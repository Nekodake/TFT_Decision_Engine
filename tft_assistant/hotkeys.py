"""Register Windows hotkeys on one thread and communicate with Tk/Qt via a queue."""
import ctypes
from ctypes import wintypes
import json
import os
import queue
import threading
import time

from . import diagnostics as debug
from .data import DATA, atomic_json


CAPTURE_HOTKEY = "F8"
QUICK_LOOKUP_HOTKEY = "F7"
HOTKEY_CONFIG_PATH = DATA / "config/hotkeys.json"

# Common preset labels -> (MOD_NOREPEAT | modifiers, virtual key)
HOTKEY_CHOICES = {
    "F6": (0x4000, 0x75),
    "F7": (0x4000, 0x76),
    "F8": (0x4000, 0x77),
    "F9": (0x4000, 0x78),
    "F10": (0x4000, 0x79),
    "F11": (0x4000, 0x7A),
    "Alt+X": (0x4001, 0x58),
    "Alt+Z": (0x4001, 0x5A),
    "Alt+Q": (0x4001, 0x51),
    "Alt+S": (0x4001, 0x53),
    "Ctrl+Alt+F8": (0x4003, 0x77),
}

_MOD_FLAGS = {
    "alt": 0x0001,
    "ctrl": 0x0002,
    "control": 0x0002,
    "shift": 0x0004,
}

# Canonical key name -> Windows Virtual-Key code
_KEY_TO_VK = {
    **{f"F{n}": 0x6F + n for n in range(1, 13)},
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
    **{f"Num{d}": 0x60 + d for d in range(10)},
    "Num*": 0x6A,
    "Num+": 0x6B,
    "Num-": 0x6D,
    "Num.": 0x6E,
    "Num/": 0x6F,
    "`": 0xC0,
    "~": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    "Tab": 0x09,
    "CapsLock": 0x14,
    "Space": 0x20,
    "PageUp": 0x21,
    "PageDown": 0x22,
    "End": 0x23,
    "Home": 0x24,
    "Left": 0x25,
    "Up": 0x26,
    "Right": 0x27,
    "Down": 0x28,
    "Insert": 0x2D,
    "Delete": 0x2E,
}

_KEY_ALIASES = {
    **{k.casefold(): k for k in _KEY_TO_VK},
    "grave": "`",
    "tilde": "`",
    "backquote": "`",
    "quoteleft": "`",
    "minus": "-",
    "equal": "=",
    "plus": "=",
    "bracketleft": "[",
    "bracketright": "]",
    "backslash": "\\",
    "semicolon": ";",
    "apostrophe": "'",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "pgup": "PageUp",
    "pgdn": "PageDown",
    "ins": "Insert",
    "del": "Delete",
    "caps": "CapsLock",
    "numpad0": "Num0",
    "numpad1": "Num1",
    "numpad2": "Num2",
    "numpad3": "Num3",
    "numpad4": "Num4",
    "numpad5": "Num5",
    "numpad6": "Num6",
    "numpad7": "Num7",
    "numpad8": "Num8",
    "numpad9": "Num9",
}
_KEY_ALIASES["~"] = "`"

_TFT_DEFAULT_SINGLE_KEYS = {
    "D": "刷新商店",
    "F": "购买经验",
    "E": "出售棋子",
    "W": "上下场",
    "Q": "查看其他棋盘",
    "R": "查看其他棋盘",
    "Space": "切回自己棋盘",
    "1": "切屏视角",
    "2": "切屏视角",
    "3": "切屏视角",
}

# RegisterHotKey ID -> (label, MOD_NOREPEAT | modifiers, virtual key, event)
_HOTKEYS = {
    1: (CAPTURE_HOTKEY, *HOTKEY_CHOICES[CAPTURE_HOTKEY], "capture"),
    2: (QUICK_LOOKUP_HOTKEY, *HOTKEY_CHOICES[QUICK_LOOKUP_HOTKEY], "quick_lookup"),
}
_MODIFIER_VKS = (0x10, 0x11, 0x12, 0x5B, 0x5C)  # Shift, Ctrl, Alt, LWin, RWin


_VK_TO_KEY = {vk: name for name, vk in _KEY_TO_VK.items() if name != "~"}


def vk_to_key_name(vk):
    """Map a Windows Virtual-Key code back to its canonical hotkey key name, or None."""
    try:
        return _VK_TO_KEY.get(int(vk))
    except (TypeError, ValueError):
        return None


def parse_hotkey(label):
    """Parse any user-entered hotkey string (e.g. 'F2', '`', 'Alt+1', 'Ctrl+Shift+X').

    Returns (canonical_label, MOD_NOREPEAT | modifiers, vk). Raises ValueError if invalid.
    """
    raw = str(label or "").strip()
    if not raw:
        raise ValueError("请输入或按下有效的快捷键")
    # Support literal '+' key as the final token (e.g. 'Num+' or 'Ctrl++')
    parts = [p.strip() for p in raw.split("+")]
    if len(parts) >= 2 and parts[-1] == "" and parts[-2] == "":
        parts = parts[:-2] + ["="]
    elif len(parts) >= 2 and parts[-1] == "" and parts[-2].casefold() == "num":
        parts = parts[:-2] + ["Num+"]
    parts = [p for p in parts if p]
    if not parts:
        raise ValueError("请输入或按下有效的快捷键")

    mod_bits = 0
    key_token = None
    for idx, token in enumerate(parts):
        low = token.casefold()
        if idx < len(parts) - 1:
            if low in _MOD_FLAGS:
                mod_bits |= _MOD_FLAGS[low]
            elif low in ("win", "meta", "super"):
                raise ValueError("不支持 Win 组合键，请改用 Ctrl / Alt / Shift 或功能键")
            else:
                raise ValueError(f"无法识别的修饰键：{token}")
        else:
            if low in _MOD_FLAGS or low in ("win", "meta", "super"):
                raise ValueError("快捷键不能只包含修饰键，请再按一个主键")
            key_token = token

    canon_key = _KEY_ALIASES.get(str(key_token or "").casefold())
    if not canon_key or canon_key not in _KEY_TO_VK:
        raise ValueError(f"不支持的按键：{key_token}（支持 F1~F12、字母、数字、小键盘及常见符号键）")

    prefix = []
    if mod_bits & 0x0002:
        prefix.append("Ctrl")
    if mod_bits & 0x0001:
        prefix.append("Alt")
    if mod_bits & 0x0004:
        prefix.append("Shift")
    canon_label = "+".join([*prefix, canon_key])
    return canon_label, 0x4000 | mod_bits, _KEY_TO_VK[canon_key]


def hotkey_conflict_warning(label):
    """Return a gentle warning string if a single-key hotkey collides with default TFT controls."""
    try:
        canon, mods, _ = parse_hotkey(label)
    except ValueError:
        return None
    if (mods & 0x0007) == 0 and canon in _TFT_DEFAULT_SINGLE_KEYS:
        return f"单键 {canon} 与云顶默认「{_TFT_DEFAULT_SINGLE_KEYS[canon]}」冲突，建议搭配 Alt/Ctrl 或改用 F6~F12 / `"
    return None


def load_hotkey_config(path=HOTKEY_CONFIG_PATH):
    cfg = {"capture": CAPTURE_HOTKEY, "quick_lookup": QUICK_LOOKUP_HOTKEY}
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            cap = saved.get("capture")
            ql = saved.get("quick_lookup")
            try:
                if cap:
                    cfg["capture"] = parse_hotkey(cap)[0]
            except ValueError:
                pass
            try:
                if ql:
                    cfg["quick_lookup"] = parse_hotkey(ql)[0]
            except ValueError:
                pass
            if cfg["capture"] == cfg["quick_lookup"]:
                cfg = {"capture": CAPTURE_HOTKEY, "quick_lookup": QUICK_LOOKUP_HOTKEY}
    except (OSError, ValueError, TypeError):
        pass
    return cfg


def save_hotkey_config(capture_key, quick_lookup_key, path=HOTKEY_CONFIG_PATH):
    cap_label, _, _ = parse_hotkey(capture_key)
    ql_label, _, _ = parse_hotkey(quick_lookup_key)
    if cap_label == ql_label:
        raise ValueError("两个功能的快捷键不能相同")
    cfg = {"capture": cap_label, "quick_lookup": ql_label}
    atomic_json(path, cfg)
    return cfg


def _build_bindings(bindings):
    if not bindings:
        return dict(_HOTKEYS)
    try:
        cap_label, cap_mods, cap_vk = parse_hotkey(bindings.get("capture", CAPTURE_HOTKEY))
    except ValueError:
        cap_label, cap_mods, cap_vk = parse_hotkey(CAPTURE_HOTKEY)
    try:
        ql_label, ql_mods, ql_vk = parse_hotkey(bindings.get("quick_lookup", QUICK_LOOKUP_HOTKEY))
    except ValueError:
        ql_label, ql_mods, ql_vk = parse_hotkey(QUICK_LOOKUP_HOTKEY)
    if ql_label == cap_label:
        fallback = QUICK_LOOKUP_HOTKEY if QUICK_LOOKUP_HOTKEY != cap_label else "Alt+X"
        ql_label, ql_mods, ql_vk = parse_hotkey(fallback)
    return {
        1: (cap_label, cap_mods, cap_vk, "capture"),
        2: (ql_label, ql_mods, ql_vk, "quick_lookup"),
    }


class CaptureHotkey:
    def __init__(self, bindings=None):
        self.bindings = _build_bindings(bindings)
        self.events = queue.Queue(maxsize=8)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="capture.hotkey", daemon=True)
        self.thread.start()

    def _notify(self, event):
        try:
            self.events.put_nowait(event)
        except queue.Full:
            debug.record("hotkey.skipped", reason="queue_full")

    @staticmethod
    def _key_down(user, vk):
        try:
            state = user.GetAsyncKeyState(vk)
        except Exception:
            return False
        return isinstance(state, int) and bool(state & 0x8000)

    def _modifiers_match(self, user, modifiers):
        req_alt = bool(modifiers & 0x0001)
        req_ctrl = bool(modifiers & 0x0002)
        req_shift = bool(modifiers & 0x0004)
        alt = self._key_down(user, 0x12)
        ctrl = self._key_down(user, 0x11)
        shift = self._key_down(user, 0x10)
        win = self._key_down(user, 0x5B) or self._key_down(user, 0x5C)
        return (alt == req_alt) and (ctrl == req_ctrl) and (shift == req_shift) and (not win)

    def _run(self):
        registered = {}
        try:
            user = ctypes.WinDLL("user32", use_last_error=True)
            user.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
            user.RegisterHotKey.restype = wintypes.BOOL
            user.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
            user.UnregisterHotKey.restype = wintypes.BOOL
            user.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                          wintypes.UINT, wintypes.UINT, wintypes.UINT]
            user.PeekMessageW.restype = wintypes.BOOL
            try:
                user.GetAsyncKeyState.argtypes = [ctypes.c_int]
                user.GetAsyncKeyState.restype = ctypes.c_short
                user.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
                user.AllowSetForegroundWindow.restype = wintypes.BOOL
            except Exception:
                pass
            for key_id, (label, modifiers, key, event) in self.bindings.items():
                prefix = "" if event == "capture" else event + "_"
                try:
                    code = None if user.RegisterHotKey(None, key_id, modifiers, key) else ctypes.get_last_error()
                except Exception as error:
                    code = str(error)
                if code is None:
                    registered[key_id] = (label, modifiers, key, event)
                    self._notify({"event": prefix + "registered"})
                    debug.record("hotkey.registered", hotkey=label)
                else:
                    self._notify({"event": prefix + "unavailable", "error": code})
                    debug.record("hotkey.unavailable", hotkey=label, error=code)
            if not registered:
                return
            message = wintypes.MSG()
            pid = os.getpid()
            was_down = {key_id: self._key_down(user, vk) for key_id, (_, _, vk, _) in registered.items()}
            pending_edge = {}
            last_fired = {}

            def emit(key_id, source):
                now_ts = time.monotonic()
                if now_ts - last_fired.get(key_id, 0.0) < 0.35:
                    return
                last_fired[key_id] = now_ts
                pending_edge.pop(key_id, None)
                label, _, _, event = registered[key_id]
                try:
                    user.AllowSetForegroundWindow(pid)
                except Exception:
                    pass
                self._notify({"event": event})
                debug.record("hotkey.pressed", hotkey=label, source=source)

            while not self.stop.is_set():
                while user.PeekMessageW(ctypes.byref(message), None, 0x0312, 0x0312, 1):
                    if message.wParam in registered:
                        was_down[message.wParam] = True
                        emit(message.wParam, "wm_hotkey")
                now_ts = time.monotonic()
                for key_id, (_, modifiers, vk, _) in registered.items():
                    down = self._key_down(user, vk)
                    mods_ok = self._modifiers_match(user, modifiers)
                    if down and not was_down.get(key_id) and mods_ok:
                        if now_ts - last_fired.get(key_id, 0.0) >= 0.35:
                            pending_edge[key_id] = now_ts
                    elif not down:
                        if key_id in pending_edge and mods_ok:
                            emit(key_id, "async_key")
                        pending_edge.pop(key_id, None)
                    elif key_id in pending_edge and now_ts - pending_edge[key_id] >= 0.035:
                        emit(key_id, "async_key")
                    was_down[key_id] = down
                self.stop.wait(0.035)
        except Exception as error:
            self._notify({"event": "unavailable", "error": str(error)})
            self._notify({"event": "quick_lookup_unavailable", "error": str(error)})
            debug.record("hotkey.failed", error=str(error))
        finally:
            for key_id, (label, _, _, _) in registered.items():
                try:
                    if user.UnregisterHotKey(None, key_id):
                        debug.record("hotkey.unregistered", hotkey=label)
                    else:
                        debug.record("hotkey.unregister_failed", hotkey=label, error=ctypes.get_last_error())
                except Exception as error:
                    debug.record("hotkey.unregister_failed", hotkey=label, error=str(error))

    def close(self):
        self.stop.set()
        self.thread.join(timeout=0.5)
