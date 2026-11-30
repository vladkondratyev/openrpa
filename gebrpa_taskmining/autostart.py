"""Автозапуск агента при входе пользователя: Планировщик заданий Windows, LaunchAgent macOS, systemd --user Linux."""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import List
from xml.sax.saxutils import escape

TASK = "GebRPA Task Mining"
WORKDIR = str(Path(__file__).resolve().parent.parent)  # чтобы работал «python -m gebrpa_taskmining»
LABEL = "ru.gebrpa.taskmining"


def command(folder: Path, window: bool = False) -> List[str]:
    exe = sys.executable
    if sys.platform.startswith("win") and window:
        exe = str(Path(exe).with_name("pythonw.exe"))  # без чёрного окна консоли
    target = sys.argv[0] if sys.argv and sys.argv[0].endswith(".pyz") else "-m"
    cmd = [exe, os.path.abspath(target)] if target != "-m" else [exe, "-m", "gebrpa_taskmining"]
    return cmd + ["--dir", str(folder), "run"] + (["--window"] if window else [])


def plist(cmd: List[str]) -> str:
    args = "".join(f"<string>{escape(a)}</string>" for a in cmd)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>{LABEL}</string>
<key>ProgramArguments</key><array>{args}</array><key>WorkingDirectory</key><string>{escape(WORKDIR)}</string><key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
</dict></plist>
"""


def unit(cmd: List[str]) -> str:
    return f"""[Unit]
Description=GebRPA Task Mining

[Service]
WorkingDirectory={WORKDIR}
ExecStart={' '.join(shlex.quote(a) for a in cmd)}
Restart=on-failure

[Install]
WantedBy=default.target
"""


def autostart(action: str, folder: Path, window: bool = False, home: Path = Path.home(), dry: bool = False) -> str:
    cmd = command(folder, window)
    if sys.platform.startswith("win"):
        line = subprocess.list2cmdline(cmd)
        if action == "show":
            return f'schtasks /Create /F /SC ONLOGON /TN "{TASK}" /TR "{line}"'
        args = (["schtasks", "/Create", "/F", "/SC", "ONLOGON", "/TN", TASK, "/TR", line] if action == "install"
                else ["schtasks", "/Delete", "/F", "/TN", TASK])
        if not dry:
            subprocess.run(args, check=True)
        return f"Задание «{TASK}»: {'создано' if action == 'install' else 'удалено'}"
    if sys.platform == "darwin":
        path = home / "Library/LaunchAgents" / f"{LABEL}.plist"
        if action == "show":
            return plist(cmd)
        if action == "install":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(plist(cmd))
            if not dry:
                subprocess.run(["launchctl", "load", "-w", str(path)], check=False)
            return f"Автозапуск установлен: {path}"
        if not dry:
            subprocess.run(["launchctl", "unload", "-w", str(path)], check=False)
        path.unlink(missing_ok=True)
        return "Автозапуск удалён"
    path = home / ".config/systemd/user/gebrpa-taskmining.service"
    if action == "show":
        return unit(cmd)
    if action == "install":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(unit(cmd))
        if not dry:
            subprocess.run(["systemctl", "--user", "enable", "--now", "gebrpa-taskmining"], check=False)
        return f"Автозапуск установлен: {path}"
    if not dry:
        subprocess.run(["systemctl", "--user", "disable", "--now", "gebrpa-taskmining"], check=False)
    path.unlink(missing_ok=True)
    return "Автозапуск удалён"
