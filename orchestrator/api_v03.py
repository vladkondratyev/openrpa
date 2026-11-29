"""API 0.3: отладчик и пробный запуск, тесты процессов, задачи сотрудникам (human-in-the-loop),
триггеры (вебхук, папка, почта), самовосстановление селекторов."""
from __future__ import annotations

import base64
import datetime as dt
import secrets as pysecrets
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from rpa_engine import Context, run_process, validate
from rpa_engine.debug import Debugger, safe
from rpa_engine.testing import run_tests

from . import services, triggers
from .models import HumanTask, Job, Process, ProcessVersion, SelectorFix, SessionLocal, TaskFile, Trigger, get_session, utcnow
from .security import DEVELOP, OPERATE, ROBOT, VIEW, Principal, audit

router = APIRouter()

# Отладка и тесты выполняют процесс на сервере оркестратора, а блок «Python-код» — это произвольный код
# с доступом к ключу шифрования и базе. Поэтому по умолчанию — только администраторам.
# RPA_SERVER_DEBUG=developer — разрешить разработчикам, off — выключить совсем.
import os as _os

from fastapi import Depends as _Depends

from .security import ADMIN, Principal as _P, current as _current


def SERVER_RUN(who: _P = _Depends(_current)) -> _P:  # noqa: N802
    return _server_check(who)


def _server_check(who: _P) -> _P:
    mode = _os.environ.get("RPA_SERVER_DEBUG", "admin").strip().lower()
    if mode == "off":
        raise HTTPException(403, "Отладка на сервере выключена (RPA_SERVER_DEBUG=off)")
    need = "developer" if mode == "developer" else "admin"
    if not who.can(need):
        raise HTTPException(403, "Отладка и тесты выполняются на сервере оркестратора и доступны администраторам. "
                                 "Разрешить разработчикам: RPA_SERVER_DEBUG=developer")
    return who


def iso(value: Optional[dt.datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def get_or_404(db: Session, model: Any, id: int) -> Any:
    obj = db.get(model, id)
    if obj is None:
        raise HTTPException(404, "Не найдено")
    return obj


# ================================================================ отладчик
class DebugSession:
    def __init__(self, sid: str, definition: Dict[str, Any], user: str) -> None:
        self.id, self.definition, self.user = sid, definition, user
        self.logs: List[Dict[str, Any]] = []
        self.result: Any = None
        self.created = time.time()
        self.ctx: Optional[Context] = None
        self.debugger: Optional[Debugger] = None
        self.thread: Optional[threading.Thread] = None

    def out(self, after: int = 0) -> Dict[str, Any]:
        d, r = self.debugger, self.result
        status = ("paused" if d and d.state == "paused" else "running") if r is None else r.status
        return {"id": self.id, "status": status, "node": d.current if d else None,
                "breakpoints": sorted(d.breakpoints) if d else [], "variables": d.variables() if d else {},
                "trace": d.trace if d else [], "logs": self.logs[after:], "log_count": len(self.logs),
                "error": r.error if r else None, "failed_node": r.failed_node if r else None,
                "outputs": safe(r.outputs) if r else {},
                "selector_fixes": self.ctx.selector_fixes if self.ctx else []}


SESSIONS: Dict[str, DebugSession] = {}
SESSION_TTL = 3600


class DebugIn(BaseModel):
    definition: Dict[str, Any]
    inputs: Dict[str, Any] = {}
    breakpoints: List[str] = []
    step: bool = False
    sandbox: Dict[str, bool] = {"external": True, "files": False}
    mocks: Dict[str, Dict[str, Any]] = {}
    process_id: Optional[int] = None
    robot: Optional[str] = None  # имя робота — отладка прямо на нём; пусто — на сервере оркестратора


def _gc_sessions() -> None:
    for sid, s in list(SESSIONS.items()):
        if s.result is not None and time.time() - s.created > SESSION_TTL:
            SESSIONS.pop(sid, None)
        elif getattr(s, "remote", False) and time.time() - s.created > 4 * SESSION_TTL:
            SESSIONS.pop(sid, None)


def _debug_access(who: Principal, remote: bool) -> None:
    if remote:  # на роботе — как обычный запуск процесса: разработчик и выше
        if not who.can("developer"):
            raise HTTPException(403, "Отладка на роботе доступна разработчикам и администраторам")
    else:
        _server_check(who)


@router.post("/api/debug", status_code=201)
def debug_start(body: DebugIn, db: Session = Depends(get_session), who: Principal = Depends(_current)) -> Dict[str, Any]:
    """Запуск процесса под отладчиком: на сервере оркестратора или прямо на роботе (body.robot)."""
    _debug_access(who, bool(body.robot))
    errors = validate(body.definition)
    if errors:
        raise HTTPException(422, {"message": "Процесс содержит ошибки", "errors": errors})
    _gc_sessions()
    if body.robot:
        from . import remote_debug
        rs = remote_debug.start(db, who, body)
        SESSIONS[rs.id] = rs
        audit(db, who, "process.debug", "process", body.process_id or "", {"session": rs.id, "robot": body.robot,
                                                                          "job": rs.job_id})
        return rs.out()
    problems: List[str] = []
    lenient = bool((body.sandbox or {}).get("external"))  # с заглушками секреты внешних систем не обязательны
    try:
        secrets, config = services.runtime(db, body.definition, problems=problems if lenient else None)
    except Exception as exc:
        raise HTTPException(422, f"Не удалось получить секреты: {exc or type(exc).__name__}") from None
    s = DebugSession(uuid.uuid4().hex[:12], body.definition, who.username)
    s.ctx = Context(log=lambda lvl, msg, node: s.logs.append({"ts": time.time(), "level": lvl, "node": node,
                                                              "message": msg[:5000]}),
                    secrets=secrets, config=config)
    s.ctx.sandbox = {k: v for k, v in (body.sandbox or {}).items() if v}
    s.ctx.mocks = body.mocks
    for problem in problems:
        s.logs.append({"ts": time.time(), "level": "warning", "node": None,
                       "message": f"Пропущен {problem} — для заглушек он не нужен"})
    s.debugger = Debugger(set(body.breakpoints), body.step)
    s.ctx.debugger = s.debugger

    def work() -> None:
        try:
            s.result = run_process(body.definition, body.inputs, s.ctx)
        except Exception as exc:  # pragma: no cover — движок сам ловит ошибки
            from rpa_engine.runner import RunResult

            s.result = RunResult(status="failed", error=str(exc))
        if s.ctx.selector_fixes and body.process_id:
            _save_fixes(body.process_id, None, s.ctx.selector_fixes)

    s.thread = threading.Thread(target=work, daemon=True, name=f"debug-{s.id}")
    SESSIONS[s.id] = s
    s.thread.start()
    audit(db, who, "process.debug", "process", body.process_id or "", {"session": s.id, "sandbox": s.ctx.sandbox})
    s.debugger.wait_paused(timeout=0.3)
    return s.out()


def _session(sid: str, who: Principal) -> Any:
    s = SESSIONS.get(sid)
    if s is None or (s.user != who.username and not who.can("admin")):
        raise HTTPException(404, "Сессия отладки не найдена или истекла")
    _debug_access(who, getattr(s, "remote", False))
    return s


@router.get("/api/debug/{sid}")
def debug_state(sid: str, after: int = 0, who: Principal = Depends(_current)) -> Dict[str, Any]:
    return _session(sid, who).out(after)


class DebugCommandIn(BaseModel):
    action: str
    breakpoints: Optional[List[str]] = None


@router.post("/api/debug/{sid}/command")
def debug_command(sid: str, body: DebugCommandIn, who: Principal = Depends(_current),
                  db: Session = Depends(get_session)) -> Dict[str, Any]:
    s = _session(sid, who)
    if getattr(s, "remote", False):
        if body.action not in ("continue", "step", "stop", "breakpoints"):
            raise HTTPException(422, "Команда: continue, step, stop или breakpoints")
        if body.action == "stop":
            j = db.get(Job, s.job_id)
            if j is not None and j.status == "queued":  # робот ещё не взял — просто отменяем запуск
                j.status, j.finished_at, j.error = "cancelled", utcnow(), "Отладка остановлена до начала"
                db.commit()
                return s.out()
        cmd = {"action": body.action}
        if body.breakpoints is not None:
            cmd["breakpoints"] = body.breakpoints
        s.send(cmd, wait=True, timeout=5)
        return s.out()
    if body.breakpoints is not None:
        s.debugger.breakpoints = set(body.breakpoints)
    if body.action != "breakpoints":
        if s.result is not None:
            raise HTTPException(409, "Процесс уже завершён")
        try:
            s.debugger.command(body.action)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        s.debugger.wait_running()
        s.debugger.wait_paused(timeout=0.5)
        if s.thread is not None and body.action == "stop":
            s.thread.join(timeout=5)
    return s.out()


class EvalIn(BaseModel):
    expression: str


@router.post("/api/debug/{sid}/eval")
def debug_eval(sid: str, body: EvalIn, who: Principal = Depends(_current)) -> Dict[str, Any]:
    s = _session(sid, who)
    if getattr(s, "remote", False):
        r = s.send({"action": "eval", "expression": body.expression})
        return r if r is not None else {"ok": False, "error": "Робот не ответил — процесс ещё не на паузе или связь потеряна"}
    try:
        return {"ok": True, "value": s.debugger.evaluate(body.expression)}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


class SetVarIn(BaseModel):
    name: str = Field(min_length=1)
    value: Any = None


@router.post("/api/debug/{sid}/variables")
def debug_set_var(sid: str, body: SetVarIn, who: Principal = Depends(_current)) -> Dict[str, Any]:
    s = _session(sid, who)
    if getattr(s, "remote", False):
        r = s.send({"action": "set_var", "name": body.name, "value": body.value})
        if r is None or not r.get("ok"):
            raise HTTPException(409, (r or {}).get("error") or "Робот не ответил")
        return s.out()
    try:
        s.debugger.set_variable(body.name, body.value)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None
    return s.out()


# ================================================================ тесты процессов
class TestIn(BaseModel):
    definition: Optional[Dict[str, Any]] = None


@router.post("/api/processes/{pid}/test", dependencies=[Depends(SERVER_RUN)])
def process_test(pid: int, body: TestIn, db: Session = Depends(get_session)) -> Dict[str, Any]:
    """Тесты процесса (definition.tests) с заглушками. Без тестов — один пробный запуск."""
    p = get_or_404(db, Process, pid)
    definition = body.definition or p.definition
    errors = validate(definition)
    if errors:
        return {"passed": False, "errors": errors, "results": [], "coverage": 0, "not_covered": []}
    _, config = services.runtime(db, {})
    return run_tests(definition, config)


# ================================================================ задачи сотрудникам
FIELD_TYPES = {"text", "textarea", "number", "date", "boolean", "select"}


def task_out(t: HumanTask, db: Session, full: bool = False) -> Dict[str, Any]:
    out = {"id": t.id, "title": t.title, "status": t.status, "decision": t.decision, "priority": t.priority,
           "assignee_role": t.assignee_role, "assignee_user": t.assignee_user, "process_name": t.process_name,
           "job_id": t.job_id, "created_at": iso(t.created_at), "due_at": iso(t.due_at),
           "completed_at": iso(t.completed_at), "completed_by": t.completed_by,
           "overdue": bool(t.due_at and t.status == "pending" and t.due_at < utcnow())}
    if full:
        files = db.execute(select(TaskFile.id, TaskFile.name, TaskFile.content_type)
                           .where(TaskFile.task_id == t.id).order_by(TaskFile.id)).all()
        out.update({"description": t.description, "form": t.form, "data": t.data, "decisions": t.decisions,
                    "result": t.result, "comment": t.comment, "on_complete_process": t.on_complete_process,
                    "completed_job_id": t.completed_job_id,
                    "files": [{"id": f.id, "name": f.name, "content_type": f.content_type} for f in files]})
    return out


class TaskFileIn(BaseModel):
    name: str
    content_type: str = "application/octet-stream"
    data_b64: str


class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = ""
    form: List[Dict[str, Any]] = []
    data: Dict[str, Any] = {}
    decisions: List[str] = ["Подтвердить", "Отклонить"]
    files: List[TaskFileIn] = []
    assignee_role: str = "operator"
    assignee_user: Optional[str] = None
    priority: int = 0
    due_minutes: Optional[int] = None
    on_complete_process: Optional[str] = None
    job_id: Optional[int] = None


def create_task(db: Session, body: TaskIn, process_name: str = "") -> HumanTask:
    for f in body.form:
        if not f.get("name"):
            raise HTTPException(422, "У поля формы нет имени")
        if (f.get("type") or "text") not in FIELD_TYPES:
            raise HTTPException(422, f"Тип поля «{f.get('type')}» не поддерживается: {', '.join(sorted(FIELD_TYPES))}")
    if body.on_complete_process and not db.execute(
            select(Process.id).where(Process.name == body.on_complete_process)).first():
        raise HTTPException(422, f"Процесс «{body.on_complete_process}» не найден")
    t = HumanTask(title=body.title, description=body.description, form=body.form, data=body.data,
                  decisions=body.decisions or ["Готово"], assignee_role=body.assignee_role,
                  assignee_user=body.assignee_user or None, priority=body.priority, job_id=body.job_id,
                  process_name=process_name, on_complete_process=body.on_complete_process or None,
                  due_at=utcnow() + dt.timedelta(minutes=body.due_minutes) if body.due_minutes else None)
    db.add(t)
    db.commit()
    for f in body.files:
        db.add(TaskFile(task_id=t.id, name=f.name, content_type=f.content_type, data=base64.b64decode(f.data_b64)))
    db.commit()
    return t


@router.get("/api/tasks")
def list_tasks(status: str = "pending", mine: bool = False, limit: int = Query(200, le=1000),
               db: Session = Depends(get_session), who: Principal = Depends(VIEW)) -> List[Dict[str, Any]]:
    q = select(HumanTask).order_by(HumanTask.priority.desc(), HumanTask.id).limit(limit)
    if status != "all":
        q = q.where(HumanTask.status == status)
    rows = db.execute(q).scalars().all()
    if mine:
        rows = [t for t in rows if t.assignee_user in (None, who.username) and who.can(t.assignee_role or "operator")]
    return [task_out(t, db) for t in rows]


@router.get("/api/tasks/count")
def count_tasks(db: Session = Depends(get_session), who: Principal = Depends(VIEW)) -> Dict[str, int]:
    rows = db.execute(select(HumanTask).where(HumanTask.status == "pending")).scalars().all()
    mine = [t for t in rows if t.assignee_user in (None, who.username) and who.can(t.assignee_role or "operator")]
    return {"pending": len(rows), "mine": len(mine)}


@router.get("/api/tasks/{tid}")
def get_task(tid: int, db: Session = Depends(get_session), who: Principal = Depends(VIEW)) -> Dict[str, Any]:
    return task_out(get_or_404(db, HumanTask, tid), db, full=True)


@router.get("/api/tasks/{tid}/files/{fid}", dependencies=[Depends(VIEW)])
def get_task_file(tid: int, fid: int, db: Session = Depends(get_session)) -> Response:
    f = get_or_404(db, TaskFile, fid)
    if f.task_id != tid:
        raise HTTPException(404, "Не найдено")
    from urllib.parse import quote

    return Response(f.data, media_type=f.content_type,
                    headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(f.name)}"})


@router.post("/api/tasks/{tid}/take")
def take_task(tid: int, db: Session = Depends(get_session), who: Principal = Depends(OPERATE)) -> Dict[str, Any]:
    t = get_or_404(db, HumanTask, tid)
    if t.status != "pending":
        raise HTTPException(409, "Задача уже закрыта")
    if t.assignee_user and t.assignee_user != who.username:
        raise HTTPException(409, f"Задачу уже взял {t.assignee_user}")
    t.assignee_user = who.username
    db.commit()
    return task_out(t, db, full=True)


class CompleteIn(BaseModel):
    decision: str
    values: Dict[str, Any] = {}
    comment: str = ""


def _coerce(field: Dict[str, Any], value: Any) -> Any:
    kind = field.get("type") or "text"
    if value in (None, ""):
        return None
    if kind == "number":
        try:
            return float(str(value).replace(" ", "").replace(",", "."))
        except ValueError:
            raise HTTPException(422, f"«{field.get('label') or field['name']}»: нужно число") from None
    if kind == "boolean":
        return value in (True, "true", "1", "да", 1)
    if kind == "select" and field.get("options") and value not in field["options"]:
        raise HTTPException(422, f"«{field.get('label') or field['name']}»: значение не из списка")
    return value


@router.post("/api/tasks/{tid}/complete")
def complete_task(tid: int, body: CompleteIn, db: Session = Depends(get_session),
                  who: Principal = Depends(OPERATE)) -> Dict[str, Any]:
    t = get_or_404(db, HumanTask, tid)
    if t.status != "pending":
        raise HTTPException(409, "Задача уже закрыта")
    if not who.can(t.assignee_role or "operator"):
        raise HTTPException(403, "Задача назначена другой роли")
    if t.assignee_user and t.assignee_user != who.username:
        raise HTTPException(409, f"Задачу выполняет {t.assignee_user}")
    if body.decision not in (t.decisions or []):
        raise HTTPException(422, "Неизвестное решение")
    values = dict(t.data or {})
    first = (t.decisions or [""])[0]
    for f in t.form or []:
        v = _coerce(f, body.values.get(f["name"], values.get(f["name"])))
        if f.get("required") and v in (None, "") and body.decision == first:
            raise HTTPException(422, f"Заполните поле «{f.get('label') or f['name']}»")
        values[f["name"]] = v
    t.status, t.decision, t.result, t.comment = "done", body.decision, values, body.comment
    t.completed_at, t.completed_by = utcnow(), who.username
    db.commit()
    audit(db, who, "task.complete", "task", t.id, {"decision": body.decision})
    if t.on_complete_process:
        p = db.execute(select(Process).where(Process.name == t.on_complete_process)).scalar_one_or_none()
        if p is not None:
            job = services.create_job(db, p, {"задача": _task_result(t)}, [], None, "task",
                                      started_by=f"задача #{t.id}")
            t.completed_job_id = job.id
            db.commit()
    return task_out(t, db, full=True)


def _task_result(t: HumanTask) -> Dict[str, Any]:
    return {"id": t.id, "decision": t.decision, "values": t.result or {}, "user": t.completed_by,
            "comment": t.comment or "", "data": t.data or {}, "status": t.status}


@router.post("/api/tasks/{tid}/cancel")
def cancel_task(tid: int, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    t = get_or_404(db, HumanTask, tid)
    if t.status == "pending":
        t.status, t.completed_at, t.completed_by = "cancelled", utcnow(), who.username
        db.commit()
    return task_out(t, db, full=True)


@router.post("/api/agent/tasks", dependencies=[Depends(ROBOT)], status_code=201)
def agent_create_task(body: TaskIn, db: Session = Depends(get_session)) -> Dict[str, Any]:
    job = db.get(Job, body.job_id) if body.job_id else None
    return {"id": create_task(db, body, job.process_name if job else "").id}


@router.get("/api/agent/tasks/{tid}", dependencies=[Depends(ROBOT)])
def agent_task(tid: int, db: Session = Depends(get_session)) -> Dict[str, Any]:
    return _task_result(get_or_404(db, HumanTask, tid))


@router.post("/api/agent/tasks/{tid}/cancel", dependencies=[Depends(ROBOT)])
def agent_cancel_task(tid: int, db: Session = Depends(get_session)) -> Dict[str, Any]:
    t = get_or_404(db, HumanTask, tid)
    if t.status == "pending":
        t.status, t.completed_at, t.completed_by = "expired", utcnow(), "робот"
        db.commit()
    return _task_result(t)


# ================================================================ триггеры
class TriggerIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: str
    process_id: int
    enabled: bool = True
    config: Dict[str, Any] = {}
    inputs: Dict[str, Any] = {}
    tags: List[str] = []


def trigger_out(t: Trigger, db: Session) -> Dict[str, Any]:
    p = db.get(Process, t.process_id)
    cfg = dict(t.config or {})
    return {"id": t.id, "name": t.name, "kind": t.kind, "process_id": t.process_id,
            "process_name": p.name if p else None, "enabled": t.enabled, "config": cfg, "inputs": t.inputs,
            "tags": t.required_tags, "webhook_path": f"/api/hooks/{t.token}" if t.kind == "webhook" else None,
            "last_fired_at": iso(t.last_fired_at), "last_checked_at": iso(t.last_checked_at),
            "last_error": t.last_error, "fired": t.fired or 0}


def _apply_trigger(t: Trigger, body: TriggerIn, db: Session) -> None:
    if body.kind not in triggers.KINDS:
        raise HTTPException(422, f"Вид триггера: {', '.join(triggers.KINDS)}")
    get_or_404(db, Process, body.process_id)
    problem = triggers.check_config(body.kind, body.config)
    if problem:
        raise HTTPException(422, problem)
    t.name, t.kind, t.process_id, t.enabled = body.name, body.kind, body.process_id, body.enabled
    t.config, t.inputs, t.required_tags = body.config, body.inputs, sorted(set(body.tags))
    if t.kind == "webhook" and not t.token:
        t.token = pysecrets.token_urlsafe(24)


@router.get("/api/triggers", dependencies=[Depends(VIEW)])
def list_triggers(db: Session = Depends(get_session)) -> List[Dict[str, Any]]:
    return [trigger_out(t, db) for t in db.execute(select(Trigger).order_by(Trigger.id)).scalars()]


@router.post("/api/triggers", status_code=201)
def create_trigger(body: TriggerIn, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    t = Trigger()
    _apply_trigger(t, body, db)
    db.add(t)
    db.commit()
    audit(db, who, "trigger.create", "trigger", t.id, {"name": t.name, "kind": t.kind})
    return trigger_out(t, db)


@router.put("/api/triggers/{tid}")
def update_trigger(tid: int, body: TriggerIn, db: Session = Depends(get_session),
                   who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    t = get_or_404(db, Trigger, tid)
    _apply_trigger(t, body, db)
    db.commit()
    audit(db, who, "trigger.update", "trigger", t.id)
    return trigger_out(t, db)


@router.delete("/api/triggers/{tid}", status_code=204)
def delete_trigger(tid: int, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Response:
    db.delete(get_or_404(db, Trigger, tid))
    db.commit()
    audit(db, who, "trigger.delete", "trigger", tid)
    return Response(status_code=204)


@router.post("/api/triggers/{tid}/regenerate", dependencies=[Depends(DEVELOP)])
def regenerate_token(tid: int, db: Session = Depends(get_session)) -> Dict[str, Any]:
    t = get_or_404(db, Trigger, tid)
    t.token = pysecrets.token_urlsafe(24)
    db.commit()
    return trigger_out(t, db)


@router.post("/api/triggers/{tid}/check", dependencies=[Depends(DEVELOP)])
def check_trigger(tid: int, db: Session = Depends(get_session)) -> Dict[str, Any]:
    """Проверить папку или ящик прямо сейчас (не дожидаясь интервала)."""
    t = get_or_404(db, Trigger, tid)
    if t.kind == "webhook":
        raise HTTPException(422, "Вебхук срабатывает от внешнего запроса")
    created = triggers.poll(db, t, force=True)
    return dict(trigger_out(t, db), created=created)


@router.post("/api/hooks/{token}", status_code=202)
async def webhook(token: str, request: Request) -> Dict[str, Any]:
    """Вебхук: внешний сервис запускает процесс. Тело JSON попадает во входную переменную."""
    raw = await request.body()
    db = SessionLocal()
    try:
        t = db.execute(select(Trigger).where(Trigger.token == token, Trigger.kind == "webhook")).scalar_one_or_none()
        if t is None or not t.enabled:
            raise HTTPException(404, "Вебхук не найден или выключен")
        problem = triggers.check_webhook_signature(t, raw, request.headers)
        if problem:
            raise HTTPException(401, problem)
        try:
            import json

            payload: Any = json.loads(raw) if raw.strip() else {}
        except ValueError:
            payload = raw.decode("utf-8", "replace")
        payload_query = dict(request.query_params)
        job = triggers.fire(db, t, {(t.config or {}).get("input_var") or "запрос": payload,
                                    **({"параметры": payload_query} if payload_query else {})})
        return {"job_id": job.id, "status": job.status}
    finally:
        db.close()


# ================================================================ самовосстановление селекторов
def _save_fixes(process_id: Optional[int], job_id: Optional[int], fixes: List[Dict[str, Any]]) -> None:
    db = SessionLocal()
    try:
        for f in fixes:
            same = db.execute(select(SelectorFix).where(
                SelectorFix.process_id == process_id, SelectorFix.node_id == f["node"],
                SelectorFix.new == f["new"], SelectorFix.status == "new")).scalar_one_or_none()
            if same:
                same.hits = (same.hits or 1) + 1
            else:
                db.add(SelectorFix(process_id=process_id, job_id=job_id, node_id=f["node"] or "", old=f["old"],
                                   new=f["new"], reason=f.get("reason") or ""))
        db.commit()
    finally:
        db.close()


class FixIn(BaseModel):
    node: Optional[str] = None
    old: str
    new: str
    reason: str = ""


@router.post("/api/agent/jobs/{jid}/selector-fixes", dependencies=[Depends(ROBOT)], status_code=201)
def agent_selector_fix(jid: int, body: FixIn, db: Session = Depends(get_session)) -> Dict[str, Any]:
    job = get_or_404(db, Job, jid)
    _save_fixes(job.process_id, jid, [body.model_dump()])
    return {"ok": True}


def fix_out(f: SelectorFix) -> Dict[str, Any]:
    return {"id": f.id, "process_id": f.process_id, "job_id": f.job_id, "node_id": f.node_id, "old": f.old,
            "new": f.new, "reason": f.reason, "status": f.status, "hits": f.hits, "created_at": iso(f.created_at)}


@router.get("/api/selector-fixes", dependencies=[Depends(VIEW)])
def list_fixes(process_id: Optional[int] = None, job_id: Optional[int] = None, status: str = "new",
               db: Session = Depends(get_session)) -> List[Dict[str, Any]]:
    q = select(SelectorFix).order_by(SelectorFix.id.desc())
    if process_id:
        q = q.where(SelectorFix.process_id == process_id)
    if job_id:
        q = q.where(SelectorFix.job_id == job_id)
    if status != "all":
        q = q.where(SelectorFix.status == status)
    return [fix_out(f) for f in db.execute(q).scalars()]


@router.post("/api/selector-fixes/{fid}/apply")
def apply_fix(fid: int, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    f = get_or_404(db, SelectorFix, fid)
    p = get_or_404(db, Process, f.process_id) if f.process_id else None
    if p is None:
        raise HTTPException(404, "Процесс не найден")
    import copy

    definition = copy.deepcopy(p.definition)
    node = next((n for n in definition.get("nodes", []) if n["id"] == f.node_id), None)
    if node is None:
        raise HTTPException(409, "Блока уже нет в процессе")
    params = node.setdefault("params", {})
    if params.get("selector") != f.old:
        raise HTTPException(409, "Селектор в процессе уже изменён вручную")
    params["selector"] = f.new
    p.definition, p.version, p.updated_at = definition, p.version + 1, utcnow()
    db.add(ProcessVersion(process_id=p.id, version=p.version, definition=definition, author=who.username))
    f.status = "applied"
    db.commit()
    audit(db, who, "selector.apply", "process", p.id, {"node": f.node_id, "old": f.old, "new": f.new})
    return fix_out(f)


@router.post("/api/selector-fixes/{fid}/dismiss", dependencies=[Depends(DEVELOP)])
def dismiss_fix(fid: int, db: Session = Depends(get_session)) -> Dict[str, Any]:
    f = get_or_404(db, SelectorFix, fid)
    f.status = "dismissed"
    db.commit()
    return fix_out(f)
