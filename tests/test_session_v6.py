"""Synthetic unit tests for the new SQLite global cache pool and streaming session runner."""

import io
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend")]

from cache_store import CacheStore, book_id_for
from pipeline import sha, write
from preview_service import load_preview_page
from session_runner import SessionController, _open_diagnostic_log, signature_of


class CountingEngine:
    def __init__(self, fail_at=0, on_upscale=None, tint_by_model=False):
        self.calls = 0
        self.fail_at = fail_at
        self.on_upscale = on_upscale
        self.tint_by_model = tint_by_model
        self.recorded_models = []

    def upscale(self, image, model, rule, color):
        self.calls += 1
        self.recorded_models.append(rule["model"])
        if self.on_upscale is not None:
            self.on_upscale(self.calls, image, model, rule, color)
        if self.calls == self.fail_at:
            raise RuntimeError("synthetic interruption")
        scale = 2 if color else 4
        out = image.resize((image.width * scale, image.height * scale))
        if self.tint_by_model:
            val = 40 if "flat" in rule["model"] else 180
            out = Image.new("RGB", out.size, (val, val, val))
        return out


def make_cbz(path: Path, pages, extra_files=None):
    with zipfile.ZipFile(path, "w") as zf:
        for item in pages:
            if len(item) == 2:
                name, color = item
                size = (80, 120)
                fmt = "PNG"
            elif len(item) == 3:
                name, color, size = item
                fmt = "PNG"
            else:
                name, color, size, fmt = item
            buf = io.BytesIO()
            Image.new("RGB", size, color).save(buf, format=fmt)
            zf.writestr(name, buf.getvalue())
        if extra_files:
            for name, raw in extra_files.items():
                zf.writestr(name, raw)


class SessionV6Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.cache = self.root / "cache_pool"
        self.output = self.root / "output"
        self.weights = self.root / "weights.bin"
        self.weights.write_bytes(b"fixture-weights")
        self.runtime = self.root / "runtime.json"
        from mode_jobs import rules_for

        ids = {r["model"] for mode in ("manga", "flat", "color") for r in rules_for(mode)}
        write(
            self.runtime,
            {"models": {m: {"path": str(self.weights), "sha256": sha(self.weights)} for m in ids}},
        )

    def test_cross_folder_cache_reuse_resident_engine_and_auto_cleanup(self):
        parent = self.root / "Library"
        sub = parent / "SeriesA"
        sub.mkdir(parents=True)
        book1 = sub / "Vol01.cbz"
        book2 = sub / "Vol02.cbz"
        make_cbz(book1, [("001.png", (90, 90, 90)), ("002.png", (20, 80, 200))])
        make_cbz(book2, [("001.png", (70, 70, 70)), ("002.png", (70, 70, 70))])

        store = CacheStore(self.cache)
        self.addCleanup(store.close)

        # 1. Scan from parent folder; verify sample metadata saved in SQLite
        events = []
        runner = SessionController(store, self.runtime, emit=lambda **kw: events.append(kw))
        summary, books = runner.scan_sources([parent], self.output, page_height=1835, samples=5)
        self.assertEqual(summary["checked"], 2)
        self.assertEqual(summary["selected"], 2)

        # 2. Scan from subfolder directly: book_id matches and fast_sample is NOT called again
        with patch("session_runner.fast_sample", side_effect=AssertionError("should hit cache")):
            sub_summary, sub_books = runner.scan_sources(
                [sub], self.output, page_height=1835, samples=5
            )
        self.assertEqual(sub_summary["selected"], 2)
        self.assertEqual({b["book_id"] for b in books}, {b["book_id"] for b in sub_books})

        # 3. Interrupt mid-book, then resume with resident engine across both books
        engine_fail = CountingEngine(fail_at=2)
        runner1 = SessionController(store, self.runtime, engine=engine_fail, auto_clean_pages=True)
        res1 = runner1.run_session([sub], self.output, default_mode="manga", page_height=1835)
        self.assertEqual(res1["failed"], 1)
        self.assertEqual(res1["completed"], 1)
        # First book failed on page 2 -> page 1 should still be cached in SQLite!
        bid1 = book_id_for(book1, signature_of(book1))
        bid2 = book_id_for(book2, signature_of(book2))
        self.assertEqual(len(store.get_cached_pages(bid1)), 1)
        # Second book finished -> its per-page temp files were auto-cleaned!
        self.assertEqual(len(store.get_cached_pages(bid2)), 0)
        self.assertFalse((self.cache / "books" / bid2 / "pages").exists())

        # 4. Resume: book2 skipped as existing, book1 reuses cached page 1 and only upscales page 2
        engine_resume = CountingEngine()
        runner2 = SessionController(
            store, self.runtime, engine=engine_resume, auto_clean_pages=True
        )
        res2 = runner2.run_session([sub], self.output, default_mode="manga", page_height=1835)
        self.assertEqual(res2["state"], "finished")
        self.assertEqual(res2["completed"], 2)
        self.assertEqual(engine_resume.calls, 1)  # Only the missing page of book1!
        self.assertEqual(len(store.get_cached_pages(bid1)), 0)

        # 5. Live preview can still read completed book directly from final CBZ + zero-copy source
        out1 = self.output / "SeriesA" / "Vol01.cbz"
        self.assertTrue(out1.is_file())
        preview = load_preview_page(store, bid1, index=0, output_path=str(out1))
        self.assertEqual(preview["count"], 2)
        self.assertTrue(preview["native"])
        self.assertIn("original", preview)
        self.assertIn("processed", preview)

    def test_output_overlap_guard_and_conflict_numbering(self):
        src = self.root / "Manga"
        src.mkdir()
        make_cbz(src / "A.zip", [("01.png", (60, 60, 60))])
        make_cbz(src / "A.cbz", [("01.png", (60, 60, 60))])

        store = CacheStore(self.cache)
        self.addCleanup(store.close)
        runner = SessionController(store, self.runtime, engine=CountingEngine())

        with self.assertRaisesRegex(ValueError, "output_overlaps_input"):
            runner.scan_sources([src], src / "nested_out", page_height=1835)

        summary, books = runner.scan_sources(
            [src], self.output, page_height=1835, conflicts="number"
        )
        outs = {Path(b["output_path"]).name for b in books}
        self.assertEqual(outs, {"A.cbz", "A(1).cbz"})

        # Reserved base names: A(1).cbz keeps its natural name while collision jumps to A(2).cbz
        make_cbz(src / "A(1).cbz", [("01.png", (60, 60, 60))])
        _, books_res = runner.scan_sources([src], self.output, page_height=1835, conflicts="number")
        by_src = {Path(b["source"]).name: Path(b["output_path"]).name for b in books_res}
        self.assertEqual(by_src["A(1).cbz"], "A(1).cbz")
        self.assertEqual(set(by_src.values()), {"A.cbz", "A(1).cbz", "A(2).cbz"})

        # Single-file output into sibling subfolder is allowed, while overwriting self is blocked
        single = src / "A.cbz"
        _, single_books = runner.scan_sources([single], src / "upscaled", page_height=1835)
        self.assertEqual(
            Path(single_books[0]["output_path"]).resolve(), (src / "upscaled" / "A.cbz").resolve()
        )
        with self.assertRaisesRegex(ValueError, "output_overlaps_input"):
            runner.scan_sources([single], src, page_height=1835)

    def test_multiple_queued_reworks_rebuild_without_aborting_unrelated_book(self):
        src = self.root / "SeriesRework"
        src.mkdir()
        b1 = src / "Vol01.cbz"
        b2 = src / "Vol02.cbz"
        b3 = src / "Vol03.cbz"
        make_cbz(b1, [("001.png", (90, 90, 90)), ("002.png", (90, 90, 90))])
        make_cbz(b2, [("001.png", (80, 80, 80)), ("002.png", (80, 80, 80))])
        make_cbz(b3, [("001.png", (70, 70, 70)), ("002.png", (70, 70, 70))])
        bid1 = book_id_for(b1, signature_of(b1))
        bid2 = book_id_for(b2, signature_of(b2))
        bid3 = book_id_for(b3, signature_of(b3))

        store = CacheStore(self.cache)
        self.addCleanup(store.close)
        events = []
        triggered = {"done": False}
        runner = None

        def on_upscale(call_idx, image, model, rule, color):
            # Trigger two reworks on already-completed books while Vol03 is actively upscaling
            if runner._current_book_id == bid3 and not triggered["done"]:
                triggered["done"] = True
                runner.request_book_action(bid1, "rework", mode="flat")
                runner.request_book_action(bid2, "rework", mode="flat")

        engine = CountingEngine(on_upscale=on_upscale, tint_by_model=True)
        runner = SessionController(
            store, self.runtime, emit=lambda **kw: events.append(kw), engine=engine
        )
        res = runner.run_session([src], self.output, default_mode="manga", page_height=1835)

        self.assertEqual(res["state"], "finished")
        self.assertEqual(res["completed"], 3)
        self.assertEqual(res["failed"], 0)
        self.assertTrue(triggered["done"])

        # Vol03 must NOT have been aborted and restarted when Vol01/Vol02 were reworked
        vol3_starts = [
            e for e in events if e.get("event") == "book_started" and e.get("book_id") == bid3
        ]
        self.assertEqual(len(vol3_starts), 1)

        # Both Vol01 and Vol02 must have rebuilt in "flat" mode (neither silently skipped)
        self.assertEqual(store.get_book(bid1)["completed_mode"], "flat")
        self.assertEqual(store.get_book(bid2)["completed_mode"], "flat")
        self.assertEqual(store.get_book(bid3)["completed_mode"], "manga")
        flat_completes = {
            e["book_id"]
            for e in events
            if e.get("event") == "book_state"
            and e.get("state") == "complete"
            and e.get("mode") == "flat"
        }
        self.assertEqual(flat_completes, {bid1, bid2})

    def test_default_mode_update_preserves_old_cbz_on_failure_and_replaces_atomically(self):
        src = self.root / "SeriesDefault"
        src.mkdir()
        b1 = src / "Vol01.cbz"
        b2 = src / "Vol02.cbz"
        make_cbz(b1, [("001.png", (90, 90, 90)), ("002.png", (90, 90, 90))])
        make_cbz(b2, [("001.png", (80, 80, 80)), ("002.png", (80, 80, 80))])
        bid1 = book_id_for(b1, signature_of(b1))
        bid2 = book_id_for(b2, signature_of(b2))

        store = CacheStore(self.cache)
        self.addCleanup(store.close)

        # Initial run builds Vol01 only in "manga" mode
        runner0 = SessionController(store, self.runtime, engine=CountingEngine(tint_by_model=True))
        res0 = runner0.run_session(
            [src], self.output, default_mode="manga", page_height=1835, only_book_ids=[bid1]
        )
        self.assertEqual(res0["state"], "finished")
        out1 = self.output / "SeriesDefault" / "Vol01.cbz"
        old_bytes = out1.read_bytes()
        old_sha = sha(out1)
        self.assertEqual(store.get_book(bid1)["output_sha256"], old_sha)

        # Second run: trigger default_mode_update("flat") during Vol02, then fail while rebuilding Vol01
        triggered = {"done": False}
        runner1 = None

        def fail_on_flat_rebuild(call_idx, image, model, rule, color):
            if runner1._current_book_id == bid2 and not triggered["done"]:
                triggered["done"] = True
                runner1.request_default_mode("flat", force=False)
            elif runner1._current_book_id == bid1 and rule["model"] == "flat-art-denoise2":
                raise RuntimeError("rebuild_failed_midway")

        runner1 = SessionController(
            store,
            self.runtime,
            engine=CountingEngine(on_upscale=fail_on_flat_rebuild, tint_by_model=True),
        )
        res1 = runner1.run_session([src], self.output, default_mode="manga", page_height=1835)
        self.assertEqual(res1["state"], "finished_with_errors")
        self.assertEqual(res1["failed"], 1)
        # Old CBZ MUST remain completely intact on disk!
        self.assertTrue(out1.is_file())
        self.assertEqual(out1.read_bytes(), old_bytes)
        self.assertEqual(sha(out1), old_sha)

        # Third run: apply default_mode_update("flat") cleanly and verify atomic replacement
        runner2 = SessionController(store, self.runtime, engine=CountingEngine(tint_by_model=True))
        runner2.request_default_mode("flat", force=False)
        res2 = runner2.run_session([src], self.output, default_mode="manga", page_height=1835)
        self.assertEqual(res2["state"], "finished")
        self.assertEqual(res2["completed"], 2)
        self.assertNotEqual(out1.read_bytes(), old_bytes)
        self.assertEqual(store.get_book(bid1)["completed_mode"], "flat")
        self.assertEqual(store.get_book(bid1)["output_sha256"], sha(out1))

    def test_model_grouped_page_ordering(self):
        src = self.root / "SeriesHeights"
        src.mkdir()
        book = src / "Mixed.cbz"
        make_cbz(
            book,
            [
                ("001.png", (80, 80, 80), (16, 1600)),  # manga-1600
                ("002.png", (20, 80, 220), (32, 48)),  # color -> illustration-detail-fdat-m-2x
                ("003.png", (80, 80, 80), (16, 1000)),  # manga-1200
                ("004.png", (80, 80, 80), (16, 1400)),  # manga-1400
                ("005.png", (80, 80, 80), (16, 1600)),  # manga-1600
                ("006.png", (80, 80, 80), (16, 1000)),  # manga-1200
                ("007.png", (20, 200, 80), (32, 48)),  # color -> illustration-detail-fdat-m-2x
                ("008.png", (80, 80, 80), (16, 1400)),  # manga-1400
            ],
        )

        store = CacheStore(self.cache)
        self.addCleanup(store.close)
        engine = CountingEngine()
        runner = SessionController(store, self.runtime, engine=engine)
        res = runner.run_session([src], self.output, default_mode="manga", page_height=1835)
        self.assertEqual(res["state"], "finished")
        self.assertEqual(
            engine.recorded_models,
            [
                "manga-1200",
                "manga-1200",
                "manga-1400",
                "manga-1400",
                "manga-1600",
                "manga-1600",
                "illustration-detail-fdat-m-2x",
                "illustration-detail-fdat-m-2x",
            ],
        )

        # Output CBZ still preserves original page order
        out_cbz = self.output / "SeriesHeights" / "Mixed.cbz"
        with zipfile.ZipFile(out_cbz, "r") as zf:
            self.assertEqual(zf.namelist(), [f"{i:03d}.jpg" for i in range(1, 9)])

    def test_single_pass_sha256_matches_output_cbz(self):
        src = self.root / "SeriesHash"
        src.mkdir()
        book = src / "WithExtras.cbz"
        make_cbz(
            book,
            [
                ("001.png", (90, 90, 90), (80, 120), "PNG"),
                ("002.jpg", (100, 100, 100), (1200, 1900), "JPEG"),  # passthrough
                ("003.png", (20, 100, 220), (80, 120), "PNG"),
            ],
            extra_files={"ComicInfo.xml": b"<ComicInfo><Title>Test</Title></ComicInfo>"},
        )
        bid = book_id_for(book, signature_of(book))

        store = CacheStore(self.cache)
        self.addCleanup(store.close)
        runner = SessionController(store, self.runtime, engine=CountingEngine())
        res = runner.run_session([src], self.output, default_mode="manga", page_height=1835)
        self.assertEqual(res["state"], "finished")

        out_cbz = self.output / "SeriesHash" / "WithExtras.cbz"
        self.assertTrue(out_cbz.is_file())
        recorded_sha = store.get_book(bid)["output_sha256"]
        self.assertEqual(recorded_sha, sha(out_cbz))
        with zipfile.ZipFile(out_cbz, "r") as zf:
            self.assertIsNone(zf.testzip())
            self.assertIn("ComicInfo.xml", zf.namelist())
            self.assertEqual(
                zf.read("ComicInfo.xml"), b"<ComicInfo><Title>Test</Title></ComicInfo>"
            )

    def test_async_packaging_overlap_and_auto_clean_and_error_propagation(self):
        src = self.root / "SeriesAsync"
        src.mkdir()
        b1 = src / "Vol01.cbz"
        b2 = src / "Vol02.cbz"
        make_cbz(b1, [("001.png", (90, 90, 90)), ("002.png", (90, 90, 90))])
        make_cbz(b2, [("001.png", (70, 70, 70)), ("002.png", (70, 70, 70))])
        bid1 = book_id_for(b1, signature_of(b1))
        bid2 = book_id_for(b2, signature_of(b2))

        store = CacheStore(self.cache)
        self.addCleanup(store.close)

        pack1_entered = threading.Event()
        vol2_upscale_started = threading.Event()
        overlapped = {"yes": False}
        complete_exists_at_emit = {}

        def emit_hook(**kw):
            if kw.get("event") == "book_state" and kw.get("state") == "complete":
                complete_exists_at_emit[kw["book_id"]] = Path(kw["output_path"]).is_file()

        runner = None

        def on_upscale(call_idx, image, model, rule, color):
            if runner._current_book_id == bid2:
                if pack1_entered.is_set():
                    overlapped["yes"] = True
                vol2_upscale_started.set()

        runner = SessionController(
            store,
            self.runtime,
            emit=emit_hook,
            engine=CountingEngine(on_upscale=on_upscale),
            auto_clean_pages=True,
        )
        orig_pack = runner._package_single_book

        def delayed_pack(pack_job):
            if pack_job["book_id"] == bid1:
                pack1_entered.set()
                vol2_upscale_started.wait(timeout=3.0)
            return orig_pack(pack_job)

        with patch.object(runner, "_package_single_book", side_effect=delayed_pack):
            res = runner.run_session([src], self.output, default_mode="manga", page_height=1835)

        self.assertEqual(res["state"], "finished")
        self.assertEqual(res["completed"], 2)
        self.assertTrue(overlapped["yes"], "Book 2 GPU work should overlap with Book 1 packaging")
        self.assertEqual(complete_exists_at_emit, {bid1: True, bid2: True})
        self.assertEqual(store.get_cached_pages(bid1), [])
        self.assertEqual(store.get_cached_pages(bid2), [])
        self.assertFalse((self.cache / "books" / bid1 / "pages").exists())
        self.assertFalse((self.cache / "books" / bid2 / "pages").exists())

        # Verify packaging errors propagate cleanly into failed_map and book_state(failed)
        src_err = self.root / "SeriesPackErr"
        src_err.mkdir()
        b3 = src_err / "Vol03.cbz"
        make_cbz(b3, [("001.png", (60, 60, 60))])
        bid3 = book_id_for(b3, signature_of(b3))
        err_events = []
        runner_err = SessionController(
            store,
            self.runtime,
            emit=lambda **kw: err_events.append(kw),
            engine=CountingEngine(),
        )
        with patch.object(
            runner_err,
            "_package_single_book",
            side_effect=ValueError("archive_verification_failed"),
        ):
            res_err = runner_err.run_session([src_err], self.output, default_mode="manga")
        self.assertEqual(res_err["state"], "finished_with_errors")
        self.assertEqual(res_err["failed"], 1)
        self.assertEqual(res_err["completed"], 0)
        states = [
            e["state"]
            for e in err_events
            if e.get("event") == "book_state" and e.get("book_id") == bid3
        ]
        self.assertEqual(states, ["failed"])

    def test_fast_disk_usage_and_diagnostic_log_rotation(self):
        store = CacheStore(self.cache)
        self.addCleanup(store.close)
        idx_row = store._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_page_cache_book_epoch'"
        ).fetchone()
        self.assertIsNotNone(idx_row)

        def db_bytes():
            total = 0
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(store.db_path) + suffix)
                if p.is_file():
                    total += p.stat().st_size
            return total

        self.assertEqual(store.fast_disk_usage_bytes(), db_bytes())

        bid = "book_usage_test"
        snap_dir = store.book_dir(bid) / "snapshot"
        snap_dir.mkdir(parents=True, exist_ok=True)
        (snap_dir / "source.cbz").write_bytes(b"x" * 2048)
        store.record_page(bid, 1, "vk", "pages/vk/000001.jpg", 100, 100, 4096)

        with_artifacts = store.fast_disk_usage_bytes()
        self.assertEqual(with_artifacts, store.disk_usage_bytes())
        self.assertEqual(with_artifacts, db_bytes() + 2048 + 4096)

        store.cleanup_book_artifacts(bid, remove_pages=True, remove_snapshot=True)
        self.assertEqual(store.fast_disk_usage_bytes(), db_bytes())

        store.record_page(bid, 2, "vk", "pages/vk/000002.jpg", 100, 100, 8192)
        self.assertEqual(store.fast_disk_usage_bytes(), db_bytes() + 8192)
        store.purge_all_temp_files()
        self.assertEqual(store.fast_disk_usage_bytes(), db_bytes())

        # Diagnostic log creation and 5MB rotation
        log_dir = self.cache / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "session-stderr.log"
        log_file.write_bytes(b"a" * (5 * 1024 * 1024 + 16))
        with _open_diagnostic_log(self.cache) as handle:
            handle.write("diagnostic-line\n")
        self.assertTrue((log_dir / "session-stderr.prev.log").is_file())
        self.assertIn("diagnostic-line", log_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
