"""Токены доступа к внешним системам с ротацией refresh-токена (OpenID Connect, Refresh Token Flow).

Диадок: при каждом обновлении identity.kontur.ru выдаёт новый refresh-токен, старый перестаёт действовать.
Поэтому обновляет токен только оркестратор (под блокировкой) и сразу сохраняет новый refresh-токен
в хранилище секретов; роботы получают готовый токен доступа через /api/agent/oauth/diadoc/token.

Секреты: diadoc_client_id, diadoc_client_secret, diadoc_refresh_token.
RPA_DIADOC_IDENTITY — адрес выдачи токенов (по умолчанию https://identity.kontur.ru/connect/token).
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, Optional, Tuple

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AuditLog, Secret, get_session, utcnow
from .security import ROBOT, decrypt, encrypt

router = APIRouter()
_lock = threading.Lock()
_cache: Dict[str, Tuple[str, float]] = {}
PROVIDERS = {"diadoc": {"identity_env": "RPA_DIADOC_IDENTITY",
                        "identity": "https://identity.kontur.ru/connect/token", "prefix": "diadoc"}}


def _secret(db: Session, name: str) -> Optional[str]:
    from .vault import maybe_resolve
    row = db.execute(select(Secret).where(Secret.name == name)).scalar_one_or_none()
    return maybe_resolve(decrypt(row.value_enc)) if row else None


def access_token(db: Session, provider: str, job_id: Any = None) -> str:
    cfg = PROVIDERS.get(provider)
    if cfg is None:
        raise HTTPException(404, f"Неизвестный провайдер {provider}")
    with _lock:
        hit = _cache.get(provider)
        if hit and hit[1] - 120 > time.time():
            return hit[0]
        pre = cfg["prefix"]
        cid, csec, refresh = (_secret(db, f"{pre}_{k}") for k in ("client_id", "client_secret", "refresh_token"))
        if not (cid and csec and refresh):
            raise HTTPException(422, f"Добавьте секреты {pre}_client_id, {pre}_client_secret и {pre}_refresh_token")
        url = os.environ.get(cfg["identity_env"], cfg["identity"])
        r = httpx.post(url, data={"grant_type": "refresh_token", "client_id": cid, "client_secret": csec,
                                  "refresh_token": refresh}, timeout=30)
        if r.status_code >= 400:
            db.add(AuditLog(username="robot", action="oauth.refresh_failed", entity="secret",
                            details={"provider": provider, "status": r.status_code, "job": job_id}))
            db.commit()
            raise HTTPException(502, f"{provider}: токен не обновлён ({r.status_code}) — выпустите новый refresh-токен "
                                     "в кабинете интегратора и обновите секрет")
        data = r.json()
        new_refresh = data.get("refresh_token")
        if new_refresh and new_refresh != refresh:  # старый больше не действует — сохраняем сразу
            row = db.execute(select(Secret).where(Secret.name == f"{pre}_refresh_token")).scalar_one()
            if not decrypt(row.value_enc).startswith("vault:"):
                row.value_enc, row.updated_by, row.updated_at = encrypt(new_refresh), "oauth-rotation", utcnow()
        db.add(AuditLog(username="robot", action="oauth.refresh", entity="secret",
                        details={"provider": provider, "job": job_id}))
        db.commit()
        token = data["access_token"]
        _cache[provider] = (token, time.time() + float(data.get("expires_in") or 3600))
        return token


class TokenIn(BaseModel):
    job_id: Optional[int] = None


@router.post("/api/agent/oauth/{provider}/token", dependencies=[Depends(ROBOT)])
def agent_token(provider: str, body: TokenIn, db: Session = Depends(get_session)) -> Dict[str, Any]:
    return {"access_token": access_token(db, provider, body.job_id)}
