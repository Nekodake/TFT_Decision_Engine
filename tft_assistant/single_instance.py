"""Windows single-instance guard (named mutex + bring existing main window to front)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os


ERROR_ALREADY_EXISTS = 183
DEFAULT_MUTEX_NAME = "Local\\TDE_TFTDecisionEngine_SingleInstance_v1"


class SingleInstanceGuard:
    """Ensure only one TDE desktop instance runs per Windows user session."""

    def __init__(self, name: str = DEFAULT_MUTEX_NAME):
        self.name = name
        self._handle = None

    def acquire(self) -> bool:
        if self._handle:
            return True
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = kernel32.CreateMutexW(None, False, self.name)
            err = ctypes.get_last_error()
            if not handle:
                return True
            if err == ERROR_ALREADY_EXISTS:
                kernel32.CloseHandle(handle)
                return False
            self._handle = handle
            return True
        except Exception:
            return True

    def release(self):
        if not self._handle:
            return
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(self._handle)
        except Exception:
            pass
        self._handle = None


def activate_existing_window(title_prefix: str = "云顶决策助手") -> bool:
    """Restore and focus an existing TDE main window belonging to another process."""
    try:
        user = ctypes.WinDLL("user32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        own_pid = os.getpid()
        found_hwnd = None

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd, _lparam):
            nonlocal found_hwnd
            length = user.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user.GetWindowTextW(hwnd, buf, length + 1)
            if not buf.value.startswith(title_prefix):
                return True
            pid = wintypes.DWORD(0)
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value and pid.value != own_pid:
                found_hwnd = hwnd
                return False
            return True

        user.EnumWindows(WNDENUMPROC(callback), 0)
        if not found_hwnd:
            return False

        # Unhide if minimized to tray (SW_SHOW=5), then restore & raise to foreground.
        user.ShowWindow(found_hwnd, 5)  # SW_SHOW
        user.ShowWindow(found_hwnd, 9)  # SW_RESTORE
        fg = user.GetForegroundWindow()
        cur_tid = kernel.GetCurrentThreadId()
        fg_tid = user.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = bool(fg_tid and fg_tid != cur_tid and user.AttachThreadInput(fg_tid, cur_tid, True))
        try:
            user.BringWindowToTop(found_hwnd)
            user.SetForegroundWindow(found_hwnd)
        finally:
            if attached:
                user.AttachThreadInput(fg_tid, cur_tid, False)
        return True
    except Exception:
        return False
