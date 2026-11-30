"""Сбор, локальный журнал и отправка. Только стандартная библиотека Python — никаких сторонних пакетов."""
from __future__ import annotations

import datetime as dt
import getpass
import json
import os
import secrets
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import __version__
from .privacy import Policy, pseudonym, to_contract
from .probe import active_window

IDLE_AFTER = 300  # простой больше 5 минут обрывает интервал


def default_dir() -> Path:
    if os.environ.get("GEBRPA_TM_DIR"):
        return Path(os.environ["GEBRPA_TM_DIR"])
    if sys.platform.startswith("win"):
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "GebRPA-TaskMining"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/GebRPA-TaskMining"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "gebrpa-taskmining"


def login() -> str:
    user = os.environ.get("USERDOMAIN", "") + "\\" + getpass.getuser() if os.environ.get("USERDOMAIN") else getpass.getuser()
    return user or socket.gethostname()


def machine_policy_path() -> Path:
    """Политика организации на машине: её кладёт администратор (GPO, MDM), пользователь не может ослабить."""
    if os.environ.get("GEBRPA_TM_POLICY"):
        return Path(os.environ["GEBRPA_TM_POLICY"])
    if sys.platform.startswith("win"):
        return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "GebRPA-TaskMining" / "policy.json"
    if sys.platform == "darwin":
        return Path("/Library/Application Support/GebRPA-TaskMining/policy.json")
    return Path("/etc/gebrpa-taskmining/policy.json")


MANAGED_KEYS = ("server", "token", "salt", "policy", "actions", "upload_every", "keep_local_days")


# ---------------------------------------------------------------- настройки
class Config:
    """config.json в папке агента. Сотрудник и служба ИБ могут открыть его в блокноте.
    Если на машине есть политика организации (policy.json), её поля главнее пользовательских."""

    def __init__(self, folder: Optional[Path] = None) -> None:
        self.dir = Path(folder or default_dir())
        self.path = self.dir / "config.json"
        self.data: Dict[str, Any] = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        self.managed = False
        mp = machine_policy_path()
        if mp.exists():
            org = json.loads(mp.read_text("utf-8"))
            self.managed = True
            if not self.data:  # первый запуск у пользователя: согласие получено письменно, по политике организации
                self.data = {"salt": org.get("salt") or secrets.token_hex(32),
                             "salt_source": "organization" if org.get("salt") else "random",
                             "interval": 2, "consent": {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                                                        "mode": "организация (policy.json)"}}
            self.data.update({k: org[k] for k in MANAGED_KEYS if k in org and k != "salt"})
            if org.get("salt"):
                self.data["salt"], self.data["salt_source"] = org["salt"], "organization"
            if not self.path.exists():
                self.save()

    @property
    def policy(self) -> Policy:
        return Policy.from_dict(self.data.get("policy", {}))

    @property
    def user(self) -> str:
        return pseudonym(login(), self.data["salt"])

    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")
        try:
            os.chmod(self.path, 0o600)  # внутри токен
        except OSError:
            pass

    @classmethod
    def create(cls, folder: Optional[Path], server: str, token: str, salt: Optional[str], policy: Policy,
               upload_every: int = 300, keep_local_days: int = 7, actions: bool = False) -> "Config":
        c = cls(folder)
        c.data = {"server": server.rstrip("/"), "token": token,
                  # соль от ИБ — позволяет по запросу сотрудника найти его псевдоним; случайная — не позволяет никому
                  "salt": salt or secrets.token_hex(32), "salt_source": "organization" if salt else "random",
                  "policy": policy.to_dict(), "interval": 2, "upload_every": upload_every,
                  "keep_local_days": keep_local_days, "actions": bool(actions),
                  "consent": {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}}
        c.save()
        return c


# ---------------------------------------------------------------- сбор
class Collector:
    """Раз в interval секунд спрашивает активное окно; соседние одинаковые замеры склеивает в интервал."""

    def __init__(self, user: str, policy: Optional[Policy] = None,
                 probe: Callable[[], Tuple[str, str]] = active_window, clock: Callable[[], float] = time.time,
                 idle_after: float = IDLE_AFTER, paused: Callable[[], bool] = lambda: False) -> None:
        self.user, self.policy, self.probe, self.clock = user, policy or Policy(), probe, clock
        self.idle_after, self.paused = idle_after, paused
        self.current: Optional[Tuple[str, str]] = None
        self.started = 0.0
        self.last_seen = 0.0
        self.events: List[Dict[str, Any]] = []

    def tick(self) -> None:
        now = self.clock()
        step = None
        if not self.paused() and self.policy.in_work_time(dt.datetime.fromtimestamp(now)):
            try:
                app, title = self.probe()
            except Exception:
                app, title = "", ""
            step = self.policy.step(app, title)
        key = (step["app"], step["title"]) if step else None
        gap = now - self.last_seen > self.idle_after
        if self.current is not None and (key != self.current or gap):
            self._close(self.last_seen if gap else now)
        if self.current is None and key is not None:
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

    def add_action(self, event: Dict[str, Any]) -> None:
        self.events.append({"user": self.user, **event})


# ---------------------------------------------------------------- локальный журнал
class Journal:
    """Всё, что будет отправлено, сначала пишется сюда (outbox.jsonl), отправленное — в sent/ДАТА.jsonl.
    Сотрудник видит ровно то, что ушло на сервер: gebrpa-taskmining show."""

    def __init__(self, folder: Path, keep_days: int = 7) -> None:
        self.dir, self.keep_days = folder, keep_days
        self.outbox = folder / "outbox.jsonl"
        self.sent_dir = folder / "sent"

    def add(self, events: List[Dict[str, Any]]) -> None:
        if not events:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        with self.outbox.open("a", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(to_contract(e), ensure_ascii=False) + "\n")

    def pending(self) -> List[Dict[str, Any]]:
        if not self.outbox.exists():
            return []
        return [json.loads(line) for line in self.outbox.read_text("utf-8").splitlines() if line.strip()]

    def mark_sent(self, events: List[Dict[str, Any]]) -> None:
        self.sent_dir.mkdir(parents=True, exist_ok=True)
        with (self.sent_dir / f"{dt.date.today().isoformat()}.jsonl").open("a", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        self.outbox.unlink(missing_ok=True)
        self.cleanup()

    def cleanup(self) -> None:
        if not self.sent_dir.exists():
            return
        limit = dt.date.today() - dt.timedelta(days=self.keep_days)
        for p in self.sent_dir.glob("*.jsonl"):
            try:
                if dt.date.fromisoformat(p.stem) < limit:
                    p.unlink()
            except ValueError:
                pass

    def recent(self, n: int = 30) -> List[Tuple[str, Dict[str, Any]]]:
        rows: List[Tuple[str, Dict[str, Any]]] = []
        if self.sent_dir.exists():
            for p in sorted(self.sent_dir.glob("*.jsonl")):
                rows += [("отправлено", json.loads(x)) for x in p.read_text("utf-8").splitlines() if x.strip()]
        rows += [("ждёт отправки", e) for e in self.pending()]
        return rows[-n:]

    def wipe(self) -> None:
        self.outbox.unlink(missing_ok=True)
        if self.sent_dir.exists():
            for p in self.sent_dir.glob("*.jsonl"):
                p.unlink()


# ---------------------------------------------------------------- пауза
def pause_file(folder: Path) -> Path:
    return folder / "paused_until"


def is_paused(folder: Path) -> bool:
    p = pause_file(folder)
    try:
        return p.exists() and float(p.read_text().strip() or 0) > time.time()
    except ValueError:
        return False


def pause(folder: Path, minutes: float) -> float:
    folder.mkdir(parents=True, exist_ok=True)
    until = time.time() + minutes * 60
    pause_file(folder).write_text(str(until))
    return until


def resume(folder: Path) -> None:
    pause_file(folder).unlink(missing_ok=True)


# ---------------------------------------------------------------- сеть
def request(cfg: Config, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    rq = urllib.request.Request(cfg.data["server"] + path, data=data, method=method, headers={
        "Authorization": f"Bearer {cfg.data['token']}", "Content-Type": "application/json",
        "User-Agent": f"gebrpa-taskmining/{__version__}"})
    with urllib.request.urlopen(rq, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def upload(cfg: Config, journal: Journal) -> int:
    events = journal.pending()
    if not events:
        return 0
    request(cfg, "POST", "/api/discovery/events", {"events": events[-20000:]})
    journal.mark_sent(events)
    return len(events)


def forget(cfg: Config) -> int:
    """Удалить всё о себе: на сервере (по псевдониму) и локально."""
    n = int(request(cfg, "POST", "/api/discovery/forget", {"user": cfg.user}).get("deleted", 0))
    Journal(cfg.dir).wipe()
    return n


def run(cfg: Config, once: bool = False, stop: Any = None) -> int:
    """stop — threading.Event: остановить сбор (из окна агента)."""
    pol = cfg.policy
    journal = Journal(cfg.dir, int(cfg.data.get("keep_local_days", 7)))
    print(f"GebRPA Task Mining {__version__}. Записывается только активная программа и замаскированный заголовок окна "
          f"(режим «{pol.title_mode}»), в рабочие часы {pol.work_hours}.\n"
          + ("Щелчки — только тип и подпись элемента, без значений полей. " if cfg.data.get("actions") else "Щелчки не собираются. ")
          + f"Клавиши, экран, буфер обмена и содержимое документов не собираются. Ваш псевдоним: {cfg.user}.\n"
          f"Что отправлено — gebrpa-taskmining show; пауза — gebrpa-taskmining pause 60; остановить — Ctrl+C.",
          flush=True)
    col = Collector(cfg.user, pol, paused=lambda: is_paused(cfg.dir))
    watcher = None
    if cfg.data.get("actions"):
        try:
            from .actions import ActionWatcher, make_probe
            watcher = ActionWatcher(make_probe(), pol, current=lambda: col.current, emit=col.add_action)
            print("Режим действий: роль и подпись элемента, по которому щёлкнули (без значений полей).", flush=True)
        except Exception as exc:
            print(f"Режим действий недоступен ({exc}) — собираются только окна.", file=sys.stderr, flush=True)
    every, interval = float(cfg.data.get("upload_every", 300)), float(cfg.data.get("interval", 2))
    last = time.time()
    try:
        while stop is None or not stop.is_set():
            col.tick()
            if watcher is not None:  # кнопку мыши опрашиваем чаще, окно — раз в interval
                until = time.time() + interval
                while time.time() < until and not (stop is not None and stop.is_set()):
                    watcher.poll()
                    time.sleep(0.08)
            if time.time() - last >= every or once:
                journal.add(col.flush())
                try:
                    upload(cfg, journal)
                except (urllib.error.URLError, OSError) as exc:
                    print(f"Сервер недоступен ({exc}); события подождут в {journal.outbox}", file=sys.stderr)
                last = time.time()
                if once:
                    return 0
            if watcher is None:
                if stop is not None:
                    stop.wait(interval)
                else:
                    time.sleep(interval)
        raise KeyboardInterrupt
    except KeyboardInterrupt:
        col._close(time.time())
        journal.add(col.flush())
        try:
            upload(cfg, journal)
        except Exception:
            pass
    return 0
