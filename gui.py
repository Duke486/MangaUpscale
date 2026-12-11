"""MangaUpscale desktop interface — streamlined UX with global cache pool & live queue."""

import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "ui_runtime"))
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))
from PySide6.QtCore import QRect, Qt, QThreadPool, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

import controller
from ui.theme import (
    VALID_THEME_MODES,
    apply_theme,
    resolve_theme,
)
from ui.theme import (
    build_stylesheet as _build_theme_stylesheet,
)
from ui.widgets import (
    ROLE_BADGE_TEXT,
    ROLE_BOOK_ID,
    ROLE_MODE_TAG,
    ROLE_PROGRESS,
    ROLE_STATE,
    ROLE_TITLE,
    HealthDialog,
    QueueItemDelegate,
    SettingsDialog,
    StorageUsageTask,
    card,
    divider,
    format_bytes,
    label,
)

controller.ROOT = ROOT


class Dialogs:
    @staticmethod
    def showerror(title, text):
        QMessageBox.warning(QApplication.activeWindow(), title, text)

    @staticmethod
    def output_conflicts():
        dialog = QMessageBox(QApplication.activeWindow())
        dialog.setWindowTitle("成品重名")
        dialog.setText("同一目录内有文件会生成同名成品。")
        dialog.setInformativeText("10 秒内未选择，将跳过每组首个之后的重名文件。")
        number = dialog.addButton("加 (1)、(2) 等编号", QMessageBox.AcceptRole)
        skip = dialog.addButton("跳过其余的同目录重名文件", QMessageBox.RejectRole)
        dialog.setDefaultButton(skip)
        dialog.setEscapeButton(skip)
        timer = QTimer(dialog)
        timer.setSingleShot(True)
        timer.setTimerType(Qt.PreciseTimer)
        timer.timeout.connect(skip.click)
        timer.start(10000)
        dialog.exec()
        timer.stop()
        return "number" if dialog.clickedButton() == number else "skip"


controller.messagebox = Dialogs


class Value:
    def __init__(self, value, callback=None):
        self.value = value
        self.callback = callback

    def get(self):
        return self.value

    def set(self, value):
        self.value = value
        if self.callback:
            self.callback(str(value))


class Field:
    def __init__(self, widget):
        self.widget = widget

    def get(self):
        if isinstance(self.widget, QCheckBox):
            return self.widget.isChecked()
        if isinstance(self.widget, QSpinBox):
            return self.widget.value()
        return self.widget.text()

    def set(self, v):
        if isinstance(self.widget, QCheckBox):
            self.widget.setChecked(bool(v))
        elif isinstance(self.widget, QSpinBox):
            self.widget.setValue(int(v))
        else:
            self.widget.setText(str(v))


class Progress:
    def __init__(self, w):
        self.w = w
        self.mode = "indeterminate"

    def configure(self, **kw):
        self.mode = kw.get("mode", self.mode)
        if self.mode == "indeterminate":
            self.w.setRange(0, 0)
        else:
            self.w.setRange(0, 1000)
            if kw.get("maximum"):
                self.w.setValue(round(1000 * kw.get("value", 0) / kw["maximum"]))

    def start(self, *a):
        self.configure(mode="indeterminate")

    def stop(self):
        self.w.setRange(0, 1000)

    def __getitem__(self, key):
        return self.mode


class Root:
    def __init__(self, w):
        self.w = w

    def after(self, ms, fn):
        QTimer.singleShot(ms, self.w, fn)

    def update_idletasks(self):
        QApplication.processEvents()

    def destroy(self):
        self.w.close()


def build_stylesheet(mode: str = "light") -> str:
    return _build_theme_stylesheet(ROOT, mode)


STYLE = build_stylesheet("light")

_THEME_LABELS = {
    "light": "☀ 浅色",
    "dark": "☾ 深色",
    "system": "◐ 跟随系统",
}


class App(QMainWindow, controller.Controller):
    def __init__(self):
        super().__init__()
        self.root = Root(self)
        self.runner_proc = None
        self.closing = False
        self.stopping = False
        self.paused = False
        self.started_at = 0
        self.queue_books = []
        self.queue_index_by_id = {}
        self.queue_filter = "all"
        self.extra_sources = []
        self.page_timings = {}
        self.active_book_id = None
        self.active_book_index = 0
        self.active_book_total = 0
        self.active_book_progress = None
        self._storage_gen = 0
        self._last_cache_usage_str = "计算中…"
        self._saved_splitter_sizes = None
        self._logs_collapsed = False

        import tomllib

        version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
            "version"
        ]
        self.setWindowTitle(f"漫画超分 · {version}")
        self.setAcceptDrops(True)

        self.settings_path = ROOT / "gui-settings.json"
        settings = controller.read_json(self.settings_path) or {}
        screen_obj = QApplication.primaryScreen()
        screen = (
            screen_obj.availableGeometry() if screen_obj is not None else QRect(0, 0, 1440, 900)
        )
        max_w = max(640, screen.width() - 24)
        max_h = max(480, screen.height() - 40)
        min_w = min(840, max_w)
        min_h = min(580, max_h)
        self.setMinimumSize(min_w, min_h)
        saved_size = settings.get("window_size")
        if (
            isinstance(saved_size, (list, tuple))
            and len(saved_size) == 2
            and all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
                for v in saved_size
            )
        ):
            win_w = max(min_w, min(int(saved_size[0]), max_w))
            win_h = max(min_h, min(int(saved_size[1]), max_h))
        else:
            win_w = min(1360, max_w)
            win_h = min(840, max_h)
        self.resize(win_w, win_h)
        self._restore_maximized = bool(settings.get("window_maximized", False))
        if self._restore_maximized:
            self.setWindowState(self.windowState() | Qt.WindowMaximized)

        default_output = str(Path.home() / "Pictures" / "MangaUpscale")
        default_cache = str(
            Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MangaUpscale" / "cache"
        )
        self.output = Value(str(settings.get("output") or default_output))
        self.cache = Value(str(settings.get("cache") or default_cache))
        self.conflict_policy = settings.get("conflict_policy", "number")
        self.auto_clean_cache = bool(settings.get("auto_clean_cache", True))
        self.recent_sources = list(settings.get("recent_sources", []))
        saved_theme = str(settings.get("theme", "light")).strip().lower()
        self.theme_mode = saved_theme if saved_theme in VALID_THEME_MODES else "light"

        surface = QWidget()
        surface.setObjectName("surface")
        self.setCentralWidget(surface)
        outer = QVBoxLayout(surface)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # === Top Header Bar ===
        topbar = QFrame()
        topbar.setObjectName("topbar")
        topbar.setFixedHeight(54)
        head = QHBoxLayout(topbar)
        head.setContentsMargins(20, 0, 20, 0)
        head.setSpacing(10)
        logo = label("漫", "logo")
        logo.setAlignment(Qt.AlignCenter)
        logo.setFixedSize(32, 32)
        head.addWidget(logo, 0, Qt.AlignVCenter)
        head.addWidget(label("漫画超分", "appTitle"), 0, Qt.AlignVCenter)
        version_pill = label(f"v{version} · 本地 CUDA", "versionPill")
        version_pill.setToolTip("Windows · NVIDIA CUDA · 全局智能缓存与常驻 GPU 队列")
        head.addWidget(version_pill, 0, Qt.AlignVCenter)
        head.addStretch()

        self.topbar_progress_pill = label("", "monoPill")
        self.topbar_progress_pill.hide()
        head.addWidget(self.topbar_progress_pill, 0, Qt.AlignVCenter)

        self.topbar_pause_btn = QPushButton("暂停")
        self.topbar_pause_btn.setObjectName("browse")
        self.topbar_pause_btn.clicked.connect(self.toggle_pause)
        self.topbar_pause_btn.hide()
        head.addWidget(self.topbar_pause_btn, 0, Qt.AlignVCenter)

        self.topbar_stop_btn = QPushButton("停止")
        self.topbar_stop_btn.setObjectName("danger")
        self.topbar_stop_btn.clicked.connect(self.stop)
        self.topbar_stop_btn.hide()
        head.addWidget(self.topbar_stop_btn, 0, Qt.AlignVCenter)

        self.toggle_right_btn = QPushButton("显示控制栏")
        self.toggle_right_btn.setObjectName("browse")
        self.toggle_right_btn.setToolTip("在实时预览页展开或收起右侧执行控制栏")
        self.toggle_right_btn.clicked.connect(self._toggle_right_column)
        self.toggle_right_btn.hide()
        head.addWidget(self.toggle_right_btn, 0, Qt.AlignVCenter)

        self.health_btn = QPushButton("🩺 环境")
        self.health_btn.setObjectName("browse")
        self.health_btn.setToolTip("检测 GPU/CUDA、运行环境依赖与超分模型完整度")
        self.health_btn.clicked.connect(self.open_health_dialog)
        head.addWidget(self.health_btn, 0, Qt.AlignVCenter)

        self.theme_btn = QPushButton(_THEME_LABELS.get(self.theme_mode, _THEME_LABELS["light"]))
        self.theme_btn.setObjectName("browse")
        self.theme_btn.setToolTip("点击切换界面主题（浅色 / 深色 / 跟随系统 · Ctrl+D）")
        self.theme_btn.clicked.connect(self.cycle_theme)
        head.addWidget(self.theme_btn, 0, Qt.AlignVCenter)

        self.settings_btn = QPushButton("⚙ 全局设置")
        self.settings_btn.setObjectName("browse")
        self.settings_btn.setToolTip("配置成品保存目录、缓存池位置、主题外观与清理策略（Ctrl+,）")
        self.settings_btn.clicked.connect(self.open_settings)
        head.addWidget(self.settings_btn, 0, Qt.AlignVCenter)

        self.status_pill = label("● 准备就绪", "statusPill")
        self.status_pill.setProperty("state", "idle")
        head.addWidget(self.status_pill, 0, Qt.AlignVCenter)
        outer.addWidget(topbar)

        # === Main Body Workspace ===
        content_wrap = QWidget()
        content_layout = QVBoxLayout(content_wrap)
        content_layout.setContentsMargins(18, 14, 18, 16)
        content_layout.setSpacing(0)
        outer.addWidget(content_wrap, 1)

        body = QSplitter(Qt.Horizontal)
        self.columns = body
        body.setHandleWidth(10)
        body.setChildrenCollapsible(False)
        content_layout.addWidget(body, 1)

        # Left Workspace: Tabs (任务与队列 / 实时预览)
        self.workspace = QTabWidget()
        self.workspace.setDocumentMode(True)
        self.workspace.tabBar().setDrawBase(False)
        body.addWidget(self.workspace)

        # Right Docked Control & Activity Column
        right_column = QWidget()
        self.right_column = right_column
        right = QVBoxLayout(right_column)
        self._right_layout = right
        right.setContentsMargins(6, 0, 0, 0)
        right.setSpacing(12)
        body.addWidget(right_column)

        body.setStretchFactor(0, 3)
        body.setStretchFactor(1, 2)
        saved_splitter = settings.get("splitter_sizes")
        if (
            isinstance(saved_splitter, (list, tuple))
            and len(saved_splitter) == 2
            and all(
                isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in saved_splitter
            )
        ):
            initial_splitter = [int(saved_splitter[0]), int(saved_splitter[1])]
        else:
            initial_splitter = [860, 420]
        self._saved_splitter_sizes = list(initial_splitter)
        body.setSizes(initial_splitter)

        # --- Tab 1: 任务与队列 ---
        settings_scroll = QScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        settings_column = QWidget()
        settings_column.setObjectName("surface")
        left = QVBoxLayout(settings_column)
        left.setContentsMargins(0, 2, 6, 8)
        left.setSpacing(14)
        settings_scroll.setWidget(settings_column)
        self.workspace.addTab(settings_scroll, "任务与队列")

        # Card 01: 选择漫画（支持多文件/多文件夹拖放 + 最近记录）
        paths = card(
            left, "选择要处理的漫画", badge="01", trailing="支持直接拖入多个文件夹或 ZIP/CBZ/EPUB"
        )
        self.source_card = paths.parentWidget()

        src_row = QHBoxLayout()
        src_row.setSpacing(8)
        self.source_edit = QLineEdit(str(settings.get("source", "")))
        self.source_edit.setPlaceholderText("拖入或选择漫画文件夹 / 压缩包（支持多选拖入）…")
        self.source_edit.setToolTip(self.source_edit.text())
        self.source_edit.textChanged.connect(self._on_source_text_changed)
        self.source_edit.textEdited.connect(self._clear_extra_sources)
        self.source_edit.editingFinished.connect(self.save_paths)
        self.source = Field(self.source_edit)
        src_row.addWidget(self.source_edit, 1)

        self.extra_sources_pill = QPushButton("")
        self.extra_sources_pill.setObjectName("chip")
        self.extra_sources_pill.setToolTip("点击清除额外拖入的路径")
        self.extra_sources_pill.clicked.connect(self._clear_extra_sources)
        self.extra_sources_pill.hide()
        src_row.addWidget(self.extra_sources_pill)

        self.browse_dir_btn = QPushButton("选文件夹…")
        self.browse_dir_btn.setObjectName("browse")
        self.browse_dir_btn.clicked.connect(self.browse_source_dir)
        src_row.addWidget(self.browse_dir_btn)

        self.browse_file_btn = QPushButton("选单本…")
        self.browse_file_btn.setObjectName("browse")
        self.browse_file_btn.clicked.connect(self.browse_source_file)
        src_row.addWidget(self.browse_file_btn)

        self.recent_btn = QPushButton("最近 ▾")
        self.recent_btn.setObjectName("browse")
        self.recent_btn.clicked.connect(self.show_recent_menu)
        src_row.addWidget(self.recent_btn)
        paths.addLayout(src_row)

        # Compact Global Output & Cache Pool Status Strip
        storage_bar = QFrame()
        storage_bar.setObjectName("sessionBar")
        sb_lay = QHBoxLayout(storage_bar)
        sb_lay.setContentsMargins(12, 8, 12, 8)
        sb_lay.setSpacing(8)
        self.storage_summary = label("", "muted")
        self.storage_summary.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        sb_lay.addWidget(self.storage_summary, 1)
        self.open_output_btn = QToolButton()
        self.open_output_btn.setObjectName("ghost")
        self.open_output_btn.setText("打开输出目录")
        self.open_output_btn.clicked.connect(self.open_output_dir)
        sb_lay.addWidget(self.open_output_btn)
        self.quick_settings_btn = QToolButton()
        self.quick_settings_btn.setObjectName("ghost")
        self.quick_settings_btn.setText("修改目录 / 清理缓存")
        self.quick_settings_btn.clicked.connect(self.open_settings)
        sb_lay.addWidget(self.quick_settings_btn)
        paths.addWidget(storage_bar)

        self.browse_buttons = [
            self.browse_dir_btn,
            self.browse_file_btn,
            self.recent_btn,
            self.settings_btn,
            self.quick_settings_btn,
            self.extra_sources_pill,
        ]
        self.editors = [self.source_edit]

        # Card 02: 超分规则与画风
        options = card(
            left, "超分规则与画风", badge="02", trailing="已有成品自动跳过 · 进度无感续跑"
        )

        threshold_row = QHBoxLayout()
        threshold_row.setSpacing(8)
        threshold_row.addWidget(label("触发超分阈值", "fieldLabel"))
        threshold_row.addStretch()
        threshold_row.addWidget(label("图片长边低于", "muted"))
        self.threshold_input = QSpinBox()
        self.threshold_input.setRange(400, 2732)
        self.threshold_input.setSuffix(" px")
        self.threshold_input.setFixedWidth(114)
        threshold_row.addWidget(self.threshold_input)
        threshold_row.addWidget(label("时超分", "muted"))
        options.addLayout(threshold_row)

        self.threshold = Value(float(settings.get("threshold", 1.5)))
        self.threshold_scale = QSlider(Qt.Horizontal)
        self.threshold_scale.setRange(400, 2732)
        self.threshold_scale.setValue(
            int(settings.get("page_height", math.ceil(2752 / float(self.threshold.get()))))
        )
        self.threshold_input.setValue(self.threshold_scale.value())
        self.threshold_input.valueChanged.connect(self.threshold_scale.setValue)
        self.threshold_scale.valueChanged.connect(self.threshold_input.setValue)
        options.addWidget(self.threshold_scale)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        preset_row.addWidget(label("预设", "muted"))
        self.preset_buttons = []
        for px, desc in (
            (1200, "1200"),
            (1600, "1600"),
            (1835, "1835 推荐"),
            (2048, "2048"),
        ):
            chip = QPushButton(desc)
            chip.setObjectName("chip")
            chip.setCheckable(True)
            chip.setProperty("preset_px", px)
            chip.clicked.connect(lambda checked=False, v=px: self.threshold_scale.setValue(v))
            preset_row.addWidget(chip)
            self.preset_buttons.append(chip)
        preset_row.addStretch()
        self.height = label("", "muted", False)
        preset_row.addWidget(self.height)
        options.addLayout(preset_row)

        options.addWidget(divider())

        style_head = QHBoxLayout()
        style_head.addWidget(label("默认画风模型", "fieldLabel"))
        style_head.addStretch()
        style_head.addWidget(label("日漫与平涂会自动识别彩页", "muted"))
        options.addLayout(style_head)

        mode = QHBoxLayout()
        mode.setSpacing(8)
        saved_mode = settings.get("bw_mode", "传统日漫")
        self.bw_mode = Value("强制全局彩页" if saved_mode == "全彩" else saved_mode)
        self.mode_buttons = []
        self.mode_group = QButtonGroup(self)
        for text, title_s, subtitle in (
            ("传统日漫", "传统日漫", "黑白线稿网点 · 4×"),
            ("平涂", "平涂插画", "平整色块线条 · 4×"),
            ("强制全局彩页", "全页彩色", "整本彩页模型 · 2×"),
        ):
            b = QPushButton(f"{title_s}\n{subtitle}")
            b.setObjectName("styleCard")
            b.setToolTip(subtitle)
            b.setProperty("mode_name", text)
            b.setCheckable(True)
            b.setChecked(text == self.bw_mode.get())
            b.setMinimumHeight(54)
            b.setMinimumWidth(0)
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            self.mode_group.addButton(b)
            self.mode_buttons.append(b)
            b.clicked.connect(
                lambda checked=False, t=text: (self.bw_mode.set(t), self.save_paths())
            )
            mode.addWidget(b, 1)
        options.addLayout(mode)

        # Card 03: 漫画处理队列
        self.queue_count_pill = label("0 本", "formatPill")
        q_card = card(left, "漫画队列", badge="03", trailing=self.queue_count_pill)

        # Compact Queue Filter Chip Bar
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.queue_filter_group = QButtonGroup(self)
        self.queue_filter_buttons = {}
        for fkey, flabel in (
            ("all", "全部"),
            ("needs", "需超分"),
            ("active", "进行中/排队"),
            ("done", "已完成"),
            ("failed", "失败"),
        ):
            chip = QPushButton(flabel)
            chip.setObjectName("chip")
            chip.setCheckable(True)
            chip.setChecked(fkey == "all")
            chip.clicked.connect(lambda _=False, k=fkey: self.set_queue_filter(k))
            self.queue_filter_group.addButton(chip)
            self.queue_filter_buttons[fkey] = chip
            filter_row.addWidget(chip)
        filter_row.addStretch()
        q_card.addLayout(filter_row)

        self.queue_list = QListWidget()
        self.queue_list.setMinimumHeight(180)
        self.queue_list.setMaximumHeight(300)
        self.queue_list.setSpacing(2)
        self.queue_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.queue_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.queue_delegate = QueueItemDelegate(
            self.queue_list, dark=(resolve_theme(self.theme_mode) == "dark")
        )
        self.queue_list.setItemDelegate(self.queue_delegate)
        self.queue_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.queue_list.customContextMenuRequested.connect(self._show_queue_context_menu)
        self.queue_list.itemDoubleClicked.connect(self._on_queue_double_click)
        q_card.addWidget(self.queue_list)
        q_card.addWidget(
            label(
                "提示：双击条目打开「实时预览」，支持 Ctrl/Shift 多选后右键批量指定画风或跳过。",
                "muted",
            )
        )

        # Collapsible: 高级选项与模型说明
        _, advanced_layout = self.foldout(left, "高级选项与模型说明")
        adv_row = QHBoxLayout()
        adv_row.setSpacing(12)
        self.limit_check = QCheckBox("跳过超出模型建议尺寸 (2048 px) 的页面")
        self.limit_check.setChecked(settings.get("skip_large", True))
        self.skip_large = Field(self.limit_check)
        adv_row.addWidget(self.limit_check)
        adv_row.addStretch()
        adv_row.addWidget(label("抽检每本前", "muted"))
        samples = QSpinBox()
        samples.setRange(1, 10)
        samples.setValue(int(settings.get("samples", 5)))
        samples.setFixedWidth(72)
        self.samples = Field(samples)
        adv_row.addWidget(samples)
        adv_row.addWidget(label("页", "muted"))
        advanced_layout.addLayout(adv_row)

        info_box = QFrame()
        info_box.setObjectName("infoBox")
        info_lay = QVBoxLayout(info_box)
        info_lay.setContentsMargins(12, 10, 12, 10)
        info_lay.setSpacing(5)
        info_lay.addWidget(
            label(
                "• 传统日漫：MangaJaNai 黑白 4×，按长边自动匹配 1200 / 1300 / 1400 / 1500 / 1600 / 1920 / 2048 px 模型。",
                "muted",
                True,
            )
        )
        info_lay.addWidget(
            label(
                "• 平涂插画：waifu2x art（降噪 2，4×）。彩页：FDAT M 原生 2×。建议输入上限为 2048 px。",
                "muted",
                True,
            )
        )
        info_lay.addWidget(
            label(
                "• 常驻单 GPU 推理引擎 + 网盘异步预取：跨书无需重载模型，成书校验后自动回收临时缓存。",
                "muted",
                True,
            )
        )
        info_lay.addWidget(
            label(
                "• 许可与合规：MangaJaNai / IllustrationJaNai 模型遵循 CC BY-NC 4.0（仅限非商业使用），请仅处理合法拥有的本地文件；详情见 THIRD_PARTY.md。",
                "muted",
                True,
            )
        )
        advanced_layout.addWidget(info_box)
        left.addStretch()

        # --- Tab 2: 实时预览 ---
        from preview_panel import PreviewPanel

        self.preview = PreviewPanel(self)
        self.workspace.addTab(self.preview, "实时预览")
        self.workspace.currentChanged.connect(self._on_workspace_tab_changed)

        # --- Right Column Card A: 执行控制与进度 ---
        activity = card(right, "执行控制", trailing="进度自动续跑")

        status_well = QFrame()
        status_well.setObjectName("statusWell")
        status_lay = QVBoxLayout(status_well)
        status_lay.setContentsMargins(14, 12, 14, 12)
        status_lay.setSpacing(8)
        state_lbl = label("准备就绪", "statusTitle", True)
        state_lbl.setMaximumHeight(54)
        status_lay.addWidget(state_lbl)
        self.status = Value("准备就绪", lambda text: self._on_status_changed(state_lbl, text))
        bar = QProgressBar()
        bar.setTextVisible(False)
        bar.setRange(0, 1000)
        bar.setValue(0)
        status_lay.addWidget(bar)
        self.progress = Progress(bar)
        detail = label("", "muted", True)
        detail.hide()
        self.detail = Value("", lambda text: (detail.setText(text), detail.setVisible(bool(text))))
        status_lay.addWidget(detail)
        summary = label("选择漫画后点击「开始处理」或「快速扫描」", "summaryBox", True)
        status_lay.addWidget(summary)
        self.summary = Value("尚未扫描", summary.setText)
        activity.addWidget(status_well)

        # Primary CTA
        self.run_button = QPushButton("开始处理")
        self.run_button.setObjectName("primary")
        self.run_button.setMinimumHeight(40)
        self.run_button.clicked.connect(lambda: self.start(True))
        activity.addWidget(self.run_button)

        self.retry_failed_btn = QPushButton("↻ 重试失败项")
        self.retry_failed_btn.setObjectName("danger")
        self.retry_failed_btn.setToolTip("仅重新处理当前队列中状态为失败的漫画分卷")
        self.retry_failed_btn.clicked.connect(self.retry_failed_books)
        self.retry_failed_btn.hide()
        activity.addWidget(self.retry_failed_btn)

        # Secondary Pre-flight Row
        preflight = QHBoxLayout()
        preflight.setSpacing(8)
        self.report_button = QPushButton("快速扫描")
        self.report_button.setToolTip("仅扫描并列出哪些漫画需要超分，不执行推理（F5）")
        self.report_button.clicked.connect(lambda: self.start(False))
        preflight.addWidget(self.report_button, 1)
        self.trial_button = QPushButton("逐本对比")
        self.trial_button.setObjectName("accent")
        self.trial_button.setToolTip("扫描后逐本抽页预览不同画风效果，确认后再批量处理")
        self.trial_button.clicked.connect(lambda: self.start(False, trial=True))
        preflight.addWidget(self.trial_button, 1)
        activity.addLayout(preflight)

        # Runtime Session Controls Row
        session_controls = QHBoxLayout()
        session_controls.setSpacing(8)
        self.pause_button = QPushButton("暂停")
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self.toggle_pause)
        session_controls.addWidget(self.pause_button, 1)
        self.stop_button = QPushButton("停止")
        self.stop_button.setObjectName("danger")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop)
        session_controls.addWidget(self.stop_button, 1)
        activity.addLayout(session_controls)

        # --- Right Column Card B: 运行动态（可折叠） ---
        log_actions = QWidget()
        log_actions_lay = QHBoxLayout(log_actions)
        log_actions_lay.setContentsMargins(0, 0, 0, 0)
        log_actions_lay.setSpacing(4)
        self.log_toggle_btn = QToolButton()
        self.log_toggle_btn.setObjectName("ghost")
        self.log_toggle_btn.setText("收起")
        self.log_toggle_btn.setToolTip("折叠或展开运行日志面板")
        self.log_toggle_btn.clicked.connect(self._toggle_logs)
        log_actions_lay.addWidget(self.log_toggle_btn)

        clear_btn = QToolButton()
        clear_btn.setObjectName("ghost")
        clear_btn.setText("清空显示")
        clear_btn.setToolTip("仅清空当前窗口显示的动态记录")
        log_actions_lay.addWidget(clear_btn)

        log_card = card(right, "运行动态", trailing=log_actions)
        self.logs = QPlainTextEdit()
        self.logs.setReadOnly(True)
        self.logs.setMaximumBlockCount(1500)
        self.logs.setMinimumHeight(100)
        self.logs.setPlaceholderText("任务启动后的实时进度与耗时将显示在此处…")
        clear_btn.clicked.connect(self.logs.clear)
        log_card.addWidget(self.logs, 1)
        self._log_card_index = right.count() - 1
        self._apply_logs_collapsed(bool(settings.get("logs_collapsed", False)))

        self.threshold_scale.valueChanged.connect(self.update_threshold)
        self.limit_check.toggled.connect(self.update_threshold)
        self.update_threshold()
        self.refresh_storage_footer()
        self.set_theme(self.theme_mode, persist=False)
        self._setup_shortcuts()

    def _setup_shortcuts(self):
        self._shortcuts = []
        bindings = [
            ("Ctrl+O", lambda: not self.is_running() and self.browse_source_dir()),
            ("Ctrl+,", lambda: not self.is_running() and self.open_settings()),
            ("Ctrl+1", lambda: self.workspace.setCurrentIndex(0)),
            ("Ctrl+2", lambda: self.workspace.setCurrentIndex(1)),
            ("Ctrl+D", self.cycle_theme),
            ("F5", lambda: not self.is_running() and self.start(False)),
        ]
        for seq, handler in bindings:
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(handler)
            self._shortcuts.append(sc)

    # === Theme & Environment Diagnostics ===
    def _update_theme_button(self):
        if hasattr(self, "theme_btn"):
            self.theme_btn.setText(_THEME_LABELS.get(self.theme_mode, _THEME_LABELS["light"]))

    def cycle_theme(self):
        idx = (
            VALID_THEME_MODES.index(self.theme_mode) if self.theme_mode in VALID_THEME_MODES else 0
        )
        next_mode = VALID_THEME_MODES[(idx + 1) % len(VALID_THEME_MODES)]
        self.set_theme(next_mode, persist=True)

    def set_theme(self, mode: str, persist: bool = True) -> str:
        normalized = str(mode or "light").strip().lower()
        if normalized not in VALID_THEME_MODES:
            normalized = "light"
        self.theme_mode = normalized
        app = QApplication.instance()
        if app is not None:
            resolved = apply_theme(app, ROOT, normalized)
        else:
            resolved = resolve_theme(normalized)
        is_dark = resolved == "dark"
        self._update_theme_button()
        if hasattr(self, "queue_delegate"):
            self.queue_delegate.set_dark(is_dark)
            self.queue_list.viewport().update()
        if hasattr(self, "preview") and hasattr(self.preview, "apply_theme"):
            self.preview.apply_theme(resolved)
        if persist:
            self.save_paths()
        return resolved

    def open_health_dialog(self):
        dialog = HealthDialog(self, root=ROOT)
        dialog.exec()
        dialog.deleteLater()

    # === Layout & Workspace Helpers ===
    def _on_workspace_tab_changed(self, idx: int):
        if idx == 1:
            if self.right_column.isVisible():
                sizes = self.columns.sizes()
                if sum(sizes) > 0 and len(sizes) >= 2 and sizes[1] > 0:
                    self._saved_splitter_sizes = sizes
                self.right_column.hide()
            self.toggle_right_btn.setText("显示控制栏")
            self.toggle_right_btn.show()
            self.preview.request_refresh()
        else:
            self.toggle_right_btn.hide()
            self.right_column.show()
            if self._saved_splitter_sizes:
                self.columns.setSizes(self._saved_splitter_sizes)
        self._refresh_topbar_controls()

    def _toggle_right_column(self):
        if self.right_column.isVisible():
            sizes = self.columns.sizes()
            if sum(sizes) > 0 and len(sizes) >= 2 and sizes[1] > 0:
                self._saved_splitter_sizes = sizes
            self.right_column.hide()
            self.toggle_right_btn.setText("显示控制栏")
        else:
            self.right_column.show()
            if self._saved_splitter_sizes:
                self.columns.setSizes(self._saved_splitter_sizes)
            self.toggle_right_btn.setText("隐藏控制栏")
        self._refresh_topbar_controls()

    def _apply_logs_collapsed(self, collapsed: bool):
        self._logs_collapsed = bool(collapsed)
        self.logs.setVisible(not self._logs_collapsed)
        self.log_toggle_btn.setText("展开" if self._logs_collapsed else "收起")
        self._right_layout.setStretch(self._log_card_index, 0 if self._logs_collapsed else 1)

    def _toggle_logs(self):
        self._apply_logs_collapsed(not self._logs_collapsed)
        self.save_paths()

    def _refresh_topbar_controls(self):
        running = self.is_running()
        right_hidden = not self.right_column.isVisible()
        if running:
            prog = getattr(self, "active_book_progress", None)
            if self.active_book_total and prog:
                pill = f"[{self.active_book_index}/{self.active_book_total}] {prog[0]}/{prog[1]} 页"
            elif self.active_book_total:
                pill = f"[{self.active_book_index}/{self.active_book_total}] 处理中…"
            else:
                pill = self.status.get()[:28] if hasattr(self, "status") else "处理中…"
            self.topbar_progress_pill.setText(pill)
            self.topbar_progress_pill.show()
        else:
            self.topbar_progress_pill.hide()

        show_quick = running and right_hidden
        self.topbar_pause_btn.setVisible(show_quick)
        self.topbar_stop_btn.setVisible(show_quick)
        if show_quick:
            self.topbar_pause_btn.setText("继续" if self.paused else "暂停")
            self.topbar_pause_btn.setEnabled(not self.stopping)
            self.topbar_stop_btn.setEnabled(not self.stopping)

    # === Drag & Drop & Multi-Input ===
    def _set_drag_over(self, active: bool):
        for widget in (self.source_edit, self.source_card):
            if widget is None:
                continue
            if widget.property("dragOver") != active:
                widget.setProperty("dragOver", active)
                widget.style().unpolish(widget)
                widget.style().polish(widget)

    def _on_source_text_changed(self, text: str):
        if self.extra_sources:
            all_paths = self.selected_inputs()
            self.source_edit.setToolTip("\n".join(all_paths))
        else:
            self.source_edit.setToolTip(text)

    def _clear_extra_sources(self, *_):
        if self.extra_sources:
            self.extra_sources = []
            self.extra_sources_pill.hide()
            self.source_edit.setToolTip(self.source_edit.text())

    def _update_extra_sources_pill(self):
        if self.extra_sources:
            self.extra_sources_pill.setText(f"+{len(self.extra_sources)} 项 ✕")
            self.extra_sources_pill.setToolTip(
                "额外拖入的路径（点击清除）：\n" + "\n".join(self.extra_sources)
            )
            self.extra_sources_pill.show()
        else:
            self.extra_sources_pill.hide()

    def selected_inputs(self) -> list:
        primary = self.source.get().strip()
        raw_items = []
        if self.extra_sources:
            if primary:
                raw_items.append(primary)
            raw_items.extend(self.extra_sources)
        elif primary:
            if ";" in primary and not Path(primary).exists():
                raw_items.extend(p.strip() for p in primary.split(";") if p.strip())
            else:
                raw_items.append(primary)
        deduped = []
        seen = set()
        for item in raw_items:
            key = os.path.normcase(item)
            if key not in seen:
                seen.add(key)
                deduped.append(item)
        return deduped

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and not self.is_running():
            event.acceptProposedAction()
            self._set_drag_over(True)

    def dragLeaveEvent(self, event):
        self._set_drag_over(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._set_drag_over(False)
        urls = event.mimeData().urls()
        if urls and not self.is_running():
            paths = []
            seen = set()
            for u in urls:
                local = u.toLocalFile()
                if local:
                    local = os.path.normpath(local)
                    key = os.path.normcase(local)
                    if key not in seen:
                        seen.add(key)
                        paths.append(local)
            if paths:
                self.extra_sources = paths[1:]
                self.source.set(paths[0])
                self._update_extra_sources_pill()
                self._on_source_text_changed(paths[0])
                self.save_paths(add_recent=paths[0])
                if len(paths) == 1:
                    self.log(f"已拖入漫画路径：{paths[0]}")
                else:
                    self.log(f"已拖入 {len(paths)} 个漫画路径：{paths[0]} 等")

    # === Source & Global Settings ===
    def browse_source_dir(self):
        start_dir = self.source.get()
        if start_dir and Path(start_dir).is_file():
            start_dir = str(Path(start_dir).parent)
        path = QFileDialog.getExistingDirectory(self, "选择漫画文件夹", start_dir)
        if path:
            self._clear_extra_sources()
            self.source.set(path)
            self.save_paths(add_recent=path)

    def browse_source_file(self):
        start_dir = self.source.get()
        if start_dir and Path(start_dir).is_file():
            start_dir = str(Path(start_dir).parent)
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择漫画压缩包",
            start_dir,
            "漫画包 (*.zip *.cbz *.epub);;所有文件 (*.*)",
        )
        if path:
            self._clear_extra_sources()
            self.source.set(path)
            self.save_paths(add_recent=path)

    def show_recent_menu(self):
        menu = QMenu(self)
        if not self.recent_sources:
            act = menu.addAction("暂无最近记录")
            act.setEnabled(False)
        else:
            for item in self.recent_sources[:10]:
                act = menu.addAction(item)
                act.triggered.connect(
                    lambda _=False, p=item: (
                        self._clear_extra_sources(),
                        self.source.set(p),
                        self.save_paths(),
                    )
                )
            menu.addSeparator()
            clr = menu.addAction("清空最近记录")
            clr.triggered.connect(self._clear_recent)
        menu.exec(self.recent_btn.mapToGlobal(self.recent_btn.rect().bottomLeft()))

    def _clear_recent(self):
        self.recent_sources = []
        self.save_paths()

    def open_output_dir(self):
        out = Path(self.output.get().strip())
        out.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(out)))

    def open_settings(self):
        dialog = SettingsDialog(self)
        if dialog.exec() == QDialog.Accepted:
            vals = dialog.values()
            if vals["output"]:
                self.output.set(vals["output"])
            if vals["cache"]:
                self.cache.set(vals["cache"])
            self.conflict_policy = vals["conflict_policy"]
            self.auto_clean_cache = vals["auto_clean_cache"]
            theme = vals.get("theme")
            if theme and theme != self.theme_mode:
                self.set_theme(theme, persist=False)
            self.save_paths()
            self.refresh_storage_footer()

    def refresh_storage_footer(self):
        out = self.output.get().strip() or "未设置"
        cache_dir = self.cache.get().strip()
        self.storage_summary.setText(f"输出：{out}   ·   缓存占用：{self._last_cache_usage_str}")
        self.storage_summary.setToolTip(f"成品输出目录：{out}\n全局缓存池目录：{cache_dir}")
        self._storage_gen += 1
        task = StorageUsageTask(cache_dir, self._storage_gen)
        task.signals.ready.connect(self._on_storage_usage_ready)
        QThreadPool.globalInstance().start(task)

    def _on_storage_usage_ready(self, gen: int, used):
        if self.closing or gen != self._storage_gen:
            return
        self._last_cache_usage_str = "—" if used is None else format_bytes(used)
        out = self.output.get().strip() or "未设置"
        cache_dir = self.cache.get().strip()
        self.storage_summary.setText(f"输出：{out}   ·   缓存占用：{self._last_cache_usage_str}")
        self.storage_summary.setToolTip(f"成品输出目录：{out}\n全局缓存池目录：{cache_dir}")

    # === Queue Management ===
    def _book_matches_filter(self, b: dict, flt: str) -> bool:
        if flt == "all":
            return True
        if flt == "needs":
            return bool(b.get("needs_upscale"))
        st = b.get("state", "queued")
        if flt == "active":
            return st in ("running", "queued", "restarting-bw") and bool(
                b.get("needs_upscale", True)
            )
        if flt == "done":
            return st in ("complete", "skipped-existing")
        if flt == "failed":
            return st == "failed"
        return True

    def set_queue_filter(self, key: str):
        self.queue_filter = key
        for fkey, btn in getattr(self, "queue_filter_buttons", {}).items():
            btn.setChecked(fkey == key)
        self._apply_queue_filters()

    def _apply_queue_filters(self):
        flt = getattr(self, "queue_filter", "all")
        for idx, b in enumerate(self.queue_books):
            item = self.queue_list.item(idx)
            if item is not None:
                item.setHidden(not self._book_matches_filter(b, flt))

    def set_queue_books(self, books):
        self.queue_books = list(books)
        self.queue_index_by_id = {b["book_id"]: i for i, b in enumerate(self.queue_books)}
        self.queue_list.clear()
        for b in self.queue_books:
            item = QListWidgetItem()
            item.setData(ROLE_BOOK_ID, b["book_id"])
            self.queue_list.addItem(item)
            self._render_queue_item(item, b)
        self._apply_queue_filters()
        need_cnt = sum(1 for b in self.queue_books if b.get("needs_upscale"))
        self.queue_count_pill.setText(f"需超分 {need_cnt} / 共 {len(self.queue_books)} 本")
        self._refresh_retry_failed_btn()
        if hasattr(self, "preview"):
            self.preview.sync_books(self.queue_books)

    def book_title(self, book_id):
        idx = self.queue_index_by_id.get(book_id)
        if idx is not None:
            return self.queue_books[idx]["title"]
        return (book_id or "")[:8]

    def update_book_row(
        self, book_id, state=None, mode=None, progress=None, output_path=None, error_code=None
    ):
        idx = self.queue_index_by_id.get(book_id)
        if idx is None:
            return
        b = self.queue_books[idx]
        if state is not None:
            b["state"] = state
        if mode is not None:
            b["preferred_mode"] = mode or None
        if progress is not None:
            b["progress"] = progress
        if output_path is not None:
            b["output_path"] = output_path
        if error_code is not None:
            b["error_code"] = error_code
        item = self.queue_list.item(idx)
        if item is not None:
            self._render_queue_item(item, b)
            item.setHidden(not self._book_matches_filter(b, getattr(self, "queue_filter", "all")))
        self._refresh_retry_failed_btn()

    def _refresh_retry_failed_btn(self, running: bool | None = None):
        if not hasattr(self, "retry_failed_btn"):
            return
        failed_count = sum(1 for b in self.queue_books if b.get("state") == "failed")
        is_busy = self.is_running() if running is None else (bool(running) or self.is_running())
        if failed_count > 0 and not is_busy:
            self.retry_failed_btn.setText(f"↻ 重试失败项 ({failed_count})")
            self.retry_failed_btn.setEnabled(True)
            self.retry_failed_btn.show()
        else:
            self.retry_failed_btn.setEnabled(False)
            self.retry_failed_btn.hide()

    def retry_failed_books(self):
        if self.is_running():
            return
        failed_ids = [
            b["book_id"]
            for b in self.queue_books
            if b.get("state") == "failed" and b.get("book_id")
        ]
        if not failed_ids:
            self._refresh_retry_failed_btn()
            return
        self.start(True, book_ids=failed_ids)

    def _render_queue_item(self, item: QListWidgetItem, b: dict):
        st = b.get("state", "queued")
        mode_map = {"manga": "日漫", "flat": "平涂", "color": "全彩"}
        m_tag = mode_map.get(b.get("preferred_mode"), "")
        m_suffix = f" · [{m_tag}]" if m_tag else ""
        prog = b.get("progress")
        if st == "running":
            p_txt = f" {prog[0]}/{prog[1]} 页" if prog else ""
            badge = f"▶ 处理中{p_txt}"
        elif st == "complete":
            badge = "✓ 已完成"
        elif st == "skipped-existing":
            badge = "✓ 成品已存在"
        elif st == "not_needed":
            badge = "— 分辨率达标"
        elif st == "skipped-user":
            badge = "⊘ 已跳过"
        elif st == "skipped-conflict":
            badge = "⊘ 重名跳过"
        elif st == "restarting-bw":
            badge = "↻ 准备重做"
        elif st == "failed":
            badge = f"✕ 失败 ({b.get('error_code') or b.get('error_type') or '异常'})"
        else:
            badge = "○ 排队中"

        item.setText(f"{b['title']}\n{badge}{m_suffix}")
        item.setData(ROLE_TITLE, b["title"])
        item.setData(ROLE_STATE, st)
        item.setData(ROLE_PROGRESS, prog)
        item.setData(ROLE_MODE_TAG, m_tag)
        item.setData(ROLE_BADGE_TEXT, badge)
        item.setToolTip(b.get("source", ""))

    def _on_queue_double_click(self, item: QListWidgetItem):
        bid = item.data(ROLE_BOOK_ID)
        if bid:
            self.preview.select_book(bid)
            self.workspace.setCurrentIndex(1)

    def _apply_multi_book_override(self, book_ids: list, mode: str = None, skip: bool = False):
        for bid in book_ids:
            self.apply_book_override(bid, mode=mode, skip=skip)

    def _reveal_in_explorer(self, path_str: str):
        p = Path(path_str)
        if not p.exists():
            return
        resolved = p.resolve()
        if sys.platform == "win32":
            try:
                subprocess.Popen(["explorer", "/select,", str(resolved)])
                return
            except OSError:
                pass
        target_dir = resolved if resolved.is_dir() else resolved.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target_dir)))

    def _show_queue_context_menu(self, pos):
        item = self.queue_list.itemAt(pos)
        if not item:
            return
        sel_items = self.queue_list.selectedItems()
        if item not in sel_items:
            sel_items = [item]
        book_ids = [it.data(ROLE_BOOK_ID) for it in sel_items if it.data(ROLE_BOOK_ID)]
        if not book_ids:
            return
        count = len(book_ids)
        bid = book_ids[0]
        idx = self.queue_index_by_id.get(bid)
        book = self.queue_books[idx] if idx is not None else None
        menu = QMenu(self)
        if count == 1:
            act_preview = menu.addAction("在实时预览中查看")
            act_preview.triggered.connect(
                lambda: (self.preview.select_book(bid), self.workspace.setCurrentIndex(1))
            )
            if self.is_running():
                act_prior = menu.addAction("优先处理此本")
                act_prior.triggered.connect(lambda: self.send_runner_cmd(cmd="switch", book_id=bid))
            if book:
                out_path = book.get("output_path") or ""
                if out_path and Path(out_path).is_file():
                    act_open_out = menu.addAction("打开成品文件")
                    act_open_out.triggered.connect(
                        lambda _=False, p=out_path: QDesktopServices.openUrl(
                            QUrl.fromLocalFile(str(Path(p).resolve()))
                        )
                    )
                src_path = book.get("source") or ""
                if src_path and Path(src_path).exists():
                    act_reveal = menu.addAction("在资源管理器中定位源文件")
                    act_reveal.triggered.connect(
                        lambda _=False, p=src_path: self._reveal_in_explorer(p)
                    )
            menu.addSeparator()
        suffix = f"（已选 {count} 本）" if count > 1 else ""
        for label_txt, mode_code in (
            ("指定画风：传统日漫（并重做黑白）", "manga"),
            ("指定画风：平涂插画（并重做黑白）", "flat"),
            ("指定画风：全页彩色（重做整本）", "color"),
        ):
            act = menu.addAction(label_txt + suffix)
            act.triggered.connect(
                lambda _=False, m=mode_code, ids=list(book_ids): self._apply_multi_book_override(
                    ids, mode=m
                )
            )
        act_reset = menu.addAction("恢复任务默认画风" + suffix)
        act_reset.triggered.connect(
            lambda _=False, ids=list(book_ids): self._apply_multi_book_override(
                ids, mode="", skip=False
            )
        )
        menu.addSeparator()
        act_skip = menu.addAction(f"跳过所选 {count} 本" if count > 1 else "跳过此本")
        act_skip.triggered.connect(
            lambda _=False, ids=list(book_ids): self._apply_multi_book_override(ids, skip=True)
        )
        menu.exec(self.queue_list.mapToGlobal(pos))

    def apply_book_override(self, book_id: str, mode: str = None, skip: bool = False):
        cache_dir = self.cache.get().strip()
        if self.is_running():
            if skip:
                self.send_runner_cmd(cmd="skip", book_id=book_id)
            else:
                self.send_runner_cmd(cmd="rework", book_id=book_id, mode=mode)
            return
        # Offline override: persist directly in SQLite CacheStore
        if cache_dir:
            from backend.cache_store import CacheStore

            store = CacheStore(cache_dir)
            try:
                if skip:
                    store.set_preference(book_id, skip=True)
                else:
                    store.set_preference(book_id, mode=mode, skip=False)
            finally:
                store.close()
        idx = self.queue_index_by_id.get(book_id)
        book = self.queue_books[idx] if idx is not None else None
        if skip:
            if book is not None:
                book["skip_flag"] = True
            self.update_book_row(book_id, state="skipped-user")
        else:
            if book is not None:
                book["skip_flag"] = False
            next_state = None
            if book is not None and (mode == "" or book.get("state") == "skipped-user"):
                next_state = "queued" if book.get("needs_upscale", True) else "not_needed"
            self.update_book_row(book_id, state=next_state, mode=mode)
        self.preview.sync_books(self.queue_books)

    def apply_default_mode_change(self, mode: str, force: bool = False):
        m_name = {"flat": "平涂", "color": "强制全局彩页"}.get(mode, "传统日漫")
        self.bw_mode.set(m_name)
        for b in self.mode_buttons:
            b.setChecked(b.property("mode_name") == m_name)
        self.save_paths()
        if self.is_running():
            self.send_runner_cmd(cmd="set_default_mode", mode=mode, force=force)
        else:
            self.log(f"默认画风已更新为「{m_name}」。")

    # === Status & Controls ===
    def _on_status_changed(self, state_label, text):
        state_label.setText(text)
        self._update_status_pill(text)
        self._refresh_topbar_controls()

    def _update_status_pill(self, text=""):
        if not hasattr(self, "status_pill"):
            return
        running = self.is_running()
        if self.paused and running:
            pill_text, state = "● 已暂停", "paused"
        elif running:
            pill_text, state = "● 处理中", "running"
        elif any(k in text for k in ("完成", "扫描完成")):
            pill_text, state = "● 已完成", "done"
        elif any(k in text for k in ("失败", "异常", "不足", "无法", "重叠")):
            pill_text, state = "● 需处理", "error"
        elif "已停止" in text:
            pill_text, state = "● 已停止", "paused"
        else:
            pill_text, state = "● 准备就绪", "idle"
        self.status_pill.setText(pill_text)
        if self.status_pill.property("state") != state:
            self.status_pill.setProperty("state", state)
            self.status_pill.style().unpolish(self.status_pill)
            self.status_pill.style().polish(self.status_pill)

    def foldout(self, parent, title):
        frame = QFrame()
        frame.setObjectName("card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(0)
        toggle = QToolButton()
        toggle.setObjectName("disclosure")
        toggle.setText(title)
        toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        toggle.setArrowType(Qt.RightArrow)
        toggle.setCheckable(True)
        toggle.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        layout.addWidget(toggle)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 10, 0, 2)
        content_layout.setSpacing(10)
        content.hide()
        toggle.toggled.connect(content.setVisible)
        toggle.toggled.connect(
            lambda checked: toggle.setArrowType(Qt.DownArrow if checked else Qt.RightArrow)
        )
        layout.addWidget(content)
        parent.addWidget(frame)
        return toggle, content_layout

    def open_trial(self):
        from trial_dialog import TrialDialog

        dialog = TrialDialog(self, books=self.queue_books)
        if dialog.exec() and dialog.run_keys:
            self.start(True, book_ids=dialog.run_keys)
        dialog.deleteLater()

    def update_threshold(self, *a):
        px = self.threshold_scale.value()
        self.threshold.set(2752 / px)
        for chip in getattr(self, "preset_buttons", []):
            chip.setChecked(chip.property("preset_px") == px)
        self.height.setText(f"≥ {px} px 保留原尺寸")

    def save_paths(self, add_recent=None):
        if add_recent:
            norm = str(add_recent).strip()
            if norm:
                self.recent_sources = [norm] + [
                    x for x in self.recent_sources if os.path.normcase(x) != os.path.normcase(norm)
                ]
                self.recent_sources = self.recent_sources[:12]

        is_max = bool(self.isMaximized())
        if is_max and self.normalGeometry().isValid():
            norm = self.normalGeometry()
            win_size = [int(norm.width()), int(norm.height())]
        else:
            sz = self.size()
            win_size = [int(sz.width()), int(sz.height())]

        splitter_sizes = None
        if hasattr(self, "columns"):
            cur_sizes = self.columns.sizes() if self.right_column.isVisible() else []
            if len(cur_sizes) == 2 and all(isinstance(v, int) and v > 0 for v in cur_sizes):
                splitter_sizes = [int(cur_sizes[0]), int(cur_sizes[1])]
                self._saved_splitter_sizes = list(splitter_sizes)
            elif (
                self._saved_splitter_sizes
                and len(self._saved_splitter_sizes) == 2
                and all(isinstance(v, int) and v > 0 for v in self._saved_splitter_sizes)
            ):
                splitter_sizes = [
                    int(self._saved_splitter_sizes[0]),
                    int(self._saved_splitter_sizes[1]),
                ]

        settings = controller.read_json(self.settings_path) or {}
        payload = {
            "source": self.source.get().strip(),
            "output": self.output.get().strip(),
            "cache": self.cache.get().strip(),
            "threshold": float(self.threshold.get()),
            "page_height": int(self.threshold_scale.value()),
            "samples": int(self.samples.get()),
            "bw_mode": self.bw_mode.get(),
            "skip_large": bool(self.skip_large.get()),
            "conflict_policy": self.conflict_policy,
            "auto_clean_cache": bool(self.auto_clean_cache),
            "recent_sources": self.recent_sources,
            "theme": self.theme_mode,
            "window_size": win_size,
            "window_maximized": is_max,
            "logs_collapsed": bool(self._logs_collapsed),
        }
        if splitter_sizes is not None:
            payload["splitter_sizes"] = splitter_sizes
        settings.update(payload)
        try:
            controller.atomic_json(self.settings_path, settings)
        except OSError as error:
            self.log(f"配置保存失败：{error}")

    def log(self, text, epoch=None):
        scrollbar = self.logs.verticalScrollBar()
        position = scrollbar.value()
        follow = position >= scrollbar.maximum() - 2
        self.logs.appendPlainText(time.strftime("%H:%M:%S", time.localtime(epoch)) + "  " + text)
        scrollbar.setValue(scrollbar.maximum() if follow else position)

    def busy(self, value):
        for w in [
            *self.mode_buttons,
            *self.preset_buttons,
            *self.editors,
            *self.browse_buttons,
            self.limit_check,
            self.threshold_scale,
            self.threshold_input,
            self.samples.widget,
            self.report_button,
            self.trial_button,
            self.run_button,
        ]:
            w.setEnabled(not value)
        self.stop_button.setEnabled(value)
        self.pause_button.setEnabled(value and not self.stopping)
        if not value:
            self.paused = False
            self.pause_button.setText("暂停")
            self.progress.stop()
        else:
            self.progress.start()
        self._update_status_pill(self.status.get())
        self._refresh_topbar_controls()
        self._refresh_retry_failed_btn(running=bool(value))

    def toggle_pause(self):
        if not self.is_running() or self.stopping:
            return
        target = not self.paused
        self.send_runner_cmd(cmd="pause" if target else "resume")
        self.paused = target
        self.pause_button.setText("继续" if self.paused else "暂停")
        self.log("已请求暂停（当前计算步结束后生效）。" if self.paused else "已恢复处理。")
        self._update_status_pill(self.status.get())
        self._refresh_topbar_controls()

    def stop(self):
        if self.stopping:
            return False
        if not self.is_running():
            self.runner_proc = None
            self.busy(False)
            return True
        self.stopping = True
        self.stop_started = time.monotonic()
        self.status.set("正在停止，安全保留已完成页面…")
        self.stop_button.setEnabled(False)
        self.pause_button.setEnabled(False)
        self._refresh_topbar_controls()
        self.send_runner_cmd(cmd="stop")
        QTimer.singleShot(150, self._poll_stop)
        return False

    def _poll_stop(self):
        if not self.is_running():
            return
        if time.monotonic() - self.stop_started > 5:
            self.runner_proc.kill()
            return
        QTimer.singleShot(150, self._poll_stop)

    def closeEvent(self, event):
        self.save_paths()
        if self.closing:
            self.preview.shutdown()
            event.accept()
            return
        self.close_after_stop = True
        if self.stop():
            self.closing = True
            self.preview.shutdown()
            event.accept()
        else:
            event.ignore()


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    saved_settings = controller.read_json(ROOT / "gui-settings.json") or {}
    apply_theme(app, ROOT, str(saved_settings.get("theme", "light")))
    window = App()
    if getattr(window, "_restore_maximized", False):
        window.showMaximized()
    else:
        window.show()
    window.raise_()
    window.activateWindow()

    def ready():
        (ROOT / "startup-status.json").write_text(
            json.dumps(
                {
                    "state": "ready",
                    "pid": os.getpid(),
                    "visible": window.isVisible(),
                    "width": window.width(),
                    "height": window.size().height(),
                }
            ),
            encoding="utf-8",
        )
        if "--startup-test" in sys.argv:
            window.close()

    QTimer.singleShot(300, ready)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
