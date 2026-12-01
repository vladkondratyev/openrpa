"""Резервная копия и перенос настроек оркестратора одним архивом.

  POST /api/backup  {"passphrase": "…"}            → gebrpa-backup-<дата>.zip (администратор)
  POST /api/restore {"archive_b64": "…", "passphrase": "…", "overwrite_secrets": false, "dry_run": false}
  python -m orchestrator backup  backup.zip  [--passphrase-env RPA_BACKUP_PASSPHRASE]
  python -m orchestrator restore backup.zip  [--passphrase-env …] [--overwrite-secrets] [--dry-run]

Что внутри (backup.json в zip): процессы со всеми версиями и выкладками test/prod, расписания, триггеры (с токенами
вебхуков — адреса у интеграций не меняются), очереди (настройки, без элементов), секреты, подключения к моделям ИИ,
OCR-шаблоны, пакеты блоков маркетплейса, пользователи (с хэшами паролей, без API-токенов).
Не входят: запуски, журналы, скриншоты, элементы очередей, задачи сотрудникам, данные Task Mining — это рабочие данные.

Секреты в архиве зашифрованы ключом из пароля архива (PBKDF2-SHA256, 390 000 итераций → Fernet), а не ключом сервера:
архив можно восстановить на другом оркестраторе с другим RPA_SECRET_KEY. Без пароля секреты в архив не попадают.

Восстановление ничего не удаляет: процесс с тем же именем получает новую версию (если схема отличается), остальное
создаётся, если его нет; секреты перезаписываются только с overwrite_secrets; пользователи никогда не перезаписываются.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import os
import zipfile
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import (AIConnection, BlockPackage, OcrTemplate, Process, ProcessVersion, Schedule, Secret, Trigger, User,
                     WorkQueue, get_session, utcnow)
from .security import ADMIN, Principal, audit, decrypt, encrypt

router = APIRouter()
FORMAT, FORMAT_VERSION = "gebrpa-backup", 1
OLD_FORMATS = ("gebrpa-backup",)  # копии, снятые до переименования в GebRPA (0.8–0.9)
ITERATIONS = 390_000


def _fernet(passphrase: str, salt: bytes) -> Any:
    from cryptography.fernet import Fernet

    key = hashlib.pbkdf2_hmac("sha256", passphrase.encode(), salt, ITERATIONS)
    return Fernet(base64.urlsafe_b64encode(key))


def _iso(t: Optional[dt.datetime]) -> Optional[str]:
    return t.isoformat() if t else None


def build_backup(db: Session, passphrase: str = "", who: str = "") -> bytes:
    from .services import VERSION

    salt = os.urandom(16)
    f = _fernet(passphrase, salt) if passphrase else None
    procs = []
    for p in db.execute(select(Process).order_by(Process.id)).scalars():
        vers = db.execute(select(ProcessVersion).where(ProcessVersion.process_id == p.id).order_by(ProcessVersion.version)).scalars()
        procs.append({"name": p.name, "description": p.description, "minutes_saved": p.minutes_saved or 0,
                      "version": p.version, "test_version": p.test_version, "prod_version": p.prod_version,
                      "definition": p.definition,
                      "versions": [{"version": v.version, "definition": v.definition, "author": v.author,
                                    "created_at": _iso(v.created_at)} for v in vers]})
    pname = {p.id: p.name for p in db.execute(select(Process)).scalars()}
    data: Dict[str, Any] = {
        "processes": procs,
        "schedules": [{"process": pname.get(s.process_id), "cron": s.cron, "enabled": s.enabled, "inputs": s.inputs,
                       "required_tags": s.required_tags, "robot_name": s.robot_name}
                      for s in db.execute(select(Schedule)).scalars() if s.process_id in pname],
        "triggers": [{"name": t.name, "kind": t.kind, "process": pname.get(t.process_id), "enabled": t.enabled,
                      "config": t.config, "inputs": t.inputs, "required_tags": t.required_tags, "token": t.token}
                     for t in db.execute(select(Trigger)).scalars() if t.process_id in pname],
        "queues": [{"name": q.name, "description": q.description, "max_retries": q.max_retries, "sla_minutes": q.sla_minutes,
                    "process": pname.get(q.process_id) if q.process_id else None, "max_parallel": q.max_parallel,
                    "robot_tags": q.robot_tags} for q in db.execute(select(WorkQueue)).scalars()],
        "ai_connections": [{c: getattr(a, c) for c in ("name", "provider", "model", "base_url", "folder_id", "secret_name",
                                                         "verify", "is_default", "description")}
                           for a in db.execute(select(AIConnection)).scalars()],
        "ocr_templates": [{"slug": o.slug, "definition": o.definition} for o in db.execute(select(OcrTemplate)).scalars()],
        "block_packages": [{c: getattr(b, c) for c in ("name", "version", "title", "description", "source", "source_url",
                                                         "sha256", "code", "manifest", "block_types", "enabled")}
                           for b in db.execute(select(BlockPackage)).scalars()],
        "users": [{"username": u.username, "full_name": u.full_name, "password_hash": u.password_hash, "role": u.role,
                   "source": u.source, "active": u.active} for u in db.execute(select(User)).scalars()],
        "secrets": [],
    }
    skipped = []
    if f is not None:
        for s in db.execute(select(Secret)).scalars():
            try:
                value = decrypt(s.value_enc)
            except Exception:
                skipped.append(s.name)  # не расшифровывается текущим ключом — переносить нечего
                continue
            data["secrets"].append({"name": s.name, "description": s.description,
                                    "value": f.encrypt(value.encode()).decode()})
    manifest = {"format": FORMAT, "format_version": FORMAT_VERSION, "app_version": VERSION,
                "created_at": utcnow().isoformat() + "Z", "created_by": who,
                "secrets": ("encrypted" if data["secrets"] else "none") if f else "not included", "secrets_skipped": skipped,
                "salt": base64.b64encode(salt).decode() if f else None, "kdf": f"pbkdf2-sha256/{ITERATIONS}",
                "counts": {k: len(v) for k, v in data.items()}}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
        z.writestr("backup.json", json.dumps(data, ensure_ascii=False, indent=1, default=str))
        z.writestr("README.txt", "Резервная копия GebRPA. Восстановление: «Резервная копия» в интерфейсе или\n"
                                 "python -m orchestrator restore <архив>. Секреты зашифрованы паролем архива.\n")
    return buf.getvalue()


def restore_backup(db: Session, archive: bytes, passphrase: str = "", overwrite_secrets: bool = False,
                   dry_run: bool = False, who: str = "restore") -> Dict[str, Any]:
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            manifest = json.loads(z.read("manifest.json"))
            data = json.loads(z.read("backup.json"))
    except (zipfile.BadZipFile, KeyError, ValueError):
        raise HTTPException(422, "Это не резервная копия GebRPA") from None
    if manifest.get("format") not in (FORMAT, *OLD_FORMATS) or manifest.get("format_version", 0) > FORMAT_VERSION:
        raise HTTPException(422, "Неизвестный формат резервной копии")
    f = None
    if data.get("secrets"):
        if not passphrase:
            raise HTTPException(422, "В архиве есть секреты — укажите пароль архива")
        f = _fernet(passphrase, base64.b64decode(manifest["salt"]))
        try:
            f.decrypt(data["secrets"][0]["value"].encode())
        except Exception:
            raise HTTPException(401, "Неверный пароль архива") from None
    st = {k: {"created": 0, "updated": 0, "skipped": 0} for k in
          ("processes", "schedules", "triggers", "queues", "secrets", "ai_connections", "ocr_templates", "block_packages", "users")}
    pid: Dict[str, int] = {}
    for p in data.get("processes", []):
        cur = db.execute(select(Process).where(Process.name == p["name"])).scalar_one_or_none()
        if cur is None:
            cur = Process(name=p["name"], description=p.get("description", ""), definition=p["definition"],
                          version=p.get("version", 1), minutes_saved=p.get("minutes_saved", 0),
                          test_version=p.get("test_version"), prod_version=p.get("prod_version"))
            db.add(cur)
            db.flush()
            for v in p.get("versions", []):
                db.add(ProcessVersion(process_id=cur.id, version=v["version"], definition=v["definition"],
                                      author=v.get("author") or "восстановлено"))
            st["processes"]["created"] += 1
        elif cur.definition != p["definition"]:
            cur.version += 1
            cur.definition = p["definition"]
            db.add(ProcessVersion(process_id=cur.id, version=cur.version, definition=p["definition"],
                                  author=f"{who} (из резервной копии)"))
            st["processes"]["updated"] += 1
        else:
            st["processes"]["skipped"] += 1
        pid[p["name"]] = cur.id
    db.flush()
    known_p = {x.name: x.id for x in db.execute(select(Process)).scalars()}
    for s in data.get("schedules", []):
        proc = known_p.get(s.get("process"))
        same = proc and db.execute(select(Schedule).where(Schedule.process_id == proc, Schedule.cron == s["cron"])).scalars().first()
        if not proc or same:
            st["schedules"]["skipped"] += 1
            continue
        from .services import next_run

        db.add(Schedule(process_id=proc, cron=s["cron"], enabled=s.get("enabled", True), inputs=s.get("inputs") or {},
                        required_tags=s.get("required_tags") or [], robot_name=s.get("robot_name"), next_run_at=next_run(s["cron"])))
        st["schedules"]["created"] += 1
    for t in data.get("triggers", []):
        proc = known_p.get(t.get("process"))
        same = db.execute(select(Trigger).where(Trigger.name == t["name"])).scalars().first()
        clash = t.get("token") and db.execute(select(Trigger).where(Trigger.token == t["token"])).scalars().first()
        if not proc or same or clash:
            st["triggers"]["skipped"] += 1
            continue
        db.add(Trigger(name=t["name"], kind=t["kind"], process_id=proc, enabled=t.get("enabled", True), config=t.get("config") or {},
                       inputs=t.get("inputs") or {}, required_tags=t.get("required_tags") or [], token=t.get("token"), state={}))
        st["triggers"]["created"] += 1
    for q in data.get("queues", []):
        cur = db.execute(select(WorkQueue).where(WorkQueue.name == q["name"])).scalar_one_or_none()
        fields = {"description": q.get("description", ""), "max_retries": q.get("max_retries", 2),
                  "sla_minutes": q.get("sla_minutes", 0), "process_id": known_p.get(q.get("process")) if q.get("process") else None,
                  "max_parallel": q.get("max_parallel", 1), "robot_tags": q.get("robot_tags") or []}
        if cur is None:
            db.add(WorkQueue(name=q["name"], **fields))
            st["queues"]["created"] += 1
        else:
            for k, v in fields.items():
                setattr(cur, k, v)
            st["queues"]["updated"] += 1
    for s in data.get("secrets", []):
        cur = db.execute(select(Secret).where(Secret.name == s["name"])).scalar_one_or_none()
        if cur is not None and not overwrite_secrets:
            st["secrets"]["skipped"] += 1
            continue
        value = f.decrypt(s["value"].encode()).decode()
        if cur is None:
            db.add(Secret(name=s["name"], value_enc=encrypt(value), description=s.get("description", ""), updated_by=who))
            st["secrets"]["created"] += 1
        else:
            cur.value_enc, cur.updated_by, cur.updated_at = encrypt(value), who, utcnow()
            st["secrets"]["updated"] += 1
    for a in data.get("ai_connections", []):
        if db.execute(select(AIConnection).where(AIConnection.name == a["name"])).scalar_one_or_none():
            st["ai_connections"]["skipped"] += 1
            continue
        db.add(AIConnection(**a))
        st["ai_connections"]["created"] += 1
    for o in data.get("ocr_templates", []):
        if db.execute(select(OcrTemplate).where(OcrTemplate.slug == o["slug"])).scalar_one_or_none():
            st["ocr_templates"]["skipped"] += 1
            continue
        db.add(OcrTemplate(slug=o["slug"], definition=o["definition"], updated_by=who))
        st["ocr_templates"]["created"] += 1
    for b in data.get("block_packages", []):
        if db.execute(select(BlockPackage).where(BlockPackage.name == b["name"])).scalar_one_or_none():
            st["block_packages"]["skipped"] += 1
            continue
        if hashlib.sha256(b["code"].encode()).hexdigest() != b["sha256"]:
            st["block_packages"]["skipped"] += 1  # код не совпадает с контрольной суммой — не ставим
            continue
        db.add(BlockPackage(**b, installed_by=who))
        st["block_packages"]["created"] += 1
    for u in data.get("users", []):
        if db.execute(select(User).where(User.username == u["username"])).scalar_one_or_none():
            st["users"]["skipped"] += 1
            continue
        db.add(User(**u))
        st["users"]["created"] += 1
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return {"dry_run": dry_run, "source": {k: manifest.get(k) for k in ("app_version", "created_at", "created_by", "secrets")},
            "result": st}


class BackupIn(BaseModel):
    passphrase: str = Field("", max_length=500)


@router.post("/api/backup")
def backup(body: BackupIn, db: Session = Depends(get_session), who: Principal = Depends(ADMIN)) -> Response:
    if body.passphrase and len(body.passphrase) < 10:
        raise HTTPException(422, "Пароль архива — не короче 10 символов")
    data = build_backup(db, body.passphrase, who.username)
    audit(db, who, "backup.create", "backup", "-", {"bytes": len(data), "secrets": bool(body.passphrase)})
    name = f"gebrpa-backup-{utcnow():%Y-%m-%d-%H%M}.zip"
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'})


class RestoreIn(BaseModel):
    archive_b64: str
    passphrase: str = ""
    overwrite_secrets: bool = False
    dry_run: bool = False


@router.post("/api/restore")
def restore(body: RestoreIn, db: Session = Depends(get_session), who: Principal = Depends(ADMIN)) -> Dict[str, Any]:
    try:
        archive = base64.b64decode(body.archive_b64)
    except ValueError:
        raise HTTPException(422, "Архив не в base64") from None
    res = restore_backup(db, archive, body.passphrase, body.overwrite_secrets, body.dry_run, who.username)
    if not body.dry_run:
        audit(db, who, "backup.restore", "backup", "-", res["result"])
    return res
