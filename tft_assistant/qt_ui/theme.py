"""Scheme B (曜石毛玻璃) palette, QSS stylesheet, and Win32 DWM/overlay helpers."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPixmap
from PySide6.QtWidgets import QWidget


FONT_FAMILY = "Microsoft YaHei UI"

# Scheme B: Frosted Obsidian Glass + Crisp White + Liquid Champagne Gold
BG_HEX = "#0C0E13"
SURFACE_HEX = "#141720"
CARD_HEX = "#1B1F2A"
CARD_HOVER_HEX = "#232836"
SELECTED_HEX = "#28241C"
INPUT_HEX = "#11141C"

FG_HEX = "#F5F7FA"
FG_SOFT_HEX = "#D2D7E3"
MUTED_HEX = "#8C93A6"

GOLD_HEX = "#D9B36C"
GOLD_BRIGHT_HEX = "#F5DC9B"
GOLD_DIM_HEX = "#5E4F33"
GOLD_SOFT_BG = "rgba(229, 197, 122, 0.15)"

SUCCESS_HEX = "#48C78E"
SUCCESS_BG = "rgba(72, 199, 142, 0.15)"
WARN_HEX = "#F4B860"
WARN_BG = "rgba(244, 184, 96, 0.15)"

COST_COLORS = {
    1: "#8A92A3",
    2: "#3BB273",
    3: "#3B9EFF",
    4: "#C06BFF",
    5: "#F2B84B",
    6: "#F2B84B",
    7: "#F2B84B",
}


def qfont(size=10, bold=False):
    font = QFont(FONT_FAMILY, size)
    font.setBold(bold)
    return font


MENU_QSS = f"""
QMenu {{
    background-color: {SURFACE_HEX};
    color: {FG_HEX};
    border: 1px solid rgba(229, 197, 122, 0.45);
    border-radius: 8px;
    padding: 4px;
    font-family: "{FONT_FAMILY}", "Segoe UI", sans-serif;
    font-size: 12px;
}}
QMenu::item {{
    background-color: transparent;
    color: {FG_HEX};
    padding: 6px 18px 6px 12px;
    border-radius: 6px;
    min-width: 120px;
}}
QMenu::item:selected {{
    background-color: #2E2A1E;
    color: {GOLD_BRIGHT_HEX};
}}
QMenu::item:disabled {{
    color: {MUTED_HEX};
}}
QMenu::separator {{
    height: 1px;
    background: rgba(229, 197, 122, 0.22);
    margin: 4px 8px;
}}
"""

APP_QSS = f"""
QWidget {{
    font-family: "{FONT_FAMILY}", "Segoe UI", sans-serif;
    color: {FG_HEX};
    outline: none;
}}

QMainWindow, QDialog {{
    background-color: {BG_HEX};
}}

QLabel {{
    background: transparent;
}}

QToolTip {{
    background-color: #101622;
    color: {FG_HEX};
    border: 1px solid rgba(217, 179, 108, 0.72);
    border-radius: 7px;
    padding: 6px 8px;
    font-family: "{FONT_FAMILY}", "Segoe UI", sans-serif;
    font-size: 12px;
}}
{MENU_QSS}

QLineEdit {{
    background-color: rgba(255, 255, 255, 0.05);
    border: 1px solid rgba(229, 197, 122, 0.25);
    border-radius: 10px;
    padding: 6px 12px;
    color: {FG_HEX};
    selection-background-color: rgba(229, 197, 122, 0.30);
    selection-color: {GOLD_BRIGHT_HEX};
    font-size: 13px;
}}
QLineEdit:focus {{
    border: 1px solid {GOLD_HEX};
    background-color: rgba(255, 255, 255, 0.08);
}}

QComboBox {{
    background-color: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(229, 197, 122, 0.26);
    border-radius: 9px;
    padding: 5px 12px;
    color: {FG_HEX};
    font-size: 12px;
    min-height: 20px;
}}
QComboBox:hover {{
    border: 1px solid {GOLD_HEX};
}}
QComboBox::drop-down {{
    border: none;
    width: 20px;
}}
QComboBox QAbstractItemView {{
    background-color: {SURFACE_HEX};
    border: 1px solid {GOLD_HEX};
    border-radius: 8px;
    color: {FG_HEX};
    selection-background-color: #2E2A1E;
    selection-color: {GOLD_BRIGHT_HEX};
    padding: 4px;
    outline: 0px;
}}
QComboBox QAbstractItemView::item {{
    background-color: {SURFACE_HEX};
    color: {FG_HEX};
    min-height: 24px;
    padding: 4px 8px;
}}
QComboBox QAbstractItemView::item:hover,
QComboBox QAbstractItemView::item:selected {{
    background-color: #2E2A1E;
    color: {GOLD_BRIGHT_HEX};
}}

QPushButton {{
    background-color: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(255, 255, 255, 0.13);
    border-radius: 13px;
    padding: 5px 14px;
    color: {FG_HEX};
    font-size: 12px;
    font-weight: 600;
}}
QPushButton:hover {{
    background-color: rgba(255, 255, 255, 0.11);
    border: 1px solid rgba(229, 197, 122, 0.55);
    color: {GOLD_BRIGHT_HEX};
}}
QPushButton:pressed {{
    background-color: rgba(229, 197, 122, 0.20);
}}
QPushButton:disabled {{
    color: #5C6270;
    background-color: rgba(255, 255, 255, 0.03);
    border: 1px solid rgba(255, 255, 255, 0.06);
}}

QPushButton[variant="primary"] {{
    background-color: #E5C57A;
    border: 1px solid #F5DC9B;
    color: #101218;
    font-weight: 700;
}}
QPushButton[variant="primary"]:hover {{
    background-color: #F5DC9B;
    color: #0B0D12;
}}
QPushButton[variant="primary"]:pressed {{
    background-color: #CFA859;
}}

QPushButton[variant="gold"] {{
    background-color: rgba(229, 197, 122, 0.15);
    border: 1px solid rgba(229, 197, 122, 0.45);
    color: {GOLD_BRIGHT_HEX};
}}
QPushButton[variant="gold"]:hover {{
    background-color: rgba(229, 197, 122, 0.24);
    border: 1px solid {GOLD_BRIGHT_HEX};
}}

QPushButton[variant="ghost"] {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {FG_SOFT_HEX};
}}
QPushButton[variant="ghost"]:hover {{
    background-color: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(229, 197, 122, 0.28);
    color: {GOLD_BRIGHT_HEX};
}}

QPushButton[variant="seg"] {{
    background-color: transparent;
    border: none;
    border-radius: 11px;
    padding: 5px 13px;
    color: {MUTED_HEX};
    font-size: 12px;
    font-weight: 600;
}}
QPushButton[variant="seg"]:hover {{
    color: {FG_HEX};
}}
QPushButton[variant="seg"][active="true"] {{
    background-color: rgba(229, 197, 122, 0.20);
    border: 1px solid rgba(229, 197, 122, 0.45);
    color: {GOLD_BRIGHT_HEX};
}}

QPushButton[variant="mini"] {{
    background-color: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
    color: {FG_SOFT_HEX};
}}
QPushButton[variant="mini"]:hover {{
    background-color: rgba(229, 197, 122, 0.20);
    border: 1px solid rgba(229, 197, 122, 0.6);
    color: {GOLD_BRIGHT_HEX};
}}
QPushButton[variant="mini"][active="true"] {{
    background-color: #E5C57A;
    border: 1px solid #F5DC9B;
    color: #101218;
    font-weight: 700;
}}

QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 6px;
    margin: 4px 1px 4px 1px;
}}
QScrollBar::handle:vertical {{
    background: rgba(229, 197, 122, 0.26);
    border-radius: 3px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: rgba(229, 197, 122, 0.58);
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 6px;
}}
QScrollBar::handle:horizontal {{
    background: rgba(229, 197, 122, 0.26);
    border-radius: 3px;
    min-width: 28px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
    width: 0px;
}}

QSplitter::handle {{
    background-color: rgba(229, 197, 122, 0.14);
    width: 2px;
    margin: 6px 4px;
    border-radius: 1px;
}}
QSplitter::handle:hover {{
    background-color: rgba(229, 197, 122, 0.55);
}}

QTabWidget::pane {{
    border: 1px solid rgba(229, 197, 122, 0.22);
    border-radius: 12px;
    background-color: rgba(255, 255, 255, 0.03);
    padding: 8px;
}}
QTabBar::tab {{
    background: rgba(255, 255, 255, 0.05);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 12px;
    padding: 6px 16px;
    margin-right: 6px;
    margin-bottom: 6px;
    color: {MUTED_HEX};
    font-weight: 600;
}}
QTabBar::tab:selected {{
    background: rgba(229, 197, 122, 0.18);
    border: 1px solid rgba(229, 197, 122, 0.55);
    color: {GOLD_BRIGHT_HEX};
}}

QSlider::groove:horizontal {{
    height: 4px;
    border-radius: 2px;
    background: rgba(255, 255, 255, 0.14);
}}
QSlider::sub-page:horizontal {{
    background: {GOLD_HEX};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: {GOLD_BRIGHT_HEX};
    border: 1px solid #101218;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}

QProgressBar {{
    background: rgba(255, 255, 255, 0.08);
    border: none;
    border-radius: 3px;
    max-height: 5px;
}}
QProgressBar::chunk {{
    background: {GOLD_HEX};
    border-radius: 3px;
}}

QTextEdit {{
    background-color: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(229, 197, 122, 0.22);
    border-radius: 10px;
    padding: 8px;
    color: {FG_HEX};
}}
"""


def apply_dark_titlebar(widget):
    """Apply Windows 11 dark titlebar & subtle champagne-gold border to standard frames."""
    try:
        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi
        dark = ctypes.c_int(1)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20
        dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 20, ctypes.byref(dark), ctypes.sizeof(dark))
        # DWMWA_CAPTION_COLOR = 35 -> BGR for #101218
        caption = ctypes.c_int(0x00181210)
        dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 35, ctypes.byref(caption), ctypes.sizeof(caption))
        # DWMWA_BORDER_COLOR = 34 -> BGR for #7A663F (subtle champagne gold)
        border = ctypes.c_int(0x003F667A)
        dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 34, ctypes.byref(border), ctypes.sizeof(border))
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33 -> DWMWCP_ROUND = 2
        corner = ctypes.c_int(2)
        dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 33, ctypes.byref(corner), ctypes.sizeof(corner))
    except Exception:
        pass


_OVERLAY_ALLOW_CAPTURE = False


def overlay_allow_capture() -> bool:
    """Return True when Recording/Demo Mode allows screen recorders to capture overlays."""
    return _OVERLAY_ALLOW_CAPTURE


def set_overlay_allow_capture(allow: bool) -> bool:
    """Toggle global capture visibility for overlay windows (WDA_NONE vs WDA_EXCLUDEFROMCAPTURE)."""
    global _OVERLAY_ALLOW_CAPTURE
    _OVERLAY_ALLOW_CAPTURE = bool(allow)
    return _OVERLAY_ALLOW_CAPTURE


def _set_overlay_affinity(widget, hwnd, allow_capture: bool) -> bool:
    """Return whether the overlay is now excluded from screen capture."""
    user = ctypes.windll.user32
    user.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user.SetWindowDisplayAffinity.restype = wintypes.BOOL
    affinity = 0x00000000 if allow_capture else 0x00000011
    if user.SetWindowDisplayAffinity(hwnd, affinity):
        return not allow_capture

    # Windows 10 can return ERROR_NOT_ENOUGH_MEMORY (8) when changing affinity
    # on a Qt per-pixel alpha window. Retry outside layered mode, not per scan.
    if ctypes.GetLastError() != 8:
        return False
    GWL_EXSTYLE, WS_EX_LAYERED = -20, 0x00080000
    style = user.GetWindowLongW(hwnd, GWL_EXSTYLE)
    if not (style & WS_EX_LAYERED):
        return False
    if not user.SetWindowLongW(hwnd, GWL_EXSTYLE, style & ~WS_EX_LAYERED):
        return False
    try:
        return bool(user.SetWindowDisplayAffinity(hwnd, affinity)) and not allow_capture
    finally:
        user.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        # Rebuild the alpha surface. QtAdviceOverlay overrides update(text, show).
        QWidget.update(widget)


def apply_overlay_capture_visibility(widget, allow_capture: bool | None = None) -> bool:
    """Immediately update Win32 SetWindowDisplayAffinity on a live overlay QWidget without restart."""
    if widget is None:
        return False
    allow = _OVERLAY_ALLOW_CAPTURE if allow_capture is None else bool(allow_capture)
    try:
        hwnd_int = int(widget.winId())
        excluded = _set_overlay_affinity(widget, wintypes.HWND(hwnd_int), allow)
        widget._win32_configured_hwnd = hwnd_int
        widget._win32_applied_allow_capture = allow
    except Exception:
        excluded = False
    if hasattr(widget, "excluded_from_capture"):
        widget.excluded_from_capture = excluded
    return excluded


def configure_overlay_win32(widget, *, force_affinity: bool = False):
    """Configure an overlay QWidget with NOACTIVATE, TOOLWINDOW, owner detach, and cached capture affinity."""
    try:
        hwnd = int(widget.winId())
        allow = _OVERLAY_ALLOW_CAPTURE
        if (
            not force_affinity
            and getattr(widget, "_win32_configured_hwnd", None) == hwnd
            and getattr(widget, "_win32_applied_allow_capture", None) == allow
        ):
            return hwnd, bool(getattr(widget, "excluded_from_capture", False))
        user = ctypes.windll.user32
        get_ptr = user.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else user.GetWindowLongW
        set_ptr = user.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else user.SetWindowLongW
        get_ptr.argtypes = [wintypes.HWND, ctypes.c_int]
        get_ptr.restype = ctypes.c_ssize_t
        set_ptr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_ptr.restype = ctypes.c_ssize_t
        # WS_EX_NOACTIVATE (0x08000000) | WS_EX_TOOLWINDOW (0x00000080), clear WS_EX_APPWINDOW
        ex_style = (get_ptr(wintypes.HWND(hwnd), -20) | 0x08000080) & ~0x00040000
        set_ptr(wintypes.HWND(hwnd), -20, ex_style)
        # Detach owner so minimizing main window never hides this overlay.
        set_ptr(wintypes.HWND(hwnd), -8, 0)
        excluded = _set_overlay_affinity(widget, wintypes.HWND(hwnd), allow)
        widget._win32_configured_hwnd = hwnd
        widget._win32_applied_allow_capture = allow
        return hwnd, excluded
    except Exception:
        return 0, False


def show_overlay_noactivate(widget):
    """Display an overlay topmost via Qt + Win32 without stealing focus or redundant layered resets."""
    was_visible = bool(widget.isVisible())
    if not was_visible:
        widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        widget.show()
    try:
        hwnd, excluded = configure_overlay_win32(widget)
        if hasattr(widget, "excluded_from_capture"):
            widget.excluded_from_capture = excluded
        if not was_visible and hwnd:
            user = ctypes.windll.user32
            user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int, wintypes.UINT]
            # HWND_TOPMOST (-1), SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_SHOWWINDOW
            user.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)
    except Exception:
        pass
    QWidget.update(widget)


class Win32FastDrag:
    """Zero-lag Windows DWM hardware surface drag for frameless/layered overlay widgets.

    Translates the HWND directly via physical cursor deltas + SetWindowPos(SWP_ASYNCWINDOWPOS)
    so moving a WA_TranslucentBackground window never triggers Qt repaints or layered surface
    re-uploads mid-drag, then emits one normal SetWindowPos on release to sync Qt geometry.
    """

    def __init__(self):
        self._active = False
        self._hwnd = 0
        self._pt0 = (0, 0)
        self._rect0 = (0, 0, 0, 0)
        self._vbounds = None
        self._last_xy = None
        self._last_ts = 0.0

    @property
    def active(self) -> bool:
        return self._active

    def begin(self, widget) -> bool:
        self._active = False
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or not hasattr(ctypes, "windll"):
            return False
        try:
            user = ctypes.windll.user32
            hwnd = int(widget.winId())
            pt = wintypes.POINT()
            rc = wintypes.RECT()
            if not user.GetCursorPos(ctypes.byref(pt)) or not user.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rc)):
                return False
            vx = int(user.GetSystemMetrics(76))   # SM_XVIRTUALSCREEN
            vy = int(user.GetSystemMetrics(77))   # SM_YVIRTUALSCREEN
            vw = int(user.GetSystemMetrics(78))   # SM_CXVIRTUALSCREEN
            vh = int(user.GetSystemMetrics(79))   # SM_CYVIRTUALSCREEN
            self._hwnd = hwnd
            self._pt0 = (int(pt.x), int(pt.y))
            self._rect0 = (int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top))
            self._vbounds = (vx, vy, vx + vw, vy + vh) if (vw > 0 and vh > 0) else None
            self._last_xy = (int(rc.left), int(rc.top))
            self._last_ts = 0.0
            self._active = True
            return True
        except Exception:
            self._active = False
            return False

    def move(self, *, force: bool = False) -> bool:
        if not self._active or not self._hwnd:
            return False
        try:
            now = time.perf_counter()
            if not force and (now - self._last_ts) < 0.006:
                return True
            user = ctypes.windll.user32
            pt = wintypes.POINT()
            if not user.GetCursorPos(ctypes.byref(pt)):
                return False
            x0, y0, w, h = self._rect0
            nx = x0 + (int(pt.x) - self._pt0[0])
            ny = y0 + (int(pt.y) - self._pt0[1])
            if self._vbounds is not None:
                vx0, vy0, vx1, vy1 = self._vbounds
                nx = max(vx0, min(nx, vx1 - w))
                ny = max(vy0, min(ny, vy1 - h))
            if self._last_xy == (nx, ny):
                return True
            self._last_xy = (nx, ny)
            self._last_ts = now
            # SWP_NOSIZE(0x1)|SWP_NOZORDER(0x4)|SWP_NOACTIVATE(0x10)|SWP_NOSENDCHANGING(0x400)|SWP_ASYNCWINDOWPOS(0x4000)
            user.SetWindowPos(wintypes.HWND(self._hwnd), None, nx, ny, 0, 0, 0x4415)
            return True
        except Exception:
            return False

    def finish(self) -> bool:
        if not self._active:
            return False
        self.move(force=True)
        hwnd = self._hwnd
        last_xy = self._last_xy
        self._active = False
        self._hwnd = 0
        if hwnd and last_xy is not None:
            try:
                user = ctypes.windll.user32
                # One final non-NOSENDCHANGING SetWindowPos syncs Qt's cached QWidget.pos() cleanly across DPIs.
                user.SetWindowPos(wintypes.HWND(hwnd), None, last_xy[0], last_xy[1], 0, 0, 0x0015)
                return True
            except Exception:
                return False
        return False


def detach_and_activate_topmost(widget):
    """Bring an independent floating window (F7 quick lookup) to front even when main window is minimized."""
    try:
        hwnd = int(widget.winId())
        user = ctypes.windll.user32
        kernel = ctypes.windll.kernel32
        set_ptr = user.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else user.SetWindowLongW
        set_ptr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_ptr.restype = ctypes.c_ssize_t
        set_ptr(wintypes.HWND(hwnd), -8, 0)
        user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user.GetForegroundWindow.restype = wintypes.HWND
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user.GetWindowThreadProcessId.restype = wintypes.DWORD
        user.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user.AttachThreadInput.restype = wintypes.BOOL
        user.BringWindowToTop.argtypes = [wintypes.HWND]
        user.SetForegroundWindow.argtypes = [wintypes.HWND]
        user.ShowWindow(wintypes.HWND(hwnd), 9)  # SW_RESTORE
        user.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
        fg = user.GetForegroundWindow()
        cur_tid = kernel.GetCurrentThreadId()
        fg_tid = user.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = bool(fg_tid and fg_tid != cur_tid and user.AttachThreadInput(fg_tid, cur_tid, True))
        try:
            user.BringWindowToTop(wintypes.HWND(hwnd))
            user.SetForegroundWindow(wintypes.HWND(hwnd))
        finally:
            if attached:
                user.AttachThreadInput(fg_tid, cur_tid, False)
    except Exception:
        pass


from ..data import ASSETS as ASSETS_DIR
LOGO_PNG_PATH = ASSETS_DIR / "logo.png"
LOGO_ICO_PATH = ASSETS_DIR / "logo.ico"
_BRAND_PIXMAPS: dict[int, QPixmap] = {}
_APP_ICON: QIcon | None = None


def set_windows_app_id(app_id: str = "TDE.TFTDecisionEngine.Desktop"):
    """Assign an explicit Windows AppUserModelID so the taskbar uses our custom TDE icon."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass


def app_icon() -> QIcon:
    """Return cached multi-size QIcon for window titlebars and Windows taskbar."""
    global _APP_ICON
    if _APP_ICON is not None and not _APP_ICON.isNull():
        return _APP_ICON
    icon = QIcon()
    if LOGO_ICO_PATH.exists():
        icon = QIcon(str(LOGO_ICO_PATH))
    if icon.isNull() and LOGO_PNG_PATH.exists():
        icon = QIcon(str(LOGO_PNG_PATH))
    _APP_ICON = icon
    return icon


def brand_pixmap(size: int = 24) -> QPixmap | None:
    """Return a crisp anti-aliased QPixmap of the TDE logo at the requested pixel size."""
    if size in _BRAND_PIXMAPS:
        return _BRAND_PIXMAPS[size]
    if not LOGO_PNG_PATH.exists():
        return None
    src = QPixmap(str(LOGO_PNG_PATH))
    if src.isNull():
        return None
    scaled = src.scaled(
        size, size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    _BRAND_PIXMAPS[size] = scaled
    return scaled
