"""Отладка прямо на роботе: процесс выполняется на машине робота (окна Windows, 1С, Citrix, сетевые
папки — там, где он будет работать по-настоящему), а точки останова, шаги, переменные и вычисление
выражений — в дизайнере, как при отладке на сервере.

Как это устроено: оркестратор ставит выбранному роботу запуск с пометкой «отладка» (snapshot процесса
с ключом definition.debug). Робот выполняет его под отладчиком движка и раз в ~секунду синхронизируется:
отправляет состояние (пауза, блок, переменные, трасса, результаты команд) и забирает команды
(continue, step, stop, breakpoints, eval, set_var). Журнал идёт обычным путём — в журнал запуска.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from . import services
from .models import Job, JobLog, Process, Robot, SessionLocal, utcnow
from .security import ROBOT

router = APIRouter()
COMMAND_TIMEOUT = 15.0


class RemoteDebugSession:
    remote = True

    def __init__(self, sid: str, user: str, job_id: int, robot: str) -> None:
        self.id, self.user, self.job_id, self.robot = sid, user, job_id, robot
        self.created = time.time()
        self.robot_state: Dict[str, Any] = {}
        self.commands: List[Dict[str, Any]] = []
        self.results: Dict[str, Dict[str, Any]] = {}
        self.cond = threading.Condition()
        self.last_sync = 0.0
        self.result = None  # совместимость с серверной сессией (_gc_sessions)

    # ---------- команды из интерфейса ----------
    def send(self, command: Dict[str, Any], wait: bool = True, timeout: float = COMMAND_TIMEOUT) -> Optional[Dict[str, Any]]:
        cid = uuid.uuid4().hex[:10]
        with self.cond:
            self.commands.append({"id": cid, **command})
            self.cond.notify_all()
            if not wait:
                return None
            end = time.time() + timeout
            while cid not in self.results and time.time() < end:
                if self._finished():
                    break
                self.cond.wait(0.2)
            return self.results.pop(cid, None)

    def _job(self) -> Optional[Job]:
        with SessionLocal() as db:
            j = db.get(Job, self.job_id)
            if j is not None:
                db.expunge(j)
            return j

    def _finished(self) -> bool:
        j = self._job()
        return j is None or j.status in services.FINAL_STATUSES

    def out(self, after: int = 0) -> Dict[str, Any]:
        j = self._job()
        st = self.robot_state
        if j is None:
            status = "failed"
        elif j.status in services.FINAL_STATUSES:
            status = j.status
        elif j.status == "queued":
            status = "waiting"  # робот занят или не на связи
        else:
            status = "paused" if st.get("state") == "paused" else "running"
        with SessionLocal() as db:
            rows = db.execute(select(JobLog).where(JobLog.job_id == self.job_id).order_by(JobLog.id)
                              .offset(after).limit(2000)).scalars().all()
            total = after + len(rows)
            logs = [{"ts": r.ts.timestamp() if r.ts else time.time(), "level": r.level, "node": r.node_id,
                     "message": r.message} for r in rows]
        return {"id": self.id, "remote": True, "robot": self.robot, "job_id": self.job_id, "status": status,
                "node": st.get("node"), "breakpoints": st.get("breakpoints", []), "variables": st.get("variables", {}),
                "trace": st.get("trace", []), "logs": logs, "log_count": total,
                "error": j.error if j is not None and j.status in services.FINAL_STATUSES else None,
                "failed_node": j.failed_node if j is not None else None,
                "outputs": (j.outputs or {}) if j is not None and j.status in services.FINAL_STATUSES else {},
                "selector_fixes": st.get("selector_fixes", []),
                "robot_online": time.time() - self.last_sync < 10 if self.last_sync else False}


def start(db: Any, who: Any, body: Any) -> RemoteDebugSession:
    robot = db.execute(select(Robot).where(Robot.name == body.robot)).scalar_one_or_none()
    if robot is None:
        raise HTTPException(404, f"Робот «{body.robot}» не найден")
    if not services.robot_online(robot):
        raise HTTPException(409, f"Робот «{body.robot}» не на связи")
    sid = uuid.uuid4().hex[:12]
    definition = dict(body.definition)
    definition["debug"] = {"session": sid, "breakpoints": list(body.breakpoints), "step": body.step,
                           "sandbox": {k: v for k, v in (body.sandbox or {}).items() if v}, "mocks": body.mocks}
    name = "Отладка: " + (db.get(Process, body.process_id).name if body.process_id and db.get(Process, body.process_id)
                          else "процесс из дизайнера")
    job = Job(process_id=body.process_id, process_name=name, process_version=0, definition=definition,
              inputs=body.inputs or {}, required_tags=[], robot_name=robot.name, source="debug",
              started_by=who.username, status="queued")
    db.add(job)
    db.commit()
    return RemoteDebugSession(sid, who.username, job.id, robot.name)


# ---------------------------------------------------------------- API робота
class SyncIn(BaseModel):
    state: str = "running"
    node: Optional[str] = None
    variables: Dict[str, Any] = {}
    trace: List[Dict[str, Any]] = []
    breakpoints: List[str] = []
    selector_fixes: List[Dict[str, Any]] = []
    results: List[Dict[str, Any]] = []


@router.post("/api/agent/debug/{sid}/sync", dependencies=[Depends(ROBOT)])
def agent_sync(sid: str, body: SyncIn, wait: float = 1.0) -> Dict[str, Any]:
    from .api_v03 import SESSIONS

    s = SESSIONS.get(sid)
    if not isinstance(s, RemoteDebugSession):
        return {"commands": [{"id": "gone", "action": "stop"}]}  # сессию закрыли — остановить отладку
    with s.cond:
        s.last_sync = time.time()
        s.robot_state = body.model_dump(exclude={"results"})
        for r in body.results:
            if r.get("id"):
                s.results[r["id"]] = r
        s.cond.notify_all()
        end = time.time() + max(0.0, min(wait, 5.0))  # короткое ожидание команд — отклик без лишних запросов
        while not s.commands and time.time() < end and body.state != "finished":
            s.cond.wait(0.1)
        commands, s.commands = s.commands, []
    return {"commands": commands}
