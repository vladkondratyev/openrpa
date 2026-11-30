"""Защита персональных данных в платформе (152-ФЗ).

  RPA_PII_MASK=logs        маскировать ПДн в журналах и текстах ошибок при записи (по умолчанию);
                           strict — то же плюс ФИО; off — не маскировать
  RPA_PII_VIEW=mask        входные данные и результаты запусков для ролей ниже «Разработчика» — с масками
                           (данные в базе не меняются, роботы и интеграции получают их как есть); off — без масок
  RPA_RETENTION_DAYS=0     через сколько дней после завершения удалять журналы, скриншоты и видео запусков,
                           очищать входные данные/результаты запусков, данные выполненных элементов очередей
                           и задач сотрудникам (0 — хранить бессрочно)

Что маскируется: паспорт РФ, СНИЛС, номер карты (с проверкой Луна), ИНН физлица (12 цифр с контрольной суммой),
счёт физлица (408…/423…), телефон, e-mail; в режиме strict — ФИО. ИНН организаций (10 цифр) и ОГРН — не ПДн.

Удаление по субъекту: POST /api/privacy/erase {value} — находит значение (паспорт, СНИЛС, телефон, ФИО…) в журналах,
входных данных и результатах запусков, элементах очередей и задачах сотрудникам и заменяет на «<удалено>»;
скриншоты и видео запусков, где оно встречалось, удаляются. Пишется в аудит (без самого значения).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import Artifact, HumanTask, Job, JobLog, QueueItem, get_session, utcnow
from .security import ADMIN, Principal, audit

router = APIRouter()


# ---------------------------------------------------------------- распознавание
def luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total, alt = total + d, not alt
    return total % 10 == 0


def inn12_ok(d: str) -> bool:
    w1, w2 = [7, 2, 4, 10, 3, 5, 9, 4, 6, 8], [3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8]
    c1 = sum(int(d[i]) * w1[i] for i in range(10)) % 11 % 10
    c2 = sum(int(d[i]) * w2[i] for i in range(11)) % 11 % 10
    return c1 == int(d[10]) and c2 == int(d[11])


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _card(m: re.Match) -> str:
    d = _digits(m.group(0))
    return f"<карта *{d[-4:]}>" if 13 <= len(d) <= 19 and luhn(d) else m.group(0)


def _inn(m: re.Match) -> str:
    return "<ИНН>" if inn12_ok(m.group(0)) else m.group(0)


_RULES: List[tuple] = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), lambda m: "<почта>"),
    (re.compile(r"(?<!\d)\d{3}-\d{3}-\d{3}[ -]\d{2}(?!\d)"), lambda m: "<СНИЛС>"),
    (re.compile(r"(?<!\d)(?<!\d[.,])(?:\d[ -]?){12,18}\d(?!\d|[.,]\d)"), _card),
    (re.compile(r"(?<!\d)(?:408|423)\d{17}(?!\d)"), lambda m: f"<счёт *{m.group(0)[-4:]}>"),
    (re.compile(r"(?<!\d)(?<!\d[.,])\d{12}(?!\d|[.,]\d)"), _inn),
    (re.compile(r"(?i)(паспорт\w*[^\d\n]{0,20})?(?<!\d)\d{2}\s?\d{2}\s(?:№\s?)?\d{6}(?!\d)"),
     lambda m: (m.group(1) or "") + "<паспорт>"),
    (re.compile(r"(?i)(?<!\d)(?:серия\s*\d{2}\s?\d{2}\s*(?:№|номер)\s*\d{6})"), lambda m: "<паспорт>"),
    (re.compile(r"(?i)(паспорт\w*[^\d\n]{0,20})\d{10}(?!\d)"), lambda m: m.group(1) + "<паспорт>"),
    (re.compile(r"(?<![\d\w])(?:\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)"), lambda m: "<телефон>"),
]
_FIO = re.compile(r"\b[А-ЯЁ][а-яё]+(?:ов|ев|ёв|ин|ын|ский|цкий|ова|ева|ёва|ина|ына|ская|цкая)\b"
                  r"(?:\s+[А-ЯЁ](?:[а-яё]+|\.)(?:\s*[А-ЯЁ](?:[а-яё]+|\.))?)")


def mode() -> str:
    m = (os.environ.get("RPA_PII_MASK", "logs") or "logs").lower()
    return m if m in ("off", "logs", "strict") else "logs"


def mask_pii(text: Any, strict: Optional[bool] = None) -> Any:
    if not isinstance(text, str) or not text:
        return text
    for rx, repl in _RULES:
        text = rx.sub(repl, text)
    if strict if strict is not None else mode() == "strict":
        text = _FIO.sub("<ФИО>", text)
    return text


def mask_obj(obj: Any, strict: Optional[bool] = None) -> Any:
    if isinstance(obj, str):
        return mask_pii(obj, strict)
    if isinstance(obj, dict):
        return {k: mask_obj(v, strict) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_obj(v, strict) for v in obj]
    return obj


def for_storage(text: Optional[str]) -> Optional[str]:
    """Журналы и тексты ошибок: маскируются при записи, если не RPA_PII_MASK=off."""
    return text if mode() == "off" or text is None else mask_pii(text)


def for_viewer(obj: Any, who: Any) -> Any:
    """Входные данные/результаты для просмотра: ниже «Разработчика» — с масками (RPA_PII_VIEW=mask)."""
    if (os.environ.get("RPA_PII_VIEW", "mask") or "mask").lower() == "off" or who is None or who.can("developer"):
        return obj
    return mask_obj(obj, strict=True)


# ---------------------------------------------------------------- сроки хранения
def retention_days() -> int:
    try:
        return max(0, int(os.environ.get("RPA_RETENTION_DAYS", "0") or 0))
    except ValueError:
        return 0


EXPIRED = "(удалено по сроку хранения)"


def purge_expired(db: Session, now: Optional[dt.datetime] = None) -> Dict[str, int]:
    days = retention_days()
    if not days:
        return {}
    limit = (now or utcnow()) - dt.timedelta(days=days)
    old = [j for j in db.execute(select(Job).where(Job.finished_at.is_not(None), Job.finished_at < limit)).scalars()]
    ids = [j.id for j in old]
    stats = {"jobs": 0, "logs": 0, "artifacts": 0, "queue_items": 0, "tasks": 0}
    if ids:
        stats["logs"] = db.execute(delete(JobLog).where(JobLog.job_id.in_(ids))).rowcount or 0
        stats["artifacts"] = db.execute(delete(Artifact).where(Artifact.job_id.in_(ids))).rowcount or 0
        for j in old:
            if j.inputs or j.outputs or (j.error and j.error != EXPIRED):
                j.inputs, j.outputs = {}, {}
                j.error = EXPIRED if j.error else None
                stats["jobs"] += 1
    for it in db.execute(select(QueueItem).where(QueueItem.status.in_(("done", "failed")),
                                                 QueueItem.finished_at.is_not(None), QueueItem.finished_at < limit)).scalars():
        if it.data or it.result:
            it.data, it.result = {}, None
            stats["queue_items"] += 1
    for t in db.execute(select(HumanTask).where(HumanTask.status != "pending")).scalars():
        done_at = getattr(t, "completed_at", None) or getattr(t, "created_at", None)
        if done_at and done_at < limit and (t.data or getattr(t, "result", None)):
            t.data = {}
            if hasattr(t, "result"):
                t.result = {}
            stats["tasks"] += 1
    db.commit()
    return stats


# ---------------------------------------------------------------- удаление по субъекту
ERASED = "<удалено>"


def subject_regex(value: str) -> re.Pattern:
    """Цифры — с любыми пробелами и дефисами между ними (паспорт «45 10 123456» = «4510123456»); текст — без учёта регистра."""
    v = value.strip()
    d = _digits(v)
    if d and len(d) >= 6 and len(d) >= len(re.sub(r"[\s()+-]", "", v)) * 0.8:
        if len(d) == 11 and d[0] in "78":  # телефон: +7 и 8 — один номер
            return re.compile(r"(?<!\d)(?:\+?7|8)[\s()-]*" + r"[\s()-]*".join(re.escape(c) for c in d[1:]) + r"(?!\d)")
        core = r"[\s()-]*".join(re.escape(c) for c in d)
        return re.compile(r"(?<!\d)" + core + r"(?!\d)")
    return re.compile(re.escape(v), re.I)


def _sub_json(obj: Any, rx: re.Pattern) -> tuple:
    if obj in (None, {}, []):
        return obj, False
    raw = json.dumps(obj, ensure_ascii=False)
    new = rx.sub(ERASED, raw)
    if new == raw:
        return obj, False
    try:
        return json.loads(new), True
    except ValueError:
        return {"_": ERASED}, True


class EraseIn(BaseModel):
    value: str = Field(min_length=3, max_length=300)
    dry_run: bool = False


def erase_subject(db: Session, value: str, dry_run: bool = False) -> Dict[str, int]:
    rx = subject_regex(value)
    stats = {"logs": 0, "jobs": 0, "artifacts": 0, "queue_items": 0, "tasks": 0}
    touched_jobs = set()
    for lg in db.execute(select(JobLog)).scalars():
        if rx.search(lg.message or ""):
            stats["logs"] += 1
            touched_jobs.add(lg.job_id)
            if not dry_run:
                lg.message = rx.sub(ERASED, lg.message)
    for j in db.execute(select(Job)).scalars():
        hit = False
        for attr in ("inputs", "outputs"):
            new, changed = _sub_json(getattr(j, attr), rx)
            if changed:
                hit = True
                if not dry_run:
                    setattr(j, attr, new)
        if j.error and rx.search(j.error):
            hit = True
            if not dry_run:
                j.error = rx.sub(ERASED, j.error)
        if hit:
            stats["jobs"] += 1
            touched_jobs.add(j.id)
    for it in db.execute(select(QueueItem)).scalars():
        hit = False
        for attr in ("data", "result"):
            new, changed = _sub_json(getattr(it, attr), rx)
            if changed:
                hit = True
                if not dry_run:
                    setattr(it, attr, new)
        if it.reference and rx.search(it.reference):
            hit = True
            if not dry_run:
                it.reference = rx.sub(ERASED, it.reference)
        if hit:
            stats["queue_items"] += 1
    for t in db.execute(select(HumanTask)).scalars():
        hit = False
        for attr in ("data", "result"):
            if not hasattr(t, attr):
                continue
            new, changed = _sub_json(getattr(t, attr), rx)
            if changed:
                hit = True
                if not dry_run:
                    setattr(t, attr, new)
        for attr in ("title", "description"):
            val = getattr(t, attr, None)
            if val and rx.search(val):
                hit = True
                if not dry_run:
                    setattr(t, attr, rx.sub(ERASED, val))
        if hit:
            stats["tasks"] += 1
    if touched_jobs:  # на скриншотах и видео этих запусков субъект мог быть виден — удаляем их
        q = select(Artifact).where(Artifact.job_id.in_(touched_jobs))
        arts = db.execute(q).scalars().all()
        stats["artifacts"] = len(arts)
        if not dry_run:
            db.execute(delete(Artifact).where(Artifact.job_id.in_(touched_jobs)))
    if not dry_run:
        db.commit()
    else:
        db.rollback()
    return stats


@router.post("/api/privacy/erase")
def erase(body: EraseIn, db: Session = Depends(get_session), who: Principal = Depends(ADMIN)) -> Dict[str, Any]:
    if len(re.sub(r"\W", "", body.value)) < 3:
        raise HTTPException(422, "Слишком короткое значение — укажите паспорт, СНИЛС, телефон, e-mail или ФИО полностью")
    stats = erase_subject(db, body.value, body.dry_run)
    fingerprint = hashlib.sha256(body.value.strip().lower().encode()).hexdigest()[:16]
    audit(db, who, "privacy.erase_check" if body.dry_run else "privacy.erase", "subject", fingerprint, stats)
    return {"dry_run": body.dry_run, **stats}


@router.get("/api/privacy/settings", dependencies=[Depends(ADMIN)])
def settings() -> Dict[str, Any]:
    return {"mask": mode(), "view": (os.environ.get("RPA_PII_VIEW", "mask") or "mask").lower(),
            "retention_days": retention_days(),
            "screenshots": (os.environ.get("RPA_PII_SCREENSHOTS", "blur") or "blur").lower()}


class CheckIn(BaseModel):
    text: str = Field(max_length=5000)


@router.post("/api/privacy/check", dependencies=[Depends(ADMIN)])
def check(body: CheckIn) -> Dict[str, Any]:
    return {"masked": mask_pii(body.text, strict=True)}
