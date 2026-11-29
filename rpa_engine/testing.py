"""Тесты процессов: пробные запуски с заглушками и проверкой результата.

Тесты хранятся в самом процессе (definition["tests"]):

    {"name": "Крупный платёж уходит на согласование",
     "inputs": {"сумма": 2000000},
     "mocks": {"n_http": {"vars": {"ответ": {"status": 200, "json": {"ok": true}}}}},
     "sandbox": {"external": true, "files": true},          # по умолчанию — оба режима включены
     "expect": {"status": "success", "outputs": {"на_согласовании": true}, "visited": ["n_task"]}}

Запуск: API оркестратора POST /api/processes/{id}/test, кнопка «Тесты» в дизайнере
или в CI:  python -m rpa_robot test процесс.json  (код возврата 1 при падении).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .context import Context
from .debug import Debugger, safe
from .runner import run_process


def run_case(definition: Dict[str, Any], case: Dict[str, Any], config: Optional[Dict[str, Any]] = None,
             secrets: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    logs: List[Dict[str, Any]] = []
    ctx = Context(log=lambda lvl, msg, node: logs.append({"level": lvl, "node": node, "message": msg}),
                  secrets=secrets, config=config)
    ctx.sandbox = case.get("sandbox") or {"external": True, "files": True}
    ctx.mocks = case.get("mocks") or {}
    dbg = Debugger()
    ctx.debugger = dbg  # без точек останова: только трасса пройденных блоков
    res = run_process(definition, case.get("inputs") or {}, ctx)
    expect = case.get("expect") or {}
    failures: List[str] = []
    want_status = expect.get("status", "success")
    if res.status != want_status:
        failures.append(f"статус {res.status}, ожидался {want_status}" + (f": {res.error}" if res.error else ""))
    for name, value in (expect.get("outputs") or {}).items():
        got = res.outputs.get(name, ctx.vars.get(name))
        if safe(got) != safe(value):
            failures.append(f"{name} = {safe(got)!r}, ожидалось {value!r}")
    visited = {t["node"] for t in dbg.trace}
    for node in expect.get("visited") or []:
        if node not in visited:
            failures.append(f"блок {node} не выполнялся")
    for node in expect.get("not_visited") or []:
        if node in visited:
            failures.append(f"блок {node} не должен был выполняться")
    total = len([n for n in definition.get("nodes") or []])
    return {"name": case.get("name") or "тест", "passed": not failures, "failures": failures,
            "status": res.status, "error": res.error, "outputs": safe(res.outputs),
            "trace": dbg.trace, "coverage": round(len(visited) / total, 3) if total else 0,
            "logs": logs[-200:]}


def run_tests(definition: Dict[str, Any], config: Optional[Dict[str, Any]] = None,
              secrets: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    cases = definition.get("tests") or [{"name": "Пробный запуск", "expect": {}}]
    results = [run_case(definition, c, config, secrets) for c in cases]
    covered = set()
    for r in results:
        covered |= {t["node"] for t in r["trace"]}
    total = len(definition.get("nodes") or [])
    return {"passed": all(r["passed"] for r in results), "results": results,
            "coverage": round(len(covered) / total, 3) if total else 0,
            "not_covered": [n["id"] for n in definition.get("nodes") or [] if n["id"] not in covered]}
