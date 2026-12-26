"""Windows per-user autostart registry helper (zero admin privileges required)."""
from __future__ import annotations

from pathlib import Path
import sys


RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "TFTDecisionEngine"


def build_autostart_command(*, minimized: bool = True) -> str:
    """Return the quoted command line registered for Windows startup."""
    flag = " --minimized" if minimized else ""
    if getattr(sys, "frozen", False):
        exe = str(Path(sys.executable).resolve())
        return f'"{exe}"{flag}'
    py_exe = Path(sys.executable).resolve()
    pyw = py_exe.with_name("pythonw.exe")
    runner = str(pyw if pyw.is_file() else py_exe)
    entry = str((Path(__file__).resolve().parent.parent / "app.py").resolve())
    return f'"{runner}" "{entry}"{flag}'


def is_autostart_enabled(value_name: str = RUN_VALUE_NAME) -> bool:
    """Return True if the per-user Windows Run entry exists."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, value_name)
            return bool(str(val or "").strip())
    except OSError:
        return False


def set_autostart_enabled(enabled: bool, *, minimized: bool = True, value_name: str = RUN_VALUE_NAME) -> bool:
    """Enable or disable Windows startup launch via HKCU Run key (no UAC needed)."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH) as key:
            if enabled:
                cmd = build_autostart_command(minimized=minimized)
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, cmd)
                return True
            try:
                winreg.DeleteValue(key, value_name)
            except FileNotFoundError:
                pass
            return True
    except OSError:
        return False


def sync_autostart_entry(enabled: bool, *, minimized: bool = True) -> bool:
    """Keep the HKCU Run path fresh when a portable installation folder is moved or upgraded."""
    if not enabled:
        return True
    return set_autostart_enabled(True, minimized=minimized)
