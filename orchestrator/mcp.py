"""MCP-сервер GebRPA: процессы, запуски, роботы и очереди как инструменты для ИИ-ассистентов
(Claude, GigaChat-агенты, корпоративные ассистенты, IDE) по Model Context Protocol.

Транспорты:
  • Streamable HTTP — POST /mcp на оркестраторе (ответ application/json), токен — Authorization: Bearer;
  • stdio — мост `python -m orchestrator mcp-stdio --server https://rpa.company.ru --token …`
    для клиентов, которые запускают MCP-сервер как локальную программу (Claude Desktop и т.п.).

Права — по роли владельца токена: смотреть может «наблюдатель», запускать и отменять — «оператор».
Каждый запуск и отмена через MCP пишутся в журнал аудита (действия mcp.*).
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from rpa_engine import validate

from . import services
from .models import Job, JobLog, Process, Robot, WorkQueue, get_session, utcnow
from .security import Principal, audit, current

router = APIRouter()
PROTOCOL_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"]
MAX_WAIT = int(os.environ.get("RPA_MCP_MAX_WAIT", "300"))
INSTRUCTIONS = (
    "GebRPA — платформа программных роботов. Сначала найдите процесс (list_processes, get_process), "
    "затем запустите его (run_process) с входными переменными из описания процесса. По умолчанию run_process "
    "ждёт завершения и возвращает итог; для долгих процессов передайте wait=false и проверяйте get_job.")


class ToolError(Exception):
    """Ошибка, которую видит модель (isError=true), а не протокольная ошибка."""


def _iso(v: Any) -> Optional[str]:
    return v.isoformat() + "Z" if v else None


def _find_process(db: Session, ref: Any) -> Process:
    p = None
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        p = db.get(Process, int(ref))
    if p is None and isinstance(ref, str):
        p = db.execute(select(Process).where(Process.name == ref)).scalar_one_or_none()
        if p is None:  # без учёта регистра и по части названия, если совпадение единственное
            low = ref.strip().lower()
            cands = [x for x in db.execute(select(Process)).scalars() if low in x.name.lower()]
            p = cands[0] if len(cands) == 1 else None
            if len(cands) > 1:
                raise ToolError("Под название подходит несколько процессов: " + "; ".join(
                    f"{x.id} — {x.name}" for x in cands[:10]) + ". Укажите id.")
    if p is None:
        raise ToolError(f"Процесс «{ref}» не найден. Список — инструмент list_processes.")
    return p


def _process_brief(p: Process) -> Dict[str, Any]:
    d = p.definition or {}
    return {"id": p.id, "name": p.name, "description": p.description or "",
            "inputs": [{"name": v.get("name"), "default": v.get("default")} for v in d.get("variables") or []],
            "outputs": d.get("outputs") or [], "minutes_saved_per_run": p.minutes_saved or 0}


def _job_view(db: Session, j: Job, log_lines: int = 20) -> Dict[str, Any]:
    out = {"job_id": j.id, "process": j.process_name, "status": j.status, "outputs": j.outputs or {},
           "error": j.error, "failed_node": j.failed_node, "robot": j.executed_by,
           "created_at": _iso(j.created_at), "started_at": _iso(j.started_at), "finished_at": _iso(j.finished_at)}
    if log_lines:
        rows = db.execute(select(JobLog).where(JobLog.job_id == j.id, JobLog.level != "debug")
                          .order_by(JobLog.id.desc()).limit(log_lines)).scalars().all()
        out["log"] = [f"{r.ts:%H:%M:%S} {r.level} {r.node_id or ''} {r.message}".replace("  ", " ")
                      for r in reversed(rows)]
    return out


# ---------------------------------------------------------------- инструменты
def t_list_processes(db: Session, who: Principal, args: Dict[str, Any]) -> Any:
    q = str(args.get("query") or "").strip().lower()
    procs = db.execute(select(Process).order_by(Process.name)).scalars().all()
    if q:
        procs = [p for p in procs if q in p.name.lower() or q in (p.description or "").lower()]
    return {"processes": [{"id": p.id, "name": p.name, "description": (p.description or "")[:300]} for p in procs[:200]]}


def t_get_process(db: Session, who: Principal, args: Dict[str, Any]) -> Any:
    return _process_brief(_find_process(db, args.get("process")))


def t_run_process(db: Session, who: Principal, args: Dict[str, Any]) -> Any:
    if not who.can("operator"):
        raise ToolError("Недостаточно прав: запускать процессы может роль «оператор» и выше")
    p = _find_process(db, args.get("process"))
    errors = validate(p.definition)
    if errors:
        raise ToolError("Процесс содержит ошибки: " + "; ".join(errors))
    inputs = args.get("inputs") or {}
    if not isinstance(inputs, dict):
        raise ToolError("inputs — объект «имя переменной: значение»")
    known = {v.get("name") for v in (p.definition or {}).get("variables") or []}
    unknown = sorted(set(inputs) - known)
    if unknown and known:
        raise ToolError(f"Неизвестные входные переменные: {', '.join(unknown)}. Есть: {', '.join(sorted(known))}")
    tags = [str(t) for t in args.get("tags") or []]
    job = services.create_job(db, p, inputs, tags, args.get("robot"), "mcp", started_by=who.username)
    audit(db, who, "mcp.run", "job", job.id, {"process": p.name})
    if args.get("wait", True) is False:
        return {"job_id": job.id, "status": job.status,
                "hint": "Запуск поставлен в очередь; статус и итог — инструмент get_job"}
    limit = min(float(args.get("timeout_seconds") or 120), MAX_WAIT)
    end = time.time() + limit
    while time.time() < end:
        db.expire_all()
        j = db.get(Job, job.id)
        if j.status in ("success", "failed", "cancelled"):
            return _job_view(db, j)
        time.sleep(0.5)
    j = db.get(Job, job.id)
    view = _job_view(db, j, log_lines=5)
    view["hint"] = f"Не завершился за {int(limit)} с; проверяйте get_job({job.id})"
    return view


def t_get_job(db: Session, who: Principal, args: Dict[str, Any]) -> Any:
    j = db.get(Job, int(args.get("job_id") or 0))
    if j is None:
        raise ToolError("Запуск не найден")
    return _job_view(db, j, log_lines=int(args.get("log_lines") or 30))


def t_list_jobs(db: Session, who: Principal, args: Dict[str, Any]) -> Any:
    q = select(Job).order_by(Job.id.desc()).limit(min(int(args.get("limit") or 20), 100))
    if args.get("process"):
        q = q.where(Job.process_id == _find_process(db, args["process"]).id)
    if args.get("status"):
        q = q.where(Job.status == args["status"])
    return {"jobs": [_job_view(db, j, log_lines=0) for j in db.execute(q).scalars()]}


def t_cancel_job(db: Session, who: Principal, args: Dict[str, Any]) -> Any:
    if not who.can("operator"):
        raise ToolError("Недостаточно прав: отменять запуски может роль «оператор» и выше")
    j = db.get(Job, int(args.get("job_id") or 0))
    if j is None:
        raise ToolError("Запуск не найден")
    if j.status == "queued":
        j.status, j.finished_at, j.error = "cancelled", utcnow(), "Отменён до запуска"
    elif j.status == "running":
        j.cancel_requested = True
    else:
        raise ToolError(f"Запуск уже завершён со статусом {j.status}")
    audit(db, who, "mcp.cancel", "job", j.id, commit=False)
    db.commit()
    return {"job_id": j.id, "status": j.status, "cancel_requested": bool(j.cancel_requested)}


def t_list_robots(db: Session, who: Principal, args: Dict[str, Any]) -> Any:
    return {"robots": [{"name": r.name, "os": r.os, "tags": r.tags or [], "online": services.robot_online(r),
                        "busy_with_job": r.current_job_id} for r in db.execute(select(Robot).order_by(Robot.name)).scalars()]}


def t_list_queues(db: Session, who: Principal, args: Dict[str, Any]) -> Any:
    from .models import QueueItem
    from sqlalchemy import func
    counts: Dict[int, Dict[str, int]] = {}
    for qid, st, n in db.execute(select(QueueItem.queue_id, QueueItem.status, func.count())
                                 .group_by(QueueItem.queue_id, QueueItem.status)):
        counts.setdefault(qid, {})[st] = n
    return {"queues": [{"name": q.name, "description": q.description, "items": counts.get(q.id, {}),
                        "sla_minutes": q.sla_minutes} for q in db.execute(select(WorkQueue).order_by(WorkQueue.name)).scalars()]}


def t_add_queue_items(db: Session, who: Principal, args: Dict[str, Any]) -> Any:
    if not who.can("operator"):
        raise ToolError("Недостаточно прав: добавлять элементы может роль «оператор» и выше")
    name = str(args.get("queue") or "")
    q = db.execute(select(WorkQueue).where(WorkQueue.name == name)).scalar_one_or_none()
    if q is None:
        raise ToolError(f"Очередь «{name}» не найдена. Список — list_queues.")
    items = args.get("items") or []
    if not isinstance(items, list) or not items:
        raise ToolError("items — непустой список элементов {data, reference?, priority?}")
    added = services.add_items(db, q, items[:1000])
    audit(db, who, "mcp.queue_add", "queue", q.id, {"added": added})
    return {"queue": q.name, "added": added, "skipped_duplicates": len(items[:1000]) - added}


RO = {"readOnlyHint": True, "openWorldHint": False}
TOOLS: List[Tuple[str, str, Dict[str, Any], Dict[str, Any], Callable[..., Any]]] = [
    ("list_processes", "Список процессов GebRPA (id, название, описание). Фильтр query — по названию и описанию.",
     {"type": "object", "properties": {"query": {"type": "string", "description": "Слово для поиска"}}},
     {"title": "Процессы", **RO}, t_list_processes),
    ("get_process", "Описание процесса: входные переменные со значениями по умолчанию, выходные переменные.",
     {"type": "object", "properties": {"process": {"type": ["string", "integer"], "description": "id или название"}},
      "required": ["process"]}, {"title": "Процесс", **RO}, t_get_process),
    ("run_process", "Запустить процесс на роботе. По умолчанию ждёт завершения (до timeout_seconds) и возвращает "
     "статус, выходные переменные, ошибку и журнал.",
     {"type": "object", "properties": {
         "process": {"type": ["string", "integer"], "description": "id или название процесса"},
         "inputs": {"type": "object", "description": "Входные переменные процесса", "additionalProperties": True},
         "wait": {"type": "boolean", "default": True},
         "timeout_seconds": {"type": "number", "default": 120, "maximum": MAX_WAIT},
         "robot": {"type": "string", "description": "Имя конкретного робота (необязательно)"},
         "tags": {"type": "array", "items": {"type": "string"}, "description": "Метки подходящих роботов"}},
      "required": ["process"]},
     {"title": "Запустить процесс", "readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}, t_run_process),
    ("get_job", "Статус и итог запуска, последние строки журнала.",
     {"type": "object", "properties": {"job_id": {"type": "integer"}, "log_lines": {"type": "integer", "default": 30}},
      "required": ["job_id"]}, {"title": "Запуск", **RO}, t_get_job),
    ("list_jobs", "Последние запуски, можно отфильтровать по процессу и статусу (queued, running, success, failed, cancelled).",
     {"type": "object", "properties": {"process": {"type": ["string", "integer"]}, "status": {"type": "string"},
                                       "limit": {"type": "integer", "default": 20, "maximum": 100}}},
     {"title": "Запуски", **RO}, t_list_jobs),
    ("cancel_job", "Отменить запуск: в очереди — сразу, выполняющийся — после текущего блока.",
     {"type": "object", "properties": {"job_id": {"type": "integer"}}, "required": ["job_id"]},
     {"title": "Отменить запуск", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": True}, t_cancel_job),
    ("list_robots", "Роботы: на связи ли, ОС, метки, чем заняты.",
     {"type": "object", "properties": {}}, {"title": "Роботы", **RO}, t_list_robots),
    ("list_queues", "Очереди данных и число элементов по статусам.",
     {"type": "object", "properties": {}}, {"title": "Очереди", **RO}, t_list_queues),
    ("add_queue_items", "Добавить элементы в очередь (например, платежи или заявки) — их обработают роботы.",
     {"type": "object", "properties": {
         "queue": {"type": "string"},
         "items": {"type": "array", "items": {"type": "object", "properties": {
             "data": {"type": "object"}, "reference": {"type": "string"}, "priority": {"type": "integer"}}}}},
      "required": ["queue", "items"]},
     {"title": "Добавить в очередь", "readOnlyHint": False, "destructiveHint": False}, t_add_queue_items),
]
TOOL_MAP = {t[0]: t for t in TOOLS}


# ---------------------------------------------------------------- JSON-RPC
def _error(mid: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle(db: Session, who: Principal, msg: Any) -> Optional[Dict[str, Any]]:
    """Обрабатывает одно сообщение JSON-RPC; для уведомлений возвращает None."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")
    mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
    if "id" not in msg:  # уведомление (notifications/initialized, cancelled…)
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "gebrpa", "title": "GebRPA", "version": services.VERSION},
            "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": n, "title": ann.get("title"), "description": d, "inputSchema": schema, "annotations": ann}
            for n, d, schema, ann, _ in TOOLS]}}
    if method == "tools/call":
        tool = TOOL_MAP.get(params.get("name"))
        if tool is None:
            return _error(mid, -32602, f"Unknown tool: {params.get('name')}")
        try:
            data = tool[4](db, who, params.get("arguments") or {})
            text = json.dumps(data, ensure_ascii=False, indent=1, default=str)
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": text}], "structuredContent": data, "isError": False}}
        except ToolError as exc:
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": str(exc)}], "isError": True}}
        except (ValueError, TypeError) as exc:
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": f"Неверные аргументы: {exc}"}], "isError": True}}
    if method in ("resources/list", "prompts/list"):
        return {"jsonrpc": "2.0", "id": mid, "result": {method.split("/")[0]: []}}
    return _error(mid, -32601, f"Method not found: {method}")


def _mcp_principal(authorization: str = Header(""), db: Session = Depends(get_session)) -> Principal:
    try:
        return current(authorization, db)
    except HTTPException:
        raise HTTPException(401, "Нужен токен GebRPA: Authorization: Bearer …",
                            headers={"WWW-Authenticate": 'Bearer realm="GebRPA MCP"'}) from None


@router.post("/mcp")
async def mcp_http(request: Request, who: Principal = Depends(_mcp_principal),
                   db: Session = Depends(get_session)) -> Response:
    if who.role == "robot":
        raise HTTPException(403, "Токен робота не подходит для MCP")
    try:
        payload = json.loads(await request.body() or b"null")
    except ValueError:
        return Response(json.dumps(_error(None, -32700, "Parse error")), status_code=400, media_type="application/json")
    from starlette.concurrency import run_in_threadpool  # запуск с ожиданием не должен держать цикл событий
    if isinstance(payload, list):  # пакет (протокол 2025-03-26)
        out = [r for r in [await run_in_threadpool(handle, db, who, m) for m in payload] if r is not None]
        if not out:
            return Response(status_code=202)
        return Response(json.dumps(out, ensure_ascii=False, default=str), media_type="application/json")
    res = await run_in_threadpool(handle, db, who, payload)
    if res is None:
        return Response(status_code=202)
    return Response(json.dumps(res, ensure_ascii=False, default=str), media_type="application/json")


@router.get("/mcp")
def mcp_get() -> Response:
    # Поток событий сервер→клиент не нужен: все ответы приходят в теле POST
    return Response(status_code=405, headers={"Allow": "POST"})


# ---------------------------------------------------------------- stdio-мост
def stdio_bridge(server: str, token: str, verify: Any = True) -> int:
    """Читает JSON-RPC из stdin построчно, пересылает в POST {server}/mcp, ответы пишет в stdout."""
    import sys
    import httpx

    url = server.rstrip("/") + "/mcp"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}
    with httpx.Client(timeout=MAX_WAIT + 30, verify=verify) as client:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                print(json.dumps(_error(None, -32700, "Parse error")), flush=True)
                continue
            try:
                r = client.post(url, content=line.encode(), headers=headers)
            except httpx.HTTPError as exc:
                if isinstance(msg, dict) and "id" in msg:
                    print(json.dumps(_error(msg["id"], -32000, f"GebRPA недоступен: {exc}"), ensure_ascii=False), flush=True)
                continue
            if r.status_code == 202 or not r.content:
                continue
            if r.status_code >= 400 and isinstance(msg, dict) and "id" in msg:
                print(json.dumps(_error(msg["id"], -32000, f"GebRPA {r.status_code}: {r.text[:300]}"),
                                 ensure_ascii=False), flush=True)
                continue
            sys.stdout.write(r.text.replace("\n", " ") + "\n")
            sys.stdout.flush()
    return 0
