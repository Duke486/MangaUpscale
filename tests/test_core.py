"""Unit tests for backend/core primitives and v6 legacy-import isolation guard."""

from __future__ import annotations

import ast
import hashlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from control import Stopped, set_hook
from core import (
    ERROR_CODES,
    check_blank_result,
    choose,
    error_report,
    is_remote_path,
    keep_awake,
    natural,
    open_generated,
    output_size,
    page_scale,
    rules_for,
    sha,
    single_gpu_mutex,
    source_signature,
    validate_member,
)

LEGACY_V5_MODULES = frozenset(
    {
        "pipeline",
        "mode_jobs",
        "queue_runner",
        "storage",
        "demand",
        "worker",
        "book_actions",
        "default_mode",
    }
)

V6_ACTIVE_FILES = [
    ROOT / "backend" / "session_runner.py",
    ROOT / "backend" / "cache_store.py",
    ROOT / "backend" / "preview_service.py",
    ROOT / "backend" / "trial_page.py",
    ROOT / "backend" / "trial_reader.py",
]


class CoreRulesTests(unittest.TestCase):
    def test_rules_for_modes(self):
        color_rules = rules_for("color")
        self.assertEqual(len(color_rules), 2)
        self.assertTrue(color_rules[0]["color"])
        self.assertFalse(color_rules[1]["color"])
        self.assertEqual(color_rules[0]["model"], "illustration-detail-fdat-m-2x")
        self.assertEqual(color_rules[1]["model"], "illustration-detail-fdat-m-2x")

        flat_rules = rules_for("flat")
        self.assertEqual(len(flat_rules), 2)
        self.assertEqual(flat_rules[1]["model"], "flat-art-denoise2")
        self.assertEqual(flat_rules[1]["engine"], "waifu2x")

        manga_rules = rules_for("manga")
        self.assertEqual(len(manga_rules), 8)  # 1 color + 7 height buckets
        self.assertEqual(manga_rules[1]["model"], "manga-1200")
        self.assertEqual(manga_rules[-1]["model"], "manga-2048")

    def test_choose_color_and_height_buckets(self):
        rules = rules_for("manga")
        self.assertEqual(
            choose({"width": 800, "height": 1200, "color": True}, rules)["model"],
            "illustration-detail-fdat-m-2x",
        )
        self.assertEqual(
            choose({"width": 800, "height": 1000, "color": False}, rules)["model"],
            "manga-1200",
        )
        self.assertEqual(
            choose({"width": 1000, "height": 1400, "color": False}, rules)["model"],
            "manga-1400",
        )
        self.assertEqual(
            choose({"width": 1200, "height": 1600, "color": False}, rules)["model"],
            "manga-1600",
        )
        self.assertEqual(
            choose({"width": 1600, "height": 2200, "color": False}, rules)["model"],
            "manga-2048",
        )
        with self.assertRaisesRegex(ValueError, "no_matching_rule"):
            choose({"width": 100, "height": 100, "color": False}, [])

    def test_page_scale_and_output_size(self):
        plan = {
            "scale": 4,
            "color_scale": 2,
            "bw_mode": "manga",
            "page_height": 1835,
            "skip_above_recommended": True,
        }
        bw_small = {"width": 800, "height": 1200, "color": False}
        color_small = {"width": 800, "height": 1200, "color": True}
        bw_large = {"width": 1400, "height": 1900, "color": False}
        bw_huge = {"width": 1500, "height": 2100, "color": False}

        self.assertEqual(page_scale(bw_small, plan), 4)
        self.assertEqual(output_size(bw_small, plan), (3200, 4800))
        self.assertEqual(page_scale(color_small, plan), 2)
        self.assertEqual(output_size(color_small, plan), (1600, 2400))
        self.assertEqual(page_scale(bw_large, plan), 1)
        self.assertEqual(output_size(bw_large, plan), (1400, 1900))
        self.assertEqual(page_scale(bw_huge, {**plan, "page_height": 3000}), 1)
        self.assertEqual(
            page_scale(bw_small, {**plan, "bw_mode": "color"}),
            2,
        )

        # Threshold-based scaling (long-edge and fit-page)
        thresh_plan = {"scale": 4, "page_threshold": 1.5, "height_metric": "long-edge"}
        self.assertEqual(page_scale({"width": 800, "height": 1200, "color": False}, thresh_plan), 4)
        self.assertEqual(
            page_scale({"width": 1400, "height": 2000, "color": False}, thresh_plan), 1
        )


class CoreImagingTests(unittest.TestCase):
    def test_natural_sort(self):
        names = ["page10.jpg", "page2.jpg", "Page1.jpg", "page100.jpg", "page11.jpg"]
        self.assertEqual(
            sorted(names, key=natural),
            ["Page1.jpg", "page2.jpg", "page10.jpg", "page11.jpg", "page100.jpg"],
        )

    def test_validate_member(self):
        self.assertEqual(validate_member("001.jpg"), "001.jpg")
        self.assertEqual(validate_member("chapter1/001.png"), "chapter1/001.png")
        for bad in ("/abs.jpg", "../escape.jpg", "a/../b.jpg", "dir\\file.jpg", "C:file.jpg"):
            with self.assertRaisesRegex(ValueError, "unsafe_member"):
                validate_member(bad)

    def test_check_blank_result(self):
        dark = Image.new("RGB", (16, 16), (40, 40, 40))
        white_rgb = Image.new("RGB", (16, 16), (255, 255, 255))
        white_l = Image.new("L", (16, 16), 255)
        normal = Image.new("RGB", (16, 16), (120, 120, 120))

        # Non-blank output is fine
        check_blank_result(dark, normal, order=3)
        # Blank input producing blank output is fine
        check_blank_result(white_rgb, white_rgb, order=4)

        # Dark input producing blank RGB or L output raises with .page
        with self.assertRaisesRegex(ValueError, "unexpected_blank_page") as ctx:
            check_blank_result(dark, white_rgb, order=7)
        self.assertEqual(ctx.exception.page, 7)

        with self.assertRaisesRegex(ValueError, "unexpected_blank_page") as ctx_l:
            check_blank_result(dark, white_l, order=9)
        self.assertEqual(ctx_l.exception.page, 9)

    def test_open_generated_and_max_pixels_restored(self):
        buf = io.BytesIO()
        Image.new("RGB", (64, 96), (10, 20, 30)).save(buf, format="PNG")
        raw = buf.getvalue()

        prev_max = Image.MAX_IMAGE_PIXELS
        with open_generated(io.BytesIO(raw), (64, 96)) as im:
            self.assertEqual(im.size, (64, 96))
        self.assertEqual(Image.MAX_IMAGE_PIXELS, prev_max)

        with self.assertRaisesRegex(ValueError, "wrong_output_size"):
            open_generated(io.BytesIO(raw), (32, 48))
        self.assertEqual(Image.MAX_IMAGE_PIXELS, prev_max)

    def test_sha_and_stop_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.bin"
            payload = b"manga-upscale-core-test" * 100
            p.write_bytes(payload)
            self.assertEqual(sha(p), hashlib.sha256(payload).hexdigest())

            def abort_hook(pause=True):
                raise Stopped("stopped_by_user")

            set_hook(abort_hook)
            try:
                with self.assertRaises(Stopped):
                    sha(p)
            finally:
                set_hook(None)


class CorePlatformWinTests(unittest.TestCase):
    def test_source_signature_file_and_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f = root / "book.cbz"
            f.write_bytes(b"hello world")
            sig_file = source_signature(f)
            st = f.stat()
            self.assertEqual(sig_file, {"size": st.st_size, "mtime_ns": st.st_mtime_ns})

            folder = root / "folder_book"
            folder.mkdir()
            self.assertEqual(source_signature(folder), {"size": 0, "mtime_ns": 0})
            (folder / "01.png").write_bytes(b"1234")
            (folder / "02.png").write_bytes(b"567890")
            sub = folder / "nested"
            sub.mkdir()
            (sub / "ignored.png").write_bytes(b"should_not_count")

            sig_dir = source_signature(folder)
            self.assertEqual(sig_dir["size"], 10)
            self.assertEqual(
                sig_dir["mtime_ns"],
                max((folder / "01.png").stat().st_mtime_ns, (folder / "02.png").stat().st_mtime_ns),
            )

    def test_is_remote_path(self):
        self.assertTrue(is_remote_path(r"\\server\share\book.cbz"))
        self.assertTrue(is_remote_path("//server/share/book.cbz"))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(is_remote_path(tmp))

    def test_single_gpu_mutex_cross_thread_exclusivity(self):
        mutex_name = f"Local\\MangaUpscaleTestMutex_{uuid.uuid4().hex}"
        if os.name != "nt":
            with single_gpu_mutex(mutex_name):
                pass
            return

        entered = threading.Event()
        release = threading.Event()
        holder_err = []

        def holder():
            try:
                with single_gpu_mutex(mutex_name):
                    entered.set()
                    release.wait(timeout=5.0)
            except BaseException as exc:
                holder_err.append(exc)
                entered.set()

        t = threading.Thread(target=holder)
        t.start()
        try:
            self.assertTrue(entered.wait(timeout=5.0))
            self.assertEqual(holder_err, [])
            with (
                self.assertRaisesRegex(RuntimeError, "another_janai_task_is_running"),
                single_gpu_mutex(mutex_name),
            ):
                pass
        finally:
            release.set()
            t.join(timeout=5.0)

        # Acquiring again after holder releases must succeed
        with single_gpu_mutex(mutex_name):
            pass

    def test_keep_awake_context_manager(self):
        if os.name == "nt":
            with (
                patch("ctypes.windll.kernel32.SetThreadExecutionState", return_value=1) as mock_es,
                keep_awake(),
            ):
                pass
            self.assertEqual(mock_es.call_count, 2)
            self.assertEqual(mock_es.call_args_list[0].args, (0x80000001,))
            self.assertEqual(mock_es.call_args_list[1].args, (0x80000000,))
        else:
            with keep_awake():
                pass


class CoreErrorsTests(unittest.TestCase):
    def test_error_report_known_unknown_and_stopped(self):
        self.assertIn("insufficient_disk_space", ERROR_CODES)
        self.assertIn("unexpected_blank_page", ERROR_CODES)

        err = ValueError("unexpected_blank_page")
        err.page = 12
        rep = error_report(err)
        self.assertEqual(rep["state"], "failed")
        self.assertEqual(rep["error_type"], "ValueError")
        self.assertEqual(rep["code"], "unexpected_blank_page")
        self.assertEqual(rep["page"], 12)
        self.assertEqual(rep["pid"], os.getpid())
        self.assertIsInstance(rep["frames"], list)

        rep_unknown = error_report(RuntimeError("some_unrecognized_message"))
        self.assertEqual(rep_unknown["code"], "processing_failed")
        self.assertEqual(rep_unknown["state"], "failed")

        rep_stopped = error_report(Stopped("stopped_by_user"))
        self.assertEqual(rep_stopped["state"], "stopped")
        self.assertEqual(rep_stopped["error_type"], "Stopped")


class CoreImportGuardTests(unittest.TestCase):
    def _collect_imported_modules(self, path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        return imported

    def test_no_v6_or_core_module_imports_legacy_v5(self):
        core_files = sorted((ROOT / "backend" / "core").glob("*.py"))
        self.assertTrue(core_files, "backend/core must contain Python modules")
        for path in [*core_files, *V6_ACTIVE_FILES]:
            imported = self._collect_imported_modules(path)
            violations = []
            for mod in sorted(imported):
                parts = mod.split(".")
                top = parts[1] if len(parts) > 1 and parts[0] == "backend" else parts[0]
                if top in LEGACY_V5_MODULES:
                    violations.append(mod)
            self.assertEqual(
                violations,
                [],
                f"{path.relative_to(ROOT)} must not import legacy v5 modules: {violations}",
            )

    def test_core_importable_from_project_root_without_backend_on_sys_path(self):
        code = (
            "import sys; "
            f"sys.path = [p for p in sys.path if not p.replace('\\\\', '/').endswith('/backend')]; "
            f"sys.path.insert(0, {str(ROOT)!r}); "
            "from backend.core import rules_for, choose, page_scale, output_size, "
            "natural, validate_member, check_blank_result, open_generated, sha, "
            "single_gpu_mutex, keep_awake, is_remote_path, source_signature, "
            "ERROR_CODES, error_report; "
            "assert len(rules_for('manga')) == 8; "
            "assert 'unsafe_member' in ERROR_CODES; "
            "print('OK')"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        self.assertEqual(proc.stdout.strip(), "OK")


if __name__ == "__main__":
    unittest.main()
