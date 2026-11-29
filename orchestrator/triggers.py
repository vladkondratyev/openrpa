"""Триггеры: запуск процесса по событию.

webhook — внешний сервис делает POST /api/hooks/<токен>; тело JSON → входная переменная
          (по умолчанию «запрос»). Можно требовать подпись: config.secret_name — имя секрета,
          заголовок X-Signature: sha256=<HMAC-SHA256(тело)>.
file    — новый файл в папке: config {folder, pattern="*", input_var="файл", move_to="", min_age_seconds=5,
          interval_seconds=30}. Папка должна быть видна и оркестратору, и роботам (сетевой ресурс).
          Если указан move_to, файл переносится туда до запуска — повторно он не сработает.
email   — новое письмо: config {host, port=993, username, password_secret, folder="INBOX",
          criteria="UNSEEN", attachments_dir, input_var="письмо", interval_seconds=60, mark_read=True}.
Проверку папок и ящиков выполняет планировщик оркестратора.
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import hashlib
import hmac
import logging
import os
import shutil
from typing import Any, Dict, List, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Job, Process, Secret, Trigger, utcnow

log = logging.getLogger("rpa.triggers")
KINDS = ("webhook", "file", "email")


def check_config(kind: str, cfg: Dict[str, Any]) -> Optional[str]:
    if kind == "file" and not cfg.get("folder"):
        return "Укажите папку (config.folder)"
    if kind == "email":
        missing = [k for k in ("host", "username", "password_secret") if not cfg.get(k)]
        if missing:
            return "Укажите параметры почты: " + ", ".join(missing)
    return None


def _secret(db: Session, name: str) -> str:
    from .security import decrypt
    from .vault import maybe_resolve

    s = db.execute(select(Secret).where(Secret.name == name)).scalar_one_or_none()
    if s is None:
        raise LookupError(f"Секрет «{name}» не найден")
    return maybe_resolve(decrypt(s.value_enc))


def check_webhook_signature(t: Trigger, body: bytes, headers: Mapping[str, str]) -> Optional[str]:
    name = (t.config or {}).get("secret_name")
    if not name:
        return None
    from .models import SessionLocal

    db = SessionLocal()
    try:
        key = _secret(db, name)
    finally:
        db.close()
    want = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
    got = (headers.get("x-signature") or "").removeprefix("sha256=").strip()
    if not got or not hmac.compare_digest(want, got):
        return "Неверная подпись запроса (X-Signature: sha256=<HMAC-SHA256 тела>)"
    return None


def fire(db: Session, t: Trigger, inputs: Dict[str, Any]) -> Job:
    from . import services

    p = db.get(Process, t.process_id)
    if p is None:
        raise LookupError("Процесс триггера удалён")
    job = services.create_job(db, p, {**(t.inputs or {}), **inputs}, t.required_tags or [], None, "trigger",
                              started_by=f"триггер «{t.name}»")
    t.last_fired_at, t.fired, t.last_error = utcnow(), (t.fired or 0) + 1, None
    db.commit()
    return job


def poll(db: Session, t: Trigger, force: bool = False) -> int:
    """Проверить один триггер; возвращает число созданных запусков."""
    cfg = t.config or {}
    interval = int(cfg.get("interval_seconds") or (30 if t.kind == "file" else 60))
    now = utcnow()
    if not force and t.last_checked_at and (now - t.last_checked_at).total_seconds() < interval:
        return 0
    t.last_checked_at = now
    try:
        created = _poll_file(db, t, cfg) if t.kind == "file" else _poll_email(db, t, cfg) if t.kind == "email" else 0
    except Exception as exc:
        t.last_error = f"{type(exc).__name__}: {exc}"[:2000]
        db.commit()
        log.warning("Триггер «%s»: %s", t.name, exc)
        return 0
    db.commit()
    return created


def _poll_file(db: Session, t: Trigger, cfg: Dict[str, Any]) -> int:
    folder = os.path.expanduser(cfg["folder"])
    if not os.path.isdir(folder):
        raise FileNotFoundError(f"Папка недоступна: {folder}")
    pattern = cfg.get("pattern") or "*"
    min_age = float(cfg.get("min_age_seconds") if cfg.get("min_age_seconds") is not None else 5)
    seen: Dict[str, float] = dict((t.state or {}).get("seen") or {})
    now = dt.datetime.now().timestamp()
    created = 0
    current = {}
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not os.path.isfile(path) or not fnmatch.fnmatch(name.lower(), pattern.lower()):
            continue
        mtime = os.path.getmtime(path)
        current[path] = mtime
        if seen.get(path) == mtime or now - mtime < min_age:  # уже запускали или файл ещё пишется
            continue
        target = path
        if cfg.get("move_to"):
            dest_dir = os.path.expanduser(cfg["move_to"])
            os.makedirs(dest_dir, exist_ok=True)
            target = os.path.join(dest_dir, name)
            if os.path.exists(target):
                base, ext = os.path.splitext(name)
                target = os.path.join(dest_dir, f"{base}_{int(now)}{ext}")
            shutil.move(path, target)
            current.pop(path, None)
        fire(db, t, {cfg.get("input_var") or "файл": target})
        seen[path] = mtime
        created += 1
    # помним только файлы, которые ещё лежат в папке
    t.state = dict(t.state or {}, seen={p: m for p, m in seen.items() if p in current})
    return created


def _poll_email(db: Session, t: Trigger, cfg: Dict[str, Any]) -> int:
    import imaplib
    import ssl

    from rpa_engine.blocks.email_ import _quote_folder, parse_message

    port = int(cfg.get("port") or 993)
    imap = imaplib.IMAP4_SSL(cfg["host"], port) if port == 993 else imaplib.IMAP4(cfg["host"], port)
    if port != 993:
        try:
            imap.starttls(ssl.create_default_context())
        except imaplib.IMAP4.error:
            pass
    created = 0
    try:
        imap.login(cfg["username"], _secret(db, cfg["password_secret"]))
        imap.select(_quote_folder(cfg.get("folder") or "INBOX"))
        typ, data = imap.uid("SEARCH", None, cfg.get("criteria") or "UNSEEN")
        for uid in (data[0] or b"").split()[:int(cfg.get("limit") or 20)]:
            typ, msg_data = imap.uid("FETCH", uid, "(BODY.PEEK[])")
            raw = next((part[1] for part in msg_data if isinstance(part, tuple)), b"")
            msg = parse_message(raw, os.path.expanduser(cfg.get("attachments_dir") or ""))
            msg.pop("html", None)
            msg["uid"] = uid.decode()
            fire(db, t, {cfg.get("input_var") or "письмо": msg})
            created += 1
            if cfg.get("mark_read", True):
                imap.uid("STORE", uid, "+FLAGS", "(\\Seen)")
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return created


def poll_all(db: Session) -> int:
    created = 0
    for t in db.execute(select(Trigger).where(Trigger.enabled.is_(True), Trigger.kind.in_(("file", "email"))))\
            .scalars().all():
        created += poll(db, t)
    return created


def expire_tasks(db: Session) -> int:
    """Просроченные задачи сотрудникам — отметить, чтобы ждущий робот пошёл по ветке «время вышло»."""
    from .models import HumanTask

    n = 0
    for task in db.execute(select(HumanTask).where(HumanTask.status == "pending", HumanTask.due_at.isnot(None),
                                                   HumanTask.due_at < utcnow())).scalars().all():
        task.status, task.completed_at = "expired", utcnow()
        n += 1
    if n:
        db.commit()
    return n


def list_jobs_for(db: Session, t: Trigger) -> List[Job]:
    return db.execute(select(Job).where(Job.source == "trigger").order_by(Job.id.desc()).limit(20)).scalars().all()
