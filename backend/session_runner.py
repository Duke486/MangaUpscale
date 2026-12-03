"""Streaming batch runner with resident GPU engine, prefetching, and JSON-line IPC."""

import argparse
import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import threading
import time
import uuid
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path, PurePosixPath

from cache_store import (
    BookSourceReader,
    CacheStore,
    book_id_for,
    discover_books,
    fast_sample,
)
from control import Stopped, set_hook
from core.errors import error_report
from core.imaging import check_blank_result, open_generated, sha
from core.platform_win import is_remote_path, keep_awake, single_gpu_mutex, source_signature
from core.rules import choose, output_size, page_scale, rules_for
from path_identity import same_location
from PIL import Image
from runtime_config import load_runtime


class _HashingFile:
    """Sequential write-through file wrapper computing SHA-256 in a single pass."""

    def __init__(self, fileobj):
        self._file = fileobj
        self._hasher = hashlib.sha256()
        self._pos = 0

    def write(self, data):
        mv = memoryview(data).cast("B")
        written = self._file.write(mv)
        if written:
            self._hasher.update(mv[:written])
            self._pos += written
        return written

    def flush(self):
        self._file.flush()

    def tell(self):
        return self._pos

    def seekable(self):
        return False

    def writable(self):
        return True

    def readable(self):
        return False

    def hexdigest(self):
        return self._hasher.hexdigest()

    def close(self):
        self._file.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


signature_of = source_signature


def resolve_output_targets(items, output_root: Path, conflicts="number"):
    """Assign conflict-free .cbz output paths while protecting source directories."""
    output_root = Path(output_root).resolve()
    planned = []
    reserved = set()

    for item in items:
        src = Path(item["source"]).resolve()
        base_root = Path(item["base_root"]).resolve()
        is_single = bool(item.get("single_file"))

        if item["kind"] == "folder":
            if same_location(output_root, src) or src in output_root.parents:
                raise ValueError("output_overlaps_input")
            rel = Path(src.name) / (src.name + ".cbz")
        elif src.parent == base_root and is_single:
            rel = Path(src.stem + ".cbz")
        else:
            if same_location(output_root, base_root) or base_root in output_root.parents:
                raise ValueError("output_overlaps_input")
            rel = Path(base_root.name) / src.relative_to(base_root).with_suffix(".cbz")

        dest = (output_root / rel).resolve()
        if same_location(dest, src) or src in dest.parents:
            raise ValueError("output_overlaps_input")
        if (
            not is_single
            and item["kind"] != "folder"
            and (same_location(dest, base_root) or base_root in dest.parents)
        ):
            raise ValueError("output_overlaps_input")

        reserved.add(str(dest).casefold())
        planned.append((item, src, dest))

    occupied = set()
    targets = {}
    skipped_conflicts = 0

    for item, src, dest in planned:
        candidate = dest
        folded = str(candidate).casefold()
        if folded in occupied:
            if conflicts is None:
                raise ValueError("output_name_collision")
            if conflicts == "skip":
                skipped_conflicts += 1
                continue
            num = 1
            while True:
                candidate = dest.with_name(f"{dest.stem}({num}).cbz")
                folded = str(candidate).casefold()
                if folded not in occupied and folded not in reserved:
                    break
                num += 1
        if same_location(candidate, src):
            raise ValueError("output_overlaps_input")
        occupied.add(folded)
        targets[item["book_id"]] = candidate

    return targets, skipped_conflicts


class SessionController:
    """In-process streaming coordinator with cooperative pause/stop/switch/rework."""

    def __init__(
        self,
        store: CacheStore,
        runtime_path: Path,
        emit=None,
        engine=None,
        auto_clean_pages=True,
    ):
        self.store = store
        self.runtime_path = Path(runtime_path)
        self.runtime = (
            load_runtime(self.runtime_path) if self.runtime_path.is_file() else {"models": {}}
        )
        self.emit_fn = emit or (lambda **kw: None)
        self._engine = engine
        self.auto_clean_pages = auto_clean_pages

        self._lock = threading.Lock()
        self._emit_lock = threading.RLock()
        self._stop_all = False
        self._paused = False
        self._abort_current_book = False
        self._switch_to = None
        self._rework_requests = {}  # book_id -> mode ("manga" | "flat" | "color" | "skip")
        self._default_mode_update = None  # (mode, force)
        self._current_book_id = None
        self._model_hashes = {}

    def emit(self, **payload):
        payload.setdefault("ts", time.time())
        with self._emit_lock:
            self.emit_fn(**payload)

    def request_stop(self):
        with self._lock:
            self._stop_all = True
            self._paused = False

    def set_paused(self, paused: bool):
        with self._lock:
            self._paused = bool(paused)
        self.emit(event="pause_changed", paused=self._paused)

    def request_book_action(self, book_id: str, action: str, mode: str = None):
        with self._lock:
            if action == "switch":
                self._switch_to = book_id
                if self._current_book_id and self._current_book_id != book_id:
                    self._abort_current_book = True
            elif action in ("rework", "restart-bw"):
                self._rework_requests[book_id] = mode
                if self._current_book_id == book_id:
                    self._switch_to = book_id
                    self._abort_current_book = True
            elif action == "skip":
                self._rework_requests[book_id] = "skip"
                if self._current_book_id == book_id:
                    self._abort_current_book = True

    def request_default_mode(self, mode: str, force: bool = False):
        with self._lock:
            self._default_mode_update = (mode, bool(force))

    def _check_stop_only(self):
        with self._lock:
            if self._stop_all:
                raise Stopped("stopped_by_user")

    def _check_hook(self, pause=True):
        acknowledged = False
        while True:
            with self._lock:
                if self._stop_all:
                    raise Stopped("stopped_by_user")
                if self._abort_current_book:
                    raise Stopped("book_interrupted")
                is_paused = self._paused and pause
            if not is_paused:
                if acknowledged:
                    self.emit(event="state", state="running")
                return
            if not acknowledged:
                self.emit(event="state", state="paused")
                acknowledged = True
            time.sleep(0.08)

    def _get_engine(self):
        if self._engine is None:
            from inference import Engine

            self._engine = Engine(resource_root=self.runtime.get("resource_root"))
            self._engine.emit = lambda ev: self.emit(event="engine", **ev)
        return self._engine

    def scan_sources(self, inputs, output_root, page_height=1835, samples=5, conflicts="number"):
        """Fast incremental header scan using global SQLite cache."""
        set_hook(self._check_hook)
        threshold = 2752 / page_height
        raw_list = discover_books(inputs)
        single_file = len(inputs) == 1 and Path(inputs[0]).is_file()
        books = []
        checked = 0
        selected_count = 0
        not_needed = 0
        failed_count = 0

        total_found = len(raw_list)
        self.emit(event="scan_started", total=total_found)

        for kind, path, base_root in raw_list:
            self._check_hook()
            checked += 1
            try:
                sig = signature_of(path)
                bid = book_id_for(path, sig)
                cached = self.store.get_book(bid)
                if cached and cached.get("max_scale") is not None:
                    sample_info = {
                        "sample_count": cached["sample_count"],
                        "max_display_scale": cached["max_scale"],
                        "min_long_edge": cached["min_long_edge"],
                    }
                else:
                    sample_info = fast_sample(path, count=samples)
                    self.store.upsert_sample(bid, path, sig, kind, sample_info)
                    cached = self.store.get_book(bid)

                needs = sample_info["max_display_scale"] > threshold
                if needs:
                    selected_count += 1
                else:
                    not_needed += 1

                entry = {
                    "book_id": bid,
                    "title": path.name if kind == "folder" else path.stem,
                    "filename": path.name,
                    "source": str(path),
                    "base_root": str(base_root),
                    "kind": kind,
                    "single_file": single_file,
                    "signature": sig,
                    "needs_upscale": needs,
                    "min_long_edge": sample_info["min_long_edge"],
                    "max_display_scale": sample_info["max_display_scale"],
                    "preferred_mode": cached.get("preferred_mode") if cached else None,
                    "skip_flag": bool(cached.get("skip_flag")) if cached else False,
                    "state": "queued" if needs else "not_needed",
                }
                books.append(entry)
            except Stopped:
                raise
            except Exception as exc:
                failed_count += 1
                bid = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:24]
                books.append(
                    {
                        "book_id": bid,
                        "title": path.name,
                        "filename": path.name,
                        "source": str(path),
                        "base_root": str(base_root),
                        "kind": kind,
                        "single_file": single_file,
                        "signature": {"size": 0, "mtime_ns": 0},
                        "needs_upscale": False,
                        "state": "failed",
                        "error_type": type(exc).__name__,
                    }
                )

            evaluated = checked - failed_count
            pct = round(100 * selected_count / evaluated, 1) if evaluated else None
            self.emit(
                event="scan_progress",
                checked=checked,
                total=total_found,
                selected=selected_count,
                not_needed=not_needed,
                failed=failed_count,
                needs_upscale_percent=pct,
            )

        selected_items = [b for b in books if b.get("needs_upscale")]
        targets, skipped_conflicts = resolve_output_targets(
            selected_items, Path(output_root), conflicts=conflicts
        )
        for b in books:
            bid = b["book_id"]
            if bid in targets:
                target = targets[bid]
                b["output_path"] = str(target)
                if b.get("skip_flag"):
                    b["state"] = "skipped-user"
                elif target.is_file():
                    b["state"] = "skipped-existing"
            elif b.get("needs_upscale"):
                b["state"] = "skipped-conflict"

        summary = {
            "checked": checked,
            "selected": selected_count,
            "not_needed": not_needed,
            "failed": failed_count,
            "needs_upscale_percent": (
                round(100 * selected_count / (checked - failed_count), 1)
                if (checked - failed_count) > 0
                else None
            ),
            "scan_complete": True,
            "name_conflicts_skipped": skipped_conflicts,
        }
        self.emit(event="scan_complete", summary=summary, books=books)
        return summary, books

    def run_session(
        self,
        inputs,
        output_root,
        default_mode="manga",
        page_height=1835,
        samples=5,
        skip_above_recommended=True,
        conflicts="number",
        only_book_ids=None,
        report_only=False,
    ):
        set_hook(self._check_hook)
        with keep_awake():
            summary, books = self.scan_sources(
                inputs, output_root, page_height=page_height, samples=samples, conflicts=conflicts
            )
            if report_only:
                self.emit(event="session_finished", state="reported", summary=summary)
                return {"state": "reported", "summary": summary, "books": books}

            book_map = {b["book_id"]: b for b in books if b.get("output_path")}
            if only_book_ids:
                allow = set(only_book_ids)
                ordered_ids = [bid for bid in book_map if bid in allow]
            else:
                ordered_ids = list(book_map.keys())

            pending = deque(ordered_ids)
            force_rebuild_ids = set()
            completed_set = set()
            failed_map = {}
            skipped_set = set()
            blocked = False

            def emit_batch(state="running"):
                self.emit(
                    event="batch_progress",
                    state=state,
                    task_total=len(ordered_ids),
                    task_completed=len(completed_set),
                    task_failed=len(failed_map),
                    task_skipped=len(skipped_set),
                )

            emit_batch("running")
            if not ordered_ids:
                final_state = "finished_with_errors" if summary["failed"] else "finished"
                self.emit(event="session_finished", state=final_state, summary=summary)
                return {"state": final_state, "summary": summary, "books": books}

            with (
                single_gpu_mutex(),
                ThreadPoolExecutor(max_workers=1) as prefetch_pool,
                ThreadPoolExecutor(max_workers=1) as packager_pool,
            ):
                prefetch_future = None
                prefetch_id = None
                pending_packs = deque()

                def settle_pack(p_bid, p_mode, p_target, p_fut, swallow_stopped=False):
                    nonlocal blocked
                    try:
                        p_fut.result()
                    except Stopped:
                        if swallow_stopped:
                            return
                        raise
                    except Exception as exc:
                        rep = error_report(exc)
                        failed_map[p_bid] = rep
                        completed_set.discard(p_bid)
                        self.emit(
                            event="book_state",
                            book_id=p_bid,
                            state="failed",
                            code=rep.get("code"),
                            error_type=rep.get("error_type"),
                            page=rep.get("page"),
                        )
                        if (
                            rep.get("code") == "insufficient_disk_space"
                            or rep.get("winerror") == 112
                        ):
                            blocked = True
                        emit_batch()
                        return
                    completed_set.add(p_bid)
                    failed_map.pop(p_bid, None)
                    force_rebuild_ids.discard(p_bid)
                    self.emit(
                        event="book_state",
                        book_id=p_bid,
                        state="complete",
                        mode=p_mode,
                        output_path=str(p_target),
                    )
                    emit_batch()

                def drain_packs(only_done=False, book_id=None, swallow_stopped=False):
                    if book_id is not None:
                        if not any(entry[0] == book_id for entry in pending_packs):
                            return
                        while pending_packs:
                            entry = pending_packs.popleft()
                            settle_pack(*entry, swallow_stopped=swallow_stopped)
                            if entry[0] == book_id:
                                break
                        return
                    if only_done:
                        remaining = deque()
                        while pending_packs:
                            entry = pending_packs.popleft()
                            if entry[3].done():
                                settle_pack(*entry, swallow_stopped=swallow_stopped)
                            else:
                                remaining.append(entry)
                        pending_packs.extend(remaining)
                        return
                    while pending_packs:
                        entry = pending_packs.popleft()
                        settle_pack(*entry, swallow_stopped=swallow_stopped)

                def maybe_prefetch_next():
                    nonlocal prefetch_future, prefetch_id
                    if prefetch_future is not None and not prefetch_future.done():
                        return
                    for nxt in pending:
                        cand = book_map[nxt]
                        if (
                            not cand.get("skip_flag")
                            and (
                                not Path(cand["output_path"]).is_file() or nxt in force_rebuild_ids
                            )
                            and is_remote_path(cand["source"])
                        ):
                            prefetch_id = nxt
                            prefetch_future = prefetch_pool.submit(self._prefetch_remote_book, cand)
                            break

                def wait_prefetch_if_needed(target_bid):
                    nonlocal prefetch_future, prefetch_id
                    if target_bid != prefetch_id or prefetch_future is None:
                        return
                    while not prefetch_future.done():
                        self._check_hook()
                        try:
                            prefetch_future.result(timeout=0.1)
                        except FutureTimeoutError:
                            continue
                        except Exception:
                            break
                    with contextlib.suppress(Exception):
                        prefetch_future.result()
                    prefetch_future = None
                    prefetch_id = None

                exiting_via_exc = False
                try:
                    while True:
                        drain_packs(only_done=True)
                        if blocked:
                            break

                        # Apply dynamic default style updates if requested
                        with self._lock:
                            dm_update = self._default_mode_update
                            self._default_mode_update = None
                        if dm_update is not None:
                            # Ensure any in-flight packaging finishes before inspecting completed_mode
                            drain_packs(only_done=False)
                            if blocked:
                                break
                            new_mode, force = dm_update
                            default_mode = new_mode
                            requeued = []
                            for bid in ordered_ids:
                                b = book_map[bid]
                                if force:
                                    b["preferred_mode"] = None
                                    b["skip_flag"] = False
                                    self.store.set_preference(bid, mode="", skip=False)
                                if not b.get("preferred_mode") and not b.get("skip_flag"):
                                    saved_row = self.store.get_book(bid) or {}
                                    existing_out = Path(b["output_path"]).is_file()
                                    mode_changed = bool(
                                        saved_row.get("completed_mode")
                                        and saved_row.get("completed_mode") != new_mode
                                    )
                                    if mode_changed or (
                                        force
                                        and existing_out
                                        and saved_row.get("completed_mode") != new_mode
                                    ):
                                        # Keep existing CBZ intact until the rebuilt CBZ is verified
                                        self._invalidate_bw_pages(bid, new_mode)
                                        force_rebuild_ids.add(bid)
                                    elif not existing_out:
                                        self._invalidate_bw_pages(bid, new_mode)
                                    completed_set.discard(bid)
                                    failed_map.pop(bid, None)
                                    skipped_set.discard(bid)
                                    if bid not in pending:
                                        requeued.append(bid)
                            for bid in requeued:
                                pending.append(bid)
                            self.emit(
                                event="default_mode_applied", mode=new_mode, requeued=len(requeued)
                            )

                        # Apply per-book rework or switch requests
                        with self._lock:
                            reworks = dict(self._rework_requests)
                            self._rework_requests.clear()
                            switch_target = self._switch_to
                            self._switch_to = None
                            self._abort_current_book = False

                        front_reworks = []
                        for r_bid, r_mode in reworks.items():
                            if r_bid not in book_map:
                                continue
                            drain_packs(book_id=r_bid)
                            if blocked:
                                break
                            b = book_map[r_bid]
                            if r_mode == "skip":
                                b["skip_flag"] = True
                                force_rebuild_ids.discard(r_bid)
                                self.store.set_preference(r_bid, skip=True)
                                self.store.cleanup_book_artifacts(
                                    r_bid, remove_pages=True, remove_snapshot=False
                                )
                                pending = deque(x for x in pending if x != r_bid)
                                skipped_set.add(r_bid)
                                completed_set.discard(r_bid)
                                self.emit(event="book_state", book_id=r_bid, state="skipped-user")
                            else:
                                b["preferred_mode"] = r_mode
                                b["skip_flag"] = False
                                self.store.set_preference(r_bid, mode=r_mode, skip=False)
                                self._invalidate_bw_pages(r_bid, r_mode)
                                force_rebuild_ids.add(r_bid)
                                completed_set.discard(r_bid)
                                skipped_set.discard(r_bid)
                                failed_map.pop(r_bid, None)
                                pending = deque(x for x in pending if x != r_bid)
                                front_reworks.append(r_bid)
                                self.emit(
                                    event="book_state",
                                    book_id=r_bid,
                                    state="restarting-bw",
                                    mode=r_mode,
                                )
                        if blocked:
                            break
                        for r_bid in reversed(front_reworks):
                            pending.appendleft(r_bid)

                        if (
                            switch_target
                            and switch_target in book_map
                            and switch_target not in reworks
                        ):
                            pending = deque(x for x in pending if x != switch_target)
                            pending.appendleft(switch_target)

                        if not pending:
                            drain_packs(only_done=False)
                            if blocked:
                                break
                            with self._lock:
                                has_more = bool(self._rework_requests or self._default_mode_update)
                            if has_more:
                                continue
                            break

                        bid = pending.popleft()
                        book = book_map[bid]
                        idx = ordered_ids.index(bid) + 1

                        if book.get("skip_flag"):
                            force_rebuild_ids.discard(bid)
                            skipped_set.add(bid)
                            self.emit(event="book_state", book_id=bid, state="skipped-user")
                            emit_batch()
                            continue

                        drain_packs(book_id=bid)
                        if blocked:
                            break

                        target = Path(book["output_path"])
                        force_rebuild = bid in force_rebuild_ids
                        if target.is_file() and not force_rebuild:
                            completed_set.add(bid)
                            self.emit(
                                event="book_state",
                                book_id=bid,
                                state="skipped-existing",
                                output_path=str(target),
                            )
                            emit_batch()
                            continue

                        with self._lock:
                            self._current_book_id = bid
                            self._abort_current_book = False

                        maybe_prefetch_next()

                        effective_mode = book.get("preferred_mode") or default_mode
                        self.emit(
                            event="book_started",
                            book_id=bid,
                            title=book["title"],
                            index=idx,
                            total=len(ordered_ids),
                            mode=effective_mode,
                        )

                        try:
                            wait_prefetch_if_needed(bid)
                            pack_job = self._process_single_book(
                                book=book,
                                mode=effective_mode,
                                page_height=page_height,
                                skip_above_recommended=skip_above_recommended,
                                overwrite=force_rebuild,
                                defer_packaging=True,
                            )
                            while len(pending_packs) >= 1:
                                settle_pack(*pending_packs.popleft())
                            if blocked:
                                break
                            pack_fut = packager_pool.submit(self._package_single_book, pack_job)
                            pending_packs.append((bid, effective_mode, target, pack_fut))
                        except Stopped as stop_exc:
                            if str(stop_exc) == "book_interrupted":
                                # Put current book back if it wasn't completed or skipped
                                if not book.get("skip_flag") and bid not in pending:
                                    pending.append(bid)
                                continue
                            raise
                        except Exception as exc:
                            rep = error_report(exc)
                            failed_map[bid] = rep
                            self.emit(
                                event="book_state",
                                book_id=bid,
                                state="failed",
                                code=rep.get("code"),
                                error_type=rep.get("error_type"),
                                page=rep.get("page"),
                            )
                            if (
                                rep.get("code") == "insufficient_disk_space"
                                or rep.get("winerror") == 112
                            ):
                                blocked = True
                                break
                        finally:
                            with self._lock:
                                self._current_book_id = None
                            emit_batch()
                except BaseException:
                    exiting_via_exc = True
                    raise
                finally:
                    drain_packs(only_done=False, swallow_stopped=exiting_via_exc)

            final_state = (
                "blocked"
                if blocked
                else ("finished_with_errors" if (failed_map or summary["failed"]) else "finished")
            )
            emit_batch(final_state)
            self.emit(
                event="session_finished",
                state=final_state,
                summary=summary,
                completed=len(completed_set),
                failed=len(failed_map),
                skipped=len(skipped_set),
            )
            return {
                "state": final_state,
                "summary": summary,
                "completed": len(completed_set),
                "failed": len(failed_map),
                "skipped": len(skipped_set),
            }

    def _prefetch_remote_book(self, book):
        try:
            src = Path(book["source"])
            snap_dir = self.store.book_dir(book["book_id"]) / "snapshot"
            snap_dir.mkdir(parents=True, exist_ok=True)
            dest = snap_dir / ("source" + src.suffix.lower())
            if dest.is_file() and dest.stat().st_size == book["signature"]["size"]:
                return
            partial = snap_dir / "source.prefetch.partial"
            with src.open("rb") as fsrc, partial.open("wb") as fdst:
                while True:
                    with self._lock:
                        if self._stop_all:
                            return
                    chunk = fsrc.read(4 * 1024**2)
                    if not chunk:
                        break
                    fdst.write(chunk)
            if partial.stat().st_size == book["signature"]["size"] and not dest.exists():
                partial.replace(dest)
            else:
                partial.unlink(missing_ok=True)
        except Exception:
            pass

    def _invalidate_bw_pages(self, book_id: str, new_mode: str):
        saved = self.store.get_book(book_id)
        if not saved or not saved.get("pages_json"):
            self.store.clear_book_pages(book_id)
            return
        if new_mode == "color":
            self.store.clear_book_pages(book_id)
            return
        pages = json.loads(saved["pages_json"])
        bw_orders = [p["order"] for p in pages if not p.get("color")]
        self.store.clear_book_pages(book_id, orders=bw_orders)

    def _process_single_book(
        self,
        book: dict,
        mode: str,
        page_height: int,
        skip_above_recommended: bool,
        overwrite=False,
        defer_packaging=False,
    ):
        bid = book["book_id"]
        src_path = Path(book["source"])
        target = Path(book["output_path"])
        target.parent.mkdir(parents=True, exist_ok=True)

        plan = {
            "scale": 4,
            "color_scale": 2,
            "bw_mode": mode,
            "page_height": page_height,
            "page_threshold": 2752 / page_height,
            "height_metric": "long-edge",
            "skip_above_recommended": skip_above_recommended,
        }
        rules = rules_for(mode)

        def reader_emit(**kw):
            self.emit(event="state", book_id=bid, **kw)

        with BookSourceReader(
            self.store, bid, src_path, book["signature"], emit=reader_emit
        ) as reader:
            members, pages = reader.analyse()
            page_map = {p["id"]: p for p in pages}
            total_pages = len(pages)

            required = (
                max(output_size(p, plan)[0] * output_size(p, plan)[1] * 4 for p in pages)
                + 64 * 1024**2
            )
            if shutil.disk_usage(self.store.root).free < required:
                raise ValueError("insufficient_disk_space")

            # Resolve output member names in original order
            output_names = {m["original"].casefold() for m in members if not m["image"]}
            page_output_names = {}
            for m in members:
                if not m["image"]:
                    continue
                name = str(PurePosixPath(m["original"]).with_suffix(".jpg"))
                if name.casefold() in output_names:
                    name = m["original"] + ".jpg"
                if name.casefold() in output_names:
                    raise ValueError("output_name_collision")
                output_names.add(name.casefold())
                page_output_names[m["id"]] = name

            # Precompute (rule, model_id) and group by (color, model_id, order)
            # so identical MangaJaNai height models run consecutively without swap thrashing
            page_rules = {}
            for m in members:
                if not m["image"]:
                    continue
                pid = m["id"]
                rule = choose(page_map[pid], rules)
                page_rules[pid] = (rule, rule["model"])

            scheduled = sorted(
                (m for m in members if m["image"]),
                key=lambda m: (
                    bool(page_map[m["id"]]["color"]),
                    page_rules[m["id"]][1],
                    m["order"],
                ),
            )

            pages_dir = self.store.book_dir(bid) / "pages"
            pages_dir.mkdir(parents=True, exist_ok=True)
            book_dir = self.store.book_dir(bid)

            work_plan = []
            for m in scheduled:
                pid = m["id"]
                p = page_map[pid]
                rule, model_id = page_rules[pid]
                multiplier = page_scale(p, plan)
                expected_size = output_size(p, plan)
                passthrough = multiplier == 1 and p.get("format") == "JPEG"
                variant_key = None
                rel_path = None
                out_file = None
                if not passthrough:
                    if multiplier == 1:
                        variant_key = "original-jpeg"
                    else:
                        model_cfg = self.runtime["models"][model_id]
                        mpath = Path(model_cfg["path"])
                        if model_id not in self._model_hashes:
                            self._model_hashes[model_id] = sha(mpath)
                        if (
                            model_cfg.get("sha256")
                            and self._model_hashes[model_id] != model_cfg["sha256"]
                        ):
                            raise ValueError("model_changed")
                        variant_key = (
                            model_id
                            + "-"
                            + hashlib.sha256(
                                json.dumps(
                                    {
                                        "m": self._model_hashes[model_id],
                                        "r": rule,
                                        "s": multiplier,
                                    },
                                    sort_keys=True,
                                ).encode()
                            ).hexdigest()[:12]
                        )
                    rel_path = Path("pages") / variant_key / f"{m['order']:06d}.jpg"
                    out_file = book_dir / rel_path
                work_plan.append(
                    {
                        "member": m,
                        "pid": pid,
                        "page": p,
                        "rule": rule,
                        "model_id": model_id,
                        "multiplier": multiplier,
                        "expected_size": expected_size,
                        "passthrough": passthrough,
                        "variant_key": variant_key,
                        "rel_path": rel_path,
                        "out_file": out_file,
                    }
                )

            outputs = {}
            done = 0
            pending_saves = deque()
            prefetched = None

            with (
                ThreadPoolExecutor(max_workers=1) as decoder,
                ThreadPoolExecutor(max_workers=2) as saver,
            ):

                def cancel_prefetch():
                    nonlocal prefetched
                    if prefetched is not None:
                        _, pf = prefetched
                        prefetched = None
                        if not pf.cancel():
                            try:
                                im_unused, _ = pf.result()
                                im_unused.close()
                            except BaseException:
                                pass

                def submit_prefetch_after(start_idx):
                    nonlocal prefetched
                    if prefetched is not None:
                        return
                    for j in range(start_idx + 1, len(work_plan)):
                        nxt = work_plan[j]
                        if nxt["passthrough"]:
                            continue
                        nxt_file = nxt["out_file"]
                        if (
                            nxt_file is not None
                            and nxt_file.is_file()
                            and nxt_file.stat().st_size > 0
                        ):
                            continue
                        prefetched = (
                            nxt["pid"],
                            decoder.submit(_read_and_decode, reader, nxt["member"]),
                        )
                        return

                def drain_one_save(ignore_errors=False):
                    if not pending_saves:
                        return
                    fut, meta = pending_saves.popleft()
                    try:
                        save_s, byte_len = fut.result()
                    except BaseException:
                        if ignore_errors:
                            return
                        raise
                    self.store.record_page(
                        bid,
                        meta["order"],
                        meta["variant_key"],
                        meta["rel_path"],
                        meta["size"][0],
                        meta["size"][1],
                        byte_len,
                    )
                    self.emit(
                        event="page_complete",
                        book_id=bid,
                        order=meta["order"],
                        completed=meta["completed"],
                        total=total_pages,
                        model=meta["model"],
                        color=meta["color"],
                        decode_s=meta["decode_s"],
                        inference_s=meta["inference_s"],
                        save_s=save_s,
                        cache_path=str(meta["abs_path"]),
                        size=meta["size"],
                    )

                loop_failed = False
                try:
                    for idx, item in enumerate(work_plan):
                        self._check_hook()
                        m = item["member"]
                        pid = item["pid"]
                        p = item["page"]
                        rule = item["rule"]
                        model_id = item["model_id"]
                        multiplier = item["multiplier"]
                        expected_size = item["expected_size"]

                        if item["passthrough"]:
                            outputs[pid] = (None, page_output_names[pid])
                            done += 1
                            self.emit(
                                event="page_complete",
                                book_id=bid,
                                order=m["order"],
                                completed=done,
                                total=total_pages,
                                model="original",
                                color=p["color"],
                                passthrough=True,
                                size=expected_size,
                            )
                            continue

                        variant_key = item["variant_key"]
                        rel_path = item["rel_path"]
                        out_file = item["out_file"]
                        out_file.parent.mkdir(parents=True, exist_ok=True)

                        # Fast check existing page cache without re-decoding whole JPEG unless size mismatches
                        cache_hit = False
                        if out_file.is_file() and out_file.stat().st_size > 0:
                            try:
                                with open_generated(out_file, expected_size) as im_chk:
                                    if im_chk.format == "JPEG":
                                        cache_hit = True
                            except Exception:
                                out_file.unlink(missing_ok=True)

                        if cache_hit:
                            outputs[pid] = (out_file, page_output_names[pid])
                            done += 1
                            self.store.record_page(
                                bid,
                                m["order"],
                                variant_key,
                                rel_path,
                                expected_size[0],
                                expected_size[1],
                                out_file.stat().st_size,
                            )
                            self.emit(
                                event="page_complete",
                                book_id=bid,
                                order=m["order"],
                                completed=done,
                                total=total_pages,
                                model=model_id if multiplier > 1 else "original",
                                color=p["color"],
                                cached=True,
                                cache_path=str(out_file),
                                size=expected_size,
                            )
                            continue

                        self.emit(
                            event="state",
                            book_id=bid,
                            state="keep-original" if multiplier == 1 else "page-inference",
                            completed=done,
                            total=total_pages,
                            model="original" if multiplier == 1 else model_id,
                        )

                        if prefetched is not None and prefetched[0] == pid:
                            _, pf = prefetched
                            prefetched = None
                            im, decode_s = pf.result()
                        else:
                            cancel_prefetch()
                            im, decode_s = _read_and_decode(reader, m)

                        # Prefetch and decode next inference page while GPU works on current page
                        submit_prefetch_after(idx)

                        try:
                            t1 = time.perf_counter()
                            if multiplier == 1:
                                result_img = im.copy()
                            else:
                                engine = self._get_engine()
                                result_img = engine.upscale(
                                    im,
                                    self.runtime["models"][model_id],
                                    rule,
                                    p["color"] or mode == "color",
                                )
                                check_blank_result(im, result_img, m["order"])
                            inference_s = round(time.perf_counter() - t1, 3)
                        finally:
                            im.close()

                        while len(pending_saves) >= 2:
                            drain_one_save()

                        done += 1
                        outputs[pid] = (out_file, page_output_names[pid])
                        pending_saves.append(
                            (
                                saver.submit(
                                    _encode_jpeg_atomic, result_img, out_file, expected_size
                                ),
                                {
                                    "order": m["order"],
                                    "completed": done,
                                    "model": "original" if multiplier == 1 else model_id,
                                    "color": p["color"],
                                    "decode_s": decode_s,
                                    "inference_s": inference_s,
                                    "variant_key": variant_key,
                                    "rel_path": rel_path,
                                    "abs_path": out_file,
                                    "size": expected_size,
                                },
                            )
                        )
                except BaseException:
                    loop_failed = True
                    raise
                finally:
                    cancel_prefetch()
                    while pending_saves:
                        drain_one_save(ignore_errors=loop_failed)

            pack_job = {
                "book_id": bid,
                "source_path": src_path,
                "local_archive_path": reader.local_archive_path,
                "target": target,
                "mode": mode,
                "page_height": page_height,
                "overwrite": overwrite,
                "members": members,
                "outputs": outputs,
                "total_pages": total_pages,
            }

        if not defer_packaging:
            self._package_single_book(pack_job)
        return pack_job

    def _package_single_book(self, pack_job: dict):
        """Package CBZ with single-pass SHA-256, verify, publish atomically, and clean cache."""
        bid = pack_job["book_id"]
        src_path = pack_job["source_path"]
        local_archive_path = pack_job["local_archive_path"]
        target = pack_job["target"]
        mode = pack_job["mode"]
        page_height = pack_job["page_height"]
        overwrite = pack_job["overwrite"]
        members = pack_job["members"]
        outputs = pack_job["outputs"]
        total_pages = pack_job["total_pages"]

        needs_source = any((not m["image"]) or (outputs[m["id"]][0] is None) for m in members)
        partial = target.with_name(f"{target.name}.{uuid.uuid4().hex[:8]}.partial")
        expected_names = []
        crc_check_sizes = {}
        self.emit(
            event="state",
            book_id=bid,
            state="packaging-jpeg",
            completed=0,
            total=total_pages,
        )
        src_zip = None
        try:
            if needs_source and not src_path.is_dir():
                src_zip = zipfile.ZipFile(local_archive_path or src_path, "r")

            def read_source_member(m):
                if src_path.is_dir():
                    return (src_path / m["original"]).read_bytes()
                zip_name = m.get("zip_member") or m["id"]
                return src_zip.read(zip_name)

            packed = 0
            try:
                with _HashingFile(partial.open("xb")) as hfile:
                    with zipfile.ZipFile(
                        hfile, "w", compression=zipfile.ZIP_STORED, allowZip64=True
                    ) as dst:
                        for m in members:
                            self._check_stop_only()
                            if m["image"]:
                                cpath, out_name = outputs[m["id"]]
                                data = (
                                    read_source_member(m) if cpath is None else cpath.read_bytes()
                                )
                                dst.writestr(out_name, data)
                                crc_check_sizes[out_name] = len(data)
                                expected_names.append(out_name)
                                packed += 1
                                if packed == total_pages or packed % 10 == 0:
                                    self.emit(
                                        event="state",
                                        book_id=bid,
                                        state="packaging-jpeg",
                                        completed=packed,
                                        total=total_pages,
                                    )
                            else:
                                out_name = m["original"]
                                dst.writestr(out_name, read_source_member(m))
                                expected_names.append(out_name)
                    hfile.flush()
                    digest = hfile.hexdigest()
            finally:
                if src_zip is not None:
                    src_zip.close()
                    src_zip = None

            self.emit(
                event="state",
                book_id=bid,
                state="verifying",
                completed=total_pages,
                total=total_pages,
            )
            with zipfile.ZipFile(partial, "r") as zchk:
                if zchk.namelist() != expected_names or zchk.testzip() is not None:
                    raise ValueError("archive_verification_failed")
                for out_name, exp_len in crc_check_sizes.items():
                    if zchk.getinfo(out_name).file_size != exp_len:
                        raise ValueError("packed_size_changed")

            if target.exists() and not overwrite:
                raise FileExistsError("target_exists")

            if overwrite:
                os.replace(partial, target)
            else:
                partial.rename(target)

            self.store.mark_completed(bid, target, digest, mode, page_height)
        except BaseException:
            if src_zip is not None:
                src_zip.close()
                src_zip = None
            partial.unlink(missing_ok=True)
            raise

        # Reclaim per-page and remote snapshot caches automatically once CBZ is safely published!
        if self.auto_clean_pages:
            self.store.cleanup_book_artifacts(bid, remove_pages=True, remove_snapshot=True)


def _read_and_decode(reader: BookSourceReader, member: dict):
    t0 = time.perf_counter()
    raw_bytes = reader.read_member(member)
    im = Image.open(io.BytesIO(raw_bytes))
    try:
        im.load()
    except BaseException:
        im.close()
        raise
    return im, round(time.perf_counter() - t0, 3)


def _open_diagnostic_log(cache_root: Path):
    """Open line-buffered diagnostic stderr/stdout log under <cache>/logs/, rotating at 5 MB."""
    log_dir = Path(cache_root) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "session-stderr.log"
    max_bytes = 5 * 1024 * 1024
    try:
        if log_path.is_file() and log_path.stat().st_size > max_bytes:
            prev = log_dir / "session-stderr.prev.log"
            try:
                log_path.replace(prev)
            except OSError:
                log_path.write_text("", encoding="utf-8")
    except OSError:
        pass
    return log_path.open("a", encoding="utf-8", buffering=1, errors="replace")


def _encode_jpeg_atomic(result_img: Image.Image, out_file: Path, expected_size: tuple):
    t0 = time.perf_counter()
    try:
        if result_img.size != expected_size:
            raise ValueError("wrong_output_size")
        if result_img.mode not in ("RGB", "L"):
            result_img = result_img.convert("RGB")
        buf = io.BytesIO()
        result_img.save(buf, format="JPEG", quality=95, subsampling=0)
        data = buf.getvalue()
        tmp = out_file.with_suffix(".jpg.tmp")
        tmp.write_bytes(data)
        tmp.replace(out_file)
        return round(time.perf_counter() - t0, 3), len(data)
    finally:
        result_img.close()


def main():
    from parent_guard import start as guard_parent

    guard_parent()
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, help="JSON session config file")
    args = parser.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    out_stream = sys.stdout
    write_lock = threading.Lock()

    def send_message(**payload):
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with write_lock:
            try:
                out_stream.write(line)
                out_stream.flush()
            except OSError:
                pass

    # Redirect stray library stdout/stderr to a rotating diagnostic log while keeping IPC handle
    diag_log = _open_diagnostic_log(Path(cfg["cache"]))
    sys.stdout = diag_log
    sys.stderr = diag_log

    store = CacheStore(cfg["cache"])
    runner = SessionController(
        store=store,
        runtime_path=Path(cfg["runtime"]),
        emit=send_message,
        auto_clean_pages=cfg.get("auto_clean_cache", True),
    )

    def command_listener():
        for raw_line in sys.stdin:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                cmd = json.loads(raw_line)
            except ValueError:
                continue
            act = cmd.get("cmd")
            if act == "stop":
                runner.request_stop()
                break
            elif act == "pause":
                runner.set_paused(True)
            elif act == "resume":
                runner.set_paused(False)
            elif act in ("switch", "rework", "skip"):
                runner.request_book_action(cmd["book_id"], act, cmd.get("mode"))
            elif act == "set_default_mode":
                runner.request_default_mode(cmd["mode"], cmd.get("force", False))

    listener = threading.Thread(target=command_listener, daemon=True)
    listener.start()

    exit_code = 0
    try:
        res = runner.run_session(
            inputs=cfg["inputs"],
            output_root=cfg["output"],
            default_mode=cfg.get("bw_mode", "manga"),
            page_height=int(cfg.get("page_height", 1835)),
            samples=int(cfg.get("samples", 5)),
            skip_above_recommended=bool(cfg.get("skip_large", True)),
            conflicts=cfg.get("conflicts", "number"),
            only_book_ids=cfg.get("book_ids"),
            report_only=bool(cfg.get("report_only", False)),
        )
        if res["state"] in ("blocked", "finished_with_errors"):
            exit_code = 1
    except Stopped:
        send_message(event="session_finished", state="stopped")
        exit_code = 2
    except BaseException as exc:
        rep = error_report(exc)
        send_message(event="session_error", **rep)
        exit_code = 1
    finally:
        store.close()
        sys.stdout = out_stream
        try:
            diag_log.flush()
            diag_log.close()
        except OSError:
            pass
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
