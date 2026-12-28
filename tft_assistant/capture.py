"""Win32 client-area capture. No game process memory is accessed."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from PIL import Image, ImageGrab, ImageStat
from . import diagnostics as debug


@dataclass
class Window:
    handle: int
    title: str
    width: int
    height: int
    class_name: str = ""


_NON_GAME_CLASSES = frozenset({
    "Chrome_WidgetWin_0",
    "Chrome_WidgetWin_1",
    "MozillaWindowClass",
    "ApplicationFrameWindow",
    "CabinetWClass",
    "ConsoleWindowClass",
    "CASCADIA_HOSTING_WINDOW_CLASS",
    "Notepad",
    "TXGuiFoundation",
    "WeChatMainWndForPC",
})
_GAME_WINDOW_CLASSES = frozenset({"RiotWindowClass", "UnrealWindow"})
_JCC_WINDOW_CLASSES = frozenset({"UnityWndClass"})
_NON_GAME_TITLE_MARKERS = (
    "google chrome",
    "microsoft edge",
    "mozilla firefox",
    "bilibili",
    "哔哩哔哩",
    "github",
    "visual studio code",
    " - chrome",
    " - edge",
    " - firefox",
    "tft_decision_engine",
    "云顶决策助手",
    "联盟战棋决策助手",
    "聯盟戰棋決策助手",
)


def is_tft_game_window(window: Window) -> bool:
    """Return True when window looks like the official TFT / LoL PC client."""
    if window is None:
        return False
    cls = str(getattr(window, "class_name", "") or "").strip()
    if cls in _NON_GAME_CLASSES or cls.startswith("Qt"):
        return False
    title_low = str(getattr(window, "title", "") or "").strip().casefold()
    if not title_low or any(marker in title_low for marker in _NON_GAME_TITLE_MARKERS):
        return False
    if cls in _GAME_WINDOW_CLASSES:
        return True
    return (
        title_low == "tft"
        or title_low == "league of legends (tm) client"
        or "teamfight tactics" in title_low
        or "云顶之弈" in title_low
        or "联盟战棋" in title_low
        or "聯盟戰棋" in title_low
    )


def is_jcc_game_window(window: Window) -> bool:
    """Return True when window looks like the Golden Spatula (金铲铲之战) official PC client."""
    if window is None:
        return False
    cls = str(getattr(window, "class_name", "") or "").strip()
    if cls in _NON_GAME_CLASSES or cls.startswith("Qt"):
        return False
    title_low = str(getattr(window, "title", "") or "").strip().casefold()
    if not title_low or any(marker in title_low for marker in _NON_GAME_TITLE_MARKERS):
        return False
    if any(k in title_low for k in ("金铲铲之战", "金铲铲", "jkchess", "golden spatula")):
        return True
    return cls in _JCC_WINDOW_CLASSES and ("铲" in title_low or "jk" in title_low or "spatula" in title_low)


def is_likely_game_window(window: Window, client_mode: str = "any") -> bool:
    """Return True when window looks like a real TFT or Golden Spatula game client."""
    mode = str(client_mode or "any").strip().lower()
    if mode == "jcc":
        return is_jcc_game_window(window)
    if mode == "tft":
        return is_tft_game_window(window)
    return is_tft_game_window(window) or is_jcc_game_window(window)


def game_window_priority(window: Window, client_mode: str = "tft") -> tuple[int, int, str]:
    """Lower tuple sorts first; prioritizes the active client_mode ('tft' or 'jcc')."""
    mode = str(client_mode or "tft").strip().lower()
    cls = str(getattr(window, "class_name", "") or "").strip()
    title_low = str(getattr(window, "title", "") or "").strip().casefold()
    tft_hit = is_tft_game_window(window)
    jcc_hit = is_jcc_game_window(window)
    if mode == "jcc":
        if jcc_hit and cls in _JCC_WINDOW_CLASSES:
            rank = 0
        elif jcc_hit:
            rank = 1
        elif tft_hit:
            rank = 2
        else:
            rank = 3
        kw_rank = 0 if any(w in title_low for w in ("金铲铲", "jkchess", "spatula")) else 1
        return (rank, kw_rank, window.title)

    if tft_hit and cls in _GAME_WINDOW_CLASSES:
        rank = 0
    elif tft_hit and (title_low == "tft" or title_low == "league of legends (tm) client"):
        rank = 1
    elif tft_hit:
        rank = 2
    elif jcc_hit:
        rank = 3
    else:
        rank = 4
    return (rank, 0 if any(w in title_low for w in ("league", "云顶", "联盟战棋", "聯盟戰棋", "teamfight", "tft")) else 1, window.title)


def windows(client_mode: str = "tft") -> list[Window]:
    user = ctypes.windll.user32
    result = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def visit(handle, _):
        length = user.GetWindowTextLengthW(handle)
        if length and user.IsWindowVisible(handle):
            buffer = ctypes.create_unicode_buffer(length + 1)
            user.GetWindowTextW(handle, buffer, len(buffer))
            cls_buf = ctypes.create_unicode_buffer(256)
            cls_len = user.GetClassNameW(handle, cls_buf, len(cls_buf))
            cls_name = cls_buf.value if cls_len else ""
            rect = wintypes.RECT()
            user.GetClientRect(handle, ctypes.byref(rect))
            if rect.right >= 800 and rect.bottom >= 500:
                result.append(Window(int(handle), buffer.value, rect.right, rect.bottom, cls_name))
        return True

    user.EnumWindows(visit, 0)
    return sorted(result, key=lambda w: game_window_priority(w, client_mode=client_mode))


def foreground_handle():
    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = wintypes.HWND
    return user.GetForegroundWindow()


def resolve_target(selected: Window, available: list[Window], foreground: int | None) -> Window | None:
    """Reattach only to the selected title; prefer its current foreground instance."""
    matches = [window for window in available if window.title.strip().casefold() == selected.title.strip().casefold()]
    active = next((window for window in matches if window.handle == foreground), None)
    current = next((window for window in matches if window.handle == selected.handle), None)
    return active or current or (matches[0] if len(matches) == 1 else None)


def is_alive(window: Window) -> bool:
    if window is None or not getattr(window, "handle", None):
        return False
    user = ctypes.windll.user32
    return bool(user.IsWindow(wintypes.HWND(window.handle)))


def is_foreground(window: Window) -> bool:
    user = ctypes.windll.user32
    return foreground_handle() == window.handle and not user.IsIconic(wintypes.HWND(window.handle))


def activate(window: Window):
    """Called only after an explicit capture-button click, never by a timer."""
    user = ctypes.windll.user32
    handle = wintypes.HWND(window.handle)
    if not user.IsWindow(handle):
        raise ValueError("所选窗口已关闭，请刷新窗口列表")
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.SetForegroundWindow.argtypes = [wintypes.HWND]
    if user.IsIconic(handle):
        user.ShowWindow(handle, 9)  # SW_RESTORE
    user.SetForegroundWindow(handle)


def _visible_capture(window: Window, width: int, height: int) -> Image.Image:
    user = ctypes.windll.user32
    if not is_foreground(window):
        from .hotkeys import CAPTURE_HOTKEY
        raise ValueError(f"采集已暂停：请切回所选游戏窗口，按 {CAPTURE_HOTKEY} 截图")
    point = wintypes.POINT(0, 0)
    if not user.ClientToScreen(wintypes.HWND(window.handle), ctypes.byref(point)):
        raise ValueError("无法定位游戏画面，请刷新窗口列表后重试")
    # Wait for our compact advice window to finish hiding before reading pixels.
    try:
        ctypes.windll.dwmapi.DwmFlush()
    except (AttributeError, OSError):
        pass
    image = ImageGrab.grab(bbox=(point.x, point.y, point.x + width, point.y + height), all_screens=True)
    # A focus change during the grab can expose a different app in this rectangle.
    if not is_foreground(window):
        debug.record("capture.discarded", reason="foreground_changed_during_grab")
        raise ValueError("截图期间切出了游戏，已丢弃该画面；请在游戏前台重新采集")
    debug.record("capture.backend", backend="ImageGrab", size=list(image.size))
    return image


def capture_subrect(window: Window, rel_box: tuple[float, float, float, float]):
    """Fast foreground-only grab of a relative sub-rectangle (x0, y0, x1, y1). Returns (image, (w, h)) or (None, None)."""
    user = ctypes.windll.user32
    handle = wintypes.HWND(window.handle)
    if not user.IsWindow(handle) or user.IsIconic(handle) or not is_foreground(window):
        return None, None
    rect = wintypes.RECT()
    if not user.GetClientRect(handle, ctypes.byref(rect)) or rect.right <= 0 or rect.bottom <= 0:
        return None, None
    point = wintypes.POINT(0, 0)
    if not user.ClientToScreen(handle, ctypes.byref(point)):
        return None, None
    w, h = rect.right, rect.bottom
    rx0, ry0, rx1, ry1 = rel_box
    x0 = point.x + max(0, round(rx0 * w))
    y0 = point.y + max(0, round(ry0 * h))
    x1 = point.x + min(w, round(rx1 * w))
    y1 = point.y + min(h, round(ry1 * h))
    if x1 - x0 < 20 or y1 - y0 < 8:
        return None, None
    image = ImageGrab.grab(bbox=(x0, y0, x1, y1), all_screens=True)
    if not is_foreground(window):
        return None, None
    return image, (w, h)


def capture(window: Window, foreground_only=False) -> Image.Image:
    user, gdi = ctypes.windll.user32, ctypes.windll.gdi32
    handle = wintypes.HWND(window.handle)
    if not user.IsWindow(handle) or user.IsIconic(handle):
        raise ValueError("游戏窗口已关闭或最小化，请恢复窗口后重新选择")
    rect = wintypes.RECT()
    user.GetClientRect(handle, ctypes.byref(rect))
    width, height = rect.right, rect.bottom
    if not width or not height:
        raise ValueError("窗口没有可捕获的画面")
    if foreground_only:
        return _visible_capture(window, width, height)
    user.GetDC.restype = wintypes.HDC
    gdi.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi.CreateCompatibleDC.restype = wintypes.HDC
    gdi.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi.SelectObject.restype = wintypes.HGDIOBJ
    gdi.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi.DeleteDC.argtypes = [wintypes.HDC]
    gdi.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    user.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    source = user.GetDC(handle)
    target = gdi.CreateCompatibleDC(source)
    bitmap = gdi.CreateCompatibleBitmap(source, width, height)
    previous = gdi.SelectObject(target, bitmap)
    try:
        ok = user.PrintWindow(handle, target, 3)
        header = ctypes.create_string_buffer(40)
        import struct
        header.raw = struct.pack("IiiHHIIiiII", 40, width, -height, 1, 32, 0, width * height * 4, 0, 0, 0, 0)
        pixels = ctypes.create_string_buffer(width * height * 4)
        gdi.SelectObject(target, previous)
        read = gdi.GetDIBits(target, bitmap, 0, height, pixels, header, 0)
        if ok and read:
            image = Image.frombytes("RGB", (width, height), pixels.raw, "raw", "BGRX")
            if sum(ImageStat.Stat(image.resize((32, 18))).mean) > 10:
                debug.record("capture.backend", backend="PrintWindow", size=[width, height])
                return image
        debug.record("capture.backend_fallback", backend="PrintWindow", ok=bool(ok), read=read)
    finally:
        gdi.SelectObject(target, previous)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(target)
        user.ReleaseDC(handle, source)
    return _visible_capture(window, width, height)
