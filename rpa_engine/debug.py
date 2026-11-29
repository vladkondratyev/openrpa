"""Отладчик процесса: точки останова, пошаговое выполнение, просмотр и правка
переменных, вычисление выражений на паузе, трасса пройденных блоков.

    dbg = Debugger(breakpoints={"n3"}, step=False)
    ctx = Context(...); ctx.debugger = dbg
    threading.Thread(target=run_process, args=(definition, inputs, ctx)).start()
    dbg.wait_paused(); dbg.snapshot(); dbg.command("step"); dbg.command("continue")
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, List, Optional, Set

from .context import Cancelled


def safe(value: Any, limit: int = 4000) -> Any:
    """Значение переменной для показа: JSON-совместимое и не огромное."""
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = json.dumps(repr(value), ensure_ascii=False)
    if len(text) > limit:
        return {"__truncated__": True, "preview": text[:limit] + "…", "size": len(text)}
    return json.loads(text)


class Debugger:
    def __init__(self, breakpoints: Optional[Set[str]] = None, step: bool = False) -> None:
        self.breakpoints: Set[str] = set(breakpoints or ())
        self.mode = "step" if step else "run"
        self.state = "running"          # running | paused | finished
        self.current: Optional[str] = None
        self.trace: List[Dict[str, Any]] = []
        self._cond = threading.Condition()
        self._action: Optional[str] = None
        self._ctx: Any = None
        self._t0 = 0.0

    # ---------- вызывается движком ----------
    def before(self, ctx: Any, node_id: str) -> None:
        self._ctx = ctx
        self.current = node_id
        if self.mode == "step" or node_id in self.breakpoints:
            with self._cond:
                self.state = "paused"
                self._action = None
                self._cond.notify_all()
                while self._action is None:
                    self._cond.wait(0.5)
                    ctx.check_cancel()
                action, self._action = self._action, None
                self.state = "running"
                self._cond.notify_all()
            if action == "stop":
                raise Cancelled("Отладка остановлена")
            self.mode = "step" if action == "step" else "run"
        self._t0 = time.time()

    def after(self, ctx: Any, node_id: str, handle: Optional[str], error: Optional[str] = None) -> None:
        self.trace.append({"node": node_id, "handle": "error" if error else handle, "error": error,
                           "ms": int((time.time() - self._t0) * 1000)})

    def finish(self) -> None:
        with self._cond:
            self.state = "finished"
            self._cond.notify_all()

    # ---------- вызывается интерфейсом ----------
    def command(self, action: str) -> None:
        if action not in ("continue", "step", "stop"):
            raise ValueError("Команда: continue, step или stop")
        with self._cond:
            if action == "stop" and self.state != "paused" and self._ctx is not None:
                self._ctx.cancel_event.set()
            self._action = action
            self._cond.notify_all()

    def wait_paused(self, timeout: float = 10) -> bool:
        deadline = time.time() + timeout
        with self._cond:
            while self.state not in ("paused", "finished") and time.time() < deadline:
                self._cond.wait(0.1)
            return self.state == "paused"

    def wait_running(self, timeout: float = 5) -> None:
        """Дождаться, пока движок подхватит команду (для детерминированных тестов и API)."""
        deadline = time.time() + timeout
        with self._cond:
            while self._action is not None and time.time() < deadline:
                self._cond.wait(0.05)

    def variables(self) -> Dict[str, Any]:
        if self._ctx is None:
            return {}
        return {k: safe(self._ctx.mask_value(v)) for k, v in self._ctx.vars.items() if not k.startswith("_")}

    def evaluate(self, expression: str) -> Any:
        if self._ctx is None:
            raise RuntimeError("Процесс ещё не начал выполняться")
        return safe(self._ctx.mask_value(self._ctx.eval(expression)))

    def set_variable(self, name: str, value: Any) -> None:
        if self.state != "paused":
            raise RuntimeError("Менять переменные можно только на паузе")
        self._ctx.vars[name] = value
