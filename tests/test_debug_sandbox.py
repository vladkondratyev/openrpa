"""Отладчик, пробный запуск с заглушками и тесты процессов."""
from __future__ import annotations

import json
import subprocess
import sys
import threading

from rpa_engine import Context, run_process
from rpa_engine.debug import Debugger
from rpa_engine.testing import run_tests


def proc(nodes, edges, **extra):
    d = {"nodes": [{"id": n[0], "type": n[1], "params": n[2] if len(n) > 2 else {}} for n in nodes],
         "edges": [{"source": e[0], "sourceHandle": e[1], "target": e[2]} for e in edges]}
    d.update(extra)
    return d


LOOP = proc(
    [("s", "core.start"), ("init", "core.set_variable", {"name": "сумма", "value": "{{ 0 }}"}),
     ("loop", "core.for_each", {"collection": "[1, 2, 3]", "item": "x"}),
     ("add", "core.python", {"code": "сумма += x"}), ("e", "core.end")],
    [("s", "out", "init"), ("init", "out", "loop"), ("loop", "body", "add"), ("loop", "done", "e")],
    outputs=["сумма"])


def start(definition, dbg, inputs=None, **ctx_kw):
    ctx = Context(**ctx_kw)
    ctx.debugger = dbg
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("res", run_process(definition, inputs, ctx)))
    t.start()
    return t, box


def test_breakpoint_inspect_modify_continue():
    dbg = Debugger(breakpoints={"add"})
    t, box = start(LOOP, dbg)
    assert dbg.wait_paused() and dbg.current == "add"
    assert dbg.variables()["x"] == 1 and dbg.evaluate("сумма + 100") == 100
    dbg.set_variable("сумма", 1000)
    dbg.command("continue"); dbg.wait_running()
    assert dbg.wait_paused() and dbg.variables()["x"] == 2
    dbg.breakpoints.clear()
    dbg.command("continue")
    t.join(5)
    assert box["res"].outputs == {"сумма": 1006}
    assert [x["node"] for x in dbg.trace][:3] == ["s", "init", "loop"]


def test_step_and_stop():
    dbg = Debugger(step=True)
    t, box = start(LOOP, dbg)
    assert dbg.wait_paused() and dbg.current == "s"
    dbg.command("step"); dbg.wait_running()
    assert dbg.wait_paused() and dbg.current == "init"
    dbg.command("stop")
    t.join(5)
    assert box["res"].status == "cancelled" and dbg.state == "finished"


def test_secrets_masked_in_debugger():
    d = proc([("s", "core.start"), ("v", "core.set_variable", {"name": "p", "value": "{{ secret('pwd') }}"}),
              ("e", "core.end")], [("s", "out", "v"), ("v", "out", "e")])
    dbg = Debugger(breakpoints={"e"})
    t, _ = start(d, dbg, secrets={"pwd": "Sup3rSecret"})
    assert dbg.wait_paused()
    assert dbg.variables()["p"] == "***"
    dbg.command("continue")
    t.join(5)


HTTP = proc(
    [("s", "core.start"),
     ("req", "http.request", {"url": "https://api.bank.local/limits", "result": "ответ",
                              "headers": "{\"Authorization\": \"Bearer {{ secret('api') }}\"}"}),
     ("if", "core.if", {"condition": "ответ['json'].get('limit', 0) > 100"}),
     ("big", "core.set_variable", {"name": "итог", "value": "большой"}),
     ("small", "core.set_variable", {"name": "итог", "value": "малый"}),
     ("mv", "files.delete", {"path": "/definitely/not/here"}),
     ("e", "core.end")],
    [("s", "out", "req"), ("req", "out", "if"), ("if", "true", "big"), ("if", "false", "small"),
     ("big", "out", "mv"), ("small", "out", "mv"), ("mv", "out", "e")],
    outputs=["итог"])


def test_sandbox_stubs_external_and_files():
    ctx = Context()
    ctx.sandbox = {"external": True, "files": True}
    res = run_process(HTTP, None, ctx)
    assert res.status == "success" and res.outputs == {"итог": "малый"}
    ctx = Context()
    ctx.sandbox = {"external": True, "files": True}
    ctx.mocks = {"req": {"vars": {"ответ": {"status": 200, "json": {"limit": 500}}}}}
    assert run_process(HTTP, None, ctx).outputs == {"итог": "большой"}


def test_mock_error_goes_to_error_branch():
    d = proc([("s", "core.start"), ("req", "http.request", {"url": "https://x"}),
              ("ok", "core.set_variable", {"name": "r", "value": "ok"}),
              ("bad", "core.set_variable", {"name": "r", "value": "{{ last_error }}"})],
             [("s", "out", "req"), ("req", "out", "ok"), ("req", "error", "bad")], outputs=["r"])
    ctx = Context()
    ctx.mocks = {"req": {"error": "таймаут"}}
    assert run_process(d, None, ctx).outputs == {"r": "HTTP-запрос: таймаут"}


def test_process_tests_and_cli(tmp_path):
    definition = dict(HTTP, tests=[
        {"name": "Малый лимит", "expect": {"outputs": {"итог": "малый"}, "visited": ["small"], "not_visited": ["big"]}},
        {"name": "Большой лимит", "mocks": {"req": {"vars": {"ответ": {"json": {"limit": 1000}}}}},
         "expect": {"outputs": {"итог": "большой"}}},
        {"name": "Нарочно неверный", "expect": {"outputs": {"итог": "огромный"}}},
    ])
    report = run_tests(definition)
    assert [r["passed"] for r in report["results"]] == [True, True, False]
    assert "ожидалось 'огромный'" in report["results"][2]["failures"][0]
    assert report["coverage"] == 1.0 and report["not_covered"] == []
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"definition": definition}, ensure_ascii=False), encoding="utf-8")
    out = subprocess.run([sys.executable, "-m", "rpa_robot", "test", str(f)], capture_output=True, text=True)
    assert out.returncode == 1 and "✓ Малый лимит" in out.stdout and "✗ Нарочно неверный" in out.stdout
    definition["tests"] = definition["tests"][:2]
    f.write_text(json.dumps(definition, ensure_ascii=False), encoding="utf-8")
    assert subprocess.run([sys.executable, "-m", "rpa_robot", "test", str(f)], capture_output=True).returncode == 0
