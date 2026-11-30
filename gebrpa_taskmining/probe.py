"""Какое окно сейчас активно: имя программы и заголовок. Больше ничего агент у системы не спрашивает."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Tuple


# ---------------------------------------------------------------- активное окно
def _windows() -> Tuple[str, str]:
    import ctypes
    from ctypes import wintypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    hwnd = user32.GetForegroundWindow()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    app = ""
    h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)):
            app = os.path.basename(path.value)
        kernel32.CloseHandle(h)
    return app, buf.value


_JXA = ("var se=Application('System Events');var p=se.processes.whose({frontmost:true})[0];"
        "var t='';try{t=p.windows[0].name()}catch(e){};JSON.stringify([p.name(),t])")


def _macos() -> Tuple[str, str]:
    out = subprocess.run(["osascript", "-l", "JavaScript", "-e", _JXA], capture_output=True, text=True, timeout=5)
    app, title = json.loads(out.stdout or '["",""]')
    return app, title or ""


def _linux() -> Tuple[str, str]:
    wid = subprocess.run(["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=5).stdout.strip()
    title = subprocess.run(["xdotool", "getwindowname", wid], capture_output=True, text=True, timeout=5).stdout.strip()
    pid = subprocess.run(["xdotool", "getwindowpid", wid], capture_output=True, text=True, timeout=5).stdout.strip()
    app = os.path.basename(os.readlink(f"/proc/{pid}/exe")) if pid else ""
    return app, title


def active_window() -> Tuple[str, str]:
    if sys.platform.startswith("win"):
        return _windows()
    if sys.platform == "darwin":
        return _macos()
    return _linux()
