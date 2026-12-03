"""Reusable Qt widgets, delegates, and dialogs for MangaUpscale."""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from ui.theme import get_palette


def label(text: str = "", kind: str | None = None, wrap: bool = False) -> QLabel:
    w = QLabel(text)
    if kind:
        w.setObjectName(kind)
    w.setWordWrap(wrap)
    return w


def card(parent, title: str = "", badge: str | None = None, trailing=None) -> QVBoxLayout:
    w = QFrame()
    w.setObjectName("card")
    lay = QVBoxLayout(w)
    lay.setContentsMargins(18, 16, 18, 16)
    lay.setSpacing(12)
    if title or badge or trailing:
        header = QHBoxLayout()
        header.setSpacing(8)
        if badge:
            header.addWidget(label(badge, "stepBadge"))
        if title:
            header.addWidget(label(title, "section"))
        header.addStretch()
        if trailing is not None:
            if isinstance(trailing, str):
                header.addWidget(label(trailing, "formatPill"))
            else:
                header.addWidget(trailing)
        lay.addLayout(header)
    parent.addWidget(w)
    return lay


def divider() -> QFrame:
    line = QFrame()
    line.setObjectName("divider")
    line.setFrameShape(QFrame.HLine)
    return line


def format_bytes(num_bytes: int) -> str:
    val = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024
    return f"{val:.1f} GB"


class StorageUsageSignals(QObject):
    ready = Signal(int, object)


class StorageUsageTask(QRunnable):
    """Offloads CacheStore disk-usage scan off the Qt UI main thread."""

    def __init__(self, cache_dir: str, generation: int):
        super().__init__()
        self.cache_dir = cache_dir
        self.generation = generation
        self.signals = StorageUsageSignals()

    def run(self):
        if not self.cache_dir or not Path(self.cache_dir).exists():
            self.signals.ready.emit(self.generation, 0)
            return
        try:
            from backend.cache_store import CacheStore

            store = CacheStore(self.cache_dir)
            try:
                fn = getattr(store, "fast_disk_usage_bytes", store.disk_usage_bytes)
                used = int(fn())
            finally:
                store.close()
        except Exception:
            used = None
        with contextlib.suppress(RuntimeError):
            self.signals.ready.emit(self.generation, used)


ROLE_BOOK_ID = Qt.UserRole
ROLE_STATE = Qt.UserRole + 1
ROLE_PROGRESS = Qt.UserRole + 2
ROLE_MODE_TAG = Qt.UserRole + 3
ROLE_BADGE_TEXT = Qt.UserRole + 4
ROLE_TITLE = Qt.UserRole + 5


class QueueItemDelegate(QStyledItemDelegate):
    """Renders crisp two-line queue rows with theme-aware status pills and inline progress bar."""

    def __init__(self, parent=None, dark: bool = False):
        super().__init__(parent)
        self._dark = bool(dark)

    @property
    def dark(self) -> bool:
        return self._dark

    @dark.setter
    def dark(self, value: bool) -> None:
        self._dark = bool(value)

    def set_dark(self, dark: bool) -> None:
        self._dark = bool(dark)

    def paint(self, painter: QPainter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        pal = get_palette("dark" if self._dark else "light")
        state_palette = pal["queue_states"]

        rect = QRectF(option.rect).adjusted(2, 2, -2, -2)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)

        if selected:
            painter.setBrush(QColor(pal["queue_sel_bg"]))
            painter.setPen(QPen(QColor(pal["queue_sel_border"]), 1.2))
            painter.drawRoundedRect(rect, 8, 8)
        elif hovered:
            painter.setBrush(QColor(pal["queue_hover_bg"]))
            painter.setPen(QPen(QColor(pal["queue_hover_border"]), 1.0))
            painter.drawRoundedRect(rect, 8, 8)

        state = index.data(ROLE_STATE) or "queued"
        dot_hex, pill_bg_hex, pill_fg_hex = state_palette.get(state, state_palette["queued"])
        title_text = index.data(ROLE_TITLE)
        badge_text = index.data(ROLE_BADGE_TEXT)
        mode_tag = index.data(ROLE_MODE_TAG) or ""
        progress = index.data(ROLE_PROGRESS)

        if title_text is None or badge_text is None:
            raw = (index.data(Qt.DisplayRole) or "").split("\n", 1)
            title_text = raw[0] if raw else ""
            badge_text = raw[1] if len(raw) > 1 else ""

        pad_x = 10.0
        inner_left = rect.left() + pad_x
        inner_right = rect.right() - pad_x
        line1_y = rect.top() + 7.0

        # Color-coded status dot
        dot_r = 4.0
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(dot_hex))
        painter.drawEllipse(QRectF(inner_left, line1_y + 5.0, dot_r * 2, dot_r * 2))

        title_left = inner_left + dot_r * 2 + 8.0
        title_right = inner_right

        # Optional right-aligned mode tag pill
        if mode_tag:
            tag_font = QFont(option.font)
            tag_font.setPointSize(max(8, tag_font.pointSize() - 1))
            tag_font.setWeight(QFont.DemiBold)
            tag_fm = QFontMetrics(tag_font)
            tag_w = tag_fm.horizontalAdvance(mode_tag) + 12.0
            tag_h = 18.0
            tag_rect = QRectF(inner_right - tag_w, line1_y, tag_w, tag_h)
            painter.setBrush(QColor(pal["queue_tag_bg"]))
            painter.setPen(QPen(QColor(pal["queue_tag_border"]), 1.0))
            painter.drawRoundedRect(tag_rect, 5, 5)
            painter.setFont(tag_font)
            painter.setPen(QColor(pal["queue_tag_fg"]))
            painter.drawText(tag_rect, Qt.AlignCenter, mode_tag)
            title_right = tag_rect.left() - 8.0

        # Line 1: Elided book title
        title_font = QFont(option.font)
        title_font.setWeight(QFont.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor(pal["queue_title_sel_fg"] if selected else pal["queue_title_fg"]))
        title_fm = QFontMetrics(title_font)
        elided_title = title_fm.elidedText(
            str(title_text), Qt.ElideRight, max(20, int(title_right - title_left))
        )
        painter.drawText(
            QRectF(title_left, line1_y - 1.0, max(20.0, title_right - title_left), 20.0),
            Qt.AlignLeft | Qt.AlignVCenter,
            elided_title,
        )

        # Line 2: Status pill
        pill_font = QFont(option.font)
        pill_font.setPointSize(max(8, pill_font.pointSize() - 1))
        pill_font.setWeight(QFont.Medium)
        pill_fm = QFontMetrics(pill_font)
        pill_text = pill_fm.elidedText(
            str(badge_text), Qt.ElideRight, max(40, int(inner_right - title_left - 12))
        )
        pill_w = min(inner_right - title_left, pill_fm.horizontalAdvance(pill_text) + 14.0)
        pill_h = 18.0
        pill_rect = QRectF(title_left, line1_y + 21.0, pill_w, pill_h)
        painter.setBrush(QColor(pill_bg_hex))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(pill_rect, 5, 5)
        painter.setFont(pill_font)
        painter.setPen(QColor(pill_fg_hex))
        painter.drawText(pill_rect, Qt.AlignCenter, pill_text)

        # Sleek inline progress bar at bottom of running books
        if state == "running" and progress and len(progress) == 2 and progress[1] > 0:
            done, total = progress
            ratio = max(0.0, min(1.0, float(done) / float(total)))
            bar_y = rect.bottom() - 7.5
            bar_w = max(10.0, inner_right - inner_left)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(pal["queue_bar_track"]))
            painter.drawRoundedRect(QRectF(inner_left, bar_y, bar_w, 3.5), 1.75, 1.75)
            if ratio > 0:
                painter.setBrush(QColor(pal["queue_bar_fill"]))
                painter.drawRoundedRect(
                    QRectF(inner_left, bar_y, max(4.0, bar_w * ratio), 3.5), 1.75, 1.75
                )

        painter.restore()

    def sizeHint(self, option, index):
        state = index.data(ROLE_STATE)
        progress = index.data(ROLE_PROGRESS)
        h = 64 if (state == "running" and progress) else 52
        return QSize(max(120, option.rect.width()), h)


class SettingsDialog(QDialog):
    """Global once-configured directories, theme appearance, conflict policy, and cache maintenance."""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self._usage_gen = 0
        self._closed = False
        self.setWindowTitle("全局设置")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)

        layout.addWidget(label("固定目录与存储策略", "section"))
        layout.addWidget(
            label(
                "以下目录通常只需设置一次。缓存池采用全局 SQLite 索引，所有任务自动共享进度，无需手动管理断点文件夹。",
                "muted",
                True,
            )
        )

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)

        self.output_edit = QLineEdit(owner.output.get())
        self.cache_edit = QLineEdit(owner.cache.get())
        for row, title, edit in (
            (0, "成品保存目录", self.output_edit),
            (1, "全局缓存池目录", self.cache_edit),
        ):
            grid.addWidget(label(title, "fieldLabel"), row, 0)
            grid.addWidget(edit, row, 1)
            btn = QPushButton("浏览…")
            btn.setObjectName("browse")
            btn.setFixedWidth(68)
            btn.clicked.connect(lambda _=False, e=edit: self._browse(e))
            grid.addWidget(btn, row, 2)
        layout.addLayout(grid)

        layout.addWidget(divider())

        theme_row = QHBoxLayout()
        theme_row.addWidget(label("主题外观", "fieldLabel"))
        theme_row.addStretch()
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("浅色", "light")
        self.theme_combo.addItem("深色", "dark")
        self.theme_combo.addItem("跟随系统", "system")
        theme_idx = self.theme_combo.findData(getattr(owner, "theme_mode", "light"))
        self.theme_combo.setCurrentIndex(max(0, theme_idx))
        theme_row.addWidget(self.theme_combo)
        layout.addLayout(theme_row)

        policy_row = QHBoxLayout()
        policy_row.addWidget(label("同目录重名成品", "fieldLabel"))
        policy_row.addStretch()
        self.conflict_combo = QComboBox()
        self.conflict_combo.addItem("自动添加 (1)、(2) 编号", "number")
        self.conflict_combo.addItem("跳过后续重名文件", "skip")
        idx = self.conflict_combo.findData(owner.conflict_policy)
        self.conflict_combo.setCurrentIndex(max(0, idx))
        policy_row.addWidget(self.conflict_combo)
        layout.addLayout(policy_row)

        self.auto_clean_check = QCheckBox("单本 CBZ 校验完成后自动清理临时快照与单页缓存（推荐）")
        self.auto_clean_check.setChecked(owner.auto_clean_cache)
        layout.addWidget(self.auto_clean_check)

        # Cache Pool Maintenance Well
        well = QFrame()
        well.setObjectName("well")
        wlay = QHBoxLayout(well)
        wlay.setContentsMargins(12, 10, 12, 10)
        self.usage_label = label("正在计算缓存占用…", "muted")
        wlay.addWidget(self.usage_label, 1)
        self.clear_cache_btn = QPushButton("一键清理临时缓存")
        self.clear_cache_btn.setObjectName("danger")
        self.clear_cache_btn.setEnabled(not owner.is_running())
        self.clear_cache_btn.clicked.connect(self._purge_cache)
        wlay.addWidget(self.clear_cache_btn)
        layout.addWidget(well)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel_btn = QPushButton("取消")
        save_btn = QPushButton("保存设置")
        save_btn.setObjectName("primary")
        cancel_btn.clicked.connect(self.reject)
        save_btn.clicked.connect(self.accept)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(save_btn)
        layout.addLayout(buttons)

        self._refresh_usage()

    def _browse(self, edit):
        path = QFileDialog.getExistingDirectory(self, "选择文件夹", edit.text())
        if path:
            edit.setText(path)
            if edit is self.cache_edit:
                self._refresh_usage()

    def _refresh_usage(self):
        cache_dir = self.cache_edit.text().strip()
        if not cache_dir or not Path(cache_dir).exists():
            self.usage_label.setText("当前临时缓存占用：0 B")
            return
        self.usage_label.setText("正在计算缓存占用…")
        self._usage_gen += 1
        task = StorageUsageTask(cache_dir, self._usage_gen)
        task.signals.ready.connect(self._on_usage_ready)
        QThreadPool.globalInstance().start(task)

    def _on_usage_ready(self, gen: int, used):
        if self._closed or gen != self._usage_gen:
            return
        if used is None:
            self.usage_label.setText("当前缓存池占用：—（读取失败）")
        else:
            self.usage_label.setText(
                f"当前缓存池占用：{format_bytes(used)}（清理不影响已完成成品）"
            )

    def done(self, result):
        self._closed = True
        super().done(result)

    def _purge_cache(self):
        cache_dir = self.cache_edit.text().strip()
        if not cache_dir:
            return
        reply = QMessageBox.question(
            self,
            "确认清理临时缓存",
            "将删除缓存池中的未完成单页图片和网盘临时快照，不会影响任何已输出的成品漫画。确定继续？",
        )
        if reply != QMessageBox.Yes:
            return
        from backend.cache_store import CacheStore

        store = CacheStore(cache_dir)
        try:
            store.purge_all_temp_files()
        finally:
            store.close()
        self._refresh_usage()
        self.owner.log("已清理全局临时缓存。")

    def values(self):
        return {
            "output": self.output_edit.text().strip(),
            "cache": self.cache_edit.text().strip(),
            "conflict_policy": self.conflict_combo.currentData(),
            "auto_clean_cache": self.auto_clean_check.isChecked(),
            "theme": self.theme_combo.currentData(),
        }


def _fallback_collect_diagnostics(root: Path) -> dict:
    """Graceful fallback when doctor.collect_diagnostics is unavailable."""
    from backend.runtime_config import load_runtime

    runtime = load_runtime(root / "runtime.json")
    dependencies: dict[str, str | None] = {}
    for package in ("Pillow", "numpy", "torch", "spandrel", "tensorrt_cu12"):
        try:
            dependencies[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            dependencies[package] = None

    models = {key: Path(value["path"]).is_file() for key, value in runtime["models"].items()}

    gpu: dict = {"available": False, "name": None, "vram_gb": None, "cuda": None}
    try:
        import torch

        if torch.cuda.is_available():
            props = torch.cuda.get_device_properties(0)
            gpu = {
                "available": True,
                "name": str(props.name),
                "vram_gb": round(props.total_memory / (1024**3), 2),
                "cuda": str(getattr(torch.version, "cuda", None) or ""),
            }
        else:
            gpu["cuda"] = getattr(torch.version, "cuda", None)
    except Exception:
        pass

    configured_py = Path(runtime["python"]).is_file()
    qt_exists = (root / "ui_runtime/PySide6/__init__.py").is_file()
    res_exists = Path(runtime.get("resource_root", root)).is_dir()
    ok = (
        all(models.values())
        and all(dependencies.values())
        and qt_exists
        and configured_py
        and res_exists
    )
    return {
        "python": sys.version.split()[0],
        "configured_python_exists": configured_py,
        "qt_runtime_exists": qt_exists,
        "resource_root_exists": res_exists,
        "dependencies": dependencies,
        "model_files_present": models,
        "gpu": gpu,
        "ok": ok,
    }


def _collect_diagnostics_safe(root: Path) -> dict:
    try:
        import doctor

        collector = getattr(doctor, "collect_diagnostics", None)
        if callable(collector):
            return collector(root)
    except Exception:
        pass
    return _fallback_collect_diagnostics(root)


class DiagnosticsSignals(QObject):
    ready = Signal(int, object)


class DiagnosticsTask(QRunnable):
    """Runs environment & GPU diagnostics off the Qt UI thread."""

    def __init__(self, root: Path, generation: int):
        super().__init__()
        self.root = Path(root)
        self.generation = generation
        self.signals = DiagnosticsSignals()

    def run(self):
        try:
            report = _collect_diagnostics_safe(self.root)
        except Exception as exc:
            report = {"error": str(exc), "ok": False}
        with contextlib.suppress(RuntimeError):
            self.signals.ready.emit(self.generation, report)


def _set_badge(widget: QLabel, text: str, status: str) -> None:
    widget.setText(text)
    if widget.property("status") != status:
        widget.setProperty("status", status)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        child_widget = item.widget()
        if child_widget is not None:
            child_widget.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


_DEP_DISPLAY_NAMES = {
    "torch": "PyTorch",
    "tensorrt_cu12": "TensorRT",
    "Pillow": "Pillow",
    "spandrel": "spandrel",
    "numpy": "NumPy",
    "PySide6": "PySide6",
}


class HealthDialog(QDialog):
    """Non-blocking environment, GPU/CUDA, dependency, and model diagnostics dialog."""

    def __init__(self, parent=None, root: Path | None = None, auto_run: bool = True):
        super().__init__(parent)
        self.root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
        self._gen = 0
        self._closed = False
        self._last_report: dict | None = None

        self.setWindowTitle("环境与显卡自检")
        self.setMinimumSize(620, 520)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)

        # Top summary header
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(label("运行环境与硬件诊断", "section"))
        head.addStretch()
        self.overall_badge = label("检测中…", "diagBadge")
        head.addWidget(self.overall_badge)
        outer.addLayout(head)

        outer.addWidget(
            label(
                "实时检查 NVIDIA CUDA 显卡、核心推理依赖库以及本地超分模型文件完整度。",
                "muted",
                True,
            )
        )

        # Scrollable status cards
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body_widget = QWidget()
        body_widget.setObjectName("surface")
        body = QVBoxLayout(body_widget)
        body.setContentsMargins(0, 2, 4, 2)
        body.setSpacing(12)
        scroll.setWidget(body_widget)
        outer.addWidget(scroll, 1)

        # Card 1: GPU & CUDA
        self.gpu_badge = label("检测中…", "diagBadge")
        gpu_card = card(body, "GPU & CUDA 状态", badge="01", trailing=self.gpu_badge)
        self.gpu_name_label = label("正在探测显卡与 CUDA 驱动…", "fieldLabel", True)
        self.gpu_detail_label = label("", "muted", True)
        gpu_card.addWidget(self.gpu_name_label)
        gpu_card.addWidget(self.gpu_detail_label)

        # Card 2: Runtime & Dependencies
        self.env_badge = label("检测中…", "diagBadge")
        env_card = card(body, "运行环境与依赖库", badge="02", trailing=self.env_badge)
        self.runtime_summary_label = label("正在读取 Python 与依赖版本…", "muted", True)
        env_card.addWidget(self.runtime_summary_label)
        self.deps_grid = QGridLayout()
        self.deps_grid.setHorizontalSpacing(10)
        self.deps_grid.setVerticalSpacing(8)
        env_card.addLayout(self.deps_grid)

        # Card 3: Model Files
        self.models_badge = label("检测中…", "diagBadge")
        models_card = card(body, "模型文件完整度", badge="03", trailing=self.models_badge)
        self.models_summary_label = label("正在校验本地权重文件…", "muted", True)
        models_card.addWidget(self.models_summary_label)
        self.models_grid = QGridLayout()
        self.models_grid.setHorizontalSpacing(10)
        self.models_grid.setVerticalSpacing(6)
        models_card.addLayout(self.models_grid)

        body.addStretch()

        # Footer action bar
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.copy_btn = QPushButton("复制诊断报告")
        self.copy_btn.setObjectName("browse")
        self.copy_btn.setEnabled(False)
        self.copy_btn.clicked.connect(self._copy_report)
        footer.addWidget(self.copy_btn)

        self.recheck_btn = QPushButton("重新检测")
        self.recheck_btn.setObjectName("accent")
        self.recheck_btn.clicked.connect(self.start_check)
        footer.addWidget(self.recheck_btn)

        footer.addStretch()
        close_btn = QPushButton("关闭")
        close_btn.setObjectName("primary")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        outer.addLayout(footer)

        if auto_run:
            self.start_check()

    def start_check(self) -> None:
        self._gen += 1
        self._last_report = None
        self.copy_btn.setEnabled(False)
        self.recheck_btn.setEnabled(False)
        _set_badge(self.overall_badge, "检测中…", "loading")
        _set_badge(self.gpu_badge, "检测中…", "loading")
        _set_badge(self.env_badge, "检测中…", "loading")
        _set_badge(self.models_badge, "检测中…", "loading")
        self.gpu_name_label.setText("正在探测显卡与 CUDA 驱动…")
        self.gpu_detail_label.setText("")
        self.runtime_summary_label.setText("正在读取 Python 与依赖版本…")
        self.models_summary_label.setText("正在校验本地权重文件…")
        _clear_layout(self.deps_grid)
        _clear_layout(self.models_grid)

        task = DiagnosticsTask(self.root, self._gen)
        task.signals.ready.connect(self._on_diagnostics_ready)
        QThreadPool.globalInstance().start(task)

    def _on_diagnostics_ready(self, gen: int, report: dict) -> None:
        if self._closed or gen != self._gen:
            return
        self.render_report(report)

    def render_report(self, report: dict) -> None:
        self._last_report = dict(report or {})
        self.recheck_btn.setEnabled(True)
        self.copy_btn.setEnabled(True)

        if report.get("error"):
            _set_badge(self.overall_badge, "✕ 检测失败", "error")
            _set_badge(self.gpu_badge, "异常", "error")
            _set_badge(self.env_badge, "异常", "error")
            _set_badge(self.models_badge, "异常", "error")
            self.gpu_name_label.setText(f"诊断执行失败：{report['error']}")
            return

        # 1. GPU & CUDA
        gpu = report.get("gpu") or {}
        gpu_available = bool(gpu.get("available"))
        gpu_name = gpu.get("name")
        vram_gb = gpu.get("vram_gb")
        cuda_ver = gpu.get("cuda")

        if gpu_available:
            _set_badge(self.gpu_badge, "✓ CUDA 可用", "ok")
            self.gpu_name_label.setText(str(gpu_name or "NVIDIA CUDA 设备"))
            parts = []
            if vram_gb is not None:
                parts.append(f"显存：{float(vram_gb):.1f} GB")
            if cuda_ver:
                parts.append(f"CUDA：{cuda_ver}")
            self.gpu_detail_label.setText("  ·  ".join(parts) if parts else "CUDA 加速已就绪")
        else:
            _set_badge(self.gpu_badge, "⚠ 未检测到 CUDA", "warn")
            self.gpu_name_label.setText("未检测到可用的 NVIDIA CUDA 显卡")
            hint = "请确认已安装 NVIDIA 显卡驱动与 CUDA 版 PyTorch。"
            if cuda_ver:
                hint = f"当前 PyTorch 构建 CUDA {cuda_ver}，但未检测到可用 GPU。"
            self.gpu_detail_label.setText(hint)

        # 2. Runtime & Dependencies
        py_ver = report.get("python") or sys.version.split()[0]
        qt_ok = bool(report.get("qt_runtime_exists", True))
        py_ok = bool(report.get("configured_python_exists", True))
        res_ok = bool(report.get("resource_root_exists", True))

        try:
            import PySide6

            pyside_ver = getattr(PySide6, "__version__", None)
        except Exception:
            pyside_ver = None

        raw_deps = dict(report.get("dependencies") or {})
        dep_entries: list[tuple[str, str | None]] = [("PySide6", pyside_ver)]
        for key in ("torch", "tensorrt_cu12", "Pillow", "spandrel", "numpy"):
            if key in raw_deps:
                dep_entries.append((key, raw_deps[key]))
        for key, val in raw_deps.items():
            if key not in ("torch", "tensorrt_cu12", "Pillow", "spandrel", "numpy", "PySide6"):
                dep_entries.append((key, val))

        missing_deps = [k for k, v in raw_deps.items() if not v]
        env_all_ok = not missing_deps and qt_ok and py_ok and res_ok
        _set_badge(
            self.env_badge,
            "✓ 依赖完整" if env_all_ok else f"✕ 缺失 {len(missing_deps)} 项",
            "ok" if env_all_ok else "error",
        )
        runtime_notes = [f"Python {py_ver}"]
        if not py_ok:
            runtime_notes.append("配置的 Python 路径不存在")
        if not qt_ok:
            runtime_notes.append("Qt 运行时缺失")
        if not res_ok:
            runtime_notes.append("资源根目录缺失")
        self.runtime_summary_label.setText("  ·  ".join(runtime_notes))

        _clear_layout(self.deps_grid)
        for idx, (pkg, ver) in enumerate(dep_entries):
            row, col = divmod(idx, 2)
            cell = QFrame()
            cell.setObjectName("well")
            clay = QHBoxLayout(cell)
            clay.setContentsMargins(10, 6, 10, 6)
            clay.setSpacing(8)
            clay.addWidget(label(_DEP_DISPLAY_NAMES.get(pkg, pkg), "fieldLabel"))
            clay.addStretch()
            badge = label(str(ver) if ver else "未安装", "diagBadge")
            _set_badge(badge, str(ver) if ver else "未安装", "ok" if ver else "error")
            clay.addWidget(badge)
            self.deps_grid.addWidget(cell, row, col)

        # 3. Model Files
        models = dict(report.get("model_files_present") or {})
        total_models = len(models)
        present_models = sum(1 for ok in models.values() if ok)
        missing_models = [k for k, ok in models.items() if not ok]

        if total_models == 0:
            _set_badge(self.models_badge, "未配置模型", "warn")
            self.models_summary_label.setText("runtime.json 中未列出任何模型条目。")
        elif not missing_models:
            _set_badge(self.models_badge, f"✓ {present_models} / {total_models} 就绪", "ok")
            self.models_summary_label.setText(
                f"全部 {total_models} 个超分模型权重已就绪，可直接开始推理。"
            )
        else:
            _set_badge(self.models_badge, f"✕ {present_models} / {total_models} 就绪", "error")
            self.models_summary_label.setText(
                f"缺失 {len(missing_models)} 个模型文件，请运行安装脚本补齐后再处理。"
            )

        _clear_layout(self.models_grid)
        ordered_models = sorted(models.items(), key=lambda kv: (bool(kv[1]), kv[0]))
        for idx, (mkey, ok) in enumerate(ordered_models):
            row, col = divmod(idx, 2)
            cell = QFrame()
            cell.setObjectName("well")
            clay = QHBoxLayout(cell)
            clay.setContentsMargins(10, 5, 10, 5)
            clay.setSpacing(8)
            clay.addWidget(label(str(mkey), "fieldLabel"))
            clay.addStretch()
            badge = label("✓ 已就绪" if ok else "✕ 缺失", "diagBadge")
            _set_badge(badge, "✓ 已就绪" if ok else "✕ 缺失", "ok" if ok else "error")
            clay.addWidget(badge)
            self.models_grid.addWidget(cell, row, col)

        # Overall pill
        overall_ok = bool(report.get("ok")) and gpu_available
        if overall_ok:
            _set_badge(self.overall_badge, "● 全部就绪", "ok")
        elif bool(report.get("ok")) and not gpu_available:
            _set_badge(self.overall_badge, "● 缺少 CUDA 显卡", "warn")
        else:
            _set_badge(self.overall_badge, "● 存在缺失项", "error")

    def format_report_text(self) -> str:
        if not self._last_report:
            return ""
        return json.dumps(self._last_report, ensure_ascii=False, indent=2)

    def _copy_report(self) -> None:
        text = self.format_report_text()
        if not text:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.copy_btn.setText("✓ 已复制到剪贴板")
        QTimer.singleShot(1800, self._restore_copy_btn)

    def _restore_copy_btn(self) -> None:
        if not self._closed:
            self.copy_btn.setText("复制诊断报告")

    def done(self, result):
        self._closed = True
        super().done(result)
