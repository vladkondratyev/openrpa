"""HashiCorp Vault как хранилище секретов.

Значение секрета в разделе «Секреты» может быть ссылкой вместо самого пароля:

    vault:secret/data/bank/abs#password      — KV v2 (путь с /data/)
    vault:kv/bank/abs#password               — KV v1

Оркестратор читает значение из Vault в момент выдачи задачи роботу, в своей базе
пароль не хранится. Настройки — переменные окружения оркестратора:

    RPA_VAULT_ADDR=https://vault.bank.local:8200
    RPA_VAULT_TOKEN=hvs.…                               — или AppRole:
    RPA_VAULT_ROLE_ID=…  RPA_VAULT_SECRET_ID=…  (RPA_VAULT_APPROLE_PATH=approle)
    RPA_VAULT_NAMESPACE=…  (Vault Enterprise)   RPA_VAULT_CACERT=/path/ca.pem
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, Optional, Tuple

PREFIX = "vault:"
_lock = threading.Lock()
_token: Dict[str, Any] = {"value": None, "expires": 0.0}
_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
CACHE_SECONDS = 60


class VaultError(RuntimeError):
    pass


def is_ref(value: Optional[str]) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def _addr() -> str:
    addr = os.environ.get("RPA_VAULT_ADDR", "").rstrip("/")
    if not addr:
        raise VaultError("Секрет ссылается на Vault, но RPA_VAULT_ADDR не задан")
    return addr


def _client() -> Any:
    import httpx

    verify: Any = os.environ.get("RPA_VAULT_CACERT") or True
    headers = {}
    if os.environ.get("RPA_VAULT_NAMESPACE"):
        headers["X-Vault-Namespace"] = os.environ["RPA_VAULT_NAMESPACE"]
    return httpx.Client(base_url=_addr(), timeout=20, verify=verify, headers=headers)


def _get_token(c: Any) -> str:
    if os.environ.get("RPA_VAULT_TOKEN"):
        return os.environ["RPA_VAULT_TOKEN"]
    role, secret = os.environ.get("RPA_VAULT_ROLE_ID"), os.environ.get("RPA_VAULT_SECRET_ID")
    if not (role and secret):
        raise VaultError("Для Vault задайте RPA_VAULT_TOKEN или RPA_VAULT_ROLE_ID + RPA_VAULT_SECRET_ID")
    with _lock:
        if _token["value"] and _token["expires"] > time.time() + 30:
            return _token["value"]
        path = os.environ.get("RPA_VAULT_APPROLE_PATH", "approle")
        r = c.post(f"/v1/auth/{path}/login", json={"role_id": role, "secret_id": secret})
        if r.status_code >= 400:
            raise VaultError(f"Vault AppRole: вход не выполнен ({r.status_code})")
        auth = r.json()["auth"]
        _token.update(value=auth["client_token"], expires=time.time() + int(auth.get("lease_duration") or 600))
        return _token["value"]


def resolve(ref: str) -> str:
    """vault:mount/path#field → значение поля."""
    body = ref[len(PREFIX):].strip().lstrip("/")
    path, _, field = body.partition("#")
    if not path or not field:
        raise VaultError(f"Ссылка на Vault должна быть вида vault:путь#поле, а не «{ref}»")
    cached = _cache.get(path)
    if cached and cached[0] > time.time():
        data = cached[1]
    else:
        with _client() as c:
            r = c.get(f"/v1/{path}", headers={"X-Vault-Token": _get_token(c)})
        if r.status_code == 404:
            raise VaultError(f"Vault: путь {path} не найден")
        if r.status_code >= 400:
            raise VaultError(f"Vault {r.status_code}: нет доступа к {path}")
        payload = r.json().get("data") or {}
        data = payload.get("data") if isinstance(payload.get("data"), dict) and "/data/" in f"/{path}" else payload
        _cache[path] = (time.time() + CACHE_SECONDS, data)
    if field not in data:
        raise VaultError(f"Vault: в {path} нет поля «{field}»")
    return str(data[field])


def maybe_resolve(value: str) -> str:
    return resolve(value) if is_ref(value) else value
