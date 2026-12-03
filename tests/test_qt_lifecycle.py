"""Real Qt event-loop tests for the refactored streamlined UI and SQLite TrialDialog."""

import io
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "ui_runtime"), str(ROOT / "backend")]
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PIL import Image
from PySide6.QtCore import QMimeData, QPoint, QPointF, QProcess, Qt, QTimer, QUrl
from PySide6.QtGui import QDropEvent, QImage, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

import gui
from backend.cache_store import CacheStore, book_id_for


class QtLifecycle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.window = gui.App()
        self.window.preview.shutdown()
        self.window.settings_path = self.root / "gui-settings.json"
        self.window.cache.set(str(self.root / "cache_pool"))
        self.window.output.set(str(self.root / "output"))

        self.mock_proc = Mock()
        self.mock_proc.state.return_value = QProcess.Running
        self.window.runner_proc = self.mock_proc

    def tearDown(self):
        self.window.runner_proc = None
        self.window.closing = True
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def test_size_editor_preserves_processing_parameter_and_busy_lock(self):
        self.window.threshold_input.setValue(1600)
        self.assertEqual(self.window.threshold_scale.value(), 1600)
        self.assertEqual(self.window.threshold.get(), 2752 / 1600)
        self.window.busy(True)
        self.assertFalse(self.window.threshold_input.isEnabled())
        self.window.busy(False)
        self.assertTrue(self.window.threshold_input.isEnabled())

    def test_direct_rework_buttons_preserve_commands(self):
        for action, mode in zip(
            self.window.preview.actions, ("manga", "flat", "color"), strict=True
        ):
            action.setEnabled(True)
            with patch.object(self.window.preview, "command") as command:
                action.click()
                command.assert_called_once_with("preference", mode)

    def test_default_style_update_selects_card_by_value(self):
        self.window.apply_default_mode_change("color", force=False)
        self.assertEqual(self.window.bw_mode.get(), "强制全局彩页")
        self.assertTrue(self.window.mode_buttons[2].isChecked())
        self.mock_proc.write.assert_called()

    def test_controls_remain_visible_and_pause_resume_send_ipc(self):
        self.window.resize(1280, 800)
        self.window.show()
        self.window.busy(False)
        self.assertTrue(self.window.pause_button.isVisible())
        self.assertTrue(self.window.stop_button.isVisible())
        self.assertFalse(self.window.pause_button.isEnabled())

        self.window.busy(True)
        self.assertTrue(self.window.pause_button.isEnabled())
        self.assertTrue(self.window.stop_button.isEnabled())

        self.window.pause_button.click()
        self.assertTrue(self.window.paused)
        self.assertEqual(self.window.pause_button.text(), "继续")

        self.window.pause_button.click()
        self.assertFalse(self.window.paused)
        self.assertEqual(self.window.pause_button.text(), "暂停")

        self.assertGreaterEqual(self.window.columns.handleWidth(), 8)
        before = self.window.columns.sizes()
        self.window.columns.setSizes([before[0] - 60, before[1] + 60])
        self.assertNotEqual(before, self.window.columns.sizes())

    def test_streamlined_main_ui_has_single_source_and_settings_dialog(self):
        self.window.show()
        self.app.processEvents()
        # No legacy task-session picker or "新建任务" clutter on the main screen
        self.assertFalse(hasattr(self.window, "task_picker"))
        self.assertFalse(
            any(btn.text() == "新建任务" for btn in self.window.findChildren(QPushButton))
        )
        self.assertTrue(self.window.settings_btn.isVisible())

        # Settings dialog edits output/cache and persists them
        self.window.runner_proc = None
        dlg = gui.SettingsDialog(self.window)
        try:
            dlg.output_edit.setText(str(self.root / "new_out"))
            dlg.cache_edit.setText(str(self.root / "new_cache"))
            dlg.auto_clean_check.setChecked(False)
            vals = dlg.values()
            self.assertEqual(vals["output"], str(self.root / "new_out"))
            self.assertEqual(vals["cache"], str(self.root / "new_cache"))
            self.assertFalse(vals["auto_clean_cache"])
        finally:
            dlg.close()

    def test_paths_and_recent_sources_remembered(self):
        saved = self.window.settings_path
        src_dir = str(self.root / "MyManga")
        self.window.source.set(src_dir)
        self.window.save_paths(add_recent=src_dir)
        stored = gui.controller.read_json(saved)
        self.assertEqual(stored["source"], src_dir)
        self.assertEqual(stored["output"], str(self.root / "output"))
        self.assertEqual(stored["cache"], str(self.root / "cache_pool"))
        self.assertIn(src_dir, stored["recent_sources"])

        real_read = gui.controller.read_json
        with patch(
            "gui.controller.read_json",
            side_effect=lambda path: (
                real_read(saved) if Path(path).name == "gui-settings.json" else real_read(path)
            ),
        ):
            reopened = gui.App()
        reopened.settings_path = self.root / "reopened.json"
        try:
            self.assertEqual(reopened.source.get(), src_dir)
            self.assertEqual(reopened.output.get(), str(self.root / "output"))
            self.assertEqual(reopened.cache.get(), str(self.root / "cache_pool"))
        finally:
            reopened.closing = True
            reopened.preview.shutdown()
            reopened.close()

    def test_queue_view_updates_from_runner_events(self):
        books = [
            {
                "book_id": "a" * 24,
                "title": "Vol01",
                "source": str(self.root / "Vol01.cbz"),
                "needs_upscale": True,
                "output_path": str(self.root / "output/Vol01.cbz"),
                "state": "queued",
            },
            {
                "book_id": "b" * 24,
                "title": "Vol02",
                "source": str(self.root / "Vol02.cbz"),
                "needs_upscale": False,
                "state": "not_needed",
            },
        ]
        self.window._handle_runner_event(
            {
                "event": "scan_complete",
                "summary": {"checked": 2, "selected": 1, "not_needed": 1, "failed": 0},
                "books": books,
            }
        )
        self.assertEqual(self.window.queue_list.count(), 2)
        self.window._handle_runner_event(
            {
                "event": "page_complete",
                "book_id": "a" * 24,
                "completed": 3,
                "total": 10,
                "inference_s": 0.4,
                "decode_s": 0.05,
            }
        )
        self.assertIn("3/10", self.window.queue_list.item(0).text())

    def test_full_width_thumbnails_lazy_load_and_scroll_without_inference(self):
        from trial_dialog import TrialDialog

        source = self.root / "fixture.cbz"
        image = io.BytesIO()
        Image.new("RGB", (500, 600), "white").save(image, "JPEG")
        with zipfile.ZipFile(source, "w") as archive:
            for page in range(40):
                archive.writestr(f"{page:03}.jpg", image.getvalue())
        stat = source.stat()
        sig = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        bid = book_id_for(source, sig)
        store = CacheStore(self.window.cache.get())
        store.upsert_sample(
            bid,
            source,
            sig,
            "archive",
            {"sample_count": 5, "max_display_scale": 4.5, "min_long_edge": 600},
        )
        store.close()

        books = [
            {
                "book_id": bid,
                "title": "fixture",
                "source": str(source),
                "signature": sig,
                "needs_upscale": True,
                "output_path": str(self.root / "output/fixture.cbz"),
            }
        ]
        with patch("backend.runtime_config.load_runtime", return_value={"python": sys.executable}):
            dialog = TrialDialog(self.window, books=books)
        try:
            dialog.resize(1000, 760)
            dialog.show()
            strip = dialog.thumbnail_strip
            for _ in range(500):
                if strip.count() and not strip.item(0).icon().isNull():
                    break
                QTest.qWait(10)
            self.assertEqual(strip.count(), 40)
            self.assertLess(len(list(Path(dialog.temp.name).glob("thumb-*.png"))), 40)
            bar = strip.horizontalScrollBar()
            event = QWheelEvent(
                QPointF(50, 50),
                QPointF(50, 50),
                QPoint(),
                QPoint(0, -120),
                Qt.NoButton,
                Qt.NoModifier,
                Qt.NoScrollPhase,
                False,
            )
            self.app.sendEvent(strip.viewport(), event)
            self.assertGreater(bar.value(), 0)
            bar.setValue(bar.maximum())
            for _ in range(500):
                if not strip.item(39).icon().isNull():
                    break
                QTest.qWait(10)
            self.assertFalse(strip.item(39).icon().isNull())
            with patch.object(dialog, "launch") as generation:
                strip.setCurrentRow(39)
                for _ in range(500):
                    if dialog.read_request is None:
                        break
                    QTest.qWait(10)
                generation.assert_not_called()
                dialog.mode.setCurrentIndex(dialog.mode.findData("flat"))
                generation.assert_not_called()
                dialog.generate_trial()
                generation.assert_called_once_with(39, "flat")
        finally:
            dialog.reject()

    def test_conflict_dialog_defaults_to_skip_after_ten_seconds(self):
        class FastTimer(QTimer):
            def start(self, duration):
                self.requested_duration = duration
                super().start(1)

        timer = FastTimer()
        with patch("gui.QTimer", return_value=timer):
            self.assertEqual(gui.Dialogs.output_conflicts(), "skip")
        self.assertEqual(timer.requested_duration, 10000)

        def choose_number():
            dialog = QApplication.activeModalWidget()
            self.assertIsInstance(dialog, QMessageBox)
            next(button for button in dialog.buttons() if "(1)" in button.text()).click()

        QTimer.singleShot(0, choose_number)
        self.assertEqual(gui.Dialogs.output_conflicts(), "number")

    def test_trial_loads_original_and_keeps_zoom_when_result_arrives(self):
        from trial_dialog import TrialDialog

        source = self.root / "fixture.cbz"
        data = io.BytesIO()
        Image.new("L", (500, 600), 180).save(data, "PNG")
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("002.png", data.getvalue())
            archive.writestr("001.png", data.getvalue())
        stat = source.stat()
        sig = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        bid = book_id_for(source, sig)
        store = CacheStore(self.window.cache.get())
        store.upsert_sample(
            bid,
            source,
            sig,
            "archive",
            {"sample_count": 2, "max_display_scale": 4.5, "min_long_edge": 600},
        )
        store.close()

        books = [
            {
                "book_id": bid,
                "title": "fixture",
                "source": str(source),
                "signature": sig,
                "needs_upscale": True,
                "output_path": str(self.root / "output/fixture.cbz"),
            }
        ]
        with patch("backend.runtime_config.load_runtime", return_value={"python": sys.executable}):
            dialog = TrialDialog(self.window, books=books)
        try:
            for _ in range(500):
                if dialog.original.picture:
                    break
                QTest.qWait(10)
            self.assertEqual(dialog.page.maximum(), 2)
            self.assertTrue(dialog.original.picture)
            self.assertEqual(dialog.thumbnail_strip.count(), 2)
            dialog.mode.setCurrentIndex(dialog.mode.findData(""))
            dialog.plan["page_height"] = 400
            dialog.generate_trial()
            dialog.original.set_view(3, 0.2, 0.6)
            for _ in range(500):
                if dialog.result.picture and dialog.request is None:
                    break
                QTest.qWait(10)
            self.assertIsNotNone(dialog.result.picture)
            self.assertIsNone(dialog.request)
            self.assertEqual(
                (dialog.result.zoom, dialog.result.cx, dialog.result.cy), (3, 0.2, 0.6)
            )
            self.assertEqual(
                (dialog.curtain.zoom, dialog.curtain.cx, dialog.curtain.cy), (3, 0.2, 0.6)
            )
            self.assertTrue(dialog.confirm.isEnabled())
            dialog.confirm.click()
            self.assertTrue(dialog.confirmed(0))
            dialog.default = "flat" if dialog.default == "manga" else "manga"
            self.assertTrue(dialog.confirmed(0))
        finally:
            dialog.reject()

    def test_preview_curtain_toggle_and_view_sync(self):
        from preview_panel import build_mipmap_levels

        self.window.resize(1280, 800)
        self.window.show()
        self.window.workspace.setCurrentIndex(1)
        self.app.processEvents()

        orig_img = QImage(400, 600, QImage.Format_RGB32)
        orig_img.fill(Qt.lightGray)
        proc_img = QImage(1600, 2400, QImage.Format_RGB32)
        proc_img.fill(Qt.white)

        preview = self.window.preview
        orig_levels = build_mipmap_levels(orig_img)
        proc_levels = build_mipmap_levels(proc_img)
        preview.boxes[0].set_levels(orig_levels, 1024)
        preview.boxes[1].set_levels(proc_levels, 4096)
        preview.curtain.set_pair(orig_levels, proc_levels, 1024, 4096)

        preview.sync_view(2.5, 0.35, 0.65)
        self.assertEqual(preview.stage_stack.currentIndex(), 0)
        preview.curtain_mode_btn.click()
        self.assertEqual(preview.stage_stack.currentIndex(), 1)
        self.assertEqual(preview.view_mode, "curtain")
        self.assertAlmostEqual(preview.curtain.zoom, 2.5)
        self.assertAlmostEqual(preview.curtain.cx, 0.35)
        self.assertAlmostEqual(preview.curtain.cy, 0.65)

        preview.curtain.set_view(4.0, 0.25, 0.75)
        preview.curtain.changed.emit(4.0, 0.25, 0.75)
        preview.side_mode_btn.click()
        self.assertEqual(preview.stage_stack.currentIndex(), 0)
        self.assertAlmostEqual(preview.boxes[0].zoom, 4.0)
        self.assertAlmostEqual(preview.boxes[1].cx, 0.25)
        self.assertAlmostEqual(preview.boxes[1].cy, 0.75)

    def test_preview_true_pixel_zoom_badge_and_stale_generation_rejected(self):
        import base64
        import json

        from preview_panel import DecodePair, build_mipmap_levels

        self.window.resize(1280, 800)
        self.window.show()
        self.window.workspace.setCurrentIndex(1)
        self.app.processEvents()

        preview = self.window.preview
        preview.closed = False
        preview.selected_book = "book-1"
        preview.generation = 5

        orig_img = QImage(500, 800, QImage.Format_RGB32)
        orig_img.fill(Qt.gray)
        proc_img = QImage(2000, 3200, QImage.Format_RGB32)
        proc_img.fill(Qt.white)

        # Stale generation must be discarded
        preview.decoded(
            4,
            {
                "req_id": 4,
                "book": "book-1",
                "count": 3,
                "index": 0,
                "signature": ["s0"],
                "original_levels": build_mipmap_levels(orig_img),
                "processed_levels": build_mipmap_levels(proc_img),
                "original_bytes": 100,
                "processed_bytes": 200,
            },
        )
        self.assertIsNone(preview.boxes[0].picture)

        # Matching generation applies levels and displays true pixel fit badge
        preview.decoded(
            5,
            {
                "req_id": 5,
                "book": "book-1",
                "count": 3,
                "index": 1,
                "signature": ["s1"],
                "original_levels": build_mipmap_levels(orig_img),
                "processed_levels": build_mipmap_levels(proc_img),
                "original_bytes": 100,
                "processed_bytes": 200,
            },
        )
        self.assertIsNotNone(preview.boxes[1].picture)
        self.assertTrue(preview.zoom_badge.text().startswith("适屏 ("))
        self.assertTrue(preview.zoom_badge.text().endswith("%)"))

        preview.native_size()
        self.assertEqual(preview.zoom_badge.text(), "100%")

        # Verify DecodePair supports both file paths and base64 fallback
        img_a = self.root / "orig.png"
        img_b = self.root / "proc.png"
        Image.new("RGB", (64, 64), "gray").save(img_a, "PNG")
        Image.new("RGB", (128, 128), "white").save(img_b, "PNG")

        received = []
        path_task = DecodePair(
            json.dumps(
                {
                    "book": "book-1",
                    "original_path": str(img_a),
                    "processed_path": str(img_b),
                    "original_bytes": img_a.stat().st_size,
                    "processed_bytes": img_b.stat().st_size,
                }
            ),
            7,
        )
        path_task.signals.ready.connect(lambda g, d: received.append((g, d)))
        path_task.run()
        self.assertEqual(len(received), 1)
        self.assertIn("original_levels", received[0][1])
        self.assertEqual(received[0][1]["processed_levels"][0].width(), 128)

        b64_task = DecodePair(
            json.dumps(
                {
                    "book": "book-1",
                    "original": base64.b64encode(img_a.read_bytes()).decode("ascii"),
                    "processed": base64.b64encode(img_b.read_bytes()).decode("ascii"),
                }
            ),
            8,
        )
        b64_task.signals.ready.connect(lambda g, d: received.append((g, d)))
        b64_task.run()
        self.assertEqual(len(received), 2)
        self.assertEqual(received[1][1]["original_levels"][0].width(), 64)

    def test_preview_tab_auto_collapses_and_restores_right_column(self):
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()

        self.assertEqual(self.window.workspace.currentIndex(), 0)
        self.assertTrue(self.window.right_column.isVisible())
        self.assertFalse(self.window.toggle_right_btn.isVisible())

        self.window.workspace.setCurrentIndex(1)
        self.app.processEvents()
        self.assertFalse(self.window.right_column.isVisible())
        self.assertTrue(self.window.toggle_right_btn.isVisible())

        self.window.toggle_right_btn.click()
        self.app.processEvents()
        self.assertTrue(self.window.right_column.isVisible())

        self.window.workspace.setCurrentIndex(0)
        self.app.processEvents()
        self.assertTrue(self.window.right_column.isVisible())
        self.assertFalse(self.window.toggle_right_btn.isVisible())

    def test_queue_filter_chips_and_multifile_drop_inputs(self):
        books = [
            {
                "book_id": "1" * 24,
                "title": "RunningVol",
                "source": str(self.root / "r.cbz"),
                "needs_upscale": True,
                "state": "running",
                "progress": (2, 10),
            },
            {
                "book_id": "2" * 24,
                "title": "DoneVol",
                "source": str(self.root / "d.cbz"),
                "needs_upscale": True,
                "state": "complete",
            },
            {
                "book_id": "3" * 24,
                "title": "FailVol",
                "source": str(self.root / "f.cbz"),
                "needs_upscale": True,
                "state": "failed",
            },
            {
                "book_id": "4" * 24,
                "title": "HighResVol",
                "source": str(self.root / "h.cbz"),
                "needs_upscale": False,
                "state": "not_needed",
            },
        ]
        self.window.set_queue_books(books)
        self.assertEqual(self.window.queue_list.count(), 4)

        self.window.queue_filter_buttons["needs"].click()
        self.assertEqual(self.window.queue_list.count(), 4)
        self.assertEqual(
            [self.window.queue_list.item(i).isHidden() for i in range(4)],
            [False, False, False, True],
        )

        self.window.queue_filter_buttons["active"].click()
        self.assertEqual(
            [self.window.queue_list.item(i).isHidden() for i in range(4)],
            [False, True, True, True],
        )

        self.window.queue_filter_buttons["done"].click()
        self.assertEqual(
            [self.window.queue_list.item(i).isHidden() for i in range(4)],
            [True, False, True, True],
        )

        self.window.queue_filter_buttons["failed"].click()
        self.assertEqual(
            [self.window.queue_list.item(i).isHidden() for i in range(4)],
            [True, True, False, True],
        )

        self.window.queue_filter_buttons["all"].click()
        self.assertEqual(
            [self.window.queue_list.item(i).isHidden() for i in range(4)],
            [False, False, False, False],
        )

        # Multi-file drag-and-drop populates selected_inputs() cleanly
        self.window.runner_proc = None
        f1 = self.root / "vol1.cbz"
        f2 = self.root / "vol2.cbz"
        f3 = self.root / "folder3"
        f1.write_bytes(b"a")
        f2.write_bytes(b"b")
        f3.mkdir()

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in (f1, f2, f3)])
        drop_event = QDropEvent(
            QPointF(10, 10),
            Qt.CopyAction,
            mime,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        self.window.dropEvent(drop_event)
        self.assertEqual(self.window.selected_inputs(), [str(f1), str(f2), str(f3)])
        self.assertEqual(len(self.window.extra_sources), 2)
        self.assertFalse(self.window.extra_sources_pill.isHidden())

        self.window.extra_sources_pill.click()
        self.assertEqual(self.window.selected_inputs(), [str(f1)])
        self.assertEqual(self.window.extra_sources, [])

    def test_stop_keeps_event_loop_responsive(self):
        pulses = []
        timer = QTimer()
        timer.setInterval(10)
        timer.timeout.connect(lambda: pulses.append(1))
        timer.start()
        self.assertFalse(self.window.stop())
        QTest.qWait(160)
        timer.stop()
        self.assertGreater(len(pulses), 2)
        self.mock_proc.write.assert_called()
        self.assertTrue(self.window.stopping)

    def test_theme_switching_light_dark_and_persistence(self):
        import ui.theme as theme_mod

        light_qss = theme_mod.build_stylesheet(ROOT, "light")
        dark_qss = theme_mod.build_stylesheet(ROOT, "dark")
        self.assertNotEqual(light_qss, dark_qss)
        self.assertIn("#F3F5F8", light_qss)
        self.assertIn("#0F1117", dark_qss)
        self.assertIn("QMainWindow", light_qss)
        self.assertIn("QMainWindow", dark_qss)

        self.assertEqual(self.window.set_theme("dark"), "dark")
        self.assertEqual(self.window.theme_mode, "dark")
        self.assertTrue(self.window.queue_delegate.dark)
        self.assertIn("深色", self.window.theme_btn.text())
        self.assertIn("#0F1117", self.app.styleSheet())

        stored = gui.controller.read_json(self.window.settings_path)
        self.assertEqual(stored["theme"], "dark")

        # SettingsDialog reflects active theme and keeps backward-compatible values()
        self.window.runner_proc = None
        dlg = gui.SettingsDialog(self.window)
        try:
            self.assertEqual(dlg.values()["theme"], "dark")
            dlg.theme_combo.setCurrentIndex(dlg.theme_combo.findData("light"))
            self.assertEqual(dlg.values()["theme"], "light")
        finally:
            dlg.close()

        self.assertEqual(self.window.set_theme("light"), "light")
        self.assertFalse(self.window.queue_delegate.dark)
        self.assertIn("浅色", self.window.theme_btn.text())
        self.assertEqual(gui.controller.read_json(self.window.settings_path)["theme"], "light")

    def test_health_dialog_renders_diagnostics(self):
        import json

        from PySide6.QtWidgets import QLabel

        import doctor
        from ui.widgets import HealthDialog

        mock_report = {
            "python": "3.11.9",
            "configured_python_exists": True,
            "qt_runtime_exists": True,
            "resource_root_exists": True,
            "dependencies": {
                "Pillow": "10.4.0",
                "numpy": "1.26.4",
                "torch": "2.5.1+cu124",
                "spandrel": "0.4.1",
                "tensorrt_cu12": "10.3.0",
            },
            "model_files_present": {
                "manga_1600": True,
                "waifu2x_art": True,
                "fdat_color": False,
            },
            "gpu": {
                "available": True,
                "name": "NVIDIA GeForce RTX 4090",
                "vram_gb": 24.0,
                "cuda": "12.4",
            },
            "ok": False,
        }

        with patch.object(doctor, "collect_diagnostics", return_value=mock_report, create=True):
            dialog = HealthDialog(self.window, root=ROOT)
            try:
                dialog.show()
                for _ in range(300):
                    if dialog._last_report is not None:
                        break
                    QTest.qWait(10)

                self.assertIsNotNone(dialog._last_report)
                self.assertIn("RTX 4090", dialog.gpu_name_label.text())
                self.assertIn("24.0 GB", dialog.gpu_detail_label.text())
                self.assertIn("12.4", dialog.gpu_detail_label.text())
                self.assertIn("3.11.9", dialog.runtime_summary_label.text())
                self.assertIn("2 / 3", dialog.models_badge.text())

                all_texts = [lbl.text() for lbl in dialog.findChildren(QLabel)]
                self.assertTrue(any("2.5.1+cu124" in t for t in all_texts))
                self.assertTrue(any("10.4.0" in t for t in all_texts))
                self.assertTrue(any("fdat_color" in t for t in all_texts))
                self.assertTrue(any("缺失" in t for t in all_texts))

                self.assertTrue(dialog.copy_btn.isEnabled())
                copied = json.loads(dialog.format_report_text())
                self.assertEqual(copied["gpu"]["name"], "NVIDIA GeForce RTX 4090")
            finally:
                dialog.reject()

    def test_retry_failed_button_visibility_and_dispatch(self):
        self.window.runner_proc = None
        self.window.show()
        self.app.processEvents()

        books = [
            {
                "book_id": "f1" + "0" * 22,
                "title": "FailedA",
                "source": str(self.root / "fa.cbz"),
                "needs_upscale": True,
                "state": "failed",
            },
            {
                "book_id": "ok" + "0" * 22,
                "title": "DoneB",
                "source": str(self.root / "db.cbz"),
                "needs_upscale": True,
                "state": "complete",
            },
            {
                "book_id": "f2" + "0" * 22,
                "title": "FailedC",
                "source": str(self.root / "fc.cbz"),
                "needs_upscale": True,
                "state": "failed",
            },
        ]
        self.window.set_queue_books(books)
        self.assertTrue(self.window.retry_failed_btn.isVisible())
        self.assertTrue(self.window.retry_failed_btn.isEnabled())
        self.assertIn("(2)", self.window.retry_failed_btn.text())

        with patch.object(self.window, "start") as start_mock:
            self.window.retry_failed_btn.click()
            start_mock.assert_called_once_with(True, book_ids=["f1" + "0" * 22, "f2" + "0" * 22])

        self.window.busy(True)
        self.assertFalse(self.window.retry_failed_btn.isVisible())

        self.window.busy(False)
        self.assertTrue(self.window.retry_failed_btn.isVisible())

        self.window.update_book_row("f1" + "0" * 22, state="complete")
        self.assertIn("(1)", self.window.retry_failed_btn.text())
        self.window.update_book_row("f2" + "0" * 22, state="complete")
        self.assertFalse(self.window.retry_failed_btn.isVisible())

    def test_window_size_splitter_and_logs_collapsed_persistence(self):
        saved = self.window.settings_path
        screen = QApplication.primaryScreen().availableGeometry()
        max_w = max(640, screen.width() - 24)
        max_h = max(480, screen.height() - 40)
        target_w = min(1120, max_w)
        target_h = min(720, max_h)

        self.window.resize(target_w, target_h)
        self.window.show()
        self.app.processEvents()
        self.window.columns.setSizes([460, 260])
        self.app.processEvents()
        self.window._toggle_logs()
        self.window.save_paths()

        stored = gui.controller.read_json(saved)
        self.assertEqual(stored["window_size"], [target_w, target_h])
        self.assertEqual(stored["window_maximized"], False)
        self.assertTrue(stored["logs_collapsed"])
        self.assertIsInstance(stored["splitter_sizes"], list)
        self.assertEqual(len(stored["splitter_sizes"]), 2)
        self.assertTrue(all(v > 0 for v in stored["splitter_sizes"]))
        expected_splitter = list(stored["splitter_sizes"])

        real_read = gui.controller.read_json
        with patch(
            "gui.controller.read_json",
            side_effect=lambda path: (
                real_read(saved) if Path(path).name == "gui-settings.json" else real_read(path)
            ),
        ):
            reopened = gui.App()
        reopened.settings_path = self.root / "reopened_layout.json"
        try:
            self.assertEqual(
                [reopened.size().width(), reopened.size().height()],
                [target_w, target_h],
            )
            self.assertEqual(reopened._saved_splitter_sizes, expected_splitter)
            self.assertTrue(reopened._logs_collapsed)
            self.assertEqual(reopened.log_toggle_btn.text(), "展开")
            self.assertTrue(reopened.logs.isHidden())
        finally:
            reopened.closing = True
            reopened.preview.shutdown()
            reopened.close()

        # Oversized saved window_size must clamp safely to screen available geometry
        oversized = dict(stored, window_size=[9999, 9999])
        with patch(
            "gui.controller.read_json",
            side_effect=lambda path: (
                oversized if Path(path).name == "gui-settings.json" else real_read(path)
            ),
        ):
            clamped = gui.App()
        clamped.settings_path = self.root / "clamped_layout.json"
        try:
            self.assertLessEqual(clamped.size().width(), max_w)
            self.assertLessEqual(clamped.size().height(), max_h)
        finally:
            clamped.closing = True
            clamped.preview.shutdown()
            clamped.close()

    def test_queue_apply_book_override_reset_clears_sqlite_and_ui_row(self):
        self.window.runner_proc = None
        src = self.root / "sample.cbz"
        src.write_bytes(b"zip")
        sig = {"size": 3, "mtime_ns": 12345}
        bid = book_id_for(src, sig)

        store = CacheStore(self.window.cache.get())
        try:
            store.upsert_sample(
                bid,
                src,
                sig,
                "archive",
                {"sample_count": 1, "max_display_scale": 3.0, "min_long_edge": 900},
            )
            store.set_preference(bid, mode="flat", skip=True)
        finally:
            store.close()

        self.window.set_queue_books(
            [
                {
                    "book_id": bid,
                    "title": "SampleVol",
                    "source": str(src),
                    "needs_upscale": True,
                    "preferred_mode": "flat",
                    "skip_flag": True,
                    "state": "skipped-user",
                }
            ]
        )
        self.window.apply_book_override(bid, mode="", skip=False)

        store = CacheStore(self.window.cache.get())
        try:
            row = store.get_book(bid)
            self.assertIsNone(row["preferred_mode"])
            self.assertEqual(row["skip_flag"], 0)
        finally:
            store.close()

        book = self.window.queue_books[0]
        self.assertIsNone(book["preferred_mode"])
        self.assertFalse(book["skip_flag"])
        self.assertEqual(book["state"], "queued")
        self.assertEqual(self.window.queue_list.item(0).data(gui.ROLE_MODE_TAG), "")
        self.assertEqual(self.window.queue_list.item(0).data(gui.ROLE_STATE), "queued")

    def test_keyboard_shortcuts_switch_tabs_and_cycle_theme(self):
        from PySide6.QtGui import QKeySequence

        self.window.show()
        self.app.processEvents()
        shortcuts = {sc.key().toString(): sc for sc in self.window._shortcuts}
        for key in ("Ctrl+1", "Ctrl+2", "Ctrl+D", "Ctrl+O", "Ctrl+,", "F5"):
            self.assertIn(QKeySequence(key).toString(), shortcuts)

        self.assertEqual(self.window.workspace.currentIndex(), 0)
        shortcuts[QKeySequence("Ctrl+2").toString()].activated.emit()
        self.assertEqual(self.window.workspace.currentIndex(), 1)
        shortcuts[QKeySequence("Ctrl+1").toString()].activated.emit()
        self.assertEqual(self.window.workspace.currentIndex(), 0)

        before_theme = self.window.theme_mode
        shortcuts[QKeySequence("Ctrl+D").toString()].activated.emit()
        self.assertNotEqual(self.window.theme_mode, before_theme)
        self.window.set_theme("light", persist=False)

    def test_session_finished_logs_summary_and_alerts_when_inactive(self):
        import time as _time

        self.window.started_at = _time.time() - 75
        with (
            patch.object(self.window, "isActiveWindow", return_value=False),
            patch("controller.QApplication.alert") as alert_mock,
        ):
            self.window._handle_runner_event(
                {
                    "event": "session_finished",
                    "state": "finished_with_errors",
                    "completed": 3,
                    "skipped": 1,
                    "failed": 2,
                }
            )
            alert_mock.assert_called_once_with(self.window, 0)
        log_text = self.window.logs.toPlainText()
        self.assertIn("处理汇总：完成 3 本，跳过 1 本，失败 2 本", log_text)
        self.assertIn("总耗时 1分", log_text)


if __name__ == "__main__":
    unittest.main()
