"""Persistent JSON-line preview service backed by SQLite CacheStore and zero-copy source archives."""

import argparse
import base64
import contextlib
import json
import os
import sys
import zipfile
from collections import OrderedDict
from pathlib import Path, PurePosixPath

from cache_store import CacheStore
from core.rules import output_size


class ZipHandleCache:
    """Small LRU cache of open ZipFile handles keyed by (path, size, mtime_ns)."""

    def __init__(self, max_handles: int = 4):
        self.max_handles = max(1, int(max_handles))
        self._handles: OrderedDict[tuple[str, int, int], zipfile.ZipFile] = OrderedDict()

    def get(self, archive_path: Path) -> zipfile.ZipFile:
        path = Path(archive_path)
        s = path.stat()
        key = (str(path), s.st_size, s.st_mtime_ns)
        zf = self._handles.get(key)
        if zf is not None:
            if zf.fp is not None:
                self._handles.move_to_end(key)
                return zf
            self._handles.pop(key, None)
        # Close any stale handle for the same archive path if file changed on disk.
        for stale_key in [k for k in self._handles if k[0] == key[0] and k != key]:
            old = self._handles.pop(stale_key)
            with contextlib.suppress(Exception):
                old.close()
        zf = zipfile.ZipFile(path, "r")
        self._handles[key] = zf
        while len(self._handles) > self.max_handles:
            _, old = self._handles.popitem(last=False)
            with contextlib.suppress(Exception):
                old.close()
        return zf

    def read(self, archive_path: Path, member_name: str) -> bytes:
        return self.get(archive_path).read(member_name)

    def close_all(self):
        while self._handles:
            _, zf = self._handles.popitem(last=False)
            with contextlib.suppress(Exception):
                zf.close()


def _atomic_write_bytes(target: Path, data: bytes):
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        tmp.replace(target)
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def read_original_member(
    source_path: Path,
    cache_book_dir: Path,
    member: dict,
    zip_cache: ZipHandleCache | None = None,
) -> bytes:
    if source_path.is_dir():
        return (source_path / member["original"]).read_bytes()
    snap = cache_book_dir / "snapshot" / ("source" + source_path.suffix.lower())
    archive_file = snap if snap.is_file() else source_path
    zip_name = member.get("zip_member") or member["id"]
    if zip_cache is not None:
        return zip_cache.read(archive_file, zip_name)
    with zipfile.ZipFile(archive_file, "r") as zf:
        return zf.read(zip_name)


def build_book_entries(store: CacheStore, book_id: str, output_override: str = None):
    row = store.get_book(book_id)
    if not row or not row.get("members_json") or not row.get("pages_json"):
        return []
    members = json.loads(row["members_json"])
    pages = {p["id"]: p for p in json.loads(row["pages_json"])}
    cached_rows = store.get_cached_pages(book_id)
    latest_by_order = {}
    for cr in cached_rows:
        order = cr["page_order"]
        if order not in latest_by_order:
            p = store.book_dir(book_id) / cr["rel_path"]
            if p.is_file():
                latest_by_order[order] = (p, (cr["width"], cr["height"]))

    final_cbz = Path(output_override or row.get("output_path") or "")
    has_final = bool((output_override or row.get("output_path")) and final_cbz.is_file())

    output_names = {m["original"].casefold() for m in members if not m["image"]}
    entries = []
    for m in members:
        if not m["image"]:
            continue
        pid = m["id"]
        p = pages.get(pid, {})
        out_name = str(PurePosixPath(m["original"]).with_suffix(".jpg"))
        if out_name.casefold() in output_names:
            out_name = m["original"] + ".jpg"
        output_names.add(out_name.casefold())

        order = m["order"]
        if order in latest_by_order:
            cpath, csize = latest_by_order[order]
            entries.append(
                {
                    "order": order,
                    "member": m,
                    "color": bool(p.get("color", False)),
                    "cache": str(cpath),
                    "final": None,
                    "output_member": out_name,
                    "size": list(csize),
                }
            )
        elif has_final:
            mode = row.get("preferred_mode") or row.get("completed_mode") or "manga"
            height = row.get("completed_height") or 1835
            plan = {"scale": 4, "color_scale": 2, "bw_mode": mode, "page_height": height}
            entries.append(
                {
                    "order": order,
                    "member": m,
                    "color": bool(p.get("color", False)),
                    "cache": None,
                    "final": str(final_cbz),
                    "output_member": out_name,
                    "size": list(output_size(p, plan)) if "width" in p else [0, 0],
                }
            )

    entries.sort(key=lambda e: e["order"])
    return entries


def load_preview_page(
    store: CacheStore,
    book_id: str,
    index: int = -1,
    known=None,
    output_path: str = None,
    out_dir: str | None = None,
    zip_cache: ZipHandleCache | None = None,
):
    if not book_id:
        return {"book": "", "count": 0}
    row = store.get_book(book_id)
    if not row:
        return {"book": book_id, "count": 0}

    entries = build_book_entries(store, book_id, output_override=output_path)
    result = {"book": book_id, "count": len(entries)}
    if not entries:
        return result

    idx = len(entries) - 1 if index < 0 else max(0, min(index, len(entries) - 1))
    entry = entries[idx]
    sig = [book_id, idx, entry["cache"], entry["final"], entry["size"]]
    result["index"] = idx
    result["order"] = entry["order"]
    result["signature"] = sig
    if sig == known:
        return result

    src_path = Path(row["source_path"])
    book_dir = store.book_dir(book_id)
    original = read_original_member(src_path, book_dir, entry["member"], zip_cache=zip_cache)

    if out_dir is not None:
        out_root = Path(out_dir)
        orig_file = out_root / f"orig-{book_id[:8]}-{entry['order']:06d}.bin"
        _atomic_write_bytes(orig_file, original)
        result["original_path"] = str(orig_file)
        result["original_bytes"] = len(original)

        cache_path = Path(entry["cache"]) if entry["cache"] else None
        if cache_path is not None and cache_path.is_file():
            result["processed_path"] = entry["cache"]
            result["processed_bytes"] = cache_path.stat().st_size
        elif entry["final"]:
            if zip_cache is not None:
                processed = zip_cache.read(Path(entry["final"]), entry["output_member"])
            else:
                with zipfile.ZipFile(entry["final"], "r") as zf:
                    processed = zf.read(entry["output_member"])
            proc_file = out_root / f"proc-{book_id[:8]}-{entry['order']:06d}.bin"
            _atomic_write_bytes(proc_file, processed)
            result["processed_path"] = str(proc_file)
            result["processed_bytes"] = len(processed)
        else:
            proc_file = out_root / f"proc-{book_id[:8]}-{entry['order']:06d}.bin"
            _atomic_write_bytes(proc_file, original)
            result["processed_path"] = str(proc_file)
            result["processed_bytes"] = len(original)
        result["native"] = True
        return result

    if entry["cache"]:
        processed = Path(entry["cache"]).read_bytes()
    elif entry["final"]:
        if zip_cache is not None:
            processed = zip_cache.read(Path(entry["final"]), entry["output_member"])
        else:
            with zipfile.ZipFile(entry["final"], "r") as zf:
                processed = zf.read(entry["output_member"])
    else:
        processed = original

    result["original"] = base64.b64encode(original).decode("ascii")
    result["processed"] = base64.b64encode(processed).decode("ascii")
    result["native"] = True
    return result


def main():
    from parent_guard import start

    start()
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", required=True)
    parser.add_argument("--book", default="")
    parser.add_argument("--index", type=int, default=-1)
    parser.add_argument("--known")
    parser.add_argument("--output-path")
    parser.add_argument("--out-dir")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()

    store = CacheStore(args.cache)
    zip_cache = ZipHandleCache(max_handles=4) if args.daemon else None
    try:
        if args.daemon:
            for line in sys.stdin:
                line = line.strip()
                if not line:
                    continue
                req = {}
                try:
                    req = json.loads(line)
                    res = load_preview_page(
                        store,
                        book_id=req.get("book", ""),
                        index=int(req.get("index", -1)),
                        known=req.get("known"),
                        output_path=req.get("output_path"),
                        out_dir=req.get("out_dir"),
                        zip_cache=zip_cache,
                    )
                except Exception:
                    res = {
                        "error": "preview_unavailable",
                        "book": req.get("book", "") if isinstance(req, dict) else "",
                    }
                res["req_id"] = req.get("req_id") if isinstance(req, dict) else None
                sys.stdout.write(json.dumps(res) + "\n")
                sys.stdout.flush()
        else:
            known = json.loads(args.known) if args.known else None
            res = load_preview_page(
                store,
                book_id=args.book,
                index=args.index,
                known=known,
                output_path=args.output_path,
                out_dir=args.out_dir,
            )
            print(json.dumps(res))
    except Exception:
        print(json.dumps({"error": "preview_unavailable"}))
    finally:
        if zip_cache is not None:
            zip_cache.close_all()
        store.close()


if __name__ == "__main__":
    main()
