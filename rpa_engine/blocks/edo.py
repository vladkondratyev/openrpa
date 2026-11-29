"""ЭДО: Контур.Диадок и Saby (СБИС) — входящие документы, скачивание, произвольные вызовы API.

Диадок (https://developer.kontur.ru/doc/diadoc-api):
  вход — OpenID Connect через identity.kontur.ru. Для роботов — Refresh Token Flow: в хранилище секретов
  оркестратора лежат diadoc_client_id, diadoc_client_secret и diadoc_refresh_token (выпускается один раз
  в кабинете интегратора). Токен доступа получает оркестратор и сохраняет новый refresh-токен после каждого
  обновления (они одноразовые), роботы только запрашивают готовый токен. Без оркестратора — секрет
  diadoc_access_token или переменная RPA_SECRET_DIADOC_ACCESS_TOKEN. Тестовая площадка: RPA_DIADOC_API=
  https://diadoc-api.testkontur.ru.

Saby/СБИС (https://saby.ru/help/integration/api): JSON-RPC 2.0, вход СБИС.Аутентифицировать по логину
  и паролю, идентификатор сессии кэшируется на время запуска и обновляется при HTTP 401.
"""
from __future__ import annotations

import itertools
import json
import os
import re
from typing import Any, Dict, List, Optional

from ..context import Context
from ..registry import Param, block

P = Dict[str, Any]
CAT = "ЭДО"
_TRANSPORT: Any = None  # для тестов: httpx.MockTransport
USER_AGENT = "GebRPA/0.4"


def _http(timeout: float = 60) -> Any:
    import httpx

    return httpx.Client(timeout=timeout, transport=_TRANSPORT, headers={"User-Agent": USER_AGENT})


# ================================================================ Диадок
def diadoc_api() -> str:
    return os.environ.get("RPA_DIADOC_API", "https://diadoc-api.kontur.ru").rstrip("/")


def diadoc_token(ctx: Context) -> str:
    cached = ctx.resources.get("diadoc_token")
    if cached:
        return cached
    if ctx.orchestrator is not None and hasattr(ctx.orchestrator, "oauth_token"):
        token = ctx.orchestrator.oauth_token("diadoc")
    else:
        token = ctx.secret("diadoc_access_token")
    ctx.resources["diadoc_token"] = token
    return token


def diadoc_get(ctx: Context, path: str, params: Optional[Dict[str, Any]] = None, raw: bool = False) -> Any:
    with _http() as c:
        r = c.get(diadoc_api() + path, params={k: v for k, v in (params or {}).items() if v not in (None, "")},
                  headers={"Authorization": f"Bearer {diadoc_token(ctx)}", "Accept": "application/json"})
    if r.status_code == 401:
        ctx.resources.pop("diadoc_token", None)
        raise RuntimeError("Диадок: токен не принят (401). Проверьте секреты diadoc_* и срок refresh-токена (30 дней)")
    if r.status_code == 403:
        raise RuntimeError("Диадок 403: нет доступа к ящику — проверьте boxId и площадку (боевая/тестовая)")
    if r.status_code >= 400:
        raise RuntimeError(f"Диадок {r.status_code}: {r.text[:300]}")
    return r.content if raw else r.json()


def diadoc_boxes(ctx: Context) -> List[Dict[str, Any]]:
    data = diadoc_get(ctx, "/GetMyOrganizations", {"autoRegister": "false"})
    out = []
    for org in data.get("Organizations") or []:
        for box in org.get("Boxes") or []:
            out.append({"box_id": box.get("BoxId") or box.get("BoxIdGuid"), "title": box.get("Title") or org.get("ShortName"),
                        "organization": org.get("FullName") or org.get("ShortName"), "inn": org.get("Inn"),
                        "kpp": org.get("Kpp")})
    return out


@block("diadoc.boxes", "Диадок: ящики организаций", CAT,
       params=[Param("result", "Записать в", "variable", required=True, default="boxes")],
       description="Организации и ящики, доступные учётной записи: box_id, название, ИНН, КПП.")
def boxes(ctx: Context, p: P) -> None:
    ctx.vars[p["result"]] = diadoc_boxes(ctx)


@block("diadoc.documents", "Диадок: список документов", CAT,
       params=[Param("box_id", "Ящик (boxId)", help="Пусто — первый ящик учётной записи"),
               Param("category", "Категория (filterCategory)", required=True, default="Any.Inbound",
                     help="Тип.Статус по документации Диадока: Any.Inbound — все входящие, Any.Outbound — исходящие"),
               Param("date_from", "Дата документа с", help="ДД.ММ.ГГГГ"),
               Param("date_to", "Дата документа по", help="ДД.ММ.ГГГГ"),
               Param("counteragent", "Ящик контрагента (необязательно)"),
               Param("limit", "Не больше документов", "number", default=500),
               Param("result", "Записать в", "variable", required=True, default="documents")],
       description="Список документов ящика: message_id, entity_id, тип, номер, дата, название, контрагент.")
def documents(ctx: Context, p: P) -> None:
    box = p.get("box_id") or (diadoc_boxes(ctx) or [{}])[0].get("box_id")
    if not box:
        raise RuntimeError("Диадок: у учётной записи нет ящиков")
    out: List[Dict[str, Any]] = []
    after = None
    limit = int(p.get("limit") or 500)
    while len(out) < limit:
        data = diadoc_get(ctx, "/V3/GetDocuments", {
            "boxId": box, "filterCategory": p["category"], "fromDocumentDate": p.get("date_from"),
            "toDocumentDate": p.get("date_to"), "counteragentBoxId": p.get("counteragent"),
            "afterIndexKey": after, "count": min(100, limit - len(out))})
        docs = data.get("Documents") or []
        for d in docs:
            out.append({"box_id": box, "message_id": d.get("MessageId"), "entity_id": d.get("EntityId"),
                        "type": d.get("DocumentType") or d.get("TypeNamedId"), "number": d.get("DocumentNumber"),
                        "date": d.get("DocumentDate"), "title": d.get("Title"), "file_name": d.get("FileName"),
                        "counteragent_box_id": d.get("CounteragentBoxId"), "direction": d.get("DocumentDirection"),
                        "index_key": d.get("IndexKey")})
        if not docs or not data.get("HasMoreResults"):
            break
        after = docs[-1].get("IndexKey")
    ctx.vars[p["result"]] = out
    ctx.log(f"Диадок: документов — {len(out)}")


@block("diadoc.download", "Диадок: скачать документ", CAT,
       params=[Param("box_id", "Ящик (boxId)", required=True, default="{{ doc['box_id'] }}"),
               Param("message_id", "messageId", required=True, default="{{ doc['message_id'] }}"),
               Param("entity_id", "entityId", required=True, default="{{ doc['entity_id'] }}"),
               Param("path", "Сохранить в файл", required=True, default="{{ doc['file_name'] or doc['entity_id'] }}"),
               Param("result", "Путь к файлу в", "variable", default="file")],
       description="Содержимое документа (XML/PDF) из сообщения — в файл. Удобно в цикле по «Диадок: список документов».")
def download(ctx: Context, p: P) -> None:
    data = diadoc_get(ctx, "/V4/GetEntityContent", {"boxId": p["box_id"], "messageId": p["message_id"],
                                                    "entityId": p["entity_id"]}, raw=True)
    path = os.path.expanduser(str(p["path"]))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    if p.get("result"):
        ctx.vars[p["result"]] = path


# ================================================================ Saby / СБИС
_ids = itertools.count(1)


def sbis_url() -> str:
    return os.environ.get("RPA_SBIS_URL", "https://online.sbis.ru").rstrip("/")


def _rpc(client: Any, url: str, method: str, params: Dict[str, Any], session: Optional[str]) -> Any:
    headers = {"Content-Type": "application/json-rpc;charset=utf-8", "Accept": "application/json"}
    if session:
        headers["X-SBISSessionID"] = session
    body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": next(_ids)}, ensure_ascii=False)
    return client.post(url, content=body.encode("utf-8"), headers=headers)


def sbis_login(ctx: Context, login: str, password: str) -> str:
    with _http() as c:
        r = _rpc(c, sbis_url() + "/auth/service/", "СБИС.Аутентифицировать",
                 {"Параметр": {"Логин": login, "Пароль": password}}, None)
    data = r.json() if r.content else {}
    if r.status_code >= 400 or data.get("error"):
        err = (data.get("error") or {}).get("message") or r.text[:300]
        raise RuntimeError(f"СБИС: вход не выполнен — {err}")
    session = data.get("result")
    if not isinstance(session, str) or not session:
        raise RuntimeError("СБИС: в ответе на вход нет идентификатора сессии")
    return session


def sbis_call(ctx: Context, login: str, password: str, method: str, params: Dict[str, Any]) -> Any:
    key = f"sbis_session:{login}"
    for attempt in range(2):
        session = ctx.resources.get(key) or sbis_login(ctx, login, password)
        ctx.resources[key] = session
        with _http(120) as c:
            r = _rpc(c, sbis_url() + "/service/?srv=1", method, params, session)
        if r.status_code == 401 and attempt == 0:  # сессия истекла — входим заново
            ctx.resources.pop(key, None)
            continue
        data = r.json() if r.content else {}
        if r.status_code >= 400 or data.get("error"):
            e = data.get("error") or {}
            raise RuntimeError(f"СБИС {method}: {e.get('message') or r.text[:300]}"
                               + (f" ({e.get('details')})" if e.get("details") else ""))
        return data.get("result")
    raise RuntimeError("СБИС: сессия не принята")


def _ddmmyyyy(value: Any) -> Optional[str]:
    if not value:
        return None
    s = str(value).strip()
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2}).*", s)
    return f"{m.group(3)}.{m.group(2)}.{m.group(1)}" if m else s


SBIS_AUTH = [Param("login", "Логин Saby", required=True), Param("password", "Пароль (секрет)", "secret",
                                                                     required=True, default="sbis_password")]


@block("sbis.documents", "СБИС: список документов", CAT,
       params=SBIS_AUTH + [
           Param("type", "Тип документа", required=True, default="ДокОтгрВх",
                 help="Код типа по справочнику Saby, например ДокОтгрВх — входящие накладные/УПД, ДокОтгрИсх — исходящие"),
           Param("direction", "Направление", "select", default="", options=["", "Входящий", "Исходящий"]),
           Param("date_from", "Дата с", help="ДД.ММ.ГГГГ"), Param("date_to", "Дата по", help="ДД.ММ.ГГГГ"),
           Param("limit", "Не больше документов", "number", default=500),
           Param("result", "Записать в", "variable", required=True, default="documents")],
       description="Документы по фильтру: id, тип, дата, номер, сумма, контрагент, состояние, ссылка на карточку.")
def sbis_documents(ctx: Context, p: P) -> None:
    out: List[Dict[str, Any]] = []
    page, limit = 0, int(p.get("limit") or 500)
    while len(out) < limit:
        flt: Dict[str, Any] = {"Тип": p["type"], "Навигация": {"РазмерСтраницы": str(min(200, limit)), "Страница": str(page)}}
        for k, v in (("ДатаС", _ddmmyyyy(p.get("date_from"))), ("ДатаПо", _ddmmyyyy(p.get("date_to"))),
                     ("Направление", p.get("direction"))):
            if v:
                flt[k] = v
        res = sbis_call(ctx, p["login"], p["password"], "СБИС.СписокДокументов", {"Фильтр": flt}) or {}
        for d in res.get("Документ") or []:
            ca = d.get("Контрагент") or {}
            ul, fl = ca.get("СвЮЛ") or {}, ca.get("СвФЛ") or {}
            out.append({"id": d.get("Идентификатор"), "type": d.get("Тип"), "date": d.get("Дата"),
                        "number": d.get("Номер"), "sum": d.get("Сумма"), "name": d.get("Название"),
                        "direction": d.get("Направление"), "state": (d.get("Состояние") or {}).get("Название"),
                        "counterparty_inn": ul.get("ИНН") or fl.get("ИНН"),
                        "counterparty": ul.get("Название") or " ".join(x for x in (fl.get("Фамилия"), fl.get("Имя")) if x),
                        "link": d.get("СсылкаДляНашаОрганизация"),
                        "attachments": [a.get("Название") for a in d.get("Вложение") or []]})
        if (res.get("Навигация") or {}).get("ЕстьЕще") != "Да":
            break
        page += 1
    ctx.vars[p["result"]] = out[:limit]
    ctx.log(f"СБИС: документов — {len(out[:limit])}")


@block("sbis.download", "СБИС: скачать вложения документа", CAT,
       params=SBIS_AUTH + [Param("doc_id", "Идентификатор документа", required=True, default="{{ doc['id'] }}"),
                           Param("folder", "Папка", required=True, default="./edo"),
                           Param("result", "Пути к файлам в", "variable", default="files")],
       description="СБИС.ПрочитатьДокумент + скачивание файлов вложений по ссылкам (ссылки живут месяц).")
def sbis_download(ctx: Context, p: P) -> None:
    res = sbis_call(ctx, p["login"], p["password"], "СБИС.ПрочитатьДокумент", {"Документ": {"Идентификатор": p["doc_id"]}}) or {}
    doc = res.get("Документ", res) if isinstance(res, dict) else {}
    folder = os.path.expanduser(str(p["folder"]))
    os.makedirs(folder, exist_ok=True)
    session = ctx.resources.get(f"sbis_session:{p['login']}")
    paths = []
    with _http(300) as c:
        for i, a in enumerate(doc.get("Вложение") or [], 1):
            f = a.get("Файл") or {}
            if not f.get("Ссылка"):
                continue
            r = c.get(f["Ссылка"], headers={"X-SBISSessionID": session} if session else {})
            if r.status_code >= 400:
                raise RuntimeError(f"СБИС: файл «{f.get('Имя')}» не скачан ({r.status_code}) — ссылки действуют месяц")
            name = re.sub(r'[\\/:*?"<>|]', "_", f.get("Имя") or a.get("Название") or f"вложение_{i}")
            path = os.path.join(folder, name)
            with open(path, "wb") as fh:
                fh.write(r.content)
            paths.append(path)
    if p.get("result"):
        ctx.vars[p["result"]] = paths
    ctx.log(f"СБИС: скачано файлов — {len(paths)}")


@block("sbis.call", "СБИС: вызов метода API", CAT,
       params=SBIS_AUTH + [Param("method", "Метод", required=True, default="СБИС.ИнформацияОКонтрагенте"),
                           Param("params", "Параметры (выражение-словарь)", "expression", required=True,
                                 default="{'Участник': {'СвЮЛ': {'ИНН': '7707083893', 'КПП': '773601001'}}}"),
                           Param("result", "Результат в", "variable", required=True, default="sbis_result")],
       description="Любой метод API Saby с той же сессией: отправка (ЗаписатьДокумент → ПодготовитьДействие → "
                   "ВыполнитьДействие), карточки контрагентов, отчётность.")
def sbis_generic(ctx: Context, p: P) -> None:
    params = ctx.eval(p["params"]) if isinstance(p["params"], str) else p["params"]
    ctx.vars[p["result"]] = sbis_call(ctx, p["login"], p["password"], str(p["method"]), params or {})
