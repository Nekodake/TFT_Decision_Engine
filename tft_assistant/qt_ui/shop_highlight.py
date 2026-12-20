"""Click-through pure-visual shop card highlight overlay (zero input injection, zero memory access)."""
import ctypes
from ctypes import wintypes
import threading
import time

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

from .. import diagnostics as debug
from ..calibration import shop_strip_rect
from .theme import GOLD_BRIGHT_HEX, SUCCESS_HEX, configure_overlay_win32, qfont, show_overlay_noactivate


def _make_click_through(widget):
    """Apply WS_EX_TRANSPARENT so all mouse clicks pass directly through to the TFT game."""
    try:
        hwnd = int(widget.winId())
        user = ctypes.windll.user32
        get_ptr = user.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else user.GetWindowLongW
        set_ptr = user.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else user.SetWindowLongW
        get_ptr.argtypes = [wintypes.HWND, ctypes.c_int]
        get_ptr.restype = ctypes.c_ssize_t
        set_ptr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_ptr.restype = ctypes.c_ssize_t
        ex_style = get_ptr(wintypes.HWND(hwnd), -20) | 0x00000020 | 0x00080000  # WS_EX_TRANSPARENT | WS_EX_LAYERED
        set_ptr(wintypes.HWND(hwnd), -20, ex_style)
    except Exception:
        pass


def _client_screen_rect(window_handle):
    try:
        user = ctypes.windll.user32
        rect = wintypes.RECT()
        if not user.GetClientRect(wintypes.HWND(window_handle), ctypes.byref(rect)):
            return None
        pt = wintypes.POINT(0, 0)
        if not user.ClientToScreen(wintypes.HWND(window_handle), ctypes.byref(pt)):
            return None
        if rect.right <= 0 or rect.bottom <= 0:
            return None
        return pt.x, pt.y, rect.right, rect.bottom
    except Exception:
        return None


def _play_gentle_chime():
    def beep():
        try:
            import winsound
            winsound.Beep(1046, 65)
        except Exception:
            pass
    threading.Thread(target=beep, name="shop.chime", daemon=True).start()


class QtShopHighlightOverlay(QWidget):
    """Draws non-blocking glowing highlight frames over matching bottom shop cards."""

    def __init__(self):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.slots = []
        self.visible = False
        self._last_geom = None
        self._last_slots_sig = None
        self._last_sound_sig = None
        self._last_sound_ts = 0.0
        self._handle, self.excluded_from_capture = configure_overlay_win32(self)
        _make_click_through(self)

    @staticmethod
    def _physical_to_logical(x: int, y: int, w: int, h: int) -> tuple[int, int, int, int, float]:
        """Convert Win32 physical screen pixels into Qt logical DIP coordinates for multi-DPI safety."""
        screen = None
        try:
            for cand in QApplication.screens():
                dpr = max(1.0, float(cand.devicePixelRatio()))
                g = cand.geometry()
                px0, py0 = g.x() * dpr, g.y() * dpr
                px1, py1 = px0 + g.width() * dpr, py0 + g.height() * dpr
                if px0 <= x + w / 2 <= px1 and py0 <= y + h / 2 <= py1:
                    screen = cand
                    break
            if screen is None:
                screen = QApplication.screenAt(QPoint(x, y)) or QApplication.primaryScreen()
        except Exception:
            screen = None
        dpr = max(1.0, float(screen.devicePixelRatio())) if screen else 1.0
        if abs(dpr - 1.0) < 0.01:
            return x, y, w, h, 1.0
        g = screen.geometry()
        lx = g.x() + round((x - g.x() * dpr) / dpr)
        ly = g.y() + round((y - g.y() * dpr) / dpr)
        lw = round(w / dpr)
        lh = round(h / dpr)
        return lx, ly, lw, lh, dpr

    def update_highlights(self, window_handle, slots, *, enabled=True, sound=False, game_active=False, calibration=None):
        if not enabled or not game_active or not slots or not window_handle:
            if self.visible or self.isVisible():
                self.hide()
                self.visible = False
                self._last_geom = None
                self._last_slots_sig = None
                debug.record("shop_highlight.hidden")
            if not slots:
                self._last_sound_sig = None
            return

        rect = _client_screen_rect(window_handle)
        if not rect:
            if self.visible:
                self.hide()
                self.visible = False
                self._last_geom = None
                self._last_slots_sig = None
            return

        cx, cy, cw, ch = rect
        strip_x, strip_y, strip_w, strip_h = shop_strip_rect(cx, cy, cw, ch, calibration)
        if strip_w < 100 or strip_h < 40:
            return

        lx, ly, lw, lh, dpr = self._physical_to_logical(strip_x, strip_y, strip_w, strip_h)
        geom = (lx, ly, lw, lh)
        slots_sig = tuple(
            (s.get("slot"), s.get("id"), bool(s.get("priority")), s.get("style") or "")
            for s in slots
        )
        changed = (not self.visible) or (not self.isVisible()) or (geom != self._last_geom) or (slots_sig != self._last_slots_sig)

        if changed:
            self.slots = list(slots)
            self._last_geom = geom
            self._last_slots_sig = slots_sig
            self.setGeometry(lx, ly, lw, lh)
            show_overlay_noactivate(self)
            _make_click_through(self)
            self.visible = True
            self.update()
            debug.record("shop_highlight.shown", slots=[s.get("name") or s.get("id") for s in slots],
                         styles=[s.get("style") or ("priority" if s.get("priority") else "core") for s in slots],
                         rect=list(geom), dpr=dpr)

        if sound:
            core_slots = [s for s in slots if (s.get("style") or "core") != "early"]
            sig = tuple((s["slot"], s["id"]) for s in core_slots)
            now_ts = time.monotonic()
            if sig and sig != self._last_sound_sig and now_ts - self._last_sound_ts >= 1.5:
                self._last_sound_sig = sig
                self._last_sound_ts = now_ts
                _play_gentle_chime()

    def paintEvent(self, event):
        if not self.slots:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        # Strip holds 5 equal slots (step = w / 5.0); each card fills 95.3% of slot width.
        card_step = w / 5.0
        card_w = card_step * 0.953
        card_h = max(10.0, h - 5.0)

        for entry in self.slots:
            idx = entry.get("slot", -1)
            if not (0 <= idx < 5):
                continue
            x0 = idx * card_step + (card_step - card_w) / 2.0
            rect = QRectF(x0, 2.5, card_w, card_h)
            style = entry.get("style") or ("priority" if entry.get("priority") else "core")
            if style == "priority":
                color = QColor(GOLD_BRIGHT_HEX)
                tag = "★ 追三"
            elif style == "early":
                color = QColor("#5CC8FF")
                tag = "打工"
            else:
                color = QColor(SUCCESS_HEX)
                tag = "核心"

            # Soft outer glow + crisp 2.4px rounded frame
            glow = QColor(color)
            glow.setAlpha(44 if style == "early" else 52)
            path = QPainterPath()
            path.addRoundedRect(rect, 9, 9)
            painter.setPen(QPen(glow, 5.2 if style == "early" else 6.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

            painter.setPen(QPen(color, 2.0 if style == "early" else 2.4))
            painter.drawPath(path)

            # Top tag pill ("★ 追三" / "核心" / "打工")
            pill = QRectF(rect.center().x() - 28, rect.top() + 3, 56, 17)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(12, 14, 20, 225))
            painter.drawRoundedRect(pill, 7, 7)
            painter.setPen(color)
            painter.setFont(qfont(8, True))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, tag)
        painter.end()
