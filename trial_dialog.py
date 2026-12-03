"""Per-book trial and selection, backed by SQLite CacheStore and persistent trial_page daemon."""

import json
import os
from collections import OrderedDict
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import (
    QEvent,
    QProcess,
    QProcessEnvironment,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
)
from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from backend.cache_store import CacheStore
from controller import ROOT
from preview_panel import (
    CurtainCompareBox,
    DecodeImageTask,
    ImageBox,
    handle_inspector_key_event,
    is_text_input_widget,
    make_viewport_card,
    zoom_for_physical_scale,
)


class ModeButtons(QWidget):
    """Direct model choices with stable values for the existing preview actions."""

    def __init__(self):
        super().__init__()
        self.group = QButtonGroup(self)
        self.items = []
        self.changed = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)

    def addItem(self, title, value):
        button = QPushButton(title)
        button.setObjectName("segment")
        button.setCheckable(True)
        self.group.addButton(button, len(self.items))
        self.items.append((button, value))
        self.layout().addWidget(button)
        if len(self.items) == 1:
            button.setChecked(True)
        button.clicked.connect(lambda: self.changed() if self.changed else None)

    def currentData(self):
        index = self.group.checkedId()
        return self.items[max(0, index)][1]

    def findData(self, value):
        return next((i for i, (_, data) in enumerate(self.items) if data == value), -1)

    def setCurrentIndex(self, index):
        self.items[index][0].setChecked(True)
        if self.changed:
            self.changed()


class TrialDialog(QDialog):
    def __init__(self, owner, books=None):
        super().__init__(owner)
        self.owner = owner
        self._closed = False
        self.setWindowTitle("逐本画风对比")
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1380, screen.width() - 32), min(880, screen.height() - 48))
        self.setMinimumSize(min(820, screen.width() - 32), min(560, screen.height() - 48))

        raw_books = books if books is not None else getattr(owner, "queue_books", [])
        self.books = [
            (b["book_id"], b) for b in raw_books if b.get("needs_upscale") and b.get("output_path")
        ]
        self.store = CacheStore(owner.cache.get().strip())
        self.default = {"平涂": "flat", "强制全局彩页": "color"}.get(owner.bw_mode.get(), "manga")
        self.plan = {
            "page_threshold": 2752 / owner.threshold_scale.value(),
            "height_metric": "long-edge",
            "page_height": owner.threshold_scale.value(),
            "skip_above_recommended": owner.skip_large.get(),
        }
        self.temp = TemporaryDirectory(prefix="manga-trial-")
        from backend.runtime_config import load_runtime

        self.runtime = load_runtime(ROOT / "runtime.json")
        self.cache = {}
        self._levels_cache = OrderedDict()
        self.request = None
        self._trial_req_id = 0
        self._worker_stdout_buf = b""
        self._worker_stderr_lines = []
        self._orig_decode_gen = 0
        self._result_decode_gen = 0
        self._holding_original = False
        self.view_mode = "side"

        env = QProcessEnvironment.systemEnvironment()
        env.insert("MANGA_OWNER_PID", str(os.getpid()))
        env.insert("PYTHONIOENCODING", "utf-8")

        self.worker = QProcess(self)
        self.worker.setProcessEnvironment(env)
        self.worker.readyReadStandardOutput.connect(self._on_worker_stdout)
        self.worker.readyReadStandardError.connect(self._on_worker_stderr)
        self.worker.finished.connect(self._on_worker_finished)
        self.worker.errorOccurred.connect(self.process_error)

        self.read_id = 0
        self.read_request = None
        self.thumb_request = None
        self.thumb_failed = set()
        self.read_process = QProcess(self)
        self.thumb_process = QProcess(self)
        for process in (self.read_process, self.thumb_process):
            process.setProcessEnvironment(env)
            process.setProgram(self.runtime["python"])
            process.setArguments(["-B", str(ROOT / "backend/trial_reader.py")])
        self.read_process.readyReadStandardOutput.connect(self.read_ready)
        self.thumb_process.readyReadStandardOutput.connect(self.thumbs_ready)
        self.read_process.errorOccurred.connect(self.read_error)
        self.read_process.finished.connect(lambda *_: self.read_error())
        self.thumb_process.errorOccurred.connect(self.thumb_error)
        self.thumb_process.finished.connect(lambda *_: self.thumb_error())
        self.thumb_timer = QTimer(self)
        self.thumb_timer.setSingleShot(True)
        self.thumb_timer.setInterval(80)
        self.thumb_timer.timeout.connect(self.load_visible_thumbnails)
        self.run_keys = []
        self.active_book = -1

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        # === Top Status & Destination Bar ===
        top_bar = QFrame()
        top_bar.setObjectName("previewCard")
        top_lay = QHBoxLayout(top_bar)
        top_lay.setContentsMargins(14, 8, 14, 8)
        top_lay.setSpacing(10)
        top_title = QLabel("逐本画风对比")
        top_title.setObjectName("section")
        top_lay.addWidget(top_title)
        self.destination = QLabel()
        self.destination.setObjectName("muted")
        self.destination.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.destination.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top_lay.addWidget(self.destination, 1)
        self.status = QLabel()
        self.status.setObjectName("badge")
        top_lay.addWidget(self.status)
        layout.addWidget(top_bar)

        # === Main Split: Left Book Queue + Right Comparison Stage ===
        body = QSplitter(Qt.Horizontal)
        body.setHandleWidth(8)

        # Left Queue Card
        queue_card = QFrame()
        queue_card.setObjectName("previewCard")
        queue_card.setMinimumWidth(200)
        queue_card.setMaximumWidth(320)
        queue_lay = QVBoxLayout(queue_card)
        queue_lay.setContentsMargins(12, 12, 12, 12)
        queue_lay.setSpacing(8)
        q_head = QHBoxLayout()
        q_title = QLabel("待确认漫画")
        q_title.setObjectName("section")
        q_head.addWidget(q_title)
        q_head.addStretch()
        self.queue_counter = QLabel(f"0 / {len(self.books)}")
        self.queue_counter.setObjectName("monoPill")
        q_head.addWidget(self.queue_counter)
        queue_lay.addLayout(q_head)
        self.queue = QListWidget()
        self.queue.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.queue.setWordWrap(True)
        queue_lay.addWidget(self.queue, 1)
        body.addWidget(queue_card)

        # Right Comparison Stage
        comparison = QWidget()
        comparison_layout = QVBoxLayout(comparison)
        comparison_layout.setContentsMargins(6, 0, 0, 0)
        comparison_layout.setSpacing(10)

        # Single-Row Unified Inspection Toolbar
        toolbar_card = QFrame()
        toolbar_card.setObjectName("previewCard")
        toolbar = QHBoxLayout(toolbar_card)
        toolbar.setContentsMargins(12, 8, 12, 8)
        toolbar.setSpacing(8)
        page_lbl = QLabel("页码")
        page_lbl.setObjectName("fieldLabel")
        toolbar.addWidget(page_lbl)
        self.page = QSpinBox()
        self.page.setRange(1, 1)
        self.page.setFixedWidth(74)
        toolbar.addWidget(self.page)
        toolbar.addSpacing(4)
        model_lbl = QLabel("画风")
        model_lbl.setObjectName("fieldLabel")
        toolbar.addWidget(model_lbl)
        self.mode = ModeButtons()
        for title, mode in (
            ("使用任务默认", ""),
            ("传统日漫", "manga"),
            ("平涂", "flat"),
            ("全页彩色", "color"),
        ):
            self.mode.addItem(title, mode)
        toolbar.addWidget(self.mode)
        toolbar.addStretch()

        # Segmented View Mode Toggle: 并排 / 卷帘
        self.compare_mode_group = QButtonGroup(self)
        self.side_mode_btn = QPushButton("并排")
        self.side_mode_btn.setObjectName("segment")
        self.side_mode_btn.setCheckable(True)
        self.side_mode_btn.setChecked(True)
        self.side_mode_btn.setToolTip("左右并排对比（快捷键: V 切换）")
        self.curtain_mode_btn = QPushButton("卷帘")
        self.curtain_mode_btn.setObjectName("segment")
        self.curtain_mode_btn.setCheckable(True)
        self.curtain_mode_btn.setToolTip("单画布左右卷帘对比（快捷键: V 切换）")
        self.compare_mode_group.addButton(self.side_mode_btn, 0)
        self.compare_mode_group.addButton(self.curtain_mode_btn, 1)
        self.side_mode_btn.clicked.connect(lambda: self.set_compare_mode("side"))
        self.curtain_mode_btn.clicked.connect(lambda: self.set_compare_mode("curtain"))
        toolbar.addWidget(self.side_mode_btn)
        toolbar.addWidget(self.curtain_mode_btn)

        self.generate = QPushButton("生成预览")
        self.generate.setObjectName("accent")
        toolbar.addWidget(self.generate)

        self.fit_btn = QPushButton("适屏")
        self.fit_btn.setObjectName("segment")
        self.fit_btn.setToolTip("重置缩放适配窗口（双击画布 · 快捷键: 0）")
        self.fit_btn.clicked.connect(self.fit_view)
        toolbar.addWidget(self.fit_btn)

        self.native = QPushButton("100% 原寸")
        self.native.setObjectName("segment")
        self.native.setToolTip("以 1:1 物理像素查看预览细节（快捷键: 1）")
        toolbar.addWidget(self.native)

        self.detail_zoom_btn = QPushButton("200%")
        self.detail_zoom_btn.setObjectName("segment")
        self.detail_zoom_btn.setToolTip("以 200% 物理像素放大查看网点与线条细节（快捷键: 2）")
        self.detail_zoom_btn.clicked.connect(self.detail_zoom)
        toolbar.addWidget(self.detail_zoom_btn)

        self.hold = QPushButton("按住看原图")
        self.hold.setObjectName("segment")
        self.hold.setToolTip("按住按钮或按住空格键 (Space) 查看原图")
        self.hold.pressed.connect(self.hold_original)
        self.hold.released.connect(self.release_hold_original)
        toolbar.addWidget(self.hold)
        comparison_layout.addWidget(toolbar_card)

        # Unified Comparison Stage (0 = Side-by-Side, 1 = Split Curtain)
        self.stage_stack = QStackedWidget()

        side_page = QWidget()
        pair = QHBoxLayout(side_page)
        pair.setContentsMargins(0, 0, 0, 0)
        pair.setSpacing(10)
        self.original, self.result = ImageBox(), ImageBox()
        self.original.empty_text = "从左侧选择漫画后显示原图"
        self.result.empty_text = "选择页码与画风，点击「生成预览」查看效果"
        for title, box in (("原图", self.original), ("预览结果", self.result)):
            pair.addWidget(make_viewport_card(title, box), 1)
        self.stage_stack.addWidget(side_page)

        self.curtain = CurtainCompareBox(left_label="原图", right_label="预览结果")
        self.curtain.empty_text = "从左侧选择漫画后显示原图，点击「生成预览」进行卷帘对比"
        self.stage_stack.addWidget(make_viewport_card("卷帘对比（拖动中线滑动对比）", self.curtain))
        comparison_layout.addWidget(self.stage_stack, 1)

        self.apply_theme(getattr(owner, "resolved_theme", None) == "dark")

        self.original.changed.connect(self.sync_view)
        self.result.changed.connect(self.sync_view)
        self.curtain.changed.connect(self.sync_view)

        body.addWidget(comparison)
        body.setStretchFactor(1, 1)
        body.setSizes([250, 1060])
        body.setChildrenCollapsible(False)
        layout.addWidget(body, 1)

        # === Full-Width Dark Filmstrip ===
        self.thumbnail_strip = QListWidget()
        self.thumbnail_strip.setObjectName("filmstrip")
        self.thumbnail_strip.setViewMode(QListView.IconMode)
        self.thumbnail_strip.setFlow(QListView.LeftToRight)
        self.thumbnail_strip.setWrapping(False)
        self.thumbnail_strip.setMovement(QListView.Static)
        self.thumbnail_strip.setResizeMode(QListView.Adjust)
        self.thumbnail_strip.setIconSize(QSize(72, 96))
        self.thumbnail_strip.setGridSize(QSize(92, 134))
        self.thumbnail_strip.setFixedHeight(156)
        self.thumbnail_strip.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.thumbnail_strip.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.thumbnail_strip.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.thumbnail_strip.setToolTip("滚轮横向浏览全部页面；点击缩略图选择当前预览页")
        self.thumbnail_strip.viewport().installEventFilter(self)
        self.thumbnail_strip.horizontalScrollBar().valueChanged.connect(
            lambda *_: self.thumb_timer.start()
        )
        self.thumbnail_strip.currentRowChanged.connect(
            lambda row: self.page.setValue(row + 1) if row >= 0 else None
        )
        layout.addWidget(self.thumbnail_strip)

        # === Single-Row Bottom Action Bar ===
        decisions = QHBoxLayout()
        decisions.setSpacing(8)
        self.open_output = QPushButton("打开成品")
        self.open_output.setObjectName("browse")
        self.open_output.clicked.connect(self.open_current_output)
        self.open_output.setToolTip("打开当前漫画已有的成品文件")
        decisions.addWidget(self.open_output)
        hint_lbl = QLabel(
            "←/→ 翻页 · Space 按住看原图 · V 切换并排/卷帘 · 0 适屏 / 1 100% / 2 200% / +/- 缩放"
        )
        hint_lbl.setObjectName("muted")
        decisions.addWidget(hint_lbl)
        decisions.addStretch()
        self.skip = QPushButton("跳过到下一本")
        self.skip.clicked.connect(lambda: self.queue.setCurrentRow(self.active_book + 1))
        decisions.addWidget(self.skip)
        self.confirm = QPushButton("确认画风并下一本")
        self.confirm.setObjectName("accent")
        self.confirm.setToolTip("保存当前画风到全局缓存库；之后修改默认画风不会覆盖本次确认。")
        decisions.addWidget(self.confirm)
        self.start_batch = QPushButton()
        self.start_batch.setObjectName("primary")
        self.start_batch.setMinimumHeight(36)
        decisions.addWidget(self.start_batch)
        layout.addLayout(decisions)

        # Keyboard shortcuts: Left / Right page navigation & Space hold-original
        self._shortcuts = []
        for key, delta in (("Left", -1), ("Right", 1)):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda d=delta: self._keyboard_step_page(d))
            self._shortcuts.append(sc)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        for _ in self.books:
            self.queue.addItem("")
        self.refresh_queue()
        self.queue.currentRowChanged.connect(self.select_book)
        self.page.valueChanged.connect(self.select_page)
        self.mode.changed = self.show_result
        self.generate.clicked.connect(self.generate_trial)
        self.confirm.clicked.connect(self.confirm_book)
        self.start_batch.clicked.connect(self.accept_batch)
        self.native.clicked.connect(self.native_size)
        if self.books:
            self.queue.setCurrentRow(
                next((i for i in range(len(self.books)) if not self.confirmed(i)), 0)
            )
        self.update_buttons()

    def apply_theme(self, dark: bool):
        self.original.apply_theme(dark)
        self.result.apply_theme(dark)
        self.curtain.apply_theme(dark)

    def set_compare_mode(self, mode: str):
        mode = "curtain" if mode == "curtain" else "side"
        self.view_mode = mode
        is_curtain = mode == "curtain"
        self.side_mode_btn.setChecked(not is_curtain)
        self.curtain_mode_btn.setChecked(is_curtain)
        self.stage_stack.setCurrentIndex(1 if is_curtain else 0)
        self.sync_view(self.original.zoom, self.original.cx, self.original.cy)

    def toggle_compare_mode(self):
        self.set_compare_mode("curtain" if self.view_mode == "side" else "side")

    def _active_zoom_target(self):
        if self.view_mode == "curtain":
            return self.curtain
        return self.result if self.result.picture else self.original

    def fit_view(self):
        self.sync_view(1.0, 0.5, 0.5)

    def set_physical_scale(self, target_scale: float):
        target = self._active_zoom_target()
        zoom = zoom_for_physical_scale(target, target_scale)
        if zoom is not None:
            self.sync_view(max(0.1, min(128.0, zoom)), target.cx, target.cy)

    def sync_view(self, zoom, cx, cy):
        self.original.set_view(zoom, cx, cy)
        self.result.set_view(zoom, cx, cy)
        self.curtain.set_view(zoom, cx, cy)

    def _keyboard_step_page(self, delta: int):
        focus = QApplication.focusWidget()
        if not self.isVisible() or is_text_input_widget(focus):
            return
        if self.request is not None or self.read_request is not None or self.active_book < 0:
            return
        nxt = max(self.page.minimum(), min(self.page.maximum(), self.page.value() + delta))
        if nxt != self.page.value():
            self.page.setValue(nxt)

    def _cache_levels_put(self, key, levels, byte_count):
        self._levels_cache[key] = (levels, byte_count)
        self._levels_cache.move_to_end(key)
        while len(self._levels_cache) > 12:
            self._levels_cache.popitem(last=False)

    def _ensure_worker_daemon(self) -> bool:
        if self.worker.state() != QProcess.NotRunning:
            return True
        self._worker_stdout_buf = b""
        self._worker_stderr_lines.clear()
        self.worker.start(
            self.runtime["python"],
            ["-B", "-u", str(ROOT / "backend/trial_page.py"), "--daemon"],
        )
        return self.worker.waitForStarted(3000)

    def reader_request(self, process, action, **values):
        index = self.active_book
        book = self.books[index][1]
        self.read_id += 1
        request = {
            "id": self.read_id,
            "book": index,
            "source": book["source"],
            "signature": book["signature"],
            "action": action,
            **values,
        }
        if process.state() == QProcess.NotRunning:
            process.start()
        process.write((json.dumps(request) + "\n").encode())
        return self.read_id

    def read_page(self, page):
        if self.active_book < 0 or self.request is not None:
            return
        self.pending_page = page
        if self.read_request is not None:
            return
        self._orig_decode_gen += 1
        dest = Path(self.temp.name) / f"original-{self._orig_decode_gen}.page"
        self.read_request = self.reader_request(
            self.read_process,
            "page",
            page=page,
            destination=str(dest),
        )
        self._read_dest_path = dest
        self.status.setText("正在读取当前页…")
        self.update_buttons()

    def read_ready(self):
        while self.read_process.canReadLine():
            data = json.loads(bytes(self.read_process.readLine()))
            if data.get("id") != self.read_request:
                continue
            self.read_request = None
            if data.get("error"):
                self.status.setText("读取失败 · " + data["error"])
                self.update_buttons()
                continue
            if data["page"] != self.pending_page:
                self.read_page(self.pending_page)
                continue
            self.page.blockSignals(True)
            self.page.setRange(1, data["total"])
            self.page.setValue(data["page"] + 1)
            self.page.blockSignals(False)
            if self.thumbnail_strip.count() != data["total"]:
                self.thumbnail_strip.blockSignals(True)
                self.thumbnail_strip.clear()
                for page in range(data["total"]):
                    item = QListWidgetItem(str(page + 1))
                    item.setTextAlignment(Qt.AlignHCenter)
                    self.thumbnail_strip.addItem(item)
                self.thumbnail_strip.blockSignals(False)
            self.thumbnail_strip.blockSignals(True)
            self.thumbnail_strip.setCurrentRow(data["page"])
            self.thumbnail_strip.blockSignals(False)

            gen = self._orig_decode_gen
            task = DecodeImageTask(
                self._read_dest_path,
                gen,
                byte_count=data["bytes"],
                meta={"book": self.active_book, "page": data["page"]},
            )
            task.signals.ready.connect(self._on_original_decoded)
            QThreadPool.globalInstance().start(task)
            self.thumb_timer.start()

    def _on_original_decoded(self, gen: int, result: dict):
        if self._closed or gen != self._orig_decode_gen:
            return
        if result.get("error") or not result.get("levels"):
            self.status.setText("当前页无法解码，请选择其他页面。")
            self.update_buttons()
            return
        levels = result["levels"]
        byte_count = result.get("bytes")
        self.original.set_levels(levels, byte_count)
        self.curtain.set_original(levels, byte_count)
        self.result.reset()
        self.curtain.reset_processed()
        self.show_result()

    def load_visible_thumbnails(self):
        if (
            self.thumb_request is not None
            or self.active_book < 0
            or not self.thumbnail_strip.count()
        ):
            return
        view = self.thumbnail_strip
        first = max(0, view.horizontalScrollBar().value() // view.gridSize().width())
        count = view.viewport().width() // 92 + 3
        pages = [
            page
            for page in range(max(0, first - 2), min(view.count(), first + count))
            if view.item(page).icon().isNull() and page not in self.thumb_failed
        ]
        if not pages:
            return
        self.thumb_pages = pages
        self.thumb_request = self.reader_request(
            self.thumb_process, "thumbs", pages=pages, destination=self.temp.name
        )

    def thumbs_ready(self):
        while self.thumb_process.canReadLine():
            data = json.loads(bytes(self.thumb_process.readLine()))
            if data.get("id") != self.thumb_request:
                continue
            self.thumb_request = None
            if data["book"] != self.active_book:
                self.thumb_timer.start()
                continue
            ready = data.get("pages", [])
            self.thumb_failed.update(set(self.thumb_pages) - set(ready))
            for page in ready:
                item = self.thumbnail_strip.item(page)
                if item is not None:
                    pixmap = QPixmap(
                        str(Path(self.temp.name) / f"thumb-{self.active_book}-{page}.png")
                    )
                    icon = QIcon(pixmap)
                    icon.addPixmap(pixmap, QIcon.Selected)
                    item.setIcon(icon)
            self.thumb_timer.start()

    def read_error(self, *_):
        if self.read_request is not None:
            self.read_request = None
            self.status.setText("原图读取进程已退出，请重新选择页面。")
            self.update_buttons()

    def thumb_error(self, *_):
        self.thumb_request = None

    def eventFilter(self, obj, event):
        etype = event.type()
        if obj is self.thumbnail_strip.viewport() and etype == QEvent.Wheel:
            delta = event.pixelDelta().x() or event.pixelDelta().y()
            if not delta:
                delta = event.angleDelta().x() or event.angleDelta().y()
            bar = self.thumbnail_strip.horizontalScrollBar()
            bar.setValue(bar.value() - delta)
            event.accept()
            return True
        if obj is self.thumbnail_strip.viewport() and etype == QEvent.Resize:
            self.thumb_timer.start()
        if (
            etype in (QEvent.KeyPress, QEvent.KeyRelease)
            and event.key() == Qt.Key_Space
            and not event.isAutoRepeat()
            and self.isVisible()
            and isinstance(obj, QWidget)
        ):
            focus = QApplication.focusWidget()
            in_text = is_text_input_widget(obj) or is_text_input_widget(focus)
            if (
                etype == QEvent.KeyPress
                and not in_text
                and self.original.picture
                and self.result.picture
            ):
                if obj.window() is self and (focus is None or focus.window() is self):
                    self.hold_original()
                    event.accept()
                    return True
            elif etype == QEvent.KeyRelease and self._holding_original:
                self.release_hold_original()
                event.accept()
                return True

        if handle_inspector_key_event(self, obj, event):
            return True
        return super().eventFilter(obj, event)

    def preference(self, index):
        bid = self.books[index][0]
        row = self.store.get_book(bid) or {}
        trial = json.loads(row["trial_json"]) if row.get("trial_json") else {}
        mode = row.get("preferred_mode") or trial.get("mode") or ""
        return {"mode": mode, "trial": trial}

    def effective(self, override):
        return override or self.default

    def confirmed(self, index):
        pref = self.preference(index)
        return pref.get("trial") == {
            "signature": self.books[index][1]["signature"],
            "plan": self.plan,
            "mode": self.effective(pref.get("mode")),
        }

    def refresh_queue(self):
        confirmed_count = 0
        for i, (_, book) in enumerate(self.books):
            mode = self.preference(i).get("mode")
            effective = self.effective(mode)
            name = {"flat": "平涂", "color": "全页彩色"}.get(effective, "传统日漫")
            is_confirmed = self.confirmed(i)
            if is_confirmed:
                confirmed_count += 1
            status = "✓ 已确认" if is_confirmed else "○ 待确认"
            scope = "单包" if mode else "默认"
            item = self.queue.item(i)
            item.setText(f"{Path(book['source']).name}\n{status} · {name}（{scope}）")
            item.setToolTip(book["source"])
        if hasattr(self, "queue_counter"):
            self.queue_counter.setText(f"{confirmed_count} / {len(self.books)}")

    def output_path(self, index):
        return Path(self.books[index][1]["output_path"])

    def open_current_output(self):
        path = self.output_path(self.active_book)
        if path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def hold_original(self):
        if self.original.levels and self.result.picture:
            self._holding_original = True
            self.result.set_override_levels(self.original.levels)
            self.curtain.set_hold_original(True)

    def release_hold_original(self):
        self._holding_original = False
        self.result.clear_override_levels()
        self.curtain.set_hold_original(False)

    def select_book(self, index):
        self.active_book = index
        self._orig_decode_gen += 1
        self._result_decode_gen += 1
        self.release_hold_original()
        self.original.reset()
        self.result.reset()
        self.curtain.reset()
        self.thumb_timer.stop()
        self.thumbnail_strip.clear()
        self.thumb_failed.clear()
        if index < 0:
            self.update_buttons()
            return
        path = self.output_path(index)
        self.destination.setText(f"输出：{path}")
        self.destination.setToolTip(str(path))
        self.open_output.setEnabled(path.is_file())
        mode = self.preference(index).get("mode") or ""
        self.mode.setCurrentIndex(max(0, self.mode.findData(mode)))
        self.page.blockSignals(True)
        self.page.setRange(1, 1)
        self.page.blockSignals(False)
        self.read_page(0)

    def select_page(self):
        self._orig_decode_gen += 1
        self._result_decode_gen += 1
        self.release_hold_original()
        self.original.reset()
        self.result.reset()
        self.curtain.reset()
        self.read_page(self.page.value() - 1)

    def generate_trial(self):
        self.launch(self.page.value() - 1, self.effective(self.mode.currentData()))

    def launch(self, page, mode):
        if self.request is not None or self.read_request is not None or self.active_book < 0:
            return
        index = self.active_book
        book = self.books[index][1]
        if not self._ensure_worker_daemon():
            self.status.setText("无法启动预览引擎进程。")
            self.update_buttons()
            return
        self._trial_req_id += 1
        req_id = self._trial_req_id
        dest = Path(self.temp.name) / f"{index}-{page}-{mode}.png"
        self.request = (req_id, index, page, mode, dest)
        payload = {
            "id": req_id,
            "source": book["source"],
            "signature": book["signature"],
            "page": page,
            "mode": mode,
            "plan": self.plan,
            "destination": str(dest),
        }
        self.status.setText("正在生成预览，可继续缩放和拖动原图…" if mode else "正在读取漫画…")
        self.update_buttons()
        self.worker.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))

    def _on_worker_stderr(self):
        raw = bytes(self.worker.readAllStandardError()).decode("utf-8", "replace")
        for line in raw.splitlines():
            s = line.strip()
            if s:
                self._worker_stderr_lines.append(s)
        if len(self._worker_stderr_lines) > 40:
            del self._worker_stderr_lines[:-40]

    def _on_worker_stdout(self):
        self._worker_stdout_buf += bytes(self.worker.readAllStandardOutput())
        while b"\n" in self._worker_stdout_buf:
            raw_line, self._worker_stdout_buf = self._worker_stdout_buf.split(b"\n", 1)
            line = raw_line.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if self.request is None or data.get("id") != self.request[0]:
                continue
            _, index, page, mode, dest = self.request
            self.request = None
            if not data.get("ok"):
                err = data.get("error") or (
                    self._worker_stderr_lines[-1] if self._worker_stderr_lines else "未知错误"
                )
                self.status.setText(f"预览失败 · {err}")
                self.update_buttons()
                continue
            out_path = Path(data.get("path") or dest)
            kind = data.get("kind", "bw")
            bcount = data.get("bytes")
            if bcount is None and out_path.is_file():
                bcount = out_path.stat().st_size
            self.cache[index, page, mode] = (out_path, kind, bcount)
            self.show_result()

    def _on_worker_finished(self, code, _status):
        self._on_worker_stderr()
        if self.request is not None:
            self.request = None
            detail = self._worker_stderr_lines[-1] if self._worker_stderr_lines else str(code)
            self.status.setText(f"预览引擎已退出 · {detail}")
            self.update_buttons()

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.request = None
            self.status.setText("无法启动预览进程。")
            self.update_buttons()

    def candidate(self):
        return self.cache.get(
            (self.active_book, self.page.value() - 1, self.effective(self.mode.currentData()))
        )

    def _apply_result_levels(self, levels, byte_count, kind):
        self.result.set_levels(levels, byte_count)
        self.result.info.setText(self.result.info.text() + " · PNG 预览")
        self.curtain.set_processed(levels, byte_count)
        self.result.set_view(self.original.zoom, self.original.cx, self.original.cy)
        self.curtain.set_view(self.original.zoom, self.original.cx, self.original.cy)
        if self._holding_original and self.original.levels:
            self.result.set_override_levels(self.original.levels)
            self.curtain.set_hold_original(True)
        self.status.setText(
            {
                "bw": "预览已生成",
                "color": "此页走彩页模型，预览已生成",
                "passthrough": "此页按当前设置保留原尺寸，预览已生成",
            }.get(kind, "预览已生成")
        )
        self.update_buttons()

    def _on_result_decoded(self, gen: int, res: dict):
        if self._closed or gen != self._result_decode_gen:
            return
        if res.get("error") or not res.get("levels"):
            self.status.setText("预览图像解码失败。")
            self.update_buttons()
            return
        cache_key = res.get("cache_key")
        if cache_key is not None:
            self._cache_levels_put(cache_key, res["levels"], res.get("bytes"))
        if self.original.picture:
            self._apply_result_levels(res["levels"], res.get("bytes"), res.get("kind", "bw"))

    def show_result(self):
        self._result_decode_gen += 1
        self.release_hold_original()
        self.result.reset()
        self.curtain.reset_processed()
        candidate = self.candidate()
        if candidate and self.original.picture:
            path, kind, bcount = candidate
            cache_key = (str(path), bcount)
            cached = self._levels_cache.get(cache_key)
            if cached is not None:
                self._levels_cache.move_to_end(cache_key)
                self._apply_result_levels(cached[0], cached[1], kind)
                return
            self.status.setText("正在解码预览图像…")
            gen = self._result_decode_gen
            task = DecodeImageTask(
                path,
                gen,
                byte_count=bcount,
                meta={"kind": kind, "cache_key": cache_key},
            )
            task.signals.ready.connect(self._on_result_decoded)
            QThreadPool.globalInstance().start(task)
        elif self.request is None:
            self.status.setText("选择页面和画风，点击「生成预览」后即可确认")
        self.update_buttons()

    def update_buttons(self):
        idle = self.request is None and self.read_request is None
        self.queue.setEnabled(idle)
        self.skip.setEnabled(idle and 0 <= self.active_book < len(self.books) - 1)
        self.thumbnail_strip.setEnabled(self.request is None)
        self.page.setEnabled(idle and self.active_book >= 0)
        self.mode.setEnabled(idle and self.active_book >= 0)
        self.generate.setEnabled(idle and bool(self.original.picture) and not self.candidate())
        candidate = self.candidate()
        self.confirm.setEnabled(idle and bool(self.result.picture) and bool(candidate))
        has_img = bool(self.original.picture or self.result.picture)
        self.fit_btn.setEnabled(has_img)
        self.native.setEnabled(has_img)
        self.detail_zoom_btn.setEnabled(has_img)
        self.hold.setEnabled(bool(self.original.picture and self.result.picture))
        if self.active_book < 0:
            self.open_output.setEnabled(False)
        count = sum(self.confirmed(i) for i in range(len(self.books)))
        self.start_batch.setText(f"处理已确认的 {count} 本")
        self.start_batch.setEnabled(idle and count > 0)

    def native_size(self):
        self.set_physical_scale(1.0)

    def detail_zoom(self):
        self.set_physical_scale(2.0)

    def step_zoom(self, factor: float):
        target = self._active_zoom_target()
        pic = target._primary_picture() if hasattr(target, "_primary_picture") else target.picture
        if not pic:
            return
        new_zoom = max(0.1, min(128.0, target.zoom * factor))
        self.sync_view(new_zoom, target.cx, target.cy)

    def confirm_book(self):
        index = self.active_book
        bid, book = self.books[index]
        mode = self.effective(self.mode.currentData())
        trial = {
            "signature": book["signature"],
            "plan": self.plan,
            "mode": mode,
        }
        try:
            self.store.set_preference(bid, mode=mode, skip=False, trial=trial)
            book["preferred_mode"] = mode
        except Exception as error:
            self.status.setText(f"保存单包设置失败 · {error}")
            return
        self.refresh_queue()
        next_book = next(
            (i for i in range(index + 1, len(self.books)) if not self.confirmed(i)), None
        )
        if next_book is not None:
            self.queue.setCurrentRow(next_book)
        self.update_buttons()

    def accept_batch(self):
        self.run_keys = [key for i, (key, _) in enumerate(self.books) if self.confirmed(i)]
        self.accept()

    def done(self, result):
        self._closed = True
        self.thumb_timer.stop()
        try:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
        except Exception:
            pass
        for process in (self.read_process, self.thumb_process, self.worker):
            process.blockSignals(True)
            if process.state() != QProcess.NotRunning:
                process.kill()
                process.waitForFinished(3000)
        self.store.close()
        self.temp.cleanup()
        super().done(result)
