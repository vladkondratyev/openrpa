"""Окружения dev → test → prod, выкладка с подтверждением вторым человеком и сравнение версий.

Процесс редактируют в разработке (dev — последняя сохранённая версия). Чтобы версия заработала «по-настоящему»,
её выкладывают в тест (test) и в прод (prod): у процесса появляются test_version и prod_version.

Какую версию берёт запуск:
  • расписания, триггеры, очереди, MCP, вызов процесса из процесса, API без указания окружения — prod, если она есть;
    иначе — последнюю (как раньше: пока выкладок нет, ничего не меняется);
  • дизайнер и «Запустить» с выбором окружения — то, что выбрали (dev — последняя версия).
Если у роботов есть метки env=dev / env=test / env=prod, запуск окружения уходит только роботам с этой меткой.

  RPA_FOUR_EYES=prod   (по умолчанию) выкладку в прод подтверждает другой пользователь с ролью «Разработчик»
                       или выше; all — и в тест тоже; off — без подтверждения
  RPA_PROMOTE_VIA_TEST=1   в прод можно выложить только версию, которая сейчас в тесте
"""
from __future__ import annotations

import datetime as dt
import os
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Process, ProcessVersion, Release, Robot, get_session, utcnow
from .security import DEVELOP, VIEW, Principal, audit

router = APIRouter()
ENVS = ("dev", "test", "prod")


def four_eyes(env: str) -> bool:
    mode = (os.environ.get("RPA_FOUR_EYES", "prod") or "prod").lower()
    return mode == "all" and env in ("test", "prod") or mode == "prod" and env == "prod"


def version_definition(db: Session, process: Process, version: int) -> Optional[Dict[str, Any]]:
    if version == process.version:
        return process.definition
    v = db.execute(select(ProcessVersion).where(ProcessVersion.process_id == process.id,
                                                ProcessVersion.version == version)).scalar_one_or_none()
    return v.definition if v else None


def resolve(db: Session, process: Process, env: Optional[str]) -> Tuple[str, int, Dict[str, Any]]:
    """Окружение запуска → (окружение, версия, схема). env=None/auto — prod, если выложена, иначе dev."""
    if env in (None, "", "auto"):
        env = "prod" if process.prod_version else "dev"
    if env in ("test", "prod"):
        ver = getattr(process, f"{env}_version")
        if not ver:
            raise HTTPException(409, f"В окружение {env} ещё ничего не выложено")
        definition = version_definition(db, process, ver)
        if definition is None:
            raise HTTPException(409, f"Версия {ver} процесса не найдена")
        return env, ver, definition
    return "dev", process.version, process.definition


def env_tags(db: Session, env: str) -> List[str]:
    """Если у каких-то роботов есть метка env=<окружение> — запуск только для них."""
    tag = f"env={env}"
    for r in db.execute(select(Robot)).scalars():
        if tag in (r.tags or []):
            return [tag]
    return []


# ---------------------------------------------------------------- сравнение версий
def _label(n: Dict[str, Any]) -> str:
    return n.get("label") or n.get("type") or n.get("id")


def diff(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    """Что изменилось от схемы a к схеме b: блоки, параметры, связи, переменные."""
    na = {n["id"]: n for n in a.get("nodes") or []}
    nb = {n["id"]: n for n in b.get("nodes") or []}
    changed = []
    for i in sorted(na.keys() & nb.keys()):
        x, y = na[i], nb[i]
        params = []
        px, py = x.get("params") or {}, y.get("params") or {}
        for k in sorted(set(px) | set(py)):
            if px.get(k) != py.get(k):
                params.append({"name": k, "old": px.get(k), "new": py.get(k)})
        other = [f for f in ("type", "label") if x.get(f) != y.get(f)]
        if params or other:
            changed.append({"id": i, "label": _label(y), "type": y.get("type"), "old_label": x.get("label"),
                            "fields": other, "params": params})
    key = lambda e: (e.get("source"), e.get("sourceHandle") or "out", e.get("target"))
    ea, eb = {key(e) for e in a.get("edges") or []}, {key(e) for e in b.get("edges") or []}
    name = lambda i: _label(nb.get(i) or na.get(i) or {"id": i})
    va = {v.get("name"): v.get("default") for v in a.get("variables") or []}
    vb = {v.get("name"): v.get("default") for v in b.get("variables") or []}
    settings = [k for k in sorted(set((a.get("settings") or {})) | set((b.get("settings") or {})))
                if (a.get("settings") or {}).get(k) != (b.get("settings") or {}).get(k)]
    out = {"added": [{"id": i, "label": _label(nb[i]), "type": nb[i].get("type")} for i in sorted(nb.keys() - na.keys())],
           "removed": [{"id": i, "label": _label(na[i]), "type": na[i].get("type")} for i in sorted(na.keys() - nb.keys())],
           "changed": changed,
           "edges_added": [f"{name(s)} —{h}→ {name(t)}" for s, h, t in sorted(eb - ea)],
           "edges_removed": [f"{name(s)} —{h}→ {name(t)}" for s, h, t in sorted(ea - eb)],
           "variables": {"added": sorted(set(vb) - set(va)), "removed": sorted(set(va) - set(vb)),
                         "changed": sorted(k for k in set(va) & set(vb) if va[k] != vb[k])},
           "outputs": {"added": sorted(set(b.get("outputs") or []) - set(a.get("outputs") or [])),
                       "removed": sorted(set(a.get("outputs") or []) - set(b.get("outputs") or []))},
           "settings": settings}
    out["empty"] = not any([out["added"], out["removed"], out["changed"], out["edges_added"], out["edges_removed"],
                            *out["variables"].values(), *out["outputs"].values(), settings])
    return out


def _proc(db: Session, pid: int) -> Process:
    p = db.get(Process, pid)
    if p is None:
        raise HTTPException(404, "Процесс не найден")
    return p


@router.get("/api/processes/{pid}/diff", dependencies=[Depends(VIEW)])
def diff_endpoint(pid: int, a: int = Query(..., ge=1), b: Optional[int] = Query(None, ge=1),
                  db: Session = Depends(get_session)) -> Dict[str, Any]:
    p = _proc(db, pid)
    b = b or p.version
    da, dbb = version_definition(db, p, a), version_definition(db, p, b)
    if da is None or dbb is None:
        raise HTTPException(404, "Версия не найдена")
    return {"a": a, "b": b, **diff(da, dbb)}


# ---------------------------------------------------------------- выкладка
def release_out(r: Release, db: Session) -> Dict[str, Any]:
    p = db.get(Process, r.process_id)
    iso = lambda t: t.replace(tzinfo=dt.timezone.utc).isoformat() if t else None
    return {"id": r.id, "process_id": r.process_id, "process_name": p.name if p else None, "env": r.env,
            "version": r.version, "previous": r.previous, "status": r.status, "comment": r.comment,
            "requested_by": r.requested_by, "decided_by": r.decided_by, "decision_comment": r.decision_comment,
            "created_at": iso(r.created_at), "decided_at": iso(r.decided_at)}


def environments(db: Session, p: Process) -> Dict[str, Any]:
    pending = db.execute(select(Release).where(Release.process_id == p.id, Release.status == "pending")
                         .order_by(Release.id.desc())).scalars().all()
    last = {}
    for env in ("test", "prod"):
        r = db.execute(select(Release).where(Release.process_id == p.id, Release.env == env, Release.status == "approved")
                       .order_by(Release.id.desc())).scalars().first()
        last[env] = release_out(r, db) if r else None
    return {"dev": p.version, "test": p.test_version, "prod": p.prod_version, "last": last,
            "pending": [release_out(r, db) for r in pending], "four_eyes": {e: four_eyes(e) for e in ("test", "prod")}}


@router.get("/api/processes/{pid}/environments", dependencies=[Depends(VIEW)])
def env_endpoint(pid: int, db: Session = Depends(get_session)) -> Dict[str, Any]:
    return environments(db, _proc(db, pid))


class ReleaseIn(BaseModel):
    env: str = Field(pattern="^(test|prod)$")
    version: Optional[int] = None       # пусто — последняя (dev) для теста, текущая тестовая — для прода
    comment: str = Field("", max_length=2000)


def _apply(db: Session, p: Process, r: Release, who: Principal) -> None:
    r.previous = getattr(p, f"{r.env}_version")
    setattr(p, f"{r.env}_version", r.version)
    r.status, r.decided_by, r.decided_at = "approved", who.username, utcnow()
    db.commit()
    audit(db, who, "process.release", "process", p.id, {"env": r.env, "version": r.version, "previous": r.previous,
                                                         "requested_by": r.requested_by})


@router.post("/api/processes/{pid}/releases", status_code=201)
def request_release(pid: int, body: ReleaseIn, db: Session = Depends(get_session),
                    who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    p = _proc(db, pid)
    version = body.version or (p.test_version if body.env == "prod" and p.test_version else p.version)
    if version_definition(db, p, version) is None:
        raise HTTPException(404, f"Версии {version} нет")
    if body.env == "prod" and os.environ.get("RPA_PROMOTE_VIA_TEST") == "1" and version != p.test_version:
        raise HTTPException(409, f"В прод можно выложить только версию из теста (сейчас там v{p.test_version or '—'})")
    if getattr(p, f"{body.env}_version") == version:
        raise HTTPException(409, f"Версия {version} уже в окружении {body.env}")
    from rpa_engine.runner import validate

    errors = validate(version_definition(db, p, version))
    if errors:
        raise HTTPException(422, "Версия не проходит проверку: " + "; ".join(errors[:5]))
    for old in db.execute(select(Release).where(Release.process_id == pid, Release.env == body.env,
                                                Release.status == "pending")).scalars():
        old.status, old.decided_by, old.decided_at = "cancelled", who.username, utcnow()  # новая заявка заменяет старую
    r = Release(process_id=pid, env=body.env, version=version, comment=body.comment, requested_by=who.username)
    db.add(r)
    db.commit()
    audit(db, who, "process.release_request", "process", pid, {"env": body.env, "version": version})
    if not four_eyes(body.env):
        _apply(db, p, r, who)
    return release_out(r, db)


@router.get("/api/releases", dependencies=[Depends(VIEW)])
def list_releases(status: str = Query("pending", pattern="^(pending|all)$"), limit: int = Query(100, le=500),
                  db: Session = Depends(get_session)) -> List[Dict[str, Any]]:
    q = select(Release).order_by(Release.id.desc()).limit(limit)
    if status == "pending":
        q = q.where(Release.status == "pending")
    return [release_out(r, db) for r in db.execute(q).scalars()]


@router.get("/api/releases/{rid}", dependencies=[Depends(VIEW)])
def get_release(rid: int, db: Session = Depends(get_session)) -> Dict[str, Any]:
    r = db.get(Release, rid)
    if r is None:
        raise HTTPException(404, "Заявка не найдена")
    p = _proc(db, r.process_id)
    base = r.previous if r.status == "approved" else getattr(p, f"{r.env}_version")
    out = release_out(r, db)
    new = version_definition(db, p, r.version) or {}
    out["diff_from"] = base
    out["diff"] = diff(version_definition(db, p, base) or {}, new) if base else diff({}, new)
    return out


class DecisionIn(BaseModel):
    comment: str = Field("", max_length=2000)


def _decide(db: Session, rid: int, who: Principal) -> Tuple[Release, Process]:
    r = db.get(Release, rid)
    if r is None:
        raise HTTPException(404, "Заявка не найдена")
    if r.status != "pending":
        raise HTTPException(409, "Заявка уже рассмотрена")
    if r.requested_by == who.username:
        raise HTTPException(403, "Правило «четырёх глаз»: подтверждает другой пользователь, не автор заявки")
    return r, _proc(db, r.process_id)


@router.post("/api/releases/{rid}/approve")
def approve(rid: int, body: DecisionIn, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    r, p = _decide(db, rid, who)
    r.decision_comment = body.comment
    _apply(db, p, r, who)
    return release_out(r, db)


@router.post("/api/releases/{rid}/reject")
def reject(rid: int, body: DecisionIn, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    r, p = _decide(db, rid, who)
    r.status, r.decided_by, r.decided_at, r.decision_comment = "rejected", who.username, utcnow(), body.comment
    db.commit()
    audit(db, who, "process.release_reject", "process", p.id, {"env": r.env, "version": r.version})
    return release_out(r, db)


@router.post("/api/releases/{rid}/cancel")
def cancel(rid: int, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    r = db.get(Release, rid)
    if r is None or r.status != "pending":
        raise HTTPException(409, "Нечего отменять")
    if r.requested_by != who.username and not who.can("admin"):
        raise HTTPException(403, "Отменить может автор заявки или администратор")
    r.status, r.decided_by, r.decided_at = "cancelled", who.username, utcnow()
    db.commit()
    return release_out(r, db)
