"""Live comparison preview panel connected to SQLite CacheStore via an in-process worker."""

import base64
import contextlib
import json
import sys
import threading
from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QKeySequence,
    QPainter,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


def format_byte_size(byte_count) -> str:
    if byte_count is None:
        return ""
    value = float(max(0, byte_count))
    unit = "B"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            break
        value /= 1024
    return f" · {value:.1f} {unit}"


def build_mipmap_levels(image: QImage) -> list:
    """Build power-of-2 mipmap pyramid so downscaled views stay sharp without aliasing."""
    levels = [image]
    cur = image
    while max(cur.width(), cur.height()) > 512:
        cur = cur.scaled(
            max(1, cur.width() // 2),
            max(1, cur.height() // 2),
            Qt.IgnoreAspectRatio,
            Qt.SmoothTransformation,
        )
        levels.append(cur)
    return levels


def _pick_mipmap_level(levels: list, rect_width: float, dpr: float) -> QImage:
    image = levels[0]
    needed = rect_width * dpr
    for level in levels[1:]:
        if level.width() < needed:
            break
        image = level
    return image


_TEXT_INPUT_WIDGETS = (
    QLineEdit,
    QAbstractSpinBox,
    QPlainTextEdit,
    QTextEdit,
    QComboBox,
)


def is_text_input_widget(widget) -> bool:
    """Return True when keyboard inspector shortcuts must yield to a text/picker control."""
    return isinstance(widget, _TEXT_INPUT_WIDGETS)


def zoom_for_physical_scale(box, target_scale: float) -> float | None:
    """Compute viewport zoom needed for exact physical pixel scale (1.0 = 100%, 2.0 = 200%)."""
    if box is None or target_scale <= 0:
        return None
    pic = (
        box._primary_picture()
        if hasattr(box, "_primary_picture")
        else getattr(box, "picture", None)
    )
    if not pic:
        return None
    rect = box.geometry_for_image()
    native_size = getattr(box, "native_size", None)
    w = native_size[0] if native_size else pic.width()
    dpr = box.devicePixelRatioF()
    if rect.width() <= 0 or w <= 0 or dpr <= 0:
        return None
    return box.zoom * w * float(target_scale) / (rect.width() * dpr)


def handle_inspector_key_event(panel, obj, event) -> bool:
    """Handle shared inspector shortcuts (0, 1, 2, V, +/=, -) when panel is visible & not in text input."""
    if event.type() != QEvent.KeyPress or not panel.isVisible():
        return False
    if not isinstance(obj, QWidget):
        return False
    panel_win = panel.window()
    if obj.window() is not panel_win:
        return False
    focus = QApplication.focusWidget()
    if focus is not None and focus.window() is not panel_win:
        return False
    if is_text_input_widget(obj) or is_text_input_widget(focus):
        return False
    if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
        return False

    key = event.key()
    if key in (Qt.Key_0, Qt.Key_1, Qt.Key_2, Qt.Key_V):
        if not event.isAutoRepeat():
            if key == Qt.Key_0:
                panel.fit_view()
            elif key == Qt.Key_1:
                panel.native_size()
            elif key == Qt.Key_2:
                panel.detail_zoom()
            elif key == Qt.Key_V:
                panel.toggle_compare_mode()
        event.accept()
        return True
    if key in (Qt.Key_Plus, Qt.Key_Equal):
        panel.step_zoom(1.25)
        event.accept()
        return True
    if key == Qt.Key_Minus:
        panel.step_zoom(1.0 / 1.25)
        event.accept()
        return True
    return False


class DecodedSignals(QObject):
    ready = Signal(int, object)


class DecodeImageTask(QRunnable):
    """Background worker that decodes an image file and builds mipmap levels off the UI thread."""

    def __init__(self, path, generation: int, byte_count=None, meta=None):
        super().__init__()
        self.path = str(path)
        self.generation = generation
        self.byte_count = byte_count
        self.meta = dict(meta) if meta else {}
        self.signals = DecodedSignals()

    def run(self):
        try:
            p = Path(self.path)
            image = QImage(str(p))
            if image.isNull():
                raise ValueError("image_decode_failed")
            levels = build_mipmap_levels(image)
            bcount = self.byte_count
            if bcount is None and p.is_file():
                bcount = p.stat().st_size
            result = {
                **self.meta,
                "levels": levels,
                "bytes": bcount,
                "path": str(p),
            }
        except Exception:
            result = {**self.meta, "error": "image_decode_failed"}
        self.signals.ready.emit(self.generation, result)


class DecodePair(QRunnable):
    """Decodes preview_service JSON response supporting both out_dir file paths and Base64."""

    def __init__(self, raw, generation):
        super().__init__()
        self.raw = raw
        self.generation = generation
        self.signals = DecodedSignals()

    def run(self):
        try:
            data = json.loads(self.raw)
            for key in ("original", "processed"):
                path_key = f"{key}_path"
                bytes_key = f"{key}_bytes"
                image = None
                if data.get(path_key):
                    p = Path(data[path_key])
                    image = QImage(str(p))
                    if bytes_key not in data or data[bytes_key] is None:
                        data[bytes_key] = p.stat().st_size if p.is_file() else None
                elif key in data:
                    encoded = base64.b64decode(data.pop(key))
                    data[bytes_key] = len(encoded)
                    image = QImage.fromData(encoded)
                else:
                    continue
                if image.isNull():
                    raise ValueError("image_decode_failed")
                data[key + "_levels"] = build_mipmap_levels(image)
        except Exception:
            data = {"error": "preview_unavailable"}
        self.signals.ready.emit(self.generation, data)


class PreviewWorker(QObject):
    """Single-thread in-process preview loader backed by SQLite CacheStore + ZipHandleCache.

    Reads original & processed image bytes directly in memory and decodes QImage + mipmaps
    on a dedicated background thread without spawning child processes, temp files, or Base64.
    """

    ready = Signal(int, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cond = threading.Condition()
        self._pending = None
        self._stop = False
        self._thread = None
        self._store = None
        self._cache_root = None
        self._zip_cache = None

    def submit(self, req: dict) -> bool:
        """Enqueue a preview request, coalescing any unstarted pending request.

        Returns True if an unstarted pending request was replaced, False otherwise.
        """
        with self._cond:
            if self._stop:
                return True
            replaced = self._pending is not None
            self._pending = dict(req)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run,
                    name="manga-preview-worker",
                    daemon=True,
                )
                self._thread.start()
            self._cond.notify()
            return replaced

    def stop(self, timeout: float = 2.0):
        with self._cond:
            self._stop = True
            self._pending = None
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def _close_resources(self):
        if self._zip_cache is not None:
            with contextlib.suppress(Exception):
                self._zip_cache.close_all()
            self._zip_cache = None
        if self._store is not None:
            with contextlib.suppress(Exception):
                self._store.close()
            self._store = None
        self._cache_root = None

    def _ensure_store(self, cache_root: str):
        resolved = str(Path(cache_root).resolve())
        if self._store is not None and self._cache_root == resolved:
            return self._store, self._zip_cache
        self._close_resources()
        backend_dir = str(Path(__file__).resolve().parent / "backend")
        if backend_dir not in sys.path:
            sys.path.insert(0, backend_dir)
        from backend.cache_store import CacheStore
        from backend.preview_service import ZipHandleCache

        self._store = CacheStore(resolved)
        self._zip_cache = ZipHandleCache(max_handles=4)
        self._cache_root = resolved
        return self._store, self._zip_cache

    def _load_request(self, req: dict) -> dict:
        req_id = req.get("req_id")
        book_id = req.get("book", "")
        cache_root = req.get("cache_root", "")
        if not book_id or not cache_root:
            return {"req_id": req_id, "book": book_id, "count": 0}

        store, zip_cache = self._ensure_store(cache_root)
        from backend.preview_service import build_book_entries, read_original_member

        row = store.get_book(book_id)
        if not row:
            return {"req_id": req_id, "book": book_id, "count": 0}

        entries = build_book_entries(store, book_id, output_override=req.get("output_path"))
        result = {"req_id": req_id, "book": book_id, "count": len(entries)}
        if not entries:
            return result

        index = int(req.get("index", -1))
        idx = len(entries) - 1 if index < 0 else max(0, min(index, len(entries) - 1))
        entry = entries[idx]
        sig = [book_id, idx, entry["cache"], entry["final"], entry["size"]]
        result["index"] = idx
        result["order"] = entry["order"]
        result["signature"] = sig
        if sig == req.get("known"):
            return result

        src_path = Path(row["source_path"])
        book_dir = store.book_dir(book_id)
        orig_bytes = read_original_member(src_path, book_dir, entry["member"], zip_cache=zip_cache)

        cache_path = Path(entry["cache"]) if entry["cache"] else None
        if cache_path is not None and cache_path.is_file():
            proc_bytes = cache_path.read_bytes()
        elif entry["final"]:
            proc_bytes = zip_cache.read(Path(entry["final"]), entry["output_member"])
        else:
            proc_bytes = orig_bytes

        orig_img = QImage.fromData(orig_bytes)
        if orig_img.isNull():
            raise ValueError("image_decode_failed")
        orig_levels = build_mipmap_levels(orig_img)
        result["original_bytes"] = len(orig_bytes)
        result["original_levels"] = orig_levels

        if proc_bytes is orig_bytes:
            result["processed_bytes"] = len(orig_bytes)
            result["processed_levels"] = orig_levels
        else:
            proc_img = QImage.fromData(proc_bytes)
            if proc_img.isNull():
                raise ValueError("image_decode_failed")
            result["processed_bytes"] = len(proc_bytes)
            result["processed_levels"] = build_mipmap_levels(proc_img)

        result["native"] = True
        return result

    def _run(self):
        try:
            while True:
                with self._cond:
                    while not self._stop and self._pending is None:
                        self._cond.wait()
                    if self._stop:
                        break
                    req = self._pending
                    self._pending = None
                req_id = int(req.get("req_id", 0))
                try:
                    data = self._load_request(req)
                except Exception:
                    data = {
                        "req_id": req_id,
                        "book": req.get("book", ""),
                        "error": "preview_unavailable",
                    }
                with self._cond:
                    stopped = self._stop
                if not stopped:
                    try:
                        self.ready.emit(req_id, data)
                    except RuntimeError:
                        break
        finally:
            self._close_resources()


class ImageBox(QLabel):
    changed = Signal(float, float, float)

    def __init__(self):
        super().__init__()
        self.picture = None
        self.levels = []
        self._override_levels = None
        self.native_size = None
        self.empty_text = "尚无已完成页面\n开始处理或在左侧队列点击已处理的漫画即可在此对比"
        self.info = QLabel("—")
        self.info.setObjectName("viewportMeta")
        self.info.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.byte_count = None
        self.zoom = 1.0
        self.cx = 0.5
        self.cy = 0.5
        self.drag = None
        self._bg_color = QColor("#181A1F")
        self._border_color = QColor("#334155")
        self._empty_color = QColor("#64748B")
        self.setMinimumSize(120, 120)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.setCursor(Qt.OpenHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)

    def apply_theme(self, dark: bool):
        if dark:
            self._bg_color = QColor("#181A1F")
            self._border_color = QColor("#334155")
            self._empty_color = QColor("#64748B")
        else:
            self._bg_color = QColor("#1E222A")
            self._border_color = QColor("#475569")
            self._empty_color = QColor("#94A3B8")
        self.update()

    def set_levels(self, levels, byte_count=None):
        self.levels = levels
        self._override_levels = None
        self.picture = levels[0]
        self.native_size = (self.picture.width(), self.picture.height())
        self.byte_count = byte_count
        size = format_byte_size(byte_count)
        self.info.setText(f"{self.native_size[0]} × {self.native_size[1]} px{size}")
        self.update()

    def set_override_levels(self, levels):
        """Temporarily display alternate levels (e.g., hold-to-view original) without losing state."""
        self._override_levels = levels
        self.update()

    def clear_override_levels(self):
        if self._override_levels is not None:
            self._override_levels = None
            self.update()

    def reset(self):
        self.info.setText("—")
        self.byte_count = None
        self.picture = None
        self.levels = []
        self._override_levels = None
        self.native_size = None
        self.zoom = 1.0
        self.cx = self.cy = 0.5
        self.update()

    def geometry_for_image(self):
        if not self.picture or self.width() <= 0 or self.height() <= 0:
            return QRectF()
        w, h = self.native_size or (self.picture.width(), self.picture.height())
        if w <= 0 or h <= 0:
            return QRectF()
        fit = min(self.width() / w, self.height() / h)
        w *= fit * self.zoom
        h *= fit * self.zoom
        return QRectF(self.width() / 2 - self.cx * w, self.height() / 2 - self.cy * h, w, h)

    def real_scale_percent(self):
        if not self.picture:
            return None
        rect = self.geometry_for_image()
        w = (self.native_size or (self.picture.width(), self.picture.height()))[0]
        if rect.width() <= 0 or w <= 0:
            return round(self.zoom * 100)
        return max(1, round(rect.width() * self.devicePixelRatioF() / w * 100))

    def zoom_for_physical_scale(self, target_scale: float) -> float | None:
        return zoom_for_physical_scale(self, target_scale)

    def native_zoom_value(self):
        return zoom_for_physical_scale(self, 1.0)

    def set_view(self, zoom, cx, cy):
        self.zoom = zoom
        self.cx = max(0.0, min(1.0, cx))
        self.cy = max(0.0, min(1.0, cy))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setClipRect(self.rect())
        painter.fillRect(self.rect(), self._bg_color)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        active_levels = self._override_levels or self.levels
        if not self.picture or not active_levels:
            painter.setPen(self._empty_color)
            painter.drawText(
                self.rect().adjusted(16, 16, -16, -16), Qt.AlignCenter, self.empty_text
            )
            return
        rect = self.geometry_for_image()
        if rect.isEmpty():
            return
        image = _pick_mipmap_level(active_levels, rect.width(), self.devicePixelRatioF())
        target = rect.intersected(QRectF(self.rect()))
        source = QRectF(
            (target.x() - rect.x()) / rect.width() * image.width(),
            (target.y() - rect.y()) / rect.height() * image.height(),
            target.width() / rect.width() * image.width(),
            target.height() / rect.height() * image.height(),
        )
        painter.drawImage(target, image, source)
        painter.setPen(QPen(self._border_color, 1))
        painter.drawRect(rect.adjusted(0, 0, -0.5, -0.5))

    def wheelEvent(self, event):
        if not self.picture:
            return
        self.setFocus(Qt.MouseFocusReason)
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if not delta:
            return
        old = self.geometry_for_image()
        if old.width() <= 0 or old.height() <= 0:
            return
        zoom = max(0.1, min(128.0, self.zoom * 1.2 ** (delta / 120)))
        ratio = zoom / self.zoom
        dx = event.position().x() - self.width() / 2
        dy = event.position().y() - self.height() / 2
        cx = self.cx + dx / old.width() - dx / (old.width() * ratio)
        cy = self.cy + dy / old.height() - dy / (old.height() * ratio)
        self.set_view(zoom, cx, cy)
        self.changed.emit(self.zoom, self.cx, self.cy)
        event.accept()

    def mousePressEvent(self, event):
        self.setFocus(Qt.MouseFocusReason)
        if event.button() == Qt.LeftButton and self.picture:
            self.drag = event.position()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()

    def mouseMoveEvent(self, event):
        if self.drag is None:
            return
        rect = self.geometry_for_image()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        delta = event.position() - self.drag
        self.drag = event.position()
        self.set_view(
            self.zoom, self.cx - delta.x() / rect.width(), self.cy - delta.y() / rect.height()
        )
        self.changed.emit(self.zoom, self.cx, self.cy)
        event.accept()

    def mouseReleaseEvent(self, event):
        self.drag = None
        self.setCursor(Qt.OpenHandCursor)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        self.set_view(1.0, 0.5, 0.5)
        self.changed.emit(1.0, 0.5, 0.5)
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update()


class CurtainCompareBox(QWidget):
    """Split-curtain Before/After comparison canvas with synchronized zoom/pan & mipmap rendering."""

    changed = Signal(float, float, float)

    def __init__(self, left_label="原图", right_label="超分结果"):
        super().__init__()
        self.left_label = left_label
        self.right_label = right_label
        self.original_levels = []
        self.processed_levels = []
        self.original_picture = None
        self.processed_picture = None
        self.original_bytes = None
        self.processed_bytes = None
        self.empty_text = "尚无已完成页面\n开始处理或在左侧队列点击已处理的漫画即可在此对比"
        self.info = QLabel("—")
        self.info.setObjectName("viewportMeta")
        self.info.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.zoom = 1.0
        self.cx = 0.5
        self.cy = 0.5
        self.split = 0.5
        self._hold_original = False
        self._drag_mode = None
        self._drag_pos = None
        self._split_before_drag = None
        self._last_press_was_split = False
        self._hover_split = False
        self._dark = True
        self.apply_theme(True)
        self.setMinimumSize(180, 120)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setCursor(Qt.OpenHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)

    @property
    def hold_original(self) -> bool:
        return self._hold_original

    @hold_original.setter
    def hold_original(self, value: bool):
        self._hold_original = bool(value)

    def apply_theme(self, dark: bool):
        self._dark = bool(dark)
        if dark:
            self._bg_color = QColor("#181A1F")
            self._border_color = QColor("#334155")
            self._empty_color = QColor("#64748B")
            self._badge_bg = QColor(15, 23, 42, 195)
            self._badge_border = QColor(148, 163, 184, 120)
            self._badge_text = QColor("#F8FAFC")
            self._badge_accent_bg = QColor(37, 99, 235, 200)
            self._badge_accent_border = QColor(147, 197, 253, 185)
            self._badge_accent_text = QColor("#F8FAFC")
            self._badge_hold_bg = QColor(15, 23, 42, 205)
            self._badge_hold_border = QColor(251, 191, 36, 190)
            self._badge_hold_text = QColor("#FEF3C7")
            self._divider_halo = QColor(15, 23, 42, 175)
            self._divider_line = QColor("#F8FAFC")
            self._divider_hover = QColor("#60A5FA")
            self._handle_bg = QColor("#1E293B")
            self._handle_ring = QColor("#94A3B8")
            self._handle_ring_hover = QColor("#60A5FA")
            self._handle_icon = QColor("#F8FAFC")
        else:
            self._bg_color = QColor("#1E222A")
            self._border_color = QColor("#475569")
            self._empty_color = QColor("#94A3B8")
            self._badge_bg = QColor(255, 255, 255, 215)
            self._badge_border = QColor(148, 163, 184, 175)
            self._badge_text = QColor("#0F172A")
            self._badge_accent_bg = QColor(37, 99, 235, 215)
            self._badge_accent_border = QColor(191, 219, 254, 210)
            self._badge_accent_text = QColor("#FFFFFF")
            self._badge_hold_bg = QColor(255, 251, 235, 225)
            self._badge_hold_border = QColor(217, 119, 6, 180)
            self._badge_hold_text = QColor("#92400E")
            self._divider_halo = QColor(15, 23, 42, 160)
            self._divider_line = QColor("#FFFFFF")
            self._divider_hover = QColor("#3B82F6")
            self._handle_bg = QColor("#FFFFFF")
            self._handle_ring = QColor("#CBD5E1")
            self._handle_ring_hover = QColor("#2563EB")
            self._handle_icon = QColor("#1E293B")
        self.update()

    def _primary_picture(self):
        return self.processed_picture or self.original_picture

    def _update_info_text(self):
        parts = []
        if self.original_picture:
            ow, oh = self.original_picture.width(), self.original_picture.height()
            parts.append(f"{self.left_label} {ow}×{oh}{format_byte_size(self.original_bytes)}")
        if self.processed_picture:
            pw, ph = self.processed_picture.width(), self.processed_picture.height()
            parts.append(f"{self.right_label} {pw}×{ph}{format_byte_size(self.processed_bytes)}")
        self.info.setText("   →   ".join(parts) if parts else "—")

    def set_original(self, levels, byte_count=None):
        self.original_levels = levels or []
        self.original_picture = self.original_levels[0] if self.original_levels else None
        self.original_bytes = byte_count
        self._update_info_text()
        self.update()

    def set_processed(self, levels, byte_count=None):
        self.processed_levels = levels or []
        self.processed_picture = self.processed_levels[0] if self.processed_levels else None
        self.processed_bytes = byte_count
        self._update_info_text()
        self.update()

    def set_pair(
        self, original_levels, processed_levels, original_bytes=None, processed_bytes=None
    ):
        self.original_levels = original_levels or []
        self.processed_levels = processed_levels or []
        self.original_picture = self.original_levels[0] if self.original_levels else None
        self.processed_picture = self.processed_levels[0] if self.processed_levels else None
        self.original_bytes = original_bytes
        self.processed_bytes = processed_bytes
        self._update_info_text()
        self.update()

    def reset_processed(self):
        self.processed_levels = []
        self.processed_picture = None
        self.processed_bytes = None
        self._update_info_text()
        self.update()

    def reset(self):
        self.original_levels = []
        self.processed_levels = []
        self.original_picture = None
        self.processed_picture = None
        self.original_bytes = None
        self.processed_bytes = None
        self.zoom = 1.0
        self.cx = 0.5
        self.cy = 0.5
        self.hold_original = False
        self.info.setText("—")
        self.update()

    def set_hold_original(self, active: bool):
        active = bool(active)
        if self._hold_original != active:
            self._hold_original = active
            self.update()

    def set_view(self, zoom, cx, cy):
        self.zoom = zoom
        self.cx = max(0.0, min(1.0, cx))
        self.cy = max(0.0, min(1.0, cy))
        self.update()

    def geometry_for_image(self):
        pic = self._primary_picture()
        if not pic or self.width() <= 0 or self.height() <= 0:
            return QRectF()
        w, h = pic.width(), pic.height()
        if w <= 0 or h <= 0:
            return QRectF()
        fit = min(self.width() / w, self.height() / h)
        w *= fit * self.zoom
        h *= fit * self.zoom
        return QRectF(self.width() / 2 - self.cx * w, self.height() / 2 - self.cy * h, w, h)

    def real_scale_percent(self):
        pic = self._primary_picture()
        if not pic:
            return None
        rect = self.geometry_for_image()
        w = pic.width()
        if rect.width() <= 0 or w <= 0:
            return round(self.zoom * 100)
        return max(1, round(rect.width() * self.devicePixelRatioF() / w * 100))

    def zoom_for_physical_scale(self, target_scale: float) -> float | None:
        return zoom_for_physical_scale(self, target_scale)

    def native_zoom_value(self):
        return zoom_for_physical_scale(self, 1.0)

    def _draw_levels(self, painter: QPainter, levels: list, rect: QRectF, clip_rect: QRectF):
        if not levels or rect.isEmpty() or clip_rect.isEmpty():
            return
        target = rect.intersected(clip_rect)
        if target.isEmpty():
            return
        image = _pick_mipmap_level(levels, rect.width(), self.devicePixelRatioF())
        source = QRectF(
            (target.x() - rect.x()) / rect.width() * image.width(),
            (target.y() - rect.y()) / rect.height() * image.height(),
            target.width() / rect.width() * image.width(),
            target.height() / rect.height() * image.height(),
        )
        painter.drawImage(target, image, source)

    def _draw_badge(
        self,
        painter: QPainter,
        text: str,
        align: str = "left",
        accent: bool = False,
        hold: bool = False,
    ):
        font = QFont(self.font())
        font.setPointSize(9)
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        fm = QFontMetrics(font)
        tw = fm.horizontalAdvance(text)
        th = fm.height()
        pad_x, pad_y = (12, 5) if hold else (10, 4)
        bw, bh = tw + pad_x * 2, th + pad_y * 2
        if align == "right":
            x = self.width() - bw - 12
        elif align == "center":
            x = max(12.0, (self.width() - bw) / 2.0)
        else:
            x = 12.0
        y = 12.0
        if hold:
            bg = self._badge_hold_bg
            border = self._badge_hold_border
            text_color = self._badge_hold_text
        elif accent:
            bg = self._badge_accent_bg
            border = self._badge_accent_border
            text_color = self._badge_accent_text
        else:
            bg = self._badge_bg
            border = self._badge_border
            text_color = self._badge_text
        painter.setPen(QPen(border, 1))
        painter.setBrush(bg)
        radius = bh / 2.0 if hold else 6.0
        painter.drawRoundedRect(QRectF(x, y, bw, bh), radius, radius)
        painter.setPen(text_color)
        painter.drawText(QRectF(x, y, bw, bh), Qt.AlignCenter, text)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setClipRect(self.rect())
        painter.fillRect(self.rect(), self._bg_color)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        if not self._primary_picture():
            painter.setPen(self._empty_color)
            painter.drawText(
                self.rect().adjusted(16, 16, -16, -16), Qt.AlignCenter, self.empty_text
            )
            return

        rect = self.geometry_for_image()
        if rect.isEmpty():
            return

        full_clip = QRectF(self.rect())
        has_both = bool(self.original_levels and self.processed_levels)

        if self._hold_original and self.original_levels:
            self._draw_levels(painter, self.original_levels, rect, full_clip)
            painter.setPen(QPen(self._border_color, 1))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(rect.adjusted(0, 0, -0.5, -0.5))
            self._draw_badge(painter, "按住原图对比中", align="center", hold=True)
            return

        if not has_both:
            levels = self.processed_levels or self.original_levels
            self._draw_levels(painter, levels, rect, full_clip)
            painter.setPen(QPen(self._border_color, 1))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(rect.adjusted(0, 0, -0.5, -0.5))
            lbl = self.right_label if self.processed_levels else self.left_label
            self._draw_badge(
                painter,
                lbl,
                align="right" if self.processed_levels else "left",
                accent=bool(self.processed_levels),
            )
            return

        split_x = max(1.0, min(float(self.width() - 1), self.width() * self.split))
        left_clip = QRectF(0, 0, split_x, self.height())
        right_clip = QRectF(split_x, 0, self.width() - split_x, self.height())

        self._draw_levels(painter, self.original_levels, rect, left_clip)
        self._draw_levels(painter, self.processed_levels, rect, right_clip)

        painter.setPen(QPen(self._border_color, 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(rect.adjusted(0, 0, -0.5, -0.5))

        # Subtle themed corner badges
        if split_x > 64:
            self._draw_badge(painter, self.left_label, align="left", accent=False)
        if self.width() - split_x > 76:
            self._draw_badge(painter, self.right_label, align="right", accent=True)

        # Crisp vertical split line with dark contrast halo so it stands out on pure white pages
        active_divider = self._hover_split or self._drag_mode == "split"
        painter.setPen(QPen(self._divider_halo, 4))
        painter.drawLine(QPointF(split_x, 0), QPointF(split_x, self.height()))
        line_color = self._divider_hover if active_divider else self._divider_line
        painter.setPen(QPen(line_color, 2))
        painter.drawLine(QPointF(split_x, 0), QPointF(split_x, self.height()))

        # Circular drag handle centered vertically
        cy_px = self.height() / 2.0
        radius = 15.0
        handle_rect = QRectF(split_x - radius, cy_px - radius, radius * 2, radius * 2)
        painter.setPen(QPen(self._divider_halo, 3))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(handle_rect.adjusted(-0.5, -0.5, 0.5, 0.5))
        ring_color = self._handle_ring_hover if active_divider else self._handle_ring
        painter.setPen(QPen(ring_color, 1.8))
        painter.setBrush(self._handle_bg)
        painter.drawEllipse(handle_rect)

        icon_font = QFont(self.font())
        icon_font.setPointSize(11)
        icon_font.setBold(True)
        painter.setFont(icon_font)
        painter.setPen(self._handle_icon)
        painter.drawText(handle_rect, Qt.AlignCenter, "⇆")

    def _near_divider(self, x: float, y: float | None = None) -> bool:
        if not (self.original_levels and self.processed_levels) or self._hold_original:
            return False
        split_x = max(1.0, min(float(self.width() - 1), self.width() * self.split))
        dx = abs(x - split_x)
        if dx <= 14.0:
            return True
        if y is not None:
            dy_center = y - self.height() / 2.0
            if dx * dx + dy_center * dy_center <= 18.0 * 18.0:
                return True
            if (y <= 36.0 or y >= self.height() - 36.0) and dx <= 36.0:
                return True
        return False

    def wheelEvent(self, event):
        if not self._primary_picture():
            return
        self.setFocus(Qt.MouseFocusReason)
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if not delta:
            return
        old = self.geometry_for_image()
        if old.width() <= 0 or old.height() <= 0:
            return
        zoom = max(0.1, min(128.0, self.zoom * 1.2 ** (delta / 120)))
        ratio = zoom / self.zoom
        dx = event.position().x() - self.width() / 2
        dy = event.position().y() - self.height() / 2
        cx = self.cx + dx / old.width() - dx / (old.width() * ratio)
        cy = self.cy + dy / old.height() - dy / (old.height() * ratio)
        self.set_view(zoom, cx, cy)
        self.changed.emit(self.zoom, self.cx, self.cy)
        event.accept()

    def mousePressEvent(self, event):
        self.setFocus(Qt.MouseFocusReason)
        if event.button() == Qt.LeftButton and self._primary_picture():
            pos = event.position()
            if self._near_divider(pos.x(), pos.y()):
                self._drag_mode = "split"
                self._drag_pos = pos
                self._split_before_drag = self.split
                self._last_press_was_split = True
                self.setCursor(Qt.SplitHCursor)
                self.update()
            else:
                self._drag_mode = "pan"
                self._drag_pos = pos
                self._split_before_drag = None
                self._last_press_was_split = False
                self.setCursor(Qt.ClosedHandCursor)
            event.accept()

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self._drag_mode == "split":
            self.split = max(0.02, min(0.98, pos.x() / max(1, self.width())))
            self.update()
            event.accept()
            return
        if self._drag_mode == "pan" and self._drag_pos is not None:
            rect = self.geometry_for_image()
            if rect.width() > 0 and rect.height() > 0:
                delta = pos - self._drag_pos
                self._drag_pos = pos
                self.set_view(
                    self.zoom,
                    self.cx - delta.x() / rect.width(),
                    self.cy - delta.y() / rect.height(),
                )
                self.changed.emit(self.zoom, self.cx, self.cy)
            event.accept()
            return
        near = self._near_divider(pos.x(), pos.y())
        if near != self._hover_split:
            self._hover_split = near
            self.setCursor(Qt.SplitHCursor if near else Qt.OpenHandCursor)
            self.update()

    def mouseReleaseEvent(self, event):
        pos = event.position()
        self._drag_mode = None
        self._drag_pos = None
        near = self._near_divider(pos.x(), pos.y())
        self._hover_split = near
        self.setCursor(Qt.SplitHCursor if near else Qt.OpenHandCursor)
        self.update()
        event.accept()

    def mouseDoubleClickEvent(self, event):
        self._drag_mode = None
        self._drag_pos = None
        if self._last_press_was_split and self._split_before_drag is not None:
            self.split = self._split_before_drag
        self._split_before_drag = None
        self._last_press_was_split = False
        self.set_view(1.0, 0.5, 0.5)
        self.changed.emit(1.0, 0.5, 0.5)
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update()


def make_viewport_card(title, box):
    frame = QFrame()
    frame.setObjectName("viewportFrame")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    header = QFrame()
    header.setObjectName("viewportHeader")
    header.setFixedHeight(32)
    hlay = QHBoxLayout(header)
    hlay.setContentsMargins(12, 0, 12, 0)
    hlay.setSpacing(8)
    title_lbl = QLabel(title)
    title_lbl.setObjectName("viewportTitle")
    hlay.addWidget(title_lbl)
    hlay.addStretch()
    hlay.addWidget(box.info)
    lay.addWidget(header)
    lay.addWidget(box, 1)
    return frame


class PreviewPanel(QWidget):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.index = -1
        self.count = 0
        self.signature = None
        self.generation = 0
        self.in_flight = False
        self.decode_busy = False
        self._decode_count = 0
        self.closed = False
        self.books = []
        self.selected_book = None
        self.follow_live = True
        self.view_mode = "side"
        self._holding_original = False
        self._full_title = "等待加载任务队列"

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 2, 6, 4)
        outer.setSpacing(10)

        # Top Unified Studio Toolbar Card
        toolbar_card = QFrame()
        toolbar_card.setObjectName("previewCard")
        tb_layout = QVBoxLayout(toolbar_card)
        tb_layout.setContentsMargins(14, 12, 14, 12)
        tb_layout.setSpacing(10)

        # Row 1: Book Switcher + Current Book Title + Follow Toggle + Default Style
        book_row = QHBoxLayout()
        book_row.setSpacing(8)
        self.book_previous = QPushButton("‹ 上一本")
        self.book_previous.setObjectName("browse")
        self.book_next = QPushButton("下一本 ›")
        self.book_next.setObjectName("browse")
        self.book_previous.clicked.connect(lambda: self.move_book(-1))
        self.book_next.clicked.connect(lambda: self.move_book(1))
        book_row.addWidget(self.book_previous)
        book_row.addWidget(QLabel("第"))
        self.book_number = QSpinBox()
        self.book_number.setRange(1, 1)
        self.book_number.setKeyboardTracking(False)
        self.book_number.setFixedWidth(74)
        self.book_number.editingFinished.connect(self.jump_book)
        book_row.addWidget(self.book_number)
        self.book_total = QLabel("/ 0 本")
        self.book_total.setObjectName("muted")
        book_row.addWidget(self.book_total)
        book_row.addWidget(self.book_next)

        self.title = QLabel(self._full_title)
        self.title.setObjectName("section")
        self.title.setMinimumWidth(80)
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        book_row.addSpacing(6)
        book_row.addWidget(self.title, 1)

        self.follow_btn = QPushButton("跟随进度")
        self.follow_btn.setObjectName("chip")
        self.follow_btn.setCheckable(True)
        self.follow_btn.setChecked(True)
        self.follow_btn.setToolTip("自动跟随当前正在超分的漫画与最新页面")
        self.follow_btn.toggled.connect(self._on_follow_toggled)
        book_row.addWidget(self.follow_btn)

        self.default_style = QPushButton("批量改默认画风…")
        self.default_style.setObjectName("accent")
        self.default_style.setToolTip("修改当前批次的默认画风；手动指定过画风的漫画保持不变")
        self.default_style.setEnabled(False)
        self.default_style.clicked.connect(self.edit_default_style)
        book_row.addWidget(self.default_style)
        tb_layout.addLayout(book_row)

        # Row 2: Per-Book Rework Override Bar
        rework_bar = QFrame()
        rework_bar.setObjectName("well")
        rework_lay = QHBoxLayout(rework_bar)
        rework_lay.setContentsMargins(10, 7, 10, 7)
        rework_lay.setSpacing(6)
        rework_lbl = QLabel("单本画风重做")
        rework_lbl.setObjectName("fieldLabel")
        rework_lay.addWidget(rework_lbl)
        self.actions = []
        for text, mode in [
            ("传统日漫 · 重做黑白", "manga"),
            ("平涂 · 重做黑白", "flat"),
            ("彩页模型 · 重做整本", "color"),
        ]:
            button = QPushButton(text)
            button.setObjectName("segment")
            button.setCheckable(True)
            button.setToolTip(
                "将整本统一按全彩 2× 模型重新超分"
                if mode == "color"
                else "仅重新超分本漫画的黑白页，保留彩页缓存"
            )
            button.setEnabled(False)
            button.clicked.connect(lambda checked=False, m=mode: self.command("preference", m))
            rework_lay.addWidget(button)
            self.actions.append(button)
        rework_lay.addStretch()
        self.skip_book_btn = QPushButton("跳过此本")
        self.skip_book_btn.setObjectName("browse")
        self.skip_book_btn.setEnabled(False)
        self.skip_book_btn.clicked.connect(lambda: self.command("skip", None))
        rework_lay.addWidget(self.skip_book_btn)
        tb_layout.addWidget(rework_bar)
        outer.addWidget(toolbar_card)

        # Unified Comparison Stage (Stacked: 0 = Side-by-Side, 1 = Split Curtain)
        self.stage_stack = QStackedWidget()

        side_page = QWidget()
        pair = QHBoxLayout(side_page)
        pair.setContentsMargins(0, 0, 0, 0)
        pair.setSpacing(10)
        self.boxes = []
        for title_str in ["原始页", "超分结果"]:
            box = ImageBox()
            self.boxes.append(box)
            pair.addWidget(make_viewport_card(title_str, box), 1)
        self.stage_stack.addWidget(side_page)

        self.curtain = CurtainCompareBox(left_label="原图", right_label="超分结果")
        self.stage_stack.addWidget(make_viewport_card("卷帘对比（拖动中线滑动对比）", self.curtain))
        outer.addWidget(self.stage_stack, 1)

        # Bottom Page Navigation & View Mode Bar
        nav_card = QFrame()
        nav_card.setObjectName("previewCard")
        nav = QHBoxLayout(nav_card)
        nav.setContentsMargins(10, 6, 10, 6)
        nav.setSpacing(5)

        # Segmented comparison mode toggle: 并排 / 卷帘
        mode_wrap = QHBoxLayout()
        mode_wrap.setSpacing(3)
        self.compare_mode_group = QButtonGroup(self)
        self.side_mode_btn = QPushButton("并排")
        self.side_mode_btn.setObjectName("segment")
        self.side_mode_btn.setCheckable(True)
        self.side_mode_btn.setChecked(True)
        self.side_mode_btn.setToolTip("左右并排同步缩放对比（快捷键: V 切换）")
        self.curtain_mode_btn = QPushButton("卷帘")
        self.curtain_mode_btn.setObjectName("segment")
        self.curtain_mode_btn.setCheckable(True)
        self.curtain_mode_btn.setToolTip("单画布左右卷帘滑动对比（快捷键: V 切换）")
        self.compare_mode_group.addButton(self.side_mode_btn, 0)
        self.compare_mode_group.addButton(self.curtain_mode_btn, 1)
        self.side_mode_btn.clicked.connect(lambda: self.set_compare_mode("side"))
        self.curtain_mode_btn.clicked.connect(lambda: self.set_compare_mode("curtain"))
        mode_wrap.addWidget(self.side_mode_btn)
        mode_wrap.addWidget(self.curtain_mode_btn)
        nav.addLayout(mode_wrap)

        nav.addStretch()
        self.previous = QPushButton("← 上一页")
        self.previous.setObjectName("segment")
        self.next = QPushButton("下一页 →")
        self.next.setObjectName("segment")
        self.position = QLabel("尚无已完成页面")
        self.position.setObjectName("monoPill")
        self.previous.clicked.connect(lambda: self.move(-1))
        self.next.clicked.connect(lambda: self.move(1))
        nav.addWidget(self.previous)
        nav.addWidget(self.position)
        nav.addWidget(self.next)
        nav.addStretch()

        self.zoom_badge = QLabel("适屏")
        self.zoom_badge.setObjectName("monoPill")
        self.zoom_badge.setToolTip(
            "当前物理缩放比例 · 快捷键: 0 适屏 / 1 100% / 2 200% / +/- 缩放 / V 切换对比 / Space 按住看原图"
        )
        nav.addWidget(self.zoom_badge)

        self.reset_view_btn = QPushButton("适屏")
        self.reset_view_btn.setObjectName("segment")
        self.reset_view_btn.setToolTip("重置缩放以适配窗口（双击画布 · 快捷键: 0）")
        self.reset_view_btn.clicked.connect(self.fit_view)
        nav.addWidget(self.reset_view_btn)

        self.native_view_btn = QPushButton("100% 原寸")
        self.native_view_btn.setObjectName("segment")
        self.native_view_btn.setToolTip("以 1:1 物理像素查看超分细节（快捷键: 1）")
        self.native_view_btn.clicked.connect(self.native_size)
        nav.addWidget(self.native_view_btn)

        self.detail_view_btn = QPushButton("200%")
        self.detail_view_btn.setObjectName("segment")
        self.detail_view_btn.setToolTip("以 200% 物理像素放大查看网点与线条细节（快捷键: 2）")
        self.detail_view_btn.clicked.connect(self.detail_zoom)
        nav.addWidget(self.detail_view_btn)

        self.hold_orig_btn = QPushButton("按住看原图")
        self.hold_orig_btn.setObjectName("segment")
        self.hold_orig_btn.setToolTip("按住按钮或按住空格键 (Space) 临时查看原图")
        self.hold_orig_btn.pressed.connect(lambda: self.set_hold_original(True))
        self.hold_orig_btn.released.connect(lambda: self.set_hold_original(False))
        nav.addWidget(self.hold_orig_btn)

        outer.addWidget(nav_card)

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self.shortcuts = []
        for key, delta in [("Left", -1), ("Right", 1)]:
            shortcut = QShortcut(QKeySequence(key), owner)
            shortcut.setContext(Qt.WindowShortcut)
            shortcut.activated.connect(lambda d=delta: self.keyboard_move(d))
            self.shortcuts.append(shortcut)

        for box in self.boxes:
            box.changed.connect(self.sync_view)
        self.curtain.changed.connect(self.sync_view)

        self._worker = PreviewWorker(self)
        self._worker.ready.connect(self.decoded, Qt.QueuedConnection)
        self._worker_connected = True

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.request_refresh)
        self.poll_timer.start(1500)
        self.update_buttons()

    def apply_theme(self, dark: bool):
        for box in self.boxes:
            box.apply_theme(dark)
        self.curtain.apply_theme(dark)
        self.update()

    def set_compare_mode(self, mode: str):
        mode = "curtain" if mode == "curtain" else "side"
        self.view_mode = mode
        is_curtain = mode == "curtain"
        self.side_mode_btn.setChecked(not is_curtain)
        self.curtain_mode_btn.setChecked(is_curtain)
        self.stage_stack.setCurrentIndex(1 if is_curtain else 0)
        # Preserve current zoom/pan state across mode switches
        src = self.boxes[1] if self.boxes[1].picture else self.boxes[0]
        self.sync_view(src.zoom, src.cx, src.cy)

    def set_hold_original(self, active: bool):
        if self._holding_original == active:
            return
        self._holding_original = active
        if active and self.boxes[0].levels:
            self.boxes[1].set_override_levels(self.boxes[0].levels)
            self.curtain.set_hold_original(True)
        else:
            self.boxes[1].clear_override_levels()
            self.curtain.set_hold_original(False)

    def toggle_compare_mode(self):
        self.set_compare_mode("curtain" if self.view_mode == "side" else "side")

    def _active_zoom_target(self):
        if self.view_mode == "curtain":
            return self.curtain
        return self.boxes[1] if self.boxes[1].picture else self.boxes[0]

    def fit_view(self):
        self.sync_view(1.0, 0.5, 0.5)

    def set_physical_scale(self, target_scale: float):
        target = self._active_zoom_target()
        zoom = zoom_for_physical_scale(target, target_scale)
        if zoom is not None:
            self.sync_view(max(0.1, min(128.0, zoom)), target.cx, target.cy)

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

    def _update_zoom_badge(self):
        target = self._active_zoom_target()
        pct = target.real_scale_percent()
        if pct is None:
            self.zoom_badge.setText("适屏")
            return
        if abs(target.zoom - 1.0) < 0.01:
            self.zoom_badge.setText(f"适屏 ({pct}%)")
        else:
            self.zoom_badge.setText(f"{pct}%")

    def _elide_title(self):
        max_w = max(120, self.title.width())
        elided = QFontMetrics(self.title.font()).elidedText(self._full_title, Qt.ElideMiddle, max_w)
        self.title.setText(elided)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide_title()
        self._update_zoom_badge()

    def sync_books(self, queue_books):
        self.books = [
            {
                "task": b["book_id"],
                "title": b["title"],
                "mode": b.get("preferred_mode") or self._default_mode_code(),
                "output_path": b.get("output_path"),
                "state": b.get("state", ""),
            }
            for b in queue_books
            if b.get("needs_upscale") or b.get("output_path")
        ]
        keys = [b["task"] for b in self.books]
        if self.selected_book not in keys:
            self.selected_book = keys[0] if keys else None
            self.index = -1
            self.signature = None
        self.update_buttons()
        self.request_refresh()

    def _default_mode_code(self):
        return {"平涂": "flat", "强制全局彩页": "color"}.get(self.owner.bw_mode.get(), "manga")

    def on_active_book_changed(self, book_id: str):
        if self.follow_live and book_id:
            self.select_book(book_id, latest_page=True, keep_follow=True)

    def notify_page_ready(self, book_id: str):
        if self.selected_book == book_id:
            if self.follow_live:
                self.index = -1
            self.request_refresh()

    def _on_follow_toggled(self, checked: bool):
        self.follow_live = checked
        if checked and getattr(self.owner, "active_book_id", None):
            self.select_book(self.owner.active_book_id, latest_page=True, keep_follow=True)

    def select_book(self, book_id: str, latest_page=False, keep_follow=False):
        if not keep_follow:
            self.follow_live = False
            self.follow_btn.blockSignals(True)
            self.follow_btn.setChecked(False)
            self.follow_btn.blockSignals(False)
        if self.selected_book != book_id:
            self.selected_book = book_id
            self.index = -1 if latest_page else 0
            self.count = 0
            self.signature = None
            self.generation += 1
            self.set_hold_original(False)
            for box in self.boxes:
                box.reset()
            self.curtain.reset()
            self._update_zoom_badge()
        self.update_buttons()
        self.request_refresh(force=True)

    def request_refresh(self, force: bool = False):
        if self.closed or not self.selected_book:
            return
        if not force and (self.in_flight or self.decode_busy):
            return
        if not self.isVisible() and not getattr(self.owner, "force_preview_poll", False):
            return
        cache_root = self.owner.cache.get().strip()
        if not cache_root:
            return
        book_meta = next((b for b in self.books if b["task"] == self.selected_book), {})
        self.generation += 1
        req = {
            "req_id": self.generation,
            "cache_root": cache_root,
            "book": self.selected_book,
            "index": self.index,
            "known": self.signature,
            "output_path": book_meta.get("output_path"),
        }
        replaced = self._worker.submit(req)
        if not replaced:
            self._decode_count += 1
        self.in_flight = True
        self.decode_busy = self._decode_count > 0

    def decoded(self, generation, data):
        self._decode_count = max(0, self._decode_count - 1)
        self.decode_busy = self._decode_count > 0
        if not self.decode_busy or generation >= self.generation:
            self.in_flight = False
        if self.closed:
            return
        if generation != self.generation:
            return
        req_id = data.get("req_id")
        if req_id is not None and req_id != self.generation:
            return
        if data.get("book") != self.selected_book:
            return
        self.count = data.get("count", 0)
        if not self.count:
            self.signature = None
            self.set_hold_original(False)
            for box in self.boxes:
                box.reset()
            self.curtain.reset()
        elif "original_levels" in data:
            orig_levels = data["original_levels"]
            proc_levels = data.get("processed_levels") or orig_levels
            orig_bytes = data.get("original_bytes")
            proc_bytes = data.get("processed_bytes")
            self.boxes[0].set_levels(orig_levels, orig_bytes)
            self.boxes[1].set_levels(proc_levels, proc_bytes)
            self.curtain.set_pair(orig_levels, proc_levels, orig_bytes, proc_bytes)
            if self._holding_original:
                self.boxes[1].set_override_levels(orig_levels)
                self.curtain.set_hold_original(True)
            self.index = data["index"]
            self.signature = data["signature"]
        elif "signature" in data:
            self.index = data.get("index", self.index)
            self.signature = data["signature"]

        self.position.setText(
            f"第 {self.index + 1} / {self.count} 已出图页"
            if self.count and self.index >= 0
            else "等待此漫画生成页面…"
        )
        self._update_zoom_badge()
        self.update_buttons()

    def sync_view(self, zoom, cx, cy):
        for box in self.boxes:
            box.set_view(zoom, cx, cy)
        self.curtain.set_view(zoom, cx, cy)
        self._update_zoom_badge()

    def eventFilter(self, obj, event):
        etype = event.type()
        if (
            etype == QEvent.ShortcutOverride
            and event.key() in (Qt.Key_Left, Qt.Key_Right)
            and (is_text_input_widget(obj) or isinstance(obj, QSlider))
        ):
            event.accept()
            return True

        if (
            etype in (QEvent.KeyPress, QEvent.KeyRelease)
            and event.key() == Qt.Key_Space
            and not event.isAutoRepeat()
            and self.isVisible()
            and isinstance(obj, QWidget)
        ):
            focus = QApplication.focusWidget()
            in_text = is_text_input_widget(obj) or is_text_input_widget(focus)
            if etype == QEvent.KeyPress and not in_text and self.boxes[0].picture:
                # Only intercept if event belongs to our window
                if obj.window() is self.window() and (
                    focus is None or focus.window() is self.window()
                ):
                    self.set_hold_original(True)
                    event.accept()
                    return True
            elif etype == QEvent.KeyRelease and self._holding_original:
                self.set_hold_original(False)
                event.accept()
                return True

        if handle_inspector_key_event(self, obj, event):
            return True
        return super().eventFilter(obj, event)

    def keyboard_move(self, delta):
        if not self.isVisible() or is_text_input_widget(QApplication.focusWidget()):
            return
        self.move(delta)

    def move_book(self, delta):
        keys = [b["task"] for b in self.books]
        if self.selected_book not in keys:
            return
        idx = max(0, min(len(keys) - 1, keys.index(self.selected_book) + delta))
        if keys[idx] != self.selected_book:
            self.select_book(keys[idx])

    def jump_book(self):
        keys = [b["task"] for b in self.books]
        idx = self.book_number.value() - 1
        if 0 <= idx < len(keys) and keys[idx] != self.selected_book:
            self.select_book(keys[idx])

    def move(self, delta):
        if not self.count:
            return
        self.follow_live = False
        self.follow_btn.blockSignals(True)
        self.follow_btn.setChecked(False)
        self.follow_btn.blockSignals(False)
        current = self.count - 1 if self.index < 0 else self.index
        self.index = max(0, min(self.count - 1, current + delta))
        self.signature = None
        self.request_refresh(force=True)

    def command(self, action, mode):
        if not self.selected_book:
            return
        bid = self.selected_book
        if action == "skip":
            self.owner.apply_book_override(bid, skip=True)
        else:
            self.owner.apply_book_override(bid, mode=mode)

    def edit_default_style(self):
        dialog = DefaultStyleDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        mode, force = dialog.values()
        self.owner.apply_default_mode_change(mode, force)

    def update_buttons(self):
        selected = next((b for b in self.books if b["task"] == self.selected_book), None)
        keys = [b["task"] for b in self.books]
        index = keys.index(self.selected_book) if selected else -1
        self.book_previous.setEnabled(index > 0)
        self.book_next.setEnabled(0 <= index < len(keys) - 1)
        self.book_number.setEnabled(bool(keys))
        self.book_total.setText(f"/ {len(keys)} 本")
        if not self.book_number.hasFocus() and not self.book_number.lineEdit().hasFocus():
            self.book_number.blockSignals(True)
            self.book_number.setRange(1, max(1, len(keys)))
            self.book_number.setValue(max(1, index + 1))
            self.book_number.blockSignals(False)
        if selected:
            self._full_title = selected["title"]
            self.title.setToolTip(selected["title"])
        else:
            self._full_title = "等待加载任务队列"
            self.title.setToolTip("")
        self._elide_title()
        for button, mode in zip(self.actions, ["manga", "flat", "color"], strict=True):
            button.setEnabled(bool(selected))
            button.setChecked(bool(selected) and selected["mode"] == mode)
        self.skip_book_btn.setEnabled(bool(selected))
        self.default_style.setEnabled(bool(self.books))
        self.previous.setEnabled(self.count > 0 and self.index > 0)
        self.next.setEnabled(self.count > 0 and self.index < self.count - 1)
        has_img = bool(self.boxes[0].picture)
        self.reset_view_btn.setEnabled(has_img)
        self.native_view_btn.setEnabled(has_img)
        self.detail_view_btn.setEnabled(has_img)
        self.hold_orig_btn.setEnabled(has_img and bool(self.boxes[1].picture))

    def shutdown(self):
        self.closed = True
        self.poll_timer.stop()
        try:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
        except Exception:
            pass
        if self._worker_connected:
            self._worker_connected = False
            with contextlib.suppress(Exception):
                self._worker.ready.disconnect(self.decoded)
        self._worker.stop()
        self.in_flight = False
        self.decode_busy = False
        self._decode_count = 0


class DefaultStyleDialog(QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.setWindowTitle("修改默认画风")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)
        title = QLabel("修改当前批次默认画风")
        title.setObjectName("section")
        layout.addWidget(title)
        hint = QLabel(
            "保留已单独指定画风或手动跳过的漫画；其余漫画将采用新画风处理。\n"
            "若正在运行，将在当前页完成后平滑切换。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        layout.addWidget(hint)
        self.mode = QComboBox()
        for name, value in (
            ("传统日漫（MangaJaNai 4×）", "manga"),
            ("平涂插画（waifu2x 降噪 2）", "flat"),
            ("强制全局彩页（FDAT 2× 所有页）", "color"),
        ):
            self.mode.addItem(name, value)
        current = {"平涂": "flat", "强制全局彩页": "color"}.get(panel.owner.bw_mode.get(), "manga")
        self.mode.setCurrentIndex(max(0, self.mode.findData(current)))
        layout.addWidget(self.mode)
        self.force = QCheckBox("同时覆盖已单独指定画风或跳过的漫画")
        layout.addWidget(self.force)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch()
        cancel = QPushButton("取消")
        apply_btn = QPushButton("应用修改")
        apply_btn.setObjectName("primary")
        cancel.clicked.connect(self.reject)
        apply_btn.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(apply_btn)
        layout.addLayout(buttons)

    def values(self):
        return self.mode.currentData(), self.force.isChecked()
