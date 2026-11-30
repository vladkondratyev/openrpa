"""ИИ-помощник разработчика: разбор упавшего запуска и правка схемы в дизайнере по просьбе.

Разбор ошибки работает и без ИИ — по правилам (таймаут селектора, нет файла, нет доступа, нет переменной…).
Если в «Моделях ИИ» есть подключение, модель уточняет причину и может предложить новые параметры упавшего блока;
предложение применяется только по кнопке и создаёт новую версию процесса.

В модель уходят: схема процесса, тип и параметры упавшего блока, текст ошибки и последние строки журнала —
с маскированием персональных данных (паспорт, СНИЛС, карты, телефоны, почта, ФИО). Значения секретов в процесс
не попадают (там только ссылки secret('…')), входные данные запуска не отправляются.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from rpa_engine import llm
from rpa_engine.registry import catalog
from rpa_engine.runner import validate

from .models import Job, JobLog, Process, ProcessVersion, get_session
from .privacy import mask_obj, mask_pii
from .security import DEVELOP, OPERATE, Principal, audit

router = APIRouter()

# ---------------------------------------------------------------- правила
RULES = [
    (r"Timeout \d+ms exceeded.*?(?:waiting for (?:locator|selector)\(?[\"']?(?P<sel>[^\n\"')]+))?",
     "Элемент не найден за отведённое время{sel}: страницу или окно могли переделать, или они ещё не загрузились.",
     "Проверьте селектор «Инспектором элементов» или рекордером; включите «Самовосстановление селекторов» в настройках "
     "процесса; при медленной загрузке увеличьте «Таймаут» блока или добавьте «Ждать элемент» перед ним."),
    (r"(?:No such file or directory|FileNotFoundError|не найден файл|Файл не найден)[^\n]*?(?P<path>[\w./\\:\-а-яё ]+\.\w{2,5})?",
     "Файл не найден{path}.", "Проверьте путь в параметрах блока и входных переменных: путь — на машине робота, "
     "а не на вашем компьютере; сетевая папка должна быть доступна учётной записи робота."),
    (r"\b(401|Unauthorized|403|Forbidden|invalid_grant|Неверный логин|Authentication failed|LOGIN failed)\b",
     "Сервис отказал в доступе (ошибка входа или прав).", "Проверьте секрет с паролем или токеном в разделе «Секреты» "
     "и права учётной записи; токены OAuth могли истечь — переподключите их."),
    (r"(Connection refused|ConnectError|Name or service not known|getaddrinfo|ConnectTimeout|Max retries exceeded|"
     r"Temporary failure in name resolution|SSL: CERTIFICATE_VERIFY_FAILED)",
     "Нет связи с внешним сервисом: {m}.", "Проверьте адрес, доступность сервиса с машины робота, прокси и сертификат "
     "(для внутренних сервисов с самоподписанным сертификатом — параметр «Проверять сертификат»)."),
    (r"(?:секрет|secret)[^\n]*?[«'\"](?P<name>[\w.-]+)[»'\"][^\n]*?(?:не найден|not found)",
     "Секрет «{name}» не найден.", "Создайте его в разделе «Секреты» или исправьте имя в параметрах блока."),
    (r"(?:name '(?P<var>\w+)' is not defined|KeyError: '(?P<key>[^']+)'|Нет переменной [«'](?P<var2>[^»']+))",
     "В выражении используется «{var}», которой нет в процессе.", "Задайте переменную раньше блоком «Присвоить "
     "переменную» или во входных переменных процесса; проверьте опечатку и регистр."),
    (r"(Worksheet .* does not exist|Лист .* не найден)", "В книге Excel нет нужного листа.",
     "Проверьте имя листа в блоке; пустое поле — первый лист книги."),
    (r"(tesseract is not installed|TesseractNotFoundError)", "На машине робота не установлен Tesseract (OCR).",
     "Установите Tesseract с русским языком (apt install tesseract-ocr-rus, brew install tesseract-lang) "
     "или используйте Yandex Vision."),
    (r"(JSONDecodeError|Expecting value)", "Сервис вернул не JSON (часто — страницу ошибки или пустой ответ).",
     "Посмотрите ответ сервиса в журнале с галочкой «отладка»; проверьте адрес и заголовок Accept."),
    (r"(Неизвестные ключи селектора|Часть селектора без «=»)", "Селектор окна записан с ошибкой.",
     "Формат: app=Программа; role=button; name=Подпись — ключи app, window, role, name, id, value, index."),
    (r"(PermissionError|Permission denied|Отказано в доступе)", "Нет прав на файл или папку.",
     "Выдайте права учётной записи робота или закройте файл, открытый в другой программе (Excel держит файл)."),
]


def rules_explain(error: str) -> Optional[Dict[str, str]]:
    for pattern, cause, fix in RULES:
        m = re.search(pattern, error or "", re.I | re.S)
        if not m:
            continue
        g = {k: v for k, v in m.groupdict().items() if v}
        sel = f" (селектор {g['sel'].strip()})" if g.get("sel") else ""
        path = f": {g['path'].strip()}" if g.get("path") else ""
        var = g.get("var") or g.get("key") or g.get("var2") or "?"
        return {"cause": cause.format(sel=sel, path=path, name=g.get("name", "?"), var=var, m=m.group(1)), "fix": fix}
    return None


def _node(definition: Dict[str, Any], node_id: Optional[str]) -> Optional[Dict[str, Any]]:
    return next((n for n in definition.get("nodes") or [] if n.get("id") == node_id), None)


def _block_info(t: str) -> Dict[str, Any]:
    return next((b for b in catalog() if b["type"] == t), {})


def _robot_info(db: Session, name: Optional[str]) -> Optional[Dict[str, Any]]:
    from .models import Robot

    r = db.execute(select(Robot).where(Robot.name == name)).scalar_one_or_none() if name else None
    return {"name": r.name, "os": r.os, "tags": r.tags} if r else None


def _conn_or_none(db: Session) -> Optional[Dict[str, Any]]:
    from .api_extra import _conn

    try:
        return _conn(db, None)
    except HTTPException:
        return None


EXPLAIN_SYSTEM = """Ты — опытный разработчик RPA-процессов платформы GebRPA. Тебе дают упавший запуск: схему процесса,
упавший блок, его описание и параметры, входные переменные процесса, робот и его ОС, текст ошибки и конец журнала.
Объясни причину простыми словами для бизнес-аналитика и предложи конкретное исправление. Обрати внимание на
несоответствия: путь Windows (C:\…) на роботе Linux/macOS и наоборот, жёстко прописанное значение там, где в процессе
есть подходящая входная переменная (тогда предложи {{ имя_переменной }}), опечатки в именах переменных и секретов.
Если ошибку можно исправить, изменив параметры упавшего блока, предложи новые значения ТОЛЬКО для существующих
параметров этого блока. Секреты не выдумывай.
Верни только JSON: {"cause": "...", "fix": "...", "params": {"имя_параметра": "новое значение"} или null,
"confidence": "высокая|средняя|низкая"}"""


def explain_job(db: Session, job: Job, use_ai: bool = True) -> Dict[str, Any]:
    if job.status != "failed":
        raise HTTPException(422, "Разбирать можно только упавший запуск")
    node = _node(job.definition or {}, job.failed_node)
    block = _block_info(node["type"]) if node else {}
    logs = db.execute(select(JobLog).where(JobLog.job_id == job.id).order_by(JobLog.id.desc()).limit(30)).scalars().all()
    tail = [f"[{lg.level}] {lg.node_id or ''} {lg.message}" for lg in reversed(logs)]
    rules = rules_explain(job.error or "")
    out: Dict[str, Any] = {"source": "rules" if rules else "none", "cause": (rules or {}).get("cause", ""),
                           "fix": (rules or {}).get("fix", ""), "params": None, "confidence": "средняя" if rules else "",
                           "node": {"id": node["id"], "type": node["type"], "label": node.get("label") or block.get("title", ""),
                                    "params": node.get("params", {})} if node else None}
    conn = _conn_or_none(db) if use_ai else None
    if conn is None:
        if not rules:
            out["cause"] = "Автоматический разбор не распознал ошибку."
            out["fix"] = ("Откройте блок в дизайнере и пройдите процесс в отладчике до этого шага; подключите модель ИИ "
                          "в «Моделях ИИ» — тогда разбор будет подробнее.")
        return out
    ctx = {"process": job.process_name, "failed_block": {"id": job.failed_node, "type": node["type"] if node else None,
                                                         "label": node.get("label") if node else None,
                                                         "params": mask_obj(node.get("params", {}), True) if node else None,
                                                         "description": block.get("description", ""),
                                                         "params_schema": [{"name": p["name"], "title": p.get("title"),
                                                                            "kind": p.get("kind"), "required": p.get("required")}
                                                                           for p in block.get("params", [])]},
           "error": mask_pii(job.error or "", True)[:4000], "log_tail": [mask_pii(t, True)[:500] for t in tail],
           "rules_hint": rules,
           "process_variables": [{"name": v.get("name"), "default": mask_pii(str(v.get("default", "")), True)[:200]}
                                 for v in (job.definition or {}).get("variables", [])],
           "robot": _robot_info(db, job.executed_by),
           "process_nodes": [{"id": n["id"], "type": n["type"], "label": n.get("label")} for n in (job.definition or {}).get("nodes", [])]}
    try:
        data = llm.extract_json(llm.chat(conn, json.dumps(ctx, ensure_ascii=False), system=EXPLAIN_SYSTEM, max_tokens=3000))
    except Exception as exc:  # модель недоступна — остаётся разбор по правилам
        out["ai_error"] = str(exc)[:300]
        return out
    if isinstance(data, dict) and data.get("cause"):
        allowed = {p["name"] for p in block.get("params", [])}
        params = data.get("params") if isinstance(data.get("params"), dict) else None
        params = {k: v for k, v in (params or {}).items() if k in allowed} or None
        out.update(source="ai", cause=str(data["cause"])[:2000], fix=str(data.get("fix") or out["fix"])[:2000],
                   params=params, confidence=str(data.get("confidence") or "")[:20])
    return out


@router.post("/api/jobs/{jid}/explain")
def explain(jid: int, ai: bool = True, db: Session = Depends(get_session), who: Principal = Depends(OPERATE)) -> Dict[str, Any]:
    job = db.get(Job, jid)
    if job is None:
        raise HTTPException(404, "Запуск не найден")
    res = explain_job(db, job, ai)
    audit(db, who, "job.explain", "job", jid, {"source": res["source"]})
    return res


class ApplyFixIn(BaseModel):
    params: Dict[str, Any]


def _save_version(db: Session, p: Process, definition: Dict[str, Any], who: Principal) -> int:
    from .models import utcnow

    p.definition = definition
    p.version += 1
    p.updated_at = utcnow()
    db.add(ProcessVersion(process_id=p.id, version=p.version, definition=definition, author=who.username))
    db.commit()
    return p.version


@router.post("/api/jobs/{jid}/explain/apply")
def apply_fix(jid: int, body: ApplyFixIn, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    job = db.get(Job, jid)
    if job is None or not job.process_id or not job.failed_node:
        raise HTTPException(404, "Нет процесса или упавшего блока")
    p = db.get(Process, job.process_id)
    if p is None:
        raise HTTPException(404, "Процесс удалён")
    definition = copy.deepcopy(p.definition)
    node = _node(definition, job.failed_node)
    if node is None:
        raise HTTPException(409, "В текущей версии процесса нет этого блока — его уже изменили")
    allowed = {x["name"] for x in _block_info(node["type"]).get("params", [])}
    bad = set(body.params) - allowed
    if bad:
        raise HTTPException(422, f"У блока нет параметров: {', '.join(sorted(bad))}")
    node.setdefault("params", {}).update(body.params)
    errors = validate(definition)
    if errors:
        raise HTTPException(422, "Исправление не прошло проверку: " + "; ".join(errors[:5]))
    ver = _save_version(db, p, definition, who)
    audit(db, who, "process.ai_fix", "process", p.id, {"job": jid, "node": job.failed_node, "params": sorted(body.params)})
    return {"process_id": p.id, "version": ver}


# ---------------------------------------------------------------- помощник в дизайнере
ASSIST_SYSTEM = """Ты — помощник разработчика в дизайнере GebRPA. Тебе дают текущую схему процесса (JSON) и просьбу
пользователя. Если просьба — изменить процесс (добавить проверку, шаг, ветку, обработку ошибки, переименовать,
поменять параметры), верни ИЗМЕНЁННУЮ схему ЦЕЛИКОМ, сохранив id и параметры блоков, которые не нужно менять.
Если просьба — вопрос (объясни, почему, что делает), ответь и верни "definition": null.
Правила схемы те же, что при создании процесса: один core.start, конец core.end, sourceHandle — имя выхода блока
(out, true/false, body/done, found/not_found, error и т.д.), выражения в строках — {{ … }}, пароли — {{ secret('имя') }}.
Верни только JSON: {"reply": "что сделано или ответ, кратко по-русски", "definition": {...} или null}"""


class AssistIn(BaseModel):
    message: str = Field(min_length=2, max_length=4000)
    definition: Dict[str, Any]
    history: List[Dict[str, str]] = Field(default_factory=list, max_length=20)
    connection: Optional[str] = None


def diff_summary(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, List[str]]:
    a = {n["id"]: n for n in old.get("nodes") or []}
    b = {n["id"]: n for n in new.get("nodes") or []}
    label = lambda n: n.get("label") or n.get("type")
    changed = [label(b[i]) for i in a.keys() & b.keys()
               if a[i].get("type") != b[i].get("type") or a[i].get("params") != b[i].get("params") or a[i].get("label") != b[i].get("label")]
    ea = {(e.get("source"), e.get("sourceHandle") or "out", e.get("target")) for e in old.get("edges") or []}
    eb = {(e.get("source"), e.get("sourceHandle") or "out", e.get("target")) for e in new.get("edges") or []}
    return {"added": [label(b[i]) for i in b.keys() - a.keys()], "removed": [label(a[i]) for i in a.keys() - b.keys()],
            "changed": changed, "edges_changed": len(ea ^ eb)}


@router.post("/api/processes/{pid}/assist")
def assist(pid: int, body: AssistIn, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    from .api_extra import DESCRIBE_SYSTEM, _catalog_brief, _conn, auto_layout, describe_lint

    p = db.get(Process, pid)
    if p is None:
        raise HTTPException(404, "Процесс не найден")
    conn = _conn(db, body.connection)
    last_fail = db.execute(select(Job).where(Job.process_id == pid, Job.status == "failed").order_by(Job.id.desc())).scalars().first()
    context = {"process": p.name, "definition": body.definition,
               "last_failed_run": {"id": last_fail.id, "failed_block": last_fail.failed_node,
                                   "error": mask_pii(last_fail.error or "", True)[:2000]} if last_fail else None}
    system = (ASSIST_SYSTEM + "\n\nПравила построения из «Процесса по описанию»:\n" + DESCRIBE_SYSTEM.split("Правила:", 1)[-1]
              + "\n\nКаталог блоков (тип — название (параметры, * обязательный) → выходы):\n" + _catalog_brief())
    history = "".join(f"{'Пользователь' if h.get('role') == 'user' else 'Помощник'}: {h.get('text', '')[:1500]}\n"
                      for h in body.history[-8:])
    prompt = f"{history}Контекст:\n{json.dumps(context, ensure_ascii=False)}\n\nПросьба: {body.message}"
    try:
        data = llm.extract_json(llm.chat(conn, prompt, system=system, max_tokens=16000))
    except llm.LLMError as exc:
        raise HTTPException(502, str(exc)) from None
    if not isinstance(data, dict):
        raise HTTPException(502, "Модель вернула неожиданный ответ")
    new = data.get("definition")
    res: Dict[str, Any] = {"reply": str(data.get("reply") or "")[:4000], "definition": None, "errors": [], "changes": None}
    if isinstance(new, dict) and new.get("nodes"):
        errors = validate(new) + describe_lint(new)
        if errors:  # один круг исправлений
            fix = (f"{prompt}\n\nТвой ответ:\n{json.dumps(data, ensure_ascii=False)}\n\nВалидатор нашёл ошибки:\n"
                   + "\n".join(errors) + "\nИсправь и верни полный JSON.")
            try:
                data2 = llm.extract_json(llm.chat(conn, fix, system=system, max_tokens=16000))
                if isinstance(data2, dict) and isinstance(data2.get("definition"), dict):
                    new, res["reply"] = data2["definition"], str(data2.get("reply") or res["reply"])[:4000]
                    errors = validate(new) + describe_lint(new)
            except llm.LLMError:
                pass
        new.setdefault("variables", body.definition.get("variables", []))
        new.setdefault("outputs", body.definition.get("outputs", []))
        for i, e in enumerate(new.get("edges") or []):
            e.setdefault("id", f"e{i}")
            e.setdefault("sourceHandle", "out")
        old_pos = {n["id"]: n.get("position") for n in body.definition.get("nodes") or []}
        if any(n["id"] not in old_pos for n in new["nodes"]):
            auto_layout(new)
        else:
            for n in new["nodes"]:
                n["position"] = old_pos[n["id"]]
        res.update(definition=new, errors=errors, changes=diff_summary(body.definition, new))
    audit(db, who, "process.assist", "process", pid, {"changed": res["definition"] is not None})
    return res
