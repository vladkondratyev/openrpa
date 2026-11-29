"""Корпоративный вход (SSO): OpenID Connect и SAML 2.0.

OIDC (Keycloak, ADFS, Microsoft Entra ID, Яндекс 360 для бизнеса, Blitz Identity, Avanpost, Okta…):
  RPA_OIDC_ISSUER=https://sso.corp.local/realms/corp     адрес издателя (берётся /.well-known/openid-configuration)
  RPA_OIDC_CLIENT_ID=gebrpa
  RPA_OIDC_CLIENT_SECRET=…                              конфиденциальный клиент; без него — публичный с PKCE
  RPA_OIDC_SCOPES=openid profile email                  (по умолчанию)
  RPA_OIDC_ROLE_CLAIM=groups                            claim со списком групп/ролей (можно a.b.c для вложенных)
  RPA_OIDC_ROLES=RPA-Admins=admin;RPA-Dev=developer;RPA-Ops=operator
  RPA_OIDC_DEFAULT_ROLE=viewer                          роль, если группы не совпали; пусто — вход запрещён
  RPA_OIDC_USERNAME_CLAIM=preferred_username            (запасные: email, sub)
  RPA_OIDC_NAME=Корпоративный вход                      подпись кнопки
  RPA_PUBLIC_URL=https://rpa.company.ru                 адрес оркестратора: redirect_uri = {RPA_PUBLIC_URL}/api/auth/oidc/callback

SAML 2.0 (ADFS, Shibboleth, Keycloak, Blitz…) — необязательная зависимость python3-saml (pip install python3-saml):
  RPA_SAML_IDP_METADATA=https://adfs.corp.local/FederationMetadata/2007-06/FederationMetadata.xml  (URL или путь)
  RPA_SAML_SP_ENTITY_ID={RPA_PUBLIC_URL}/api/auth/saml/metadata  (по умолчанию)
  RPA_SAML_ROLE_ATTRIBUTE=http://schemas.xmlsoap.org/claims/Group
  RPA_SAML_ROLES, RPA_SAML_DEFAULT_ROLE, RPA_SAML_USERNAME_ATTRIBUTE (по умолчанию — NameID), RPA_SAML_NAME

После входа браузер получает одноразовый код (60 с) в адресе /#/sso/<код>, интерфейс меняет его на токен
сессии — токен не попадает в журналы веб-серверов и историю браузера.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import logging
import os
import secrets as pysecrets
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import ApiToken, AuditLog, User, get_session, utcnow
from .security import ROLES, decrypt, encrypt, issue_token, token_hash

log = logging.getLogger("rpa.sso")
router = APIRouter()
COOKIE = "gebrpa_sso"
_cache: Dict[str, Tuple[float, Any]] = {}
# SAML: ответ провайдера приходит кросс-сайтовым POST, cookie SameSite=Lax в нём нет — номера выданных
# запросов (для проверки InResponseTo) и уже принятых утверждений (защита от повтора) храним на сервере.
_saml_requests: Dict[str, float] = {}
_saml_seen: Dict[str, float] = {}


def _remember(store: Dict[str, float], key: str, ttl: float = 600) -> None:
    now = time.time()
    for k in [k for k, exp in store.items() if exp < now]:
        store.pop(k, None)
    store[key] = now + ttl


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def public_url(request: Request) -> str:
    return (env("RPA_PUBLIC_URL") or str(request.base_url)).rstrip("/")


def _cached(key: str, ttl: float, load: Any) -> Any:
    hit = _cache.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    value = load()
    _cache[key] = (time.time() + ttl, value)
    return value


def _b64url(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def map_role(groups: Any, mapping: str, default: str) -> Optional[str]:
    """Самая сильная роль из совпавших групп. Группы сравниваются без учёта регистра; для DN из AD
    достаточно совпадения CN (CN=RPA-Admins,OU=… ↔ RPA-Admins)."""
    if isinstance(groups, str):
        groups = [groups]
    names = set()
    for g in groups or []:
        g = str(g).strip()
        names.add(g.lower())
        if g.upper().startswith("CN="):
            names.add(g.split(",")[0][3:].lower())
    best = None
    for pair in mapping.split(";"):
        group, _, role = pair.rpartition("=")  # «CN=RPA-Admins,OU=…,DC=corp=admin» — роль после последнего «=»
        group, role = group.strip(), role.strip()
        if not group or role not in ROLES:
            continue
        cn = group.split(",")[0][3:] if group.upper().startswith("CN=") else group
        if group.lower() in names or cn.lower() in names:
            if best is None or ROLES.index(role) > ROLES.index(best):
                best = role
    if best is None and default in ROLES:
        best = default
    return best


def login_user(db: Session, username: str, full_name: str, role: Optional[str], source: str) -> str:
    """Создаёт/обновляет пользователя SSO и возвращает одноразовый код для интерфейса."""
    if not role:
        db.add(AuditLog(username=username, action="auth.failed", entity="user", details={"via": source, "reason": "no role"}))
        db.commit()
        raise HTTPException(403, "Вход запрещён: ваши группы не сопоставлены ни с одной ролью GebRPA")
    user = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
    if user is None:
        user = User(username=username, source=source, role=role)
        db.add(user)
    elif user.source == "local" and user.password_hash:
        raise HTTPException(409, f"Пользователь {username} уже есть с локальным паролем — войдите паролем "
                                 "или попросите администратора удалить локальную учётную запись")
    if user.active is False:  # у нового пользователя active ещё None — значение по умолчанию ставится при вставке
        raise HTTPException(403, "Учётная запись отключена")
    if user.role != "admin":  # администратора, назначенного вручную, не понижаем
        user.role = role
    user.full_name = full_name or user.full_name
    user.source = source
    user.last_login = utcnow()
    db.commit()
    code = "sso_" + pysecrets.token_urlsafe(24)
    db.add(ApiToken(user_id=user.id, token_hash=token_hash(code), kind="sso_code", name=source,
                    expires_at=utcnow() + dt.timedelta(seconds=60)))
    db.add(AuditLog(username=username, action="auth.login", entity="user", entity_id=str(user.id),
                    details={"via": source, "role": user.role}))
    db.commit()
    return code


# ================================================================ JWT (id_token)
def _jwk_public_key(jwk: Dict[str, Any]) -> Any:
    from cryptography.hazmat.primitives.asymmetric import ec, rsa

    if jwk.get("kty") == "RSA":
        n = int.from_bytes(_b64url(jwk["n"]), "big")
        e = int.from_bytes(_b64url(jwk["e"]), "big")
        return rsa.RSAPublicNumbers(e, n).public_key()
    if jwk.get("kty") == "EC":
        curve = {"P-256": ec.SECP256R1(), "P-384": ec.SECP384R1(), "P-521": ec.SECP521R1()}[jwk["crv"]]
        x = int.from_bytes(_b64url(jwk["x"]), "big")
        y = int.from_bytes(_b64url(jwk["y"]), "big")
        return ec.EllipticCurvePublicNumbers(x, y, curve).public_key()
    raise ValueError(f"Неподдерживаемый тип ключа {jwk.get('kty')}")


ALGS = {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"}


def verify_jwt(token: str, jwks: Dict[str, Any], issuer: str, audience: str, nonce: Optional[str] = None,
               leeway: int = 120) -> Dict[str, Any]:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding, utils

    try:
        h64, p64, s64 = token.split(".")
        header, claims, sig = json.loads(_b64url(h64)), json.loads(_b64url(p64)), _b64url(s64)
    except (ValueError, TypeError) as exc:
        raise ValueError("id_token повреждён") from exc
    alg = header.get("alg")
    if alg not in ALGS:  # none и HS* (симметричные) не принимаем
        raise ValueError(f"Недопустимый алгоритм подписи id_token: {alg}")
    keys = [k for k in jwks.get("keys", []) if not header.get("kid") or k.get("kid") == header.get("kid")]
    if not keys:
        raise ValueError("Ключ подписи id_token не найден в JWKS провайдера")
    digest = {"256": hashes.SHA256(), "384": hashes.SHA384(), "512": hashes.SHA512()}[alg[2:]]
    data = f"{h64}.{p64}".encode()
    ok = False
    for jwk in keys:
        try:
            key = _jwk_public_key(jwk)
            if alg.startswith("RS"):
                key.verify(sig, data, padding.PKCS1v15(), digest)
            elif alg.startswith("PS"):
                key.verify(sig, data, padding.PSS(mgf=padding.MGF1(digest), salt_length=digest.digest_size), digest)
            else:
                half = len(sig) // 2
                der = utils.encode_dss_signature(int.from_bytes(sig[:half], "big"), int.from_bytes(sig[half:], "big"))
                key.verify(der, data, ec.ECDSA(digest))
            ok = True
            break
        except (InvalidSignature, ValueError, KeyError, TypeError, AttributeError):
            continue
    if not ok:
        raise ValueError("Подпись id_token не прошла проверку")
    now = time.time()
    if claims.get("iss") != issuer:
        raise ValueError(f"Чужой издатель id_token: {claims.get('iss')}")
    aud = claims.get("aud")
    if audience not in (aud if isinstance(aud, list) else [aud]):
        raise ValueError("id_token выпущен для другого клиента")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") not in (None, audience):
        raise ValueError("id_token: azp не совпадает с client_id")
    if float(claims.get("exp", 0)) + leeway < now:
        raise ValueError("Срок действия id_token истёк")
    if claims.get("nbf") and float(claims["nbf"]) - leeway > now:
        raise ValueError("id_token ещё не действует")
    if nonce is not None and claims.get("nonce") != nonce:
        raise ValueError("nonce не совпадает — возможна подмена ответа")
    return claims


# ================================================================ OIDC
def oidc_enabled() -> bool:
    return bool(env("RPA_OIDC_ISSUER") and env("RPA_OIDC_CLIENT_ID"))


def oidc_config() -> Dict[str, Any]:
    issuer = env("RPA_OIDC_ISSUER").rstrip("/")

    def load() -> Dict[str, Any]:
        r = httpx.get(issuer + "/.well-known/openid-configuration", timeout=15)
        r.raise_for_status()
        return r.json()
    return _cached("oidc:" + issuer, 3600, load)


def oidc_jwks(uri: str, refresh: bool = False) -> Dict[str, Any]:
    if refresh:
        _cache.pop("jwks:" + uri, None)

    def load() -> Dict[str, Any]:
        r = httpx.get(uri, timeout=15)
        r.raise_for_status()
        return r.json()
    return _cached("jwks:" + uri, 3600, load)


def _claim(claims: Dict[str, Any], path: str) -> Any:
    cur: Any = claims
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _set_cookie(resp: Response, request: Request, data: Dict[str, Any]) -> None:
    resp.set_cookie(COOKIE, encrypt(json.dumps(data)), max_age=600, httponly=True, samesite="lax",
                    secure=public_url(request).startswith("https"), path="/api/auth")


def _read_cookie(request: Request) -> Dict[str, Any]:
    raw = request.cookies.get(COOKIE)
    if not raw:
        raise HTTPException(400, "Сессия входа не найдена или устарела — начните вход заново")
    try:
        data = json.loads(decrypt(raw))
    except Exception:
        raise HTTPException(400, "Сессия входа повреждена — начните вход заново") from None
    if data.get("exp", 0) < time.time():
        raise HTTPException(400, "Время на вход истекло — начните заново")
    return data


@router.get("/api/auth/sso")
def sso_info() -> Dict[str, Any]:
    providers = []
    if oidc_enabled():
        providers.append({"kind": "oidc", "name": env("RPA_OIDC_NAME", "Корпоративный вход"),
                          "url": "/api/auth/oidc/start"})
    if env("RPA_SAML_IDP_METADATA"):
        providers.append({"kind": "saml", "name": env("RPA_SAML_NAME", "Вход через SAML"), "url": "/api/auth/saml/start"})
    return {"providers": providers}


@router.get("/api/auth/oidc/start")
def oidc_start(request: Request) -> Response:
    if not oidc_enabled():
        raise HTTPException(404, "OIDC не настроен (RPA_OIDC_ISSUER, RPA_OIDC_CLIENT_ID)")
    cfg = oidc_config()
    state, nonce, verifier = (pysecrets.token_urlsafe(24) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {"response_type": "code", "client_id": env("RPA_OIDC_CLIENT_ID"),
              "redirect_uri": public_url(request) + "/api/auth/oidc/callback",
              "scope": env("RPA_OIDC_SCOPES", "openid profile email"), "state": state, "nonce": nonce,
              "code_challenge": challenge, "code_challenge_method": "S256"}
    resp = RedirectResponse(cfg["authorization_endpoint"] + ("&" if "?" in cfg["authorization_endpoint"] else "?")
                            + urlencode(params), status_code=302)
    _set_cookie(resp, request, {"state": state, "nonce": nonce, "verifier": verifier, "exp": time.time() + 600})
    return resp


@router.get("/api/auth/oidc/callback")
def oidc_callback(request: Request, code: str = "", state: str = "", error: str = "",
                  error_description: str = "", db: Session = Depends(get_session)) -> Response:
    if error:
        raise HTTPException(401, f"Провайдер отказал во входе: {error} {error_description}".strip())
    saved = _read_cookie(request)
    if not state or not pysecrets.compare_digest(state, saved.get("state", "")):
        raise HTTPException(400, "state не совпадает — возможна подмена запроса")
    cfg = oidc_config()
    client_id, secret = env("RPA_OIDC_CLIENT_ID"), env("RPA_OIDC_CLIENT_SECRET")
    form = {"grant_type": "authorization_code", "code": code, "code_verifier": saved["verifier"],
            "redirect_uri": public_url(request) + "/api/auth/oidc/callback", "client_id": client_id}
    auth = None
    if secret:
        methods = cfg.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if "client_secret_basic" in methods:
            auth = (client_id, secret)
        else:
            form["client_secret"] = secret
    r = httpx.post(cfg["token_endpoint"], data=form, auth=auth, timeout=20, headers={"Accept": "application/json"})
    if r.status_code >= 400:
        raise HTTPException(401, f"Провайдер не выдал токен: {r.status_code} {r.text[:300]}")
    id_token = r.json().get("id_token")
    if not id_token:
        raise HTTPException(401, "Провайдер не вернул id_token (нужен scope openid)")
    issuer = cfg.get("issuer") or env("RPA_OIDC_ISSUER").rstrip("/")
    try:
        try:
            claims = verify_jwt(id_token, oidc_jwks(cfg["jwks_uri"]), issuer, client_id, saved["nonce"])
        except ValueError as exc:
            if "Ключ подписи" not in str(exc):
                raise
            claims = verify_jwt(id_token, oidc_jwks(cfg["jwks_uri"], refresh=True), issuer, client_id, saved["nonce"])
    except ValueError as exc:
        db.add(AuditLog(username="", action="auth.failed", entity="user", details={"via": "oidc", "reason": str(exc)}))
        db.commit()
        raise HTTPException(401, f"Вход отклонён: {exc}") from None
    groups = _claim(claims, env("RPA_OIDC_ROLE_CLAIM", "groups"))
    if groups is None and cfg.get("userinfo_endpoint"):  # группы часто отдаются только в userinfo
        access = r.json().get("access_token")
        if access:
            ui = httpx.get(cfg["userinfo_endpoint"], headers={"Authorization": f"Bearer {access}"}, timeout=15)
            if ui.status_code == 200 and ui.json().get("sub") == claims.get("sub"):
                groups = _claim(ui.json(), env("RPA_OIDC_ROLE_CLAIM", "groups"))
                claims = {**ui.json(), **claims}
    username = next((str(claims[k]) for k in (env("RPA_OIDC_USERNAME_CLAIM", "preferred_username"), "email", "sub")
                     if claims.get(k)), "")
    role = map_role(groups, env("RPA_OIDC_ROLES"), env("RPA_OIDC_DEFAULT_ROLE"))
    one_time = login_user(db, username, str(claims.get("name") or ""), role, "oidc")
    resp = RedirectResponse(f"/#/sso/{one_time}", status_code=302)
    resp.delete_cookie(COOKIE, path="/api/auth")
    return resp


class ExchangeIn(BaseModel):
    code: str


@router.post("/api/auth/sso/exchange")
def sso_exchange(body: ExchangeIn, db: Session = Depends(get_session)) -> Dict[str, Any]:
    tok = db.execute(select(ApiToken).where(ApiToken.token_hash == token_hash(body.code),
                                            ApiToken.kind == "sso_code")).scalar_one_or_none()
    if tok is None or (tok.expires_at and tok.expires_at < utcnow()):
        raise HTTPException(401, "Код входа недействителен или устарел — войдите заново")
    user = db.get(User, tok.user_id)
    db.delete(tok)  # код одноразовый
    db.commit()
    if user is None or not user.active:
        raise HTTPException(401, "Учётная запись недоступна")
    from .api_extra import user_out
    return {"token": issue_token(db, user, "session", f"вход через {tok.name}"), "user": user_out(user)}


# ================================================================ SAML 2.0 (python3-saml)
def _saml_settings(request: Request) -> Dict[str, Any]:
    try:
        from onelogin.saml2.idp_metadata_parser import OneLogin_Saml2_IdPMetadataParser as Parser
    except ImportError:
        raise HTTPException(501, "Для SAML установите python3-saml: pip install python3-saml") from None
    src = env("RPA_SAML_IDP_METADATA")
    if not src:
        raise HTTPException(404, "SAML не настроен (RPA_SAML_IDP_METADATA)")

    def load() -> Dict[str, Any]:
        if src.startswith(("http://", "https://")):
            return Parser.parse_remote(src, timeout=15)
        with open(src, encoding="utf-8") as fh:
            return Parser.parse(fh.read())
    idp = _cached("saml:" + src, 3600, load)
    base = public_url(request)
    sp = {"entityId": env("RPA_SAML_SP_ENTITY_ID", base + "/api/auth/saml/metadata"),
          "assertionConsumerService": {"url": base + "/api/auth/saml/acs",
                                       "binding": "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"},
          "NameIDFormat": "urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified"}
    settings = {"strict": True, "debug": False, "sp": sp, "idp": idp.get("idp", {}),
                "security": {"wantAssertionsSigned": True, "wantMessagesSigned": False,
                             "rejectDeprecatedAlgorithm": True, "requestedAuthnContext": False}}
    return settings


def _saml_request(request: Request, form: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    base = public_url(request)
    from urllib.parse import urlparse
    u = urlparse(base)
    return {"https": "on" if u.scheme == "https" else "off", "http_host": u.netloc, "script_name": request.url.path,
            "server_port": str(u.port or (443 if u.scheme == "https" else 80)),
            "get_data": dict(request.query_params), "post_data": form or {}}


@router.get("/api/auth/saml/metadata")
def saml_metadata(request: Request) -> Response:
    from onelogin.saml2.settings import OneLogin_Saml2_Settings
    s = OneLogin_Saml2_Settings(_saml_settings(request), sp_validation_only=True)
    return Response(s.get_sp_metadata(), media_type="application/samlmetadata+xml")


@router.get("/api/auth/saml/start")
def saml_start(request: Request) -> Response:
    from onelogin.saml2.auth import OneLogin_Saml2_Auth
    auth = OneLogin_Saml2_Auth(_saml_request(request), _saml_settings(request))
    url = auth.login()
    _remember(_saml_requests, auth.get_last_request_id())
    return RedirectResponse(url, status_code=302)


@router.post("/api/auth/saml/acs")
async def saml_acs(request: Request, db: Session = Depends(get_session)) -> Response:
    from onelogin.saml2.auth import OneLogin_Saml2_Auth
    from urllib.parse import parse_qs  # без python-multipart: форма SAML — обычный urlencoded
    form = {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8", "replace")).items()}
    if "SAMLResponse" not in form:
        raise HTTPException(400, "Нет SAMLResponse в запросе")
    auth = OneLogin_Saml2_Auth(_saml_request(request, form), _saml_settings(request))
    auth.process_response()
    reason = ""
    if auth.get_errors() or not auth.is_authenticated():
        reason = auth.get_last_error_reason() or ", ".join(auth.get_errors()) or "не аутентифицирован"
    else:
        in_response_to = auth.get_last_response_in_response_to() if hasattr(auth, "get_last_response_in_response_to") else None
        if in_response_to is None:
            from onelogin.saml2.response import OneLogin_Saml2_Response
            in_response_to = OneLogin_Saml2_Response(auth.get_settings(), form["SAMLResponse"]).get_in_response_to()
        if not in_response_to or _saml_requests.pop(in_response_to, 0) < time.time():
            reason = "ответ не на наш запрос входа или запрос устарел (InResponseTo)"
        elif auth.get_last_assertion_id() in _saml_seen:
            reason = "это утверждение уже использовалось (повтор)"
        else:
            _remember(_saml_seen, auth.get_last_assertion_id(), 3600)
    if reason:
        db.add(AuditLog(username="", action="auth.failed", entity="user", details={"via": "saml", "reason": reason}))
        db.commit()
        raise HTTPException(401, f"Вход SAML отклонён: {reason}")
    attrs = auth.get_attributes()
    uattr = env("RPA_SAML_USERNAME_ATTRIBUTE")
    username = (attrs.get(uattr) or [None])[0] if uattr else auth.get_nameid()
    groups = attrs.get(env("RPA_SAML_ROLE_ATTRIBUTE", "http://schemas.xmlsoap.org/claims/Group")) or []
    name_attr = attrs.get("http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name") or attrs.get("displayName") or [""]
    role = map_role(groups, env("RPA_SAML_ROLES"), env("RPA_SAML_DEFAULT_ROLE"))
    one_time = login_user(db, str(username), str(name_attr[0]), role, "saml")
    resp = RedirectResponse(f"/#/sso/{one_time}", status_code=303)
    resp.delete_cookie(COOKIE, path="/api/auth")
    return resp
