"""Наблюдаемость: метрики Prometheus (/metrics) и отправка журнала аудита в SIEM.

Метрики — текстовый формат Prometheus 0.0.4, без внешних библиотек. Доступ:
  RPA_METRICS_TOKEN=...   отдельный токен для Prometheus (Authorization: Bearer ...);
  без него /metrics доступен с любым токеном с ролью «наблюдатель» и выше.

SIEM — каждое событие аудита (вход, неудачный вход, изменения процессов, выдача секретов роботу…)
уходит в syslog (RFC 5424) сразу после записи:
  RPA_SIEM_URL=udp://siem.corp.local:514 | tcp://siem:514 | tls://siem:6514
  RPA_SIEM_FORMAT=cef (по умолчанию; ArcSight, MaxPatrol SIEM, KUMA, QRadar) | json (Splunk, ELK, Wazuh)
  RPA_SIEM_CA=/путь/к/ca.pem — свой удостоверяющий центр для tls://
Отправка идёт из фонового потока через очередь: недоступный SIEM не тормозит API, события
копятся в очереди (до 10 000) и уходят после восстановления связи.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import queue
import socket
import ssl
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from . import services
from .models import AuditLog, HumanTask, Job, Process, QueueItem, Robot, WorkQueue, get_session, utcnow

log = logging.getLogger("rpa.observability")
router = APIRouter()
HOSTNAME = socket.gethostname()


# ================================================================ Prometheus
def _esc(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class Metrics:
    def __init__(self) -> None:
        self.lines: List[str] = []
        self._declared: set = set()

    def add(self, name: str, kind: str, help_: str, value: float, labels: Optional[Dict[str, Any]] = None) -> None:
        if name not in self._declared:
            self._declared.add(name)
            self.lines += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}"]
        lab = ""
        if labels:
            lab = "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in labels.items()) + "}"
        num = repr(float(value)) if isinstance(value, float) else str(int(value))
        self.lines.append(f"{name}{lab} {num}")

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def collect(db: Session) -> str:
    m = Metrics()
    m.add("gebrpa_info", "gauge", "Версия оркестратора GebRPA", 1, {"version": services.VERSION})

    for status, n in db.execute(select(Job.status, func.count()).group_by(Job.status)):
        m.add("gebrpa_jobs", "gauge", "Запуски по статусу (все, что хранятся в базе)", n, {"status": status})
    since = utcnow() - dt.timedelta(hours=24)
    rows = db.execute(select(Job.process_name, Job.status, func.count())
                      .where(Job.finished_at >= since).group_by(Job.process_name, Job.status))
    for name, status, n in rows:
        m.add("gebrpa_jobs_finished_24h", "gauge", "Завершённые за 24 часа запуски по процессу и итогу", n,
              {"process": name, "status": status})
    durations: Dict[str, Tuple[float, int]] = {}
    for name, started, finished in db.execute(select(Job.process_name, Job.started_at, Job.finished_at)
                                              .where(Job.finished_at >= since, Job.started_at.isnot(None))):
        total, cnt = durations.get(name, (0.0, 0))
        durations[name] = (total + max(0.0, (finished - started).total_seconds()), cnt + 1)
    for name, (total, cnt) in sorted(durations.items()):
        m.add("gebrpa_job_duration_seconds_sum", "gauge", "Суммарная длительность запусков за 24 часа, секунд",
              round(total, 3), {"process": name})
        m.add("gebrpa_job_duration_seconds_count", "gauge", "Число запусков с известной длительностью за 24 часа",
              cnt, {"process": name})
    oldest = db.execute(select(func.min(Job.created_at)).where(Job.status == "queued")).scalar()
    m.add("gebrpa_job_queue_wait_seconds", "gauge", "Сколько ждёт самый старый запуск в очереди, секунд",
          round((utcnow() - oldest).total_seconds(), 1) if oldest else 0.0)

    robots = db.execute(select(Robot)).scalars().all()
    states = {"online": 0, "busy": 0, "offline": 0}
    for r in robots:
        online = services.robot_online(r)
        state = "offline" if not online else ("busy" if r.current_job_id else "online")
        states[state] += 1
        m.add("gebrpa_robot_up", "gauge", "Робот на связи (1) или нет (0)", 1 if online else 0,
              {"robot": r.name, "os": r.os or ""})
    for state, n in states.items():
        m.add("gebrpa_robots", "gauge", "Роботы по состоянию: online — свободен, busy — выполняет запуск", n,
              {"state": state})

    queues = {q.id: q for q in db.execute(select(WorkQueue)).scalars()}
    for qid, status, n in db.execute(select(QueueItem.queue_id, QueueItem.status, func.count())
                                     .group_by(QueueItem.queue_id, QueueItem.status)):
        if qid in queues:
            m.add("gebrpa_queue_items", "gauge", "Элементы очередей по статусу", n,
                  {"queue": queues[qid].name, "status": status})
    now = utcnow()
    for qid, n in db.execute(select(QueueItem.queue_id, func.count())
                             .where(QueueItem.deadline.isnot(None), QueueItem.deadline < now,
                                    QueueItem.status.in_(("new", "in_progress")))
                             .group_by(QueueItem.queue_id)):
        if qid in queues:
            m.add("gebrpa_queue_sla_overdue", "gauge", "Необработанные элементы с нарушенным SLA", n,
                  {"queue": queues[qid].name})

    pending = db.execute(select(func.count()).select_from(HumanTask).where(HumanTask.status == "pending")).scalar()
    m.add("gebrpa_human_tasks_pending", "gauge", "Задачи сотрудникам, ожидающие решения", pending or 0)

    saved = 0
    minutes = {p.id: p.minutes_saved or 0 for p in db.execute(select(Process)).scalars()}
    for pid, n in db.execute(select(Job.process_id, func.count()).where(Job.status == "success")
                             .group_by(Job.process_id)):
        saved += minutes.get(pid, 0) * n
    m.add("gebrpa_saved_minutes_total", "counter", "Сэкономлено ручного труда успешными запусками, минут", saved)
    m.add("gebrpa_siem_queue", "gauge", "События аудита, ожидающие отправки в SIEM", SIEM.backlog())
    m.add("gebrpa_siem_sent_total", "counter", "Событий аудита отправлено в SIEM", SIEM.sent)
    m.add("gebrpa_siem_errors_total", "counter", "Ошибок отправки в SIEM", SIEM.errors)
    return m.text()


def _metrics_auth(authorization: str = Header(""), db: Session = Depends(get_session)) -> None:
    token = os.environ.get("RPA_METRICS_TOKEN", "")
    given = authorization[7:] if authorization.lower().startswith("bearer ") else ""
    if token and given and _same(given, token):
        return
    from .security import auth_enabled, principal_from_token  # токен пользователя с любой ролью
    if not auth_enabled(db):
        return  # режим разработки без токенов и пользователей
    principal = principal_from_token(db, given)
    if principal is None or principal.role == "robot":
        raise HTTPException(401, "Нужен токен: RPA_METRICS_TOKEN или токен пользователя",
                            headers={"WWW-Authenticate": "Bearer"})


def _same(a: str, b: str) -> bool:
    import hmac
    return hmac.compare_digest(a.encode(), b.encode())


@router.get("/metrics", dependencies=[Depends(_metrics_auth)], include_in_schema=False)
def metrics(db: Session = Depends(get_session)) -> Response:
    return Response(collect(db), media_type="text/plain; version=0.0.4; charset=utf-8")


# ================================================================ SIEM
_SEVERITY = {"auth.failed": 7, "secret.deliver": 5, "secret.write": 6, "secret.delete": 7, "user.delete": 7,
             "user.create": 5, "user.update": 6, "token.create": 5, "process.delete": 6}
_CEF_ESC = str.maketrans({"\\": "\\\\", "=": "\\=", "\n": "\\n", "\r": "\\r"})


def cef(event: Dict[str, Any]) -> str:
    def h(v: Any) -> str:  # поля заголовка
        return str(v).replace("\\", "\\\\").replace("|", "\\|")
    ext = {"rt": int(event["ts_ms"]), "suser": event["username"], "act": event["action"],
           "cs1Label": "entity", "cs1": event["entity"], "cs2Label": "entityId", "cs2": event["entity_id"],
           "cs3Label": "details", "cs3": json.dumps(event["details"], ensure_ascii=False, default=str),
           "dvchost": HOSTNAME, "externalId": event["id"]}
    sev = _SEVERITY.get(event["action"], 3)
    return (f"CEF:0|GebRPA|Orchestrator|{h(services.VERSION)}|{h(event['action'])}|{h(event['action'])}|{sev}|"
            + " ".join(f"{k}={str(v).translate(_CEF_ESC)}" for k, v in ext.items() if v not in ("", None)))


def syslog_frame(msg: str, ts: dt.datetime) -> str:
    # RFC 5424: <PRI>1 TIMESTAMP HOST APP PROCID MSGID SD MSG; facility 10 (authpriv), severity 6 (info)
    stamp = ts.replace(tzinfo=dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return f"<86>1 {stamp} {HOSTNAME} gebrpa - audit - {msg}"


class SiemForwarder:
    def __init__(self) -> None:
        self.q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=10000)
        self.sent = 0
        self.errors = 0
        self.dropped = 0
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._sock: Any = None
        self._target: Optional[str] = None

    @property
    def url(self) -> str:
        return os.environ.get("RPA_SIEM_URL", "").strip()

    def backlog(self) -> int:
        return self.q.qsize()

    def submit(self, event: Dict[str, Any]) -> None:
        if not self.url:
            return
        try:
            self.q.put_nowait(event)
        except queue.Full:
            self.dropped += 1
            return
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="siem-forwarder", daemon=True)
                self._thread.start()

    def format(self, event: Dict[str, Any]) -> str:
        if os.environ.get("RPA_SIEM_FORMAT", "cef").lower() == "json":
            body = json.dumps({"vendor": "GebRPA", "product": "Orchestrator", "version": services.VERSION,
                               "host": HOSTNAME, **{k: v for k, v in event.items() if k != "ts_ms"}},
                              ensure_ascii=False, default=str)
        else:
            body = cef(event)
        return syslog_frame(body, event["ts"])

    def _connect(self) -> Tuple[str, Any, Tuple[str, int]]:
        u = urlparse(self.url)
        scheme = (u.scheme or "udp").lower()
        addr = (u.hostname or "localhost", u.port or (6514 if scheme == "tls" else 514))
        if scheme == "udp":
            return scheme, socket.socket(socket.AF_INET, socket.SOCK_DGRAM), addr
        raw = socket.create_connection(addr, timeout=10)
        if scheme == "tls":
            ctx = ssl.create_default_context(cafile=os.environ.get("RPA_SIEM_CA") or None)
            raw = ctx.wrap_socket(raw, server_hostname=addr[0])
        elif scheme != "tcp":
            raw.close()
            raise ValueError(f"RPA_SIEM_URL: неизвестная схема {scheme}, нужна udp://, tcp:// или tls://")
        return scheme, raw, addr

    def send(self, line: str) -> None:
        if self._sock is None or self._target != self.url:
            self.close()
            self._scheme, self._sock, self._addr = self._connect()
            self._target = self.url
        data = line.encode("utf-8")
        if self._scheme == "udp":
            self._sock.sendto(data[:65000], self._addr)
        else:  # RFC 6587, octet counting
            self._sock.sendall(f"{len(data)} ".encode() + data)

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None

    def _run(self) -> None:
        pending: Optional[Dict[str, Any]] = None
        delay = 1.0
        while True:
            if not self.url:  # отправку выключили — сбрасываем очередь
                self.close()
                while not self.q.empty():
                    self.q.get_nowait()
                return
            if pending is None:
                try:
                    pending = self.q.get(timeout=30)
                except queue.Empty:
                    self.close()
                    return  # поток перезапустится со следующим событием
            try:
                self.send(self.format(pending))
                self.sent += 1
                pending, delay = None, 1.0
            except Exception as exc:  # SIEM недоступен — повторим то же событие позже
                self.errors += 1
                self.close()
                log.warning("SIEM: не удалось отправить событие аудита: %s", exc)
                time.sleep(delay)
                delay = min(delay * 2, 60.0)

    def flush(self, timeout: float = 5.0) -> bool:
        """Ждёт, пока очередь опустеет (для тестов и остановки)."""
        end = time.time() + timeout
        while time.time() < end:
            if self.q.empty():
                time.sleep(0.1)  # последнее событие могло быть взято из очереди, но ещё не отправлено
                return True
            time.sleep(0.02)
        return False


SIEM = SiemForwarder()


def audit_event(row: AuditLog) -> Dict[str, Any]:
    ts = row.ts or utcnow()
    return {"id": row.id, "ts": ts, "ts_ms": ts.replace(tzinfo=dt.timezone.utc).timestamp() * 1000,
            "username": row.username or "", "action": row.action, "entity": row.entity or "",
            "entity_id": row.entity_id or "", "details": row.details or {}}


@event.listens_for(AuditLog, "after_insert")
def _forward_audit(mapper: Any, connection: Any, target: AuditLog) -> None:
    if SIEM.url:
        SIEM.submit(audit_event(target))


def iter_metric_names(text: str) -> Iterable[str]:
    for line in text.splitlines():
        if line and not line.startswith("#"):
            yield line.split("{")[0].split(" ")[0]
