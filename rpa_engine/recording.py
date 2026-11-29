"""Видеозапись запусков.

Настройки процесса (definition.settings):
  record_video: "off" (по умолчанию) | "on_failure" — приложить видео только к неудачному запуску | "always"
  record_screen: true — писать ещё и весь экран (окна, Citrix, RDP) через ffmpeg; без него пишутся
                 только страницы браузера из веб-блоков (Playwright).

Видео копятся во временной папке и после завершения прикладываются к запуску как файлы
(видна в карточке запуска) — или удаляются, если запуск успешен, а режим «только при ошибке».
Ограничение размера одного файла — RPA_VIDEO_MAX_MB (по умолчанию 100).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, List, Optional, Tuple

MODES = ("off", "on_failure", "always")
WEB_VIDEO_SIZE = {"width": 1280, "height": 720}


def mode(ctx: Any) -> str:
    value = str((getattr(ctx, "settings", None) or {}).get("record_video") or "off")
    return value if value in MODES else "off"


class Recordings:
    """Видео одного запуска: временная папка и список готовых файлов."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="gebrpa-video-"))
        self.files: List[Tuple[str, Path, str, Optional[str]]] = []  # имя, путь, content-type, блок
        self.screen: Optional["ScreenRecorder"] = None

    def add(self, name: str, path: Path, content_type: str, node: Optional[str]) -> None:
        if path.exists() and path.stat().st_size > 0:
            self.files.append((name, path, content_type, node))


def get(ctx: Any) -> Optional[Recordings]:
    if mode(ctx) == "off":
        return None
    rec = ctx.resources.get("_recordings")
    if rec is None:
        rec = ctx.resources["_recordings"] = Recordings()
    return rec


# ---------------------------------------------------------------- браузер
def browser_context_options(ctx: Any) -> dict:
    rec = get(ctx)
    if rec is None:
        return {}
    return {"record_video_dir": str(rec.dir / "web"), "record_video_size": WEB_VIDEO_SIZE}


def collect_browser(ctx: Any, context: Any) -> None:
    """Вызывать перед закрытием браузера: закрывает контекст (Playwright дописывает видео) и запоминает файлы."""
    rec = ctx.resources.get("_recordings")
    if rec is None:
        return
    videos = [p.video for p in context.pages if p.video]
    try:
        context.close()
    except Exception:
        pass
    for i, v in enumerate(videos, 1):
        try:
            path = Path(v.path())
        except Exception:
            continue
        n = sum(1 for f in rec.files if f[0].startswith("browser")) + 1
        rec.add(f"browser-{n}.webm", path, "video/webm", getattr(ctx, "current_node", None))


# ---------------------------------------------------------------- экран
def ffmpeg_path() -> Optional[str]:
    env = os.environ.get("RPA_FFMPEG")
    if env:
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _mac_screen_index(ffmpeg: str) -> str:
    out = subprocess.run([ffmpeg, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                         capture_output=True, text=True, timeout=15).stderr
    m = re.search(r"\[(\d+)\] Capture screen 0", out)
    return m.group(1) if m else "1"


def screen_command(ffmpeg: str, out: Path, platform: str = sys.platform, fps: int = 8,
                   display: Optional[str] = None) -> List[str]:
    if platform.startswith("win"):
        src = ["-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", "1", "-i", "desktop"]
    elif platform == "darwin":
        src = ["-f", "avfoundation", "-capture_cursor", "1", "-framerate", str(fps), "-i",
               f"{_mac_screen_index(ffmpeg)}:none"]
    else:
        src = ["-f", "x11grab", "-framerate", str(fps), "-draw_mouse", "1", "-i",
               display or os.environ.get("DISPLAY", ":0")]
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *src,
            "-vf", "scale='min(1600,iw)':-2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "32",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]


class ScreenRecorder:
    def __init__(self, out: Path) -> None:
        self.out = out
        self.proc: Optional[subprocess.Popen] = None
        self.error = ""

    def start(self) -> bool:
        ffmpeg = ffmpeg_path()
        if not ffmpeg:
            self.error = "ffmpeg не найден: установите его или укажите RPA_FFMPEG"
            return False
        try:
            self.proc = subprocess.Popen(screen_command(ffmpeg, self.out), stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except OSError as exc:
            self.error = str(exc)
            return False
        threading.Timer(2.0, self._check).start()
        return True

    def _check(self) -> None:
        if self.proc and self.proc.poll() is not None:
            self.error = (self.proc.stderr.read() or b"").decode(errors="replace")[-400:]

    def stop(self) -> None:
        if not self.proc or self.proc.poll() is not None:
            return
        try:
            self.proc.stdin.write(b"q")  # ffmpeg корректно дописывает файл
            self.proc.stdin.flush()
            self.proc.wait(timeout=15)
        except Exception:
            self.proc.kill()


def start_screen(ctx: Any) -> None:
    rec = get(ctx)
    if rec is None or not (ctx.settings or {}).get("record_screen"):
        return
    recorder = ScreenRecorder(rec.dir / "screen.mp4")
    if recorder.start():
        rec.screen = recorder
    else:
        ctx.log(f"Запись экрана не началась: {recorder.error}", "warning")


# ---------------------------------------------------------------- итог
def finalize(ctx: Any, status: str) -> None:
    rec = ctx.resources.pop("_recordings", None)
    if rec is None:
        return
    try:
        if rec.screen is not None:
            rec.screen.stop()
            if rec.screen.error:
                ctx.log(f"Запись экрана прервалась: {rec.screen.error.strip()}", "warning")
            rec.add("screen.mp4", rec.screen.out, "video/mp4", None)
        keep = mode(ctx) == "always" or (mode(ctx) == "on_failure" and status != "success")
        if not keep:
            return
        limit = float(os.environ.get("RPA_VIDEO_MAX_MB", "100")) * 1024 * 1024
        for name, path, ctype, node in rec.files:
            size = path.stat().st_size
            if size > limit:
                ctx.log(f"Видео {name} ({size / 1048576:.0f} МБ) больше RPA_VIDEO_MAX_MB — не приложено", "warning")
                continue
            saved, ctx.current_node = ctx.current_node, node
            try:
                ctx.add_artifact(name, path.read_bytes(), ctype)
            finally:
                ctx.current_node = saved
    finally:
        shutil.rmtree(rec.dir, ignore_errors=True)
