"""Synthetic-only tests for trial_reader, trial_page, and preview_service."""

import base64
import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import trial_page
from cache_store import CacheStore, book_id_for
from mode_jobs import rules_for
from PIL import Image
from pipeline import metadata, sha, write
from preview_service import ZipHandleCache, load_preview_page
from session_runner import SessionController, signature_of
from storage import signature
from trial_reader import Reader, source_signature


def _make_jpeg(size=(120, 160), color="white") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def _make_png(size=(80, 120), color=(90, 90, 90)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def _make_cbz(path: Path, pages: list[tuple[str, bytes]]):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in pages:
            zf.writestr(name, data)


class _StubEngine:
    def __init__(self, noisy=False):
        self.calls = []
        self.noisy = noisy

    def upscale(self, image, model, rule, color):
        if self.noisy:
            print("STRAY LIBRARY STDOUT NOISE")
        self.calls.append((model["path"], rule["model"], color))
        scale = 2 if color else 4
        return image.resize((image.width * scale, image.height * scale))


class TrialReaderTests(unittest.TestCase):
    def test_reader_reuses_archive_and_caches_only_requested_thumbnails(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            source = directory / "fixture.cbz"
            image = io.BytesIO()
            Image.new("RGB", (1200, 1600), "white").save(image, "JPEG")
            raw = image.getvalue()
            with zipfile.ZipFile(source, "w") as archive:
                for page in range(30):
                    archive.writestr(f"{page:03}.jpg", raw)
            base = dict(source=str(source), signature=signature(source), book=0)
            reader = Reader()
            try:
                with patch("trial_reader.zipfile.ZipFile", wraps=zipfile.ZipFile) as opened:
                    response = reader.handle(
                        dict(
                            base,
                            action="page",
                            page=17,
                            destination=str(directory / "original.page"),
                        )
                    )
                    self.assertEqual(response["total"], 30)
                    self.assertEqual((directory / "original.page").read_bytes(), raw)
                    with patch.object(
                        reader.archive, "read", wraps=reader.archive.read
                    ) as read_page:
                        reader.handle(
                            dict(
                                base,
                                action="page",
                                page=17,
                                destination=str(directory / "original.page"),
                            )
                        )
                        read_page.assert_not_called()
                    response = reader.handle(
                        dict(base, action="thumbs", pages=[12, 13], destination=str(directory))
                    )
                    self.assertEqual(response["pages"], [12, 13])
                    self.assertEqual(len(list(directory.glob("thumb-*.png"))), 2)
                    with Image.open(directory / "thumb-0-12.png") as thumb:
                        self.assertLessEqual(thumb.width, 72)
                        self.assertLessEqual(thumb.height, 96)
                    with patch.object(
                        reader.archive, "open", wraps=reader.archive.open
                    ) as read_member:
                        reader.handle(
                            dict(base, action="thumbs", pages=[12, 13], destination=str(directory))
                        )
                        read_member.assert_not_called()
                    self.assertEqual(opened.call_count, 1)
                source.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "已变化"):
                    reader.handle(
                        dict(
                            base,
                            action="page",
                            page=0,
                            destination=str(directory / "original.page"),
                        )
                    )
            finally:
                reader.close()

    def test_reader_folder_manga_pages_thumbs_and_signature_change(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            folder = directory / "FolderManga"
            folder.mkdir()
            # Deliberately non-padded names to verify natural sort (page2 before page10)
            p1 = _make_jpeg((100, 140), (200, 10, 10))
            p2 = _make_jpeg((120, 160), (10, 200, 10))
            p10 = _make_jpeg((140, 180), (10, 10, 200))
            (folder / "page10.jpg").write_bytes(p10)
            (folder / "page1.jpg").write_bytes(p1)
            (folder / "page2.jpg").write_bytes(p2)
            (folder / "readme.txt").write_text("ignored non-image", encoding="utf-8")

            sig = source_signature(folder)
            self.assertEqual(sig, signature_of(folder))
            self.assertEqual(sig, trial_page.source_signature(folder))

            base = dict(source=str(folder), signature=sig, book=1)
            reader = Reader()
            try:
                with patch(
                    "trial_reader.zipfile.ZipFile",
                    side_effect=AssertionError("folder must not open ZipFile"),
                ):
                    res0 = reader.handle(
                        dict(base, action="page", page=0, destination=str(directory / "p0.jpg"))
                    )
                    self.assertEqual(res0, {"total": 3, "page": 0, "bytes": len(p1)})
                    self.assertEqual((directory / "p0.jpg").read_bytes(), p1)

                    res1 = reader.handle(
                        dict(base, action="page", page=1, destination=str(directory / "p1.jpg"))
                    )
                    self.assertEqual(res1, {"total": 3, "page": 1, "bytes": len(p2)})
                    self.assertEqual((directory / "p1.jpg").read_bytes(), p2)

                    res2 = reader.handle(
                        dict(base, action="page", page=2, destination=str(directory / "p2.jpg"))
                    )
                    self.assertEqual(res2, {"total": 3, "page": 2, "bytes": len(p10)})
                    self.assertEqual((directory / "p2.jpg").read_bytes(), p10)

                    thumbs_dir = directory / "thumbs"
                    thumbs_res = reader.handle(
                        dict(base, action="thumbs", pages=[0, 2, 99], destination=str(thumbs_dir))
                    )
                    self.assertEqual(thumbs_res["pages"], [0, 2])
                    with Image.open(thumbs_dir / "thumb-1-0.png") as thumb:
                        self.assertLessEqual(thumb.width, 72)
                        self.assertLessEqual(thumb.height, 96)
                    with Image.open(thumbs_dir / "thumb-1-2.png") as thumb:
                        self.assertLessEqual(thumb.width, 72)
                        self.assertLessEqual(thumb.height, 96)

                # Mutating folder changes signature
                (folder / "page11.jpg").write_bytes(p1)
                with self.assertRaisesRegex(ValueError, "已变化"):
                    reader.handle(
                        dict(base, action="page", page=0, destination=str(directory / "p0.jpg"))
                    )
            finally:
                reader.close()


class TrialPageTests(unittest.TestCase):
    def test_single_shot_folder_and_cbz_passthrough(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / "FolderBook"
            folder.mkdir()
            (folder / "1.png").write_bytes(_make_png((80, 120), (80, 80, 80)))
            (folder / "2.png").write_bytes(_make_png((92, 120), (90, 90, 90)))
            (folder / "10.png").write_bytes(_make_png((104, 120), (100, 100, 100)))
            (folder / "meta.txt").write_text("ignore", encoding="utf-8")

            req_path = root / "trial_folder" / "request.json"
            base = {
                "source": str(folder),
                "signature": trial_page.source_signature(folder),
                "book": 0,
            }

            # 1. Page count (page is None)
            write(req_path, base)
            with (
                patch("parent_guard.start"),
                patch.object(sys, "argv", ["trial_page", str(req_path)]),
            ):
                with patch("builtins.print") as printed:
                    trial_page.main()
                printed.assert_called_once_with("3")

                # 2. Original extraction + thumbnails (mode omitted)
                write(req_path, {**base, "page": 1})
                trial_page.main()
                with Image.open(req_path.with_name("image.png")) as img:
                    self.assertEqual(img.size, (92, 120))
                self.assertTrue(req_path.with_name("thumb-0-0.png").is_file())
                self.assertTrue(req_path.with_name("thumb-0-1.png").is_file())
                self.assertTrue(req_path.with_name("thumb-0-2.png").is_file())

                # 3. Passthrough render on folder (page_height=1 forces scale=1)
                write(req_path, {**base, "page": 2, "mode": "manga", "plan": {"page_height": 1}})
                with patch("builtins.print") as printed:
                    trial_page.main()
                printed.assert_called_once_with("passthrough")
                with Image.open(req_path.with_name("image.png")) as img:
                    self.assertEqual(img.size, (104, 120))

            # 4. Passthrough render on CBZ
            cbz = root / "ArchiveBook.cbz"
            _make_cbz(cbz, [("001.png", _make_png((88, 120), (70, 70, 70)))])
            cbz_req = root / "trial_cbz" / "request.json"
            write(
                cbz_req,
                {
                    "source": str(cbz),
                    "signature": trial_page.source_signature(cbz),
                    "book": 1,
                    "page": 0,
                    "mode": "manga",
                    "plan": {"page_height": 1},
                },
            )
            with (
                patch("parent_guard.start"),
                patch.object(sys, "argv", ["trial_page", str(cbz_req)]),
            ):
                with patch("builtins.print") as printed:
                    trial_page.main()
                printed.assert_called_once_with("passthrough")
                with Image.open(cbz_req.with_name("image.png")) as img:
                    self.assertEqual(img.size, (88, 120))

    def test_forced_color_mode_reports_color_and_caches_runtime_and_sha(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            weights = root / "weights.bin"
            weights.write_bytes(b"synthetic-model-weights")
            runtime_path = root / "runtime.json"
            ids = {r["model"] for mode in ("manga", "flat", "color") for r in rules_for(mode)}
            write(
                runtime_path,
                {"models": {m: {"path": str(weights), "sha256": sha(weights)} for m in ids}},
            )

            # Grayscale page rendered with forced mode="color" must report "color"
            bw_bytes = _make_png((80, 120), (90, 90, 90))
            page_meta = metadata(bw_bytes)
            self.assertFalse(page_meta["color"])

            engine = _StubEngine(noisy=False)
            renderer = trial_page.TrialRenderer(runtime_path=runtime_path, engine=engine)

            with (
                patch("trial_page.sha", wraps=sha) as sha_spy,
                Image.open(io.BytesIO(bw_bytes)) as img,
            ):
                kind1 = renderer.render(
                    img,
                    page_meta,
                    {"page": 0, "mode": "color", "plan": {"page_height": 1835}},
                    root / "out1.png",
                )
                kind2 = renderer.render(
                    img,
                    page_meta,
                    {"page": 0, "mode": "color", "plan": {"page_height": 1835}},
                    root / "out2.png",
                )
                kind3 = renderer.render(
                    img,
                    page_meta,
                    {"page": 0, "mode": "manga", "plan": {"page_height": 1835}},
                    root / "out3.png",
                )
            self.assertEqual(kind1, "color")
            self.assertEqual(kind2, "color")
            self.assertEqual(kind3, "bw")
            # Model SHA-256 verified only once for the same weights file across all 3 calls
            self.assertEqual(sha_spy.call_count, 1)
            self.assertEqual(len(engine.calls), 3)
            self.assertTrue(engine.calls[0][2])
            self.assertTrue(engine.calls[1][2])
            self.assertFalse(engine.calls[2][2])

    def test_daemon_mode_cbz_folder_and_error_protocol(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cbz = root / "book.cbz"
            _make_cbz(
                cbz,
                [
                    ("001.png", _make_png((84, 120), (60, 60, 60))),
                    ("002.png", _make_png((96, 120), (80, 80, 80))),
                ],
            )
            folder = root / "folder_book"
            folder.mkdir()
            (folder / "1.png").write_bytes(_make_png((72, 100), (50, 50, 50)))
            (folder / "2.png").write_bytes(_make_png((110, 100), (90, 90, 90)))

            dest_cbz = root / "out_cbz.png"
            dest_dir = root / "out_dir.png"
            dest_err = root / "out_err.png"

            requests = [
                {
                    "id": 1,
                    "source": str(cbz),
                    "signature": trial_page.source_signature(cbz),
                    "page": 1,
                    "mode": "manga",
                    "plan": {"page_height": 1},
                    "destination": str(dest_cbz),
                },
                {
                    "id": 2,
                    "source": str(folder),
                    "signature": trial_page.source_signature(folder),
                    "page": 1,
                    "mode": "color",
                    "plan": {"page_height": 1},
                    "destination": str(dest_dir),
                },
                {
                    "id": 3,
                    "source": str(folder),
                    "signature": {"size": 0, "mtime_ns": 0},
                    "page": 0,
                    "mode": "manga",
                    "plan": {"page_height": 1},
                    "destination": str(dest_err),
                },
            ]
            stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
            proc = subprocess.run(
                [sys.executable, "-B", str(ROOT / "backend" / "trial_page.py"), "--daemon"],
                input=stdin_payload,
                text=True,
                capture_output=True,
                check=True,
                timeout=30,
            )
            lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
            self.assertEqual(len(lines), 3)

            self.assertEqual(lines[0]["id"], 1)
            self.assertTrue(lines[0]["ok"])
            self.assertEqual(lines[0]["kind"], "passthrough")
            self.assertEqual(lines[0]["path"], str(dest_cbz))
            self.assertEqual(lines[0]["bytes"], dest_cbz.stat().st_size)
            with Image.open(dest_cbz) as img:
                self.assertEqual(img.size, (96, 120))

            self.assertEqual(lines[1]["id"], 2)
            self.assertTrue(lines[1]["ok"])
            self.assertEqual(lines[1]["kind"], "passthrough")
            self.assertEqual(lines[1]["path"], str(dest_dir))
            self.assertEqual(lines[1]["bytes"], dest_dir.stat().st_size)
            with Image.open(dest_dir) as img:
                self.assertEqual(img.size, (110, 100))

            self.assertEqual(lines[2]["id"], 3)
            self.assertFalse(lines[2]["ok"])
            self.assertIn("已变化", lines[2]["error"])

    def test_daemon_redirects_stray_stdout_to_stderr(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            weights = root / "weights.bin"
            weights.write_bytes(b"weights")
            runtime_path = root / "runtime.json"
            ids = {r["model"] for mode in ("manga", "flat", "color") for r in rules_for(mode)}
            write(
                runtime_path,
                {"models": {m: {"path": str(weights), "sha256": sha(weights)} for m in ids}},
            )
            folder = root / "dir_book"
            folder.mkdir()
            (folder / "01.png").write_bytes(_make_png((80, 120), (90, 90, 90)))
            dest = root / "upscaled.png"
            req = {
                "id": 42,
                "source": str(folder),
                "signature": trial_page.source_signature(folder),
                "page": 0,
                "mode": "color",
                "plan": {"page_height": 1835},
                "destination": str(dest),
            }
            fake_in = io.StringIO(json.dumps(req) + "\n")
            fake_out = io.StringIO()
            fake_err = io.StringIO()
            renderer = trial_page.TrialRenderer(
                runtime_path=runtime_path, engine=_StubEngine(noisy=True)
            )
            with (
                patch.object(sys, "stdin", fake_in),
                patch.object(sys, "stdout", fake_out),
                patch.object(sys, "stderr", fake_err),
            ):
                trial_page.run_daemon(renderer=renderer)
            # IPC stdout must contain ONLY valid JSON line
            resp = json.loads(fake_out.getvalue().strip())
            self.assertEqual(resp["id"], 42)
            self.assertTrue(resp["ok"])
            self.assertEqual(resp["kind"], "color")
            self.assertIn("STRAY LIBRARY STDOUT NOISE", fake_err.getvalue())


class PreviewServiceTests(unittest.TestCase):
    def test_zip_handle_cache_reuses_evicts_and_closes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archives = []
            for i in range(5):
                p = root / f"book_{i}.cbz"
                _make_cbz(p, [("001.png", f"payload-{i}".encode("ascii"))])
                archives.append(p)

            cache = ZipHandleCache(max_handles=4)
            try:
                with patch("preview_service.zipfile.ZipFile", wraps=zipfile.ZipFile) as opened:
                    # Repeated reads of archive 0 reuse the same open handle
                    self.assertEqual(cache.read(archives[0], "001.png"), b"payload-0")
                    self.assertEqual(cache.read(archives[0], "001.png"), b"payload-0")
                    self.assertEqual(opened.call_count, 1)
                    h0 = cache.get(archives[0])
                    self.assertIsNotNone(h0.fp)

                    # Opening 4 more archives evicts archive 0 and closes its handle
                    for i in range(1, 5):
                        self.assertEqual(
                            cache.read(archives[i], "001.png"), f"payload-{i}".encode("ascii")
                        )
                    self.assertIsNone(h0.fp)
                    self.assertEqual(len(cache._handles), 4)
            finally:
                cache.close_all()
            self.assertEqual(len(cache._handles), 0)

    def test_zero_copy_out_dir_mode_cached_and_final_cbz_plus_daemon(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cache_dir = root / "cache_pool"
            output_dir = root / "output"
            preview_tmp = root / "preview_tmp"
            weights = root / "weights.bin"
            weights.write_bytes(b"weights")
            runtime_path = root / "runtime.json"
            ids = {r["model"] for mode in ("manga", "flat", "color") for r in rules_for(mode)}
            write(
                runtime_path,
                {"models": {m: {"path": str(weights), "sha256": sha(weights)} for m in ids}},
            )

            lib = root / "Library"
            lib.mkdir()
            book = lib / "Vol01.cbz"
            _make_cbz(
                book,
                [
                    ("001.png", _make_png((80, 120), (80, 80, 80))),
                    ("002.png", _make_png((80, 120), (20, 90, 200))),
                ],
            )
            bid = book_id_for(book, signature_of(book))

            store = CacheStore(cache_dir)
            try:
                # Step 1: Fail on page 2 so page 1 stays in SQLite disk cache (zero-copy target!)
                class FailSecondEngine:
                    def __init__(self):
                        self.n = 0

                    def upscale(self, image, model, rule, color):
                        self.n += 1
                        if self.n == 2:
                            raise RuntimeError("stop_after_first")
                        scale = 2 if color else 4
                        return image.resize((image.width * scale, image.height * scale))

                runner1 = SessionController(
                    store, runtime_path, engine=FailSecondEngine(), auto_clean_pages=True
                )
                runner1.run_session([lib], output_dir, default_mode="manga", page_height=1835)
                cached_rows = store.get_cached_pages(bid)
                self.assertEqual(len(cached_rows), 1)
                expected_cache_path = str(store.book_dir(bid) / cached_rows[0]["rel_path"])

                zip_cache = ZipHandleCache(max_handles=4)
                try:
                    res_cached = load_preview_page(
                        store, bid, index=0, out_dir=str(preview_tmp), zip_cache=zip_cache
                    )
                    self.assertNotIn("original", res_cached)
                    self.assertNotIn("processed", res_cached)
                    self.assertTrue(res_cached["native"])
                    # Zero-copy: processed_path points directly to cached file on disk!
                    self.assertEqual(res_cached["processed_path"], expected_cache_path)
                    self.assertEqual(
                        res_cached["processed_bytes"], Path(expected_cache_path).stat().st_size
                    )
                    self.assertEqual(
                        Path(res_cached["original_path"]).name,
                        f"orig-{bid[:8]}-{res_cached['order']:06d}.bin",
                    )
                    self.assertEqual(
                        res_cached["original_bytes"],
                        Path(res_cached["original_path"]).stat().st_size,
                    )

                    # Default out_dir=None still returns Base64
                    res_b64 = load_preview_page(store, bid, index=0, zip_cache=zip_cache)
                    self.assertIn("original", res_b64)
                    self.assertIn("processed", res_b64)
                    self.assertEqual(
                        len(base64.b64decode(res_b64["original"])), res_cached["original_bytes"]
                    )
                finally:
                    zip_cache.close_all()

                # Step 2: Complete the book so pages are read from final CBZ
                runner2 = SessionController(
                    store, runtime_path, engine=_StubEngine(), auto_clean_pages=True
                )
                runner2.run_session([lib], output_dir, default_mode="manga", page_height=1835)
                final_cbz = output_dir / "Library" / "Vol01.cbz"
                self.assertTrue(final_cbz.is_file())

                # Verify ZipHandleCache reuses both source CBZ and final CBZ across page turns
                zip_cache = ZipHandleCache(max_handles=4)
                try:
                    with patch("preview_service.zipfile.ZipFile", wraps=zipfile.ZipFile) as opened:
                        p0 = load_preview_page(
                            store,
                            bid,
                            index=0,
                            output_path=str(final_cbz),
                            out_dir=str(preview_tmp),
                            zip_cache=zip_cache,
                        )
                        p1 = load_preview_page(
                            store,
                            bid,
                            index=1,
                            output_path=str(final_cbz),
                            out_dir=str(preview_tmp),
                            zip_cache=zip_cache,
                        )
                        # Only 2 ZipFile opens total (source CBZ + final CBZ), NOT 4!
                        self.assertEqual(opened.call_count, 2)
                    self.assertEqual(
                        Path(p0["processed_path"]).name, f"proc-{bid[:8]}-{p0['order']:06d}.bin"
                    )
                    self.assertEqual(
                        Path(p1["processed_path"]).name, f"proc-{bid[:8]}-{p1['order']:06d}.bin"
                    )
                    self.assertNotIn("original", p0)
                    self.assertNotIn("processed", p0)
                finally:
                    zip_cache.close_all()
            finally:
                store.close()

            # Step 3: Verify preview_service.py --daemon echoes req_id on success & error
            daemon_reqs = [
                {
                    "req_id": 101,
                    "book": bid,
                    "index": 0,
                    "output_path": str(final_cbz),
                    "out_dir": str(preview_tmp),
                },
                {
                    "req_id": 102,
                    "book": bid,
                    "index": "not-an-int",
                    "output_path": str(final_cbz),
                    "out_dir": str(preview_tmp),
                },
            ]
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(ROOT / "backend" / "preview_service.py"),
                    "--cache",
                    str(cache_dir),
                    "--daemon",
                ],
                input="\n".join(json.dumps(r) for r in daemon_reqs) + "\n",
                text=True,
                capture_output=True,
                check=True,
                timeout=30,
            )
            out_lines = [json.loads(line) for line in proc.stdout.strip().splitlines()]
            self.assertEqual(len(out_lines), 2)
            self.assertEqual(out_lines[0]["req_id"], 101)
            self.assertTrue(out_lines[0]["native"])
            self.assertIn("original_path", out_lines[0])
            self.assertIn("processed_path", out_lines[0])
            self.assertNotIn("original", out_lines[0])
            self.assertEqual(out_lines[1]["req_id"], 102)
            self.assertEqual(out_lines[1]["error"], "preview_unavailable")


if __name__ == "__main__":
    unittest.main()
