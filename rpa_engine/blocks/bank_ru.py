"""Банковская инфраструктура РФ: электронная подпись КриптоПро, Контур.Фокус, СПАРК-Интерфакс, СМЭВ 3.

КриптоПро. Блоки вызывают утилиты КриптоПро CSP (cryptcp, cpverify), установленные на машине робота;
сертификат с закрытым ключом должен быть в хранилище пользователя, под которым работает робот.
Путь к утилитам: RPA_CRYPTCP, RPA_CPVERIFY (по умолчанию — /opt/cprocsp/bin/amd64/… на Linux,
cryptcp/cpverify из PATH на Windows и macOS). Ключи командной строки отличаются между версиями
КриптоПро: при необходимости допишите свои в параметре «Дополнительные ключи» и проверьте
команду на тестовом файле (`cryptcp -help`).
"""
from __future__ import annotations

import glob
import os
import platform
import shlex
import subprocess
import time
import uuid
from typing import Any, Dict, List

from ..context import Context
from ..registry import Output, Param, block

P = Dict[str, Any]
CAT = "Банк"


def _tool(env: str, name: str) -> str:
    if os.environ.get(env):
        return os.environ[env]
    linux = f"/opt/cprocsp/bin/amd64/{name}"
    if platform.system() == "Linux" and os.path.exists(linux):
        return linux
    return name


def run_tool(cmd: List[str], secret: str = "", timeout: float = 120) -> str:
    """Запускает утилиту; при ошибке — понятное исключение без ПИН-кода в тексте."""
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, input=b"")
    except FileNotFoundError:
        raise RuntimeError(f"Не найдена утилита {cmd[0]}: установите КриптоПро CSP или укажите путь "
                           f"в переменной окружения") from None
    out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
    if secret:
        out = out.replace(secret, "***")
    if proc.returncode != 0 or ("ErrorCode:" in out and "ErrorCode: 0x00000000" not in out):
        tail = "\n".join(out.strip().splitlines()[-6:])
        raise RuntimeError(f"{os.path.basename(cmd[0])} завершилась с ошибкой (код {proc.returncode}): {tail}")
    return out


CERT = Param("thumbprint", "Отпечаток сертификата", required=True,
             help="SHA1-отпечаток сертификата подписанта (40 hex-символов)")
PIN = Param("pin", "ПИН-код контейнера (секрет)", "secret", help="Пусто — если контейнер без ПИН-кода")
EXTRA = Param("extra", "Дополнительные ключи cryptcp", help="Например -nochain или -cert")


@block("crypto.sign", "Подписать файл (КриптоПро)", CAT,
       params=[Param("file", "Файл", required=True), CERT, PIN,
               Param("detached", "Открепленная подпись (.sgn)", "boolean", default=True),
               Param("der", "Формат DER (иначе Base64)", "boolean", default=True),
               Param("out_dir", "Папка для подписи", help="Пусто — рядом с файлом"), EXTRA,
               Param("result", "Путь к подписи в", "variable", default="подпись")],
       description="Электронная подпись ГОСТ Р 34.10-2012 через cryptcp: открепленная (файл.sgn) "
                   "для отчётности и обмена с ЦБ/ФНС или присоединённая (файл.sig).")
def sign(ctx: Context, p: P) -> None:
    src = os.path.abspath(os.path.expanduser(p["file"]))
    if not os.path.exists(src):
        raise FileNotFoundError(src)
    out_dir = os.path.abspath(os.path.expanduser(p["out_dir"] or os.path.dirname(src)))
    os.makedirs(out_dir, exist_ok=True)
    cmd = [_tool("RPA_CRYPTCP", "cryptcp")]
    if p["detached"]:
        cmd += ["-signf", "-dir", out_dir]
        target = os.path.join(out_dir, os.path.basename(src) + ".sgn")
    else:
        cmd += ["-sign"]
        target = os.path.join(out_dir, os.path.basename(src) + ".sig")
    cmd += ["-thumbprint", str(p["thumbprint"]).replace(" ", "").lower()]
    if p["pin"]:
        cmd += ["-pin", str(p["pin"])]
    if p["der"]:
        cmd.append("-der")
    cmd += shlex.split(p["extra"] or "")
    cmd += [src] if p["detached"] else [src, target]
    run_tool(cmd, secret=str(p["pin"] or ""))
    if not os.path.exists(target):
        raise RuntimeError(f"cryptcp отработала, но подпись {target} не появилась — проверьте ключи команды")
    if p["result"]:
        ctx.vars[p["result"]] = target
    ctx.log(f"Подпись создана: {target}")


@block("crypto.verify", "Проверить подпись (КриптоПро)", CAT,
       params=[Param("file", "Подписанный файл или .sig", required=True),
               Param("signature", "Открепленная подпись (.sgn)", help="Пусто — подпись присоединённая"), EXTRA],
       outputs=[Output("valid", "Верна"), Output("invalid", "Неверна")],
       description="Проверка подписи и цепочки сертификатов через cryptcp. Ветка «Неверна» — при любой ошибке "
                   "проверки; текст ошибки в last_error.")
def verify(ctx: Context, p: P) -> str:
    src = os.path.abspath(os.path.expanduser(p["file"]))
    cmd = [_tool("RPA_CRYPTCP", "cryptcp")]
    if p["signature"]:
        sig = os.path.abspath(os.path.expanduser(p["signature"]))
        cmd += ["-vsignf", "-dir", os.path.dirname(sig)] + shlex.split(p["extra"] or "") + [src]
    else:
        cmd += ["-verify"] + shlex.split(p["extra"] or "") + [src, src + ".verified"]
    try:
        run_tool(cmd)
    except RuntimeError as exc:
        ctx.vars["last_error"] = str(exc)
        ctx.log(f"Подпись не прошла проверку: {exc}", "warning")
        return "invalid"
    return "valid"


@block("crypto.hash", "Хэш ГОСТ Р 34.11-2012", CAT,
       params=[Param("file", "Файл", required=True),
               Param("alg", "Алгоритм", "select", default="GR3411_2012_256",
                     options=["GR3411_2012_256", "GR3411_2012_512"]),
               Param("result", "Хэш в", "variable", required=True, default="хэш")],
       description="Контрольная сумма «Стрибог» через cpverify (для реестров и описей отчётности).")
def gost_hash(ctx: Context, p: P) -> None:
    out = run_tool([_tool("RPA_CPVERIFY", "cpverify"), "-mk", "-alg", p["alg"] or "GR3411_2012_256",
                    os.path.expanduser(p["file"])])
    import re

    m = re.search(r"\b([0-9A-Fa-f]{64}|[0-9A-Fa-f]{128})\b", out)
    if not m:
        raise RuntimeError(f"cpverify не вернула хэш: {out[:200]}")
    ctx.vars[p["result"]] = m.group(1).lower()


# ---------------------------------------------------------------- Контур.Фокус
@block("kontur.focus", "Контур.Фокус: карточка компании", CAT,
       params=[Param("key", "Ключ API (секрет)", "secret", required=True, default="kontur_focus_key"),
               Param("inn", "ИНН или ОГРН", required=True),
               Param("method", "Метод", "select", default="req", options=["req", "briefReport", "analytics"],
                     help="req — реквизиты и статус; briefReport — экспресс-отчёт (светофор); "
                          "analytics — маркеры риска"),
               Param("base_url", "Адрес API", default="https://focus-api.kontur.ru"),
               Param("result", "Результат в", "variable", required=True, default="фокус")],
       outputs=[Output("found", "Найдена"), Output("not_found", "Не найдена")],
       description="Результат: {found, inn, ogrn, name, status, active, head, address, raw}. raw — ответ API "
                   "без изменений. Тариф и доступные методы — по вашему договору с Контуром.")
def kontur_focus(ctx: Context, p: P) -> str:
    import httpx

    q = "".join(ch for ch in str(p["inn"]) if ch.isdigit())
    params = {"key": p["key"], ("ogrn" if len(q) in (13, 15) else "inn"): q}
    r = httpx.get(f"{(p['base_url'] or 'https://focus-api.kontur.ru').rstrip('/')}/api3/{p['method'] or 'req'}",
                  params=params, timeout=60)
    if r.status_code in (401, 403):
        raise RuntimeError("Контур.Фокус: ключ не принят или метод недоступен по тарифу")
    if r.status_code >= 400:
        raise RuntimeError(f"Контур.Фокус {r.status_code}: {r.text[:300]}")
    data = r.json()
    items = data if isinstance(data, list) else [data] if data else []
    if not items:
        ctx.vars[p["result"]] = {"found": False, "raw": data}
        return "not_found"
    it = items[0]
    ul, ip = it.get("UL") or {}, it.get("IP") or {}
    status = (ul.get("status") or ip.get("status") or {})
    heads = ul.get("heads") or []
    ctx.vars[p["result"]] = {
        "found": True, "inn": it.get("inn"), "ogrn": it.get("ogrn"),
        "name": (ul.get("legalName") or {}).get("short") or (ul.get("legalName") or {}).get("full") or ip.get("fio"),
        "status": status.get("statusString") or ("Действующее" if not status else None),
        "active": not (status.get("dissolved") or status.get("dissolving") or status.get("bankrupting")),
        "head": heads[0].get("fio") if heads else None,
        "address": _address(ul.get("legalAddress") or {}), "kind": "ЮЛ" if ul else "ИП" if ip else None,
        "raw": it}
    return "found"


def _address(addr: Dict[str, Any]) -> str:
    pa = addr.get("parsedAddressRF") or {}
    parts = []
    for key in ("regionName", "city", "street", "house"):
        v = pa.get(key)
        if isinstance(v, dict):
            parts.append(" ".join(str(x) for x in (v.get("topoShortName"), v.get("topoValue")) if x))
        elif v:
            parts.append(str(v))
    return ", ".join(x for x in parts if x) or addr.get("addressRF") or ""


# ---------------------------------------------------------------- СПАРК-Интерфакс
SPARK_NS = "http://interfax.ru/ifax"


def _soap(c: Any, url: str, method: str, args: Dict[str, str]) -> str:
    from xml.sax.saxutils import escape

    body = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args.items())
    env = ('<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
           f'<soap:Body><{method} xmlns="{SPARK_NS}">{body}</{method}></soap:Body></soap:Envelope>')
    r = c.post(url, content=env.encode(), headers={"Content-Type": "text/xml; charset=utf-8",
                                                    "SOAPAction": f'"{SPARK_NS}/{method}"'})
    if r.status_code >= 400:
        raise RuntimeError(f"СПАРК {method} {r.status_code}: {r.text[:300]}")
    return r.text


@block("spark.company", "СПАРК: отчёт о компании", CAT,
       params=[Param("login", "Логин", required=True), Param("password", "Пароль (секрет)", "secret", required=True,
                                                              default="spark_password"),
               Param("inn", "ИНН или ОГРН", required=True),
               Param("method", "Метод", default="GetCompanyShortReport",
                     help="GetCompanyShortReport, GetCompanyExtendedReport… — по вашему договору"),
               Param("url", "Адрес веб-сервиса",
                     default="http://webservicefarm.interfax.ru/IfaxWebService/ifaxwebservice.asmx"),
               Param("result", "Результат в", "variable", required=True, default="спарк")],
       outputs=[Output("found", "Найдена"), Output("not_found", "Не найдена")],
       description="SOAP-сервис СПАРК: вход (Authmethod), запрос отчёта, выход (End). Результат: {found, inn, "
                   "name, report, raw}. Адрес и набор методов уточните по документации к вашему доступу.")
def spark_company(ctx: Context, p: P) -> str:
    import re
    import xml.etree.ElementTree as ET

    import httpx

    from .http import xml_to_dict

    q = "".join(ch for ch in str(p["inn"]) if ch.isdigit())
    with httpx.Client(timeout=60) as c:  # сессия СПАРК — в cookie
        auth = _soap(c, p["url"], "Authmethod", {"Login": p["login"], "Password": p["password"]})
        if re.search(r"<AuthmethodResult>\s*False|<AuthmethodResult>\s*0", auth, re.I):
            raise RuntimeError("СПАРК: неверный логин или пароль")
        try:
            raw = _soap(c, p["url"], p["method"] or "GetCompanyShortReport",
                        {"SparkId": "", "INN": q if len(q) in (10, 12) else "", "OGRN": q if len(q) in (13, 15) else ""})
        finally:
            try:
                _soap(c, p["url"], "End", {})
            except Exception:
                pass
    m = re.search(r"<xmlData>(.*?)</xmlData>", raw, re.S)
    inner = m.group(1) if m else ""
    if inner:
        from html import unescape

        inner = unescape(inner)
    report: Any = {}
    if inner.strip():
        try:
            report = xml_to_dict(ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", inner).encode()))
        except ET.ParseError:
            report = {"text": inner}
    text = inner or raw
    name = re.search(r"<(?:ShortNameRus|FullNameRus|Name)>([^<]+)<", text)
    found = bool(report) and "Report" in text or bool(name)
    ctx.vars[p["result"]] = {"found": found, "inn": q, "name": name.group(1) if name else None, "report": report,
                             "raw": raw[:200000]}
    return "found" if found else "not_found"


# ---------------------------------------------------------------- СМЭВ 3
@block("smev.request", "СМЭВ 3: запрос через адаптер", CAT,
       params=[Param("request", "Запрос (XML или путь к файлу)", "text", required=True,
                     help="{message_id} в тексте заменится на идентификатор сообщения"),
               Param("out_dir", "Каталог исходящих адаптера", required=True),
               Param("in_dir", "Каталог входящих адаптера", required=True),
               Param("message_id", "Идентификатор сообщения", help="Пусто — сгенерировать UUID"),
               Param("wait", "Ждать ответ, минут", "number", default=30),
               Param("result", "Ответ в", "variable", required=True, default="смэв")],
       outputs=[Output("answered", "Ответ получен"), Output("timeout", "Нет ответа")],
       description="Обмен с СМЭВ 3 через Адаптер СМЭВ в режиме файлового обмена: робот кладёт конверт запроса "
                   "в каталог исходящих, адаптер подписывает и отправляет его, ответ появляется в каталоге "
                   "входящих (файл, в имени или тексте которого есть идентификатор сообщения). Формат конверта "
                   "и имена каталогов — по документации вашей версии адаптера и вида сведений.")
def smev_request(ctx: Context, p: P) -> str:
    req = str(p["request"])
    if not req.lstrip().startswith("<") and os.path.exists(os.path.expanduser(req)):
        with open(os.path.expanduser(req), encoding="utf-8") as f:
            req = f.read()
    mid = p["message_id"] or str(uuid.uuid1())
    req = req.replace("{message_id}", mid)
    out_dir, in_dir = os.path.expanduser(p["out_dir"]), os.path.expanduser(p["in_dir"])
    os.makedirs(out_dir, exist_ok=True)
    tmp = os.path.join(out_dir, f".{mid}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(req)
    os.replace(tmp, os.path.join(out_dir, f"{mid}.xml"))  # адаптер не увидит недописанный файл
    ctx.log(f"СМЭВ: запрос {mid} передан адаптеру")
    deadline = time.time() + float(p["wait"] or 30) * 60
    poll = float(os.environ.get("RPA_SMEV_POLL_SECONDS", "5"))
    while time.time() < deadline:
        ctx.check_cancel()
        for path in sorted(glob.glob(os.path.join(in_dir, "*"))):
            if not os.path.isfile(path):
                continue
            with open(path, "rb") as f:
                raw = f.read()
            text = raw.decode("utf-8", "replace")
            if mid in os.path.basename(path) or mid in text:
                ctx.vars[p["result"]] = {"message_id": mid, "file": path, "response": text,
                                         "fault": "Fault" in text or "RequestRejected" in text}
                ctx.log(f"СМЭВ: ответ на {mid} — {os.path.basename(path)}")
                return "answered"
        time.sleep(poll)
    ctx.vars[p["result"]] = {"message_id": mid, "response": None}
    return "timeout"
