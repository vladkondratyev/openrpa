"""Маркетплейс блоков: каталог пакетов, установка с проверкой SHA-256, раздача роботам.

Пакет — Python-модуль с блоками (@block), типы которых начинаются с имени пакета. Это код: он выполняется
в оркестраторе (чтобы блоки появились в дизайнере) и на роботах. Поэтому ставит пакеты только
администратор, из каталога — с проверкой контрольной суммы, всё пишется в аудит.

  RPA_MARKETPLACE_URL=https://rpa.qso-log.ru/marketplace/index.json   (по умолчанию; свой корпоративный каталог —
                                                                  любой JSON того же формата)

Формат каталога: {"packages": [{"name", "version", "title", "description", "author", "license",
  "category", "url", "sha256", "requirements": [...], "blocks": [{"type", "title"}], "homepage"}]}
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from rpa_engine.registry import PACKAGE_NAME_RE, load_package, package_sha256, unload_package

from .models import BlockPackage, SessionLocal, get_session, utcnow
from .security import ADMIN, ROBOT, VIEW, Principal, audit

log = logging.getLogger("rpa.marketplace")
router = APIRouter()
DEFAULT_INDEX = "https://rpa.qso-log.ru/marketplace/index.json"
_index_cache: Dict[str, Any] = {}


def index_url() -> str:
    return os.environ.get("RPA_MARKETPLACE_URL", DEFAULT_INDEX).strip()


def fetch_index(force: bool = False) -> Dict[str, Any]:
    url = index_url()
    hit = _index_cache.get(url)
    if hit and not force and hit[0] > time.time():
        return hit[1]
    r = httpx.get(url, timeout=20, follow_redirects=True)
    r.raise_for_status()
    data = r.json()
    for p in data.get("packages") or []:
        if p.get("url"):
            p["url"] = urljoin(url, p["url"])  # относительные ссылки — от адреса каталога
    _index_cache[url] = (time.time() + 600, data)
    return data


def packages_digest(db: Session) -> str:
    """Отпечаток набора включённых пакетов — робот сравнивает его и при изменении скачивает пакеты."""
    rows = db.execute(select(BlockPackage.name, BlockPackage.sha256).where(BlockPackage.enabled.is_(True))
                      .order_by(BlockPackage.name)).all()
    return hashlib.sha256(";".join(f"{n}:{h}" for n, h in rows).encode()).hexdigest()[:16] if rows else ""


def load_all() -> None:
    """При старте оркестратора: включённые пакеты — в реестр блоков (для дизайнера и проверки)."""
    with SessionLocal() as db:
        for p in db.execute(select(BlockPackage).where(BlockPackage.enabled.is_(True))).scalars():
            try:
                p.block_types = load_package(p.name, p.code, p.version)
                p.error = None
            except Exception as exc:
                p.error = f"{type(exc).__name__}: {exc}"
                log.error("Пакет блоков %s не загружен: %s", p.name, exc)
        db.commit()


def out(p: BlockPackage, full: bool = False) -> Dict[str, Any]:
    d = {"name": p.name, "version": p.version, "title": p.title, "description": p.description, "source": p.source,
         "source_url": p.source_url, "sha256": p.sha256, "blocks": p.block_types or [], "enabled": p.enabled,
         "error": p.error, "installed_by": p.installed_by,
         "installed_at": p.installed_at.isoformat() + "Z" if p.installed_at else None,
         "requirements": (p.manifest or {}).get("requirements", [])}
    if full:
        d["code"] = p.code
    return d


def _install(db: Session, who: Principal, name: str, code: str, meta: Dict[str, Any], source: str) -> BlockPackage:
    try:
        types = load_package(name, code, str(meta.get("version") or ""))
    except Exception as exc:
        raise HTTPException(422, f"Пакет не загрузился: {type(exc).__name__}: {exc}") from None
    p = db.execute(select(BlockPackage).where(BlockPackage.name == name)).scalar_one_or_none()
    old = p.version if p else None
    if p is None:
        p = BlockPackage(name=name)
        db.add(p)
    p.version, p.title = str(meta.get("version") or ""), str(meta.get("title") or name)
    p.description, p.source, p.source_url = str(meta.get("description") or ""), source, str(meta.get("url") or "")
    p.code, p.sha256, p.block_types, p.enabled, p.error = code, package_sha256(code), types, True, None
    p.manifest = {k: v for k, v in meta.items() if k not in ("code",)}
    p.installed_by, p.installed_at = who.username, utcnow()
    db.commit()
    audit(db, who, "package.install", "package", p.id, {"name": name, "version": p.version, "previous": old,
                                                        "source": source, "sha256": p.sha256})
    return p


@router.get("/api/marketplace", dependencies=[Depends(VIEW)])
def catalog(refresh: bool = False, db: Session = Depends(get_session)) -> Dict[str, Any]:
    installed = {p.name: p for p in db.execute(select(BlockPackage)).scalars()}
    try:
        data = fetch_index(force=refresh)
        error = None
    except Exception as exc:
        data, error = {"packages": []}, f"Каталог недоступен ({index_url()}): {exc}"
    items = []
    for e in data.get("packages") or []:
        inst = installed.get(e.get("name"))
        items.append({**e, "installed_version": inst.version if inst else None,
                      "update": bool(inst and inst.version != e.get("version")),
                      "enabled": inst.enabled if inst else None})
    return {"index": index_url(), "error": error, "packages": items}


@router.get("/api/packages", dependencies=[Depends(VIEW)])
def list_packages(db: Session = Depends(get_session)) -> List[Dict[str, Any]]:
    return [out(p) for p in db.execute(select(BlockPackage).order_by(BlockPackage.name)).scalars()]


@router.get("/api/packages/{name}", dependencies=[Depends(VIEW)])
def get_package(name: str, db: Session = Depends(get_session)) -> Dict[str, Any]:
    p = db.execute(select(BlockPackage).where(BlockPackage.name == name)).scalar_one_or_none()
    if p is None:
        raise HTTPException(404, "Пакет не установлен")
    return out(p, full=True)  # исходный код виден всем, кто видит процессы: пакет должен быть проверяемым


class InstallIn(BaseModel):
    name: str


@router.post("/api/packages/install", status_code=201)
def install(body: InstallIn, db: Session = Depends(get_session), who: Principal = Depends(ADMIN)) -> Dict[str, Any]:
    try:
        entry = next((e for e in fetch_index(force=True).get("packages") or [] if e.get("name") == body.name), None)
    except Exception as exc:
        raise HTTPException(502, f"Каталог недоступен: {exc}") from None
    if entry is None:
        raise HTTPException(404, f"Пакета «{body.name}» нет в каталоге")
    if not entry.get("sha256") or not entry.get("url"):
        raise HTTPException(422, "В каталоге у пакета нет url или sha256 — установка без проверки запрещена")
    r = httpx.get(entry["url"], timeout=30, follow_redirects=True)
    if r.status_code != 200:
        raise HTTPException(502, f"Не удалось скачать пакет: {r.status_code}")
    code = r.content.decode("utf-8")
    if package_sha256(code) != entry["sha256"].lower():
        audit(db, who, "package.checksum_mismatch", "package", "", {"name": body.name, "url": entry["url"]})
        raise HTTPException(422, "Контрольная сумма пакета не совпадает с каталогом — установка отменена")
    return out(_install(db, who, body.name, code, entry, "marketplace"))


class UploadIn(BaseModel):
    name: str
    code: str = Field(min_length=10, max_length=500_000)
    version: str = ""
    title: str = ""
    description: str = ""


@router.post("/api/packages/upload", status_code=201)
def upload(body: UploadIn, db: Session = Depends(get_session), who: Principal = Depends(ADMIN)) -> Dict[str, Any]:
    if not PACKAGE_NAME_RE.match(body.name):
        raise HTTPException(422, "Имя пакета: латиница в нижнем регистре, цифры и _, начинается с буквы")
    meta = {"version": body.version, "title": body.title, "description": body.description}
    return out(_install(db, who, body.name, body.code, meta, "upload"))


class PatchIn(BaseModel):
    enabled: bool


@router.patch("/api/packages/{name}")
def patch(name: str, body: PatchIn, db: Session = Depends(get_session), who: Principal = Depends(ADMIN)) -> Dict[str, Any]:
    p = db.execute(select(BlockPackage).where(BlockPackage.name == name)).scalar_one_or_none()
    if p is None:
        raise HTTPException(404, "Пакет не установлен")
    p.enabled = body.enabled
    if body.enabled:
        try:
            p.block_types, p.error = load_package(p.name, p.code, p.version), None
        except Exception as exc:
            raise HTTPException(422, f"Пакет не загрузился: {exc}") from None
    else:
        unload_package(p.name)
    db.commit()
    audit(db, who, "package.enable" if body.enabled else "package.disable", "package", p.id, {"name": name})
    return out(p)


@router.delete("/api/packages/{name}")
def remove(name: str, db: Session = Depends(get_session), who: Principal = Depends(ADMIN)) -> Dict[str, Any]:
    p = db.execute(select(BlockPackage).where(BlockPackage.name == name)).scalar_one_or_none()
    if p is None:
        raise HTTPException(404, "Пакет не установлен")
    unload_package(p.name)
    db.delete(p)
    db.commit()
    audit(db, who, "package.delete", "package", "", {"name": name})
    return {"ok": True}


@router.get("/api/agent/packages", dependencies=[Depends(ROBOT)])
def agent_packages(db: Session = Depends(get_session)) -> Dict[str, Any]:
    rows = db.execute(select(BlockPackage).where(BlockPackage.enabled.is_(True)).order_by(BlockPackage.name)).scalars()
    return {"digest": packages_digest(db),
            "packages": [{"name": p.name, "version": p.version, "sha256": p.sha256, "code": p.code,
                          "requirements": (p.manifest or {}).get("requirements", [])} for p in rows]}
