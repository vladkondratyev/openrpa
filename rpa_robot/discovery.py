"""Поиск процессов для автоматизации (task mining): агент на рабочем месте сотрудника.

  python -m rpa_robot discover --server https://rpa.company.ru --token … --user anna --consent

Что собирается: раз в 2 секунды — активное приложение и заголовок его окна. Заголовок маскируется
на месте, до отправки: цифры → #, адреса почты, телефоны, длинные коды → *. Нажатия клавиш, щелчки,
содержимое экрана и буфера обмена НЕ собираются. Раз в минуту события уходят на оркестратор
(/api/discovery/events), там хранятся RPA_DISCOVERY_DAYS дней (по умолчанию 30) и анализируются.

Это сбор данных о работе сотрудника: до запуска нужно его письменное согласие или иное основание
по трудовому законодательству и 152-ФЗ. Без флага --consent агент не запускается.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

_MASKS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "*@*"),                       # почта
    (re.compile(r"\+?\d[\d\s()\-]{8,}\d"), "#"),                             # телефоны, счета, ИНН
    (re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{20,}\b"), "*"),             # GUID
    (re.compile(r"(?<!\w)\d+(?:[.,:/-]\d+)*(?!\w)"), "#"),                    # числа, даты, суммы (не «1С»)
    (re.compile(r"\b[A-Za-zА-Яа-яЁё]{2,}\d[\w-]*\b"), "*"),                  # коды вида INV10231
]


def mask_title(title: str) -> str:
    t = str(title or "")
    for rx, repl in _MASKS:
        t = rx.sub(repl, t)
    t = re.sub(r"(#\s*){2,}", "# ", t)
    return re.sub(r"\s{2,}", " ", t).strip()[:200]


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


# ---------------------------------------------------------------- сбор
class Collector:
    def __init__(self, user: str, probe: Callable[[], Tuple[str, str]] = active_window,
                 clock: Callable[[], float] = time.time, idle_after: float = 300) -> None:
        self.user, self.probe, self.clock, self.idle_after = user, probe, clock, idle_after
        self.current: Optional[Tuple[str, str]] = None
        self.started = 0.0
        self.last_seen = 0.0
        self.events: List[Dict[str, Any]] = []

    def tick(self) -> None:
        now = self.clock()
        try:
            app, title = self.probe()
        except Exception:
            app, title = "", ""
        key = (app or "?", mask_title(title))
        if self.current is not None and (key != self.current or now - self.last_seen > self.idle_after):
            self._close(self.last_seen if now - self.last_seen > self.idle_after else now)
        if self.current is None:
            self.current, self.started = key, now
        self.last_seen = now

    def _close(self, end: float) -> None:
        if self.current is not None and end - self.started >= 1:
            self.events.append({"user": self.user, "ts": round(self.started, 1), "duration": round(end - self.started, 1),
                                "app": self.current[0], "title": self.current[1]})
        self.current = None

    def flush(self) -> List[Dict[str, Any]]:
        out, self.events = self.events, []
        return out


def run(server: str, token: str, user: str, interval: float = 2.0, upload_every: float = 60.0) -> int:
    print("Сбор данных для поиска процессов: активное приложение и замаскированный заголовок окна.\n"
          "Клавиши, щелчки, экран и буфер обмена не собираются. Остановить — Ctrl+C.", flush=True)
    col = Collector(user)
    http = httpx.Client(base_url=server.rstrip("/"), headers={"Authorization": f"Bearer {token}"}, timeout=30)
    pending: List[Dict[str, Any]] = []
    last_upload = time.time()
    try:
        while True:
            col.tick()
            if time.time() - last_upload >= upload_every:
                pending += col.flush()
                if pending:
                    try:
                        http.post("/api/discovery/events", json={"events": pending}).raise_for_status()
                        pending = []
                    except Exception as exc:
                        print(f"Оркестратор недоступен ({exc}), события подождут", file=sys.stderr)
                        pending = pending[-20000:]
                last_upload = time.time()
            time.sleep(interval)
    except KeyboardInterrupt:
        col._close(time.time())
        pending += col.flush()
        if pending:
            try:
                http.post("/api/discovery/events", json={"events": pending})
            except Exception:
                pass
    return 0
