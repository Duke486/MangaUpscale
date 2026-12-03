"""Design tokens and Light / Dark / System QSS theme engine for MangaUpscale."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

VALID_THEME_MODES = ("light", "dark", "system")

LIGHT_PALETTE: dict = {
    "name": "light",
    # Surfaces & Borders
    "surface": "#F3F5F8",
    "topbar": "#FFFFFF",
    "card": "#FFFFFF",
    "well": "#F8FAFC",
    "border": "#E2E8F0",
    "border_strong": "#CBD5E1",
    "border_hover": "#94A3B8",
    # Viewport (always dark neutral canvas for manga inspection)
    "viewport_bg": "#181A1F",
    "viewport_header": "#20232A",
    "viewport_border": "#2A2E37",
    "viewport_title": "#E2E8F0",
    "viewport_meta": "#94A3B8",
    "filmstrip_text": "#CBD5E1",
    "filmstrip_sel_bg": "#1E3A8A",
    "filmstrip_sel_fg": "#FFFFFF",
    "filmstrip_sel_border": "#60A5FA",
    "filmstrip_hover_bg": "#252932",
    # Typography
    "text": "#0F172A",
    "text_secondary": "#334155",
    "text_subtle": "#475569",
    "text_muted": "#64748B",
    "text_disabled": "#94A3B8",
    # Brand & Accent
    "primary": "#2563EB",
    "primary_fg": "#FFFFFF",
    "primary_hover": "#1D4ED8",
    "primary_pressed": "#1E40AF",
    "primary_border": "#1D4ED8",
    "primary_hover_border": "#1E40AF",
    "primary_disabled_bg": "#93C5FD",
    "primary_disabled_fg": "#EFF6FF",
    "accent_bg": "#EFF6FF",
    "accent_bg_hover": "#DBEAFE",
    "accent_fg": "#1D4ED8",
    "accent_fg_strong": "#1E3A8A",
    "accent_fg_badge": "#1E40AF",
    "accent_border": "#BFDBFE",
    "accent_border_soft": "#DBEAFE",
    "accent_border_hover": "#93C5FD",
    "slider_fill": "#3B82F6",
    # Status Pills
    "pill_idle_bg": "#F1F5F9",
    "pill_idle_fg": "#475569",
    "pill_idle_border": "#E2E8F0",
    "pill_running_bg": "#EFF6FF",
    "pill_running_fg": "#1D4ED8",
    "pill_running_border": "#BFDBFE",
    "pill_paused_bg": "#FFFBEB",
    "pill_paused_fg": "#B45309",
    "pill_paused_border": "#FDE68A",
    "pill_done_bg": "#ECFDF5",
    "pill_done_fg": "#047857",
    "pill_done_border": "#A7F3D0",
    "pill_error_bg": "#FEF2F2",
    "pill_error_fg": "#B91C1C",
    "pill_error_border": "#FECACA",
    # Danger Actions
    "danger_bg": "#FEF2F2",
    "danger_fg": "#DC2626",
    "danger_border": "#FECACA",
    "danger_hover_bg": "#FEE2E2",
    "danger_hover_border": "#FCA5A5",
    # Inputs & Buttons
    "input_bg": "#FFFFFF",
    "input_disabled_bg": "#F1F5F9",
    "selection_bg": "#DBEAFE",
    "selection_fg": "#0F172A",
    "button_bg": "#FFFFFF",
    "button_fg": "#1E293B",
    "button_hover_bg": "#F8FAFC",
    "button_pressed_bg": "#F1F5F9",
    "button_disabled_bg": "#F8FAFC",
    "browse_bg": "#F8FAFC",
    "browse_fg": "#334155",
    "ghost_hover_bg": "#F1F5F9",
    "style_card_bg": "#F8FAFC",
    "style_card_hover_bg": "#FFFFFF",
    # Controls & Misc
    "checkbox_bg": "#FFFFFF",
    "checkbox_disabled_bg": "#E2E8F0",
    "slider_groove": "#E2E8F0",
    "slider_handle_bg": "#FFFFFF",
    "slider_handle_disabled_bg": "#F1F5F9",
    "progress_bg": "#E2E8F0",
    "log_bg": "#F8FAFC",
    "log_fg": "#334155",
    "tab_hover_bg": "#E2E8F0",
    "tab_selected_bg": "#FFFFFF",
    "splitter_hover": "#DBEAFE",
    "list_bg": "#FFFFFF",
    "list_item_fg": "#1E293B",
    "list_sel_bg": "#EFF6FF",
    "list_sel_fg": "#1E3A8A",
    "list_sel_border": "#BFDBFE",
    "list_hover_bg": "#F8FAFC",
    "scrollbar_v": "#CBD5E1",
    "scrollbar_v_hover": "#94A3B8",
    "scrollbar_h": "#475569",
    "scrollbar_h_hover": "#64748B",
    "menu_bg": "#FFFFFF",
    "tooltip_bg": "#0F172A",
    "tooltip_fg": "#F8FAFC",
    "tooltip_border": "#334155",
    "arrow_stroke": "#475569",
    # Queue Delegate Tokens
    "queue_sel_bg": "#EFF6FF",
    "queue_sel_border": "#93C5FD",
    "queue_hover_bg": "#F8FAFC",
    "queue_hover_border": "#E2E8F0",
    "queue_title_fg": "#0F172A",
    "queue_title_sel_fg": "#1E3A8A",
    "queue_tag_bg": "#F1F5F9",
    "queue_tag_border": "#CBD5E1",
    "queue_tag_fg": "#334155",
    "queue_bar_track": "#E2E8F0",
    "queue_bar_fill": "#2563EB",
    "queue_states": {
        "running": ("#2563EB", "#EFF6FF", "#1D4ED8"),
        "complete": ("#10B981", "#ECFDF5", "#047857"),
        "skipped-existing": ("#10B981", "#ECFDF5", "#047857"),
        "restarting-bw": ("#F59E0B", "#FFFBEB", "#B45309"),
        "skipped-user": ("#F59E0B", "#FFFBEB", "#B45309"),
        "skipped-conflict": ("#F59E0B", "#FFFBEB", "#B45309"),
        "failed": ("#EF4444", "#FEF2F2", "#B91C1C"),
        "not_needed": ("#94A3B8", "#F1F5F9", "#64748B"),
        "queued": ("#64748B", "#F1F5F9", "#475569"),
    },
}

DARK_PALETTE: dict = {
    "name": "dark",
    # Surfaces & Borders
    "surface": "#0F1117",
    "topbar": "#14171F",
    "card": "#181B22",
    "well": "#1F242E",
    "border": "#2B3140",
    "border_strong": "#363E52",
    "border_hover": "#4B556B",
    # Viewport
    "viewport_bg": "#0B0D12",
    "viewport_header": "#14171F",
    "viewport_border": "#2B3140",
    "viewport_title": "#E2E8F0",
    "viewport_meta": "#94A3B8",
    "filmstrip_text": "#CBD5E1",
    "filmstrip_sel_bg": "#1E3A8A",
    "filmstrip_sel_fg": "#FFFFFF",
    "filmstrip_sel_border": "#60A5FA",
    "filmstrip_hover_bg": "#1F242E",
    # Typography
    "text": "#F1F5F9",
    "text_secondary": "#CBD5E1",
    "text_subtle": "#94A3B8",
    "text_muted": "#94A3B8",
    "text_disabled": "#64748B",
    # Brand & Accent
    "primary": "#3B82F6",
    "primary_fg": "#FFFFFF",
    "primary_hover": "#2563EB",
    "primary_pressed": "#1D4ED8",
    "primary_border": "#2563EB",
    "primary_hover_border": "#1D4ED8",
    "primary_disabled_bg": "#1E3A5F",
    "primary_disabled_fg": "#64748B",
    "accent_bg": "#172554",
    "accent_bg_hover": "#1E3A8A",
    "accent_fg": "#93C5FD",
    "accent_fg_strong": "#DBEAFE",
    "accent_fg_badge": "#93C5FD",
    "accent_border": "#1D4ED8",
    "accent_border_soft": "#1E3A8A",
    "accent_border_hover": "#3B82F6",
    "slider_fill": "#3B82F6",
    # Status Pills
    "pill_idle_bg": "#1F242E",
    "pill_idle_fg": "#94A3B8",
    "pill_idle_border": "#2B3140",
    "pill_running_bg": "#172554",
    "pill_running_fg": "#93C5FD",
    "pill_running_border": "#1E40AF",
    "pill_paused_bg": "#2E210A",
    "pill_paused_fg": "#FBBF24",
    "pill_paused_border": "#78350F",
    "pill_done_bg": "#0B2A20",
    "pill_done_fg": "#34D399",
    "pill_done_border": "#065F46",
    "pill_error_bg": "#2D1215",
    "pill_error_fg": "#F87171",
    "pill_error_border": "#7F1D1D",
    # Danger Actions
    "danger_bg": "#2D1215",
    "danger_fg": "#F87171",
    "danger_border": "#991B1B",
    "danger_hover_bg": "#451A1E",
    "danger_hover_border": "#DC2626",
    # Inputs & Buttons
    "input_bg": "#1F242E",
    "input_disabled_bg": "#151820",
    "selection_bg": "#1E3A8A",
    "selection_fg": "#F8FAFC",
    "button_bg": "#1F242E",
    "button_fg": "#E2E8F0",
    "button_hover_bg": "#272D3A",
    "button_pressed_bg": "#2E3545",
    "button_disabled_bg": "#151820",
    "browse_bg": "#1F242E",
    "browse_fg": "#E2E8F0",
    "ghost_hover_bg": "#242A36",
    "style_card_bg": "#1F242E",
    "style_card_hover_bg": "#252B38",
    # Controls & Misc
    "checkbox_bg": "#1F242E",
    "checkbox_disabled_bg": "#151820",
    "slider_groove": "#2B3140",
    "slider_handle_bg": "#F1F5F9",
    "slider_handle_disabled_bg": "#2B3140",
    "progress_bg": "#2B3140",
    "log_bg": "#13161D",
    "log_fg": "#CBD5E1",
    "tab_hover_bg": "#1F242E",
    "tab_selected_bg": "#181B22",
    "splitter_hover": "#1E3A8A",
    "list_bg": "#181B22",
    "list_item_fg": "#E2E8F0",
    "list_sel_bg": "#1E293B",
    "list_sel_fg": "#93C5FD",
    "list_sel_border": "#3B82F6",
    "list_hover_bg": "#222733",
    "scrollbar_v": "#363E52",
    "scrollbar_v_hover": "#4B556B",
    "scrollbar_h": "#475569",
    "scrollbar_h_hover": "#64748B",
    "menu_bg": "#181B22",
    "tooltip_bg": "#0B0D12",
    "tooltip_fg": "#F1F5F9",
    "tooltip_border": "#363E52",
    "arrow_stroke": "#CBD5E1",
    # Queue Delegate Tokens
    "queue_sel_bg": "#1E293B",
    "queue_sel_border": "#3B82F6",
    "queue_hover_bg": "#222733",
    "queue_hover_border": "#363E52",
    "queue_title_fg": "#F1F5F9",
    "queue_title_sel_fg": "#DBEAFE",
    "queue_tag_bg": "#252B38",
    "queue_tag_border": "#363E52",
    "queue_tag_fg": "#CBD5E1",
    "queue_bar_track": "#2B3140",
    "queue_bar_fill": "#3B82F6",
    "queue_states": {
        "running": ("#60A5FA", "#172554", "#93C5FD"),
        "complete": ("#34D399", "#0B2A20", "#34D399"),
        "skipped-existing": ("#34D399", "#0B2A20", "#34D399"),
        "restarting-bw": ("#FBBF24", "#2E210A", "#FBBF24"),
        "skipped-user": ("#FBBF24", "#2E210A", "#FBBF24"),
        "skipped-conflict": ("#FBBF24", "#2E210A", "#FBBF24"),
        "failed": ("#F87171", "#2D1215", "#F87171"),
        "not_needed": ("#64748B", "#1F242E", "#94A3B8"),
        "queued": ("#94A3B8", "#1F242E", "#CBD5E1"),
    },
}


def _detect_windows_dark_mode() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "dark" if int(val) == 0 else "light"
    except OSError:
        return None


def resolve_theme(mode: str = "light") -> str:
    """Resolve 'light', 'dark', or 'system' into concrete 'light' or 'dark'."""
    normalized = str(mode or "light").strip().lower()
    if normalized == "dark":
        return "dark"
    if normalized == "light":
        return "light"
    if normalized == "system":
        app = QApplication.instance()
        if app is not None:
            try:
                scheme = app.styleHints().colorScheme()
                if scheme == Qt.ColorScheme.Dark:
                    return "dark"
                if scheme == Qt.ColorScheme.Light:
                    return "light"
            except Exception:
                pass
        win_mode = _detect_windows_dark_mode()
        if win_mode is not None:
            return win_mode
    return "light"


def get_palette(mode: str = "light") -> dict:
    """Return the semantic design token dictionary for the resolved theme."""
    return DARK_PALETTE if resolve_theme(mode) == "dark" else LIGHT_PALETTE


def _svg_icon_paths(root: Path, resolved: str) -> tuple[str, str, str]:
    check_svg = (root / "check.svg").as_posix()
    arrow_up = (root / "arrow-up.svg").as_posix()
    arrow_down = (root / "arrow-down.svg").as_posix()
    if resolved != "dark":
        return check_svg, arrow_up, arrow_down

    # Generate light-tinted arrow SVGs in temp cache so spinbox/combo arrows stay crisp in Dark mode
    try:
        icon_dir = Path(tempfile.gettempdir()) / "mangaupscale_theme_icons"
        icon_dir.mkdir(parents=True, exist_ok=True)
        stroke = DARK_PALETTE["arrow_stroke"]
        up_file = icon_dir / "arrow-up-dark.svg"
        down_file = icon_dir / "arrow-down-dark.svg"
        up_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10">'
            f'<path d="M2 6.5L5 3.5L8 6.5" fill="none" stroke="{stroke}" '
            'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>'
        )
        down_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10">'
            f'<path d="M2 3.5L5 6.5L8 3.5" fill="none" stroke="{stroke}" '
            'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>'
        )
        if not up_file.exists() or up_file.read_text(encoding="utf-8") != up_svg:
            up_file.write_text(up_svg, encoding="utf-8")
        if not down_file.exists() or down_file.read_text(encoding="utf-8") != down_svg:
            down_file.write_text(down_svg, encoding="utf-8")
        arrow_up = up_file.as_posix()
        arrow_down = down_file.as_posix()
    except OSError:
        pass
    return check_svg, arrow_up, arrow_down


_QSS_TEMPLATE = """
/* === Global Foundation === */
QWidget {{
    font-family: "Microsoft YaHei UI", "Segoe UI", "Segoe UI Symbol", sans-serif;
    font-size: 13px;
    color: {text};
}}
QMainWindow, QWidget#surface, QDialog, QMessageBox {{
    background: {surface};
}}

/* === Top App Header === */
QFrame#topbar {{
    background: {topbar};
    border-bottom: 1px solid {border};
}}
QLabel#logo {{
    background: {primary};
    color: {primary_fg};
    border-radius: 9px;
    font-size: 17px;
    font-weight: 700;
}}
QLabel#appTitle {{
    font-size: 16px;
    font-weight: 700;
    color: {text};
}}
QLabel#versionPill {{
    background: {pill_idle_bg};
    color: {pill_idle_fg};
    border: 1px solid {pill_idle_border};
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#statusPill {{
    background: {pill_idle_bg};
    color: {pill_idle_fg};
    border: 1px solid {pill_idle_border};
    border-radius: 11px;
    padding: 4px 12px;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#statusPill[state="running"] {{
    background: {pill_running_bg};
    color: {pill_running_fg};
    border-color: {pill_running_border};
}}
QLabel#statusPill[state="paused"] {{
    background: {pill_paused_bg};
    color: {pill_paused_fg};
    border-color: {pill_paused_border};
}}
QLabel#statusPill[state="done"] {{
    background: {pill_done_bg};
    color: {pill_done_fg};
    border-color: {pill_done_border};
}}
QLabel#statusPill[state="error"] {{
    background: {pill_error_bg};
    color: {pill_error_fg};
    border-color: {pill_error_border};
}}

/* === Diagnostics Status Badges === */
QLabel#diagBadge {{
    background: {pill_idle_bg};
    color: {pill_idle_fg};
    border: 1px solid {pill_idle_border};
    border-radius: 7px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#diagBadge[status="ok"] {{
    background: {pill_done_bg};
    color: {pill_done_fg};
    border-color: {pill_done_border};
}}
QLabel#diagBadge[status="warn"] {{
    background: {pill_paused_bg};
    color: {pill_paused_fg};
    border-color: {pill_paused_border};
}}
QLabel#diagBadge[status="error"] {{
    background: {pill_error_bg};
    color: {pill_error_fg};
    border-color: {pill_error_border};
}}

/* === Cards & Containers === */
QFrame#card {{
    background: {card};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#card[dragOver="true"] {{
    background: {accent_bg};
    border: 1.5px dashed {primary};
}}
QFrame#well, QFrame#sessionBar, QFrame#statusWell, QFrame#infoBox {{
    background: {well};
    border: 1px solid {border};
    border-radius: 10px;
}}
QFrame#divider {{
    background: {border};
    min-height: 1px;
    max-height: 1px;
    border: none;
}}
QFrame#previewCard {{
    background: {card};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#viewportFrame {{
    background: {viewport_bg};
    border: 1px solid {viewport_border};
    border-radius: 10px;
}}
QFrame#viewportHeader {{
    background: {viewport_header};
    border-bottom: 1px solid {viewport_border};
    border-top-left-radius: 9px;
    border-top-right-radius: 9px;
}}
QLabel#viewportTitle {{
    color: {viewport_title};
    font-size: 12px;
    font-weight: 600;
}}
QLabel#viewportMeta {{
    color: {viewport_meta};
    font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI";
    font-size: 11px;
}}

/* === Typography === */
QLabel {{
    background: transparent;
    border: none;
    color: {text};
}}
QLabel#section {{
    font-size: 14px;
    font-weight: 700;
    color: {text};
}}
QLabel#statusTitle {{
    font-size: 15px;
    font-weight: 700;
    color: {text};
}}
QLabel#fieldLabel {{
    font-size: 13px;
    font-weight: 600;
    color: {text_secondary};
}}
QLabel#stepBadge {{
    background: {accent_bg};
    color: {accent_fg_badge};
    border: 1px solid {accent_border_soft};
    border-radius: 6px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 700;
}}
QLabel#formatPill {{
    background: {well};
    color: {text_muted};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
}}
QLabel#muted {{
    color: {text_muted};
    font-size: 12px;
}}
QLabel#badge {{
    background: {accent_bg};
    color: {accent_fg_badge};
    border: 1px solid {accent_border};
    border-radius: 8px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#summaryBox {{
    background: {card};
    color: {text_secondary};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 8px 10px;
    font-size: 12px;
}}
QLabel#monoPill {{
    background: {pill_idle_bg};
    color: {text_secondary};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 3px 10px;
    font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI";
    font-size: 12px;
    font-weight: 600;
}}

/* === Inputs === */
QLineEdit, QSpinBox, QComboBox {{
    background: {input_bg};
    border: 1px solid {border_strong};
    border-radius: 8px;
    padding: 6px 10px;
    color: {text};
    selection-background-color: {selection_bg};
    selection-color: {selection_fg};
}}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover {{
    border-color: {border_hover};
}}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{
    border: 1.5px solid {primary};
    background: {input_bg};
}}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{
    color: {text_disabled};
    background: {input_disabled_bg};
    border-color: {border};
}}
QLineEdit[dragOver="true"] {{
    background: {accent_bg};
    border: 1.5px dashed {primary};
}}
QSpinBox {{
    padding-right: 22px;
}}
QSpinBox::up-button, QSpinBox::down-button {{
    subcontrol-origin: border;
    width: 20px;
    border: none;
    background: transparent;
}}
QSpinBox::up-button {{
    subcontrol-position: top right;
    border-top-right-radius: 7px;
}}
QSpinBox::down-button {{
    subcontrol-position: bottom right;
    border-bottom-right-radius: 7px;
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
    background: {button_pressed_bg};
}}
QSpinBox::up-arrow {{
    image: url({arrow_up_svg});
    width: 9px;
    height: 9px;
}}
QSpinBox::down-arrow {{
    image: url({arrow_down_svg});
    width: 9px;
    height: 9px;
}}
QComboBox {{
    padding-right: 26px;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    border: none;
    width: 24px;
}}
QComboBox::down-arrow {{
    image: url({arrow_down_svg});
    width: 10px;
    height: 10px;
}}
QComboBox QAbstractItemView {{
    background: {menu_bg};
    color: {text};
    border: 1px solid {border_strong};
    border-radius: 8px;
    padding: 4px;
    outline: none;
    selection-background-color: {accent_bg};
    selection-color: {accent_fg};
}}

/* === Buttons === */
QPushButton, QToolButton {{
    background: {button_bg};
    color: {button_fg};
    border: 1px solid {border_strong};
    border-radius: 8px;
    padding: 7px 14px;
    font-weight: 500;
}}
QPushButton:hover, QToolButton:hover {{
    background: {button_hover_bg};
    border-color: {border_hover};
}}
QPushButton:pressed, QToolButton:pressed {{
    background: {button_pressed_bg};
}}
QPushButton:checked, QToolButton:checked {{
    background: {accent_bg};
    color: {accent_fg};
    border: 1.5px solid {primary};
    font-weight: 600;
}}
QPushButton:focus, QToolButton:focus {{
    border-color: {primary};
}}
QPushButton:disabled, QToolButton:disabled {{
    color: {text_disabled};
    background: {button_disabled_bg};
    border-color: {border};
}}
QPushButton#primary {{
    background: {primary};
    color: {primary_fg};
    border: 1px solid {primary_border};
    font-weight: 700;
    padding: 9px 18px;
}}
QPushButton#primary:hover {{
    background: {primary_hover};
    border-color: {primary_hover_border};
}}
QPushButton#primary:pressed {{
    background: {primary_pressed};
}}
QPushButton#primary:disabled {{
    background: {primary_disabled_bg};
    color: {primary_disabled_fg};
    border-color: {primary_disabled_bg};
}}
QPushButton#accent {{
    background: {accent_bg};
    color: {accent_fg};
    border: 1px solid {accent_border};
    font-weight: 600;
}}
QPushButton#accent:hover {{
    background: {accent_bg_hover};
    border-color: {accent_border_hover};
}}
QPushButton#accent:disabled {{
    background: {button_disabled_bg};
    color: {text_disabled};
    border-color: {border};
}}
QPushButton#danger {{
    background: {danger_bg};
    color: {danger_fg};
    border: 1px solid {danger_border};
    font-weight: 600;
}}
QPushButton#danger:hover {{
    background: {danger_hover_bg};
    border-color: {danger_hover_border};
}}
QPushButton#danger:disabled {{
    background: {button_disabled_bg};
    color: {text_disabled};
    border-color: {border};
}}
QPushButton#browse {{
    background: {browse_bg};
    color: {browse_fg};
    border: 1px solid {border_strong};
    padding: 6px 12px;
}}
QPushButton#browse:hover {{
    background: {accent_bg};
    color: {accent_fg};
    border-color: {accent_border_hover};
}}
QPushButton#ghost, QToolButton#ghost {{
    background: transparent;
    color: {text_muted};
    border: 1px solid transparent;
    padding: 4px 8px;
    font-size: 12px;
}}
QPushButton#ghost:hover, QToolButton#ghost:hover {{
    background: {ghost_hover_bg};
    color: {text};
    border-color: {border};
}}
QPushButton#chip {{
    background: {well};
    color: {text_subtle};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 3px 11px;
    min-height: 18px;
    font-size: 12px;
}}
QPushButton#chip:hover {{
    background: {accent_bg};
    color: {accent_fg};
    border-color: {accent_border};
}}
QPushButton#chip:checked {{
    background: {accent_bg};
    color: {accent_fg};
    border: 1px solid {primary};
    font-weight: 600;
}}
QToolButton#disclosure {{
    background: transparent;
    color: {text_secondary};
    border: none;
    padding: 4px 2px;
    font-size: 13px;
    font-weight: 600;
    text-align: left;
}}
QToolButton#disclosure:hover {{
    color: {primary};
    background: transparent;
}}
QPushButton#styleCard {{
    background: {style_card_bg};
    color: {text_secondary};
    border: 1.5px solid {border};
    border-radius: 10px;
    padding: 10px 12px;
    text-align: left;
    font-weight: 600;
}}
QPushButton#styleCard:hover {{
    background: {style_card_hover_bg};
    border-color: {accent_border_hover};
}}
QPushButton#styleCard:checked {{
    background: {accent_bg};
    color: {accent_fg_strong};
    border: 1.5px solid {primary};
}}
QPushButton#styleCard:disabled {{
    background: {button_disabled_bg};
    color: {text_disabled};
    border-color: {border};
}}
QPushButton#segment {{
    background: {well};
    color: {text_subtle};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 5px 10px;
    min-height: 22px;
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#segment:hover {{
    background: {style_card_hover_bg};
    color: {text};
    border-color: {border_strong};
}}
QPushButton#segment:checked {{
    background: {accent_bg};
    color: {accent_fg};
    border: 1.5px solid {primary};
    font-weight: 600;
}}
QPushButton#segment:disabled {{
    background: {button_disabled_bg};
    color: {text_disabled};
    border-color: {border};
}}

/* === CheckBox === */
QCheckBox {{
    spacing: 8px;
    padding: 3px 0;
    color: {text_secondary};
}}
QCheckBox::indicator {{
    width: 17px;
    height: 17px;
    border-radius: 5px;
    border: 1.5px solid {border_strong};
    background: {checkbox_bg};
}}
QCheckBox::indicator:hover {{
    border-color: {primary};
}}
QCheckBox::indicator:checked {{
    background: {primary};
    border-color: {primary};
    image: url({check_svg});
}}
QCheckBox::indicator:disabled {{
    background: {checkbox_disabled_bg};
    border-color: {border_strong};
}}

/* === Slider === */
QSlider::groove:horizontal {{
    height: 6px;
    border-radius: 3px;
    background: {slider_groove};
}}
QSlider::sub-page:horizontal {{
    background: {slider_fill};
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    width: 16px;
    height: 16px;
    margin: -5px 0;
    border-radius: 8px;
    background: {slider_handle_bg};
    border: 2px solid {primary};
}}
QSlider::handle:horizontal:hover {{
    background: {accent_bg};
}}
QSlider::handle:horizontal:disabled {{
    background: {slider_handle_disabled_bg};
    border-color: {border_strong};
}}

/* === Progress Bar === */
QProgressBar {{
    border: none;
    border-radius: 4px;
    background: {progress_bg};
    min-height: 7px;
    max-height: 7px;
}}
QProgressBar::chunk {{
    border-radius: 4px;
    background: {primary};
}}

/* === Log View === */
QPlainTextEdit {{
    background: {log_bg};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 8px 10px;
    color: {log_fg};
    font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI", "Segoe UI Symbol";
    font-size: 12px;
}}

/* === Tabs === */
QTabWidget::pane {{
    border: none;
    background: transparent;
}}
QTabBar {{
    background: transparent;
    qproperty-drawBase: 0;
}}
QTabBar::tab {{
    background: transparent;
    color: {text_muted};
    padding: 8px 20px;
    margin: 0 6px 10px 0;
    border-radius: 8px;
    font-size: 13px;
    font-weight: 600;
}}
QTabBar::tab:hover {{
    background: {tab_hover_bg};
    color: {text};
}}
QTabBar::tab:selected {{
    background: {tab_selected_bg};
    color: {accent_fg};
    border: 1px solid {border};
}}

/* === Splitter === */
QSplitter::handle:horizontal {{
    background: transparent;
}}
QSplitter::handle:horizontal:hover {{
    background: {splitter_hover};
    border-radius: 4px;
}}

/* === Lists & Filmstrip === */
QListWidget {{
    background: {list_bg};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 6px;
    outline: none;
}}
QListWidget::item {{
    padding: 9px 10px;
    border-radius: 8px;
    margin: 2px 0;
    color: {list_item_fg};
}}
QListWidget::item:selected {{
    background: {list_sel_bg};
    color: {list_sel_fg};
    border: 1px solid {list_sel_border};
}}
QListWidget::item:hover:!selected {{
    background: {list_hover_bg};
}}
QListWidget#filmstrip {{
    background: {viewport_bg};
    border: 1px solid {viewport_border};
    border-radius: 10px;
    padding: 6px;
}}
QListWidget#filmstrip::item {{
    color: {filmstrip_text};
    padding: 6px 4px;
    margin: 2px;
    border-radius: 7px;
    border: 1.5px solid transparent;
}}
QListWidget#filmstrip::item:selected {{
    background: {filmstrip_sel_bg};
    color: {filmstrip_sel_fg};
    border: 1.5px solid {filmstrip_sel_border};
}}
QListWidget#filmstrip::item:hover:!selected {{
    background: {filmstrip_hover_bg};
}}

/* === Scrollbars === */
QScrollArea {{
    border: none;
    background: transparent;
}}
QAbstractScrollArea::corner {{
    background: transparent;
    border: none;
}}
QScrollBar:vertical {{
    width: 8px;
    background: transparent;
    margin: 2px 0;
}}
QScrollBar::handle:vertical {{
    background: {scrollbar_v};
    border-radius: 4px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: {scrollbar_v_hover};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar:horizontal {{
    height: 8px;
    background: transparent;
    margin: 0 2px;
}}
QScrollBar::handle:horizontal {{
    background: {scrollbar_h};
    border-radius: 4px;
    min-width: 28px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {scrollbar_h_hover};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0;
}}

/* === Menus & Tooltips === */
QMenu {{
    background: {menu_bg};
    color: {text};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 6px;
}}
QMenu::item {{
    padding: 8px 16px;
    border-radius: 6px;
}}
QMenu::item:selected {{
    background: {accent_bg};
    color: {accent_fg};
}}
QMenu::separator {{
    height: 1px;
    background: {border};
    margin: 4px 8px;
}}
QToolTip {{
    background: {tooltip_bg};
    color: {tooltip_fg};
    border: 1px solid {tooltip_border};
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 12px;
}}
"""


def build_stylesheet(root: Path, mode: str = "light") -> str:
    """Compile the complete QSS stylesheet for the given mode ('light', 'dark', or 'system')."""
    resolved = resolve_theme(mode)
    palette = get_palette(resolved)
    check_svg, arrow_up_svg, arrow_down_svg = _svg_icon_paths(Path(root), resolved)
    tokens = {k: v for k, v in palette.items() if isinstance(v, str)}
    tokens.update(
        {
            "check_svg": check_svg,
            "arrow_up_svg": arrow_up_svg,
            "arrow_down_svg": arrow_down_svg,
        }
    )
    return _QSS_TEMPLATE.format(**tokens)


def _build_qt_palette(resolved: str) -> QPalette:
    pal = get_palette(resolved)
    qp = QPalette()
    qp.setColor(QPalette.Window, QColor(pal["surface"]))
    qp.setColor(QPalette.WindowText, QColor(pal["text"]))
    qp.setColor(QPalette.Base, QColor(pal["input_bg"]))
    qp.setColor(QPalette.AlternateBase, QColor(pal["well"]))
    qp.setColor(QPalette.Text, QColor(pal["text"]))
    qp.setColor(QPalette.PlaceholderText, QColor(pal["text_muted"]))
    qp.setColor(QPalette.Button, QColor(pal["button_bg"]))
    qp.setColor(QPalette.ButtonText, QColor(pal["button_fg"]))
    qp.setColor(QPalette.Highlight, QColor(pal["primary"]))
    qp.setColor(QPalette.HighlightedText, QColor(pal["primary_fg"]))
    qp.setColor(QPalette.ToolTipBase, QColor(pal["tooltip_bg"]))
    qp.setColor(QPalette.ToolTipText, QColor(pal["tooltip_fg"]))
    qp.setColor(QPalette.Disabled, QPalette.Text, QColor(pal["text_disabled"]))
    qp.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(pal["text_disabled"]))
    return qp


def apply_theme(app: QApplication, root: Path, mode: str = "light") -> str:
    """Apply compiled QSS and QPalette to QApplication and return resolved theme."""
    resolved = resolve_theme(mode)
    app.setPalette(_build_qt_palette(resolved))
    app.setStyleSheet(build_stylesheet(root, resolved))
    return resolved
