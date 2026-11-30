"""0.3: отладчик через API, задачи сотрудникам, триггеры, Vault, самовосстановление селекторов,
КриптоПро, ГОСТ-TLS, Контур.Фокус, СМЭВ."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import stat
import sys
import tempfile
import threading
import time
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ.setdefault("RPA_DATABASE_URL", f"sqlite:///{_db.name}")
os.environ.setdefault("RPA_TOKEN", "test-token")
os.environ.setdefault("RPA_SECRET_KEY", "test-secret-key")
os.environ["RPA_TASK_POLL_SECONDS"] = "0.05"
os.environ["RPA_SMEV_POLL_SECONDS"] = "0.05"

from fastapi.testclient import TestClient  # noqa: E402

from orchestrator.main import app  # noqa: E402
from rpa_engine import Context, run_process  # noqa: E402
from rpa_robot.agent import OrchestratorClient  # noqa: E402

AUTH = {"Authorization": "Bearer test-token"}


@pytest.fixture(scope="module")
def client():
    with TestClient(app, headers=AUTH) as c:
        yield c


def proc(nodes, edges, **extra):
    d = {"nodes": [{"id": n[0], "type": n[1], "params": n[2] if len(n) > 2 else {}, **(n[3] if len(n) > 3 else {})}
                   for n in nodes],
         "edges": [{"source": e[0], "sourceHandle": e[1], "target": e[2]} for e in edges]}
    d.update(extra)
    return d


def make_process(client, name, definition):
    r = client.post("/api/processes", json={"name": name + str(time.time_ns()), "definition": definition})
    assert r.status_code == 201, r.text
    return r.json()


SIMPLE = proc([("s", "core.start"), ("a", "core.set_variable", {"name": "x", "value": "{{ 2 * n }}"}),
               ("b", "core.log", {"message": "x={{ x }}"}), ("e", "core.end")],
              [("s", "out", "a"), ("a", "out", "b"), ("b", "out", "e")],
              variables=[{"name": "n", "default": 1}], outputs=["x"])


# ================================================================ отладчик через API
def test_debug_api_breakpoint_eval_setvar(client):
    r = client.post("/api/debug", json={"definition": SIMPLE, "inputs": {"n": 5}, "breakpoints": ["b"]})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    for _ in range(50):
        st = client.get(f"/api/debug/{sid}").json()
        if st["status"] == "paused":
            break
        time.sleep(0.05)
    assert st["node"] == "b" and st["variables"]["x"] == 10
    assert client.post(f"/api/debug/{sid}/eval", json={"expression": "x + n"}).json() == {"ok": True, "value": 15}
    assert not client.post(f"/api/debug/{sid}/eval", json={"expression": "нет_такой"}).json()["ok"]
    client.post(f"/api/debug/{sid}/variables", json={"name": "x", "value": 99})
    st = client.post(f"/api/debug/{sid}/command", json={"action": "continue"}).json()
    for _ in range(50):
        if st["status"] == "success":
            break
        time.sleep(0.05)
        st = client.get(f"/api/debug/{sid}").json()
    assert st["outputs"] == {"x": 99} and [t["node"] for t in st["trace"]] == ["s", "a", "b", "e"]
    assert any("x=99" in line["message"] for line in st["logs"])


def test_process_tests_endpoint(client):
    d = dict(SIMPLE, tests=[{"name": "удвоение", "inputs": {"n": 4}, "expect": {"outputs": {"x": 8}}}])
    p = make_process(client, "Тест", d)
    r = client.post(f"/api/processes/{p['id']}/test", json={}).json()
    assert r["passed"] and r["coverage"] == 1.0


# ================================================================ задачи сотрудникам
def test_human_task_block_with_real_orchestrator(client, tmp_path):
    scan = tmp_path / "счёт.png"
    scan.write_bytes(b"\x89PNG fake")
    d = proc([("s", "core.start"),
              ("t", "human.task", {"title": "Проверьте счёт {{ номер }}", "files": "{{ скан }}",
                                   "fields": "сумма: Сумма [number] *\nндс: НДС [select: 0%, 20%]\nок: Всё верно [boolean]",
                                   "values": "{'сумма': 1000, 'ндс': '20%'}", "decisions": "Подтвердить\nОтклонить",
                                   "result": "решение"}),
              ("ok", "core.set_variable", {"name": "итог", "value": "{{ решение['values']['сумма'] }}"}),
              ("no", "core.set_variable", {"name": "итог", "value": "отклонено"})],
             [("s", "out", "t"), ("t", "done", "ok"), ("t", "rejected", "no")],
             variables=[{"name": "номер", "default": "15"}, {"name": "скан", "default": str(scan)}], outputs=["итог"])
    orch = OrchestratorClient(client, "robot-test", None)
    box = {}
    th = threading.Thread(target=lambda: box.setdefault("res", run_process(d, None, Context(orchestrator=orch))))
    th.start()
    for _ in range(100):
        tasks = [t for t in client.get("/api/tasks").json() if t["title"] == "Проверьте счёт 15"]
        if tasks:
            break
        time.sleep(0.05)
    task = client.get(f"/api/tasks/{tasks[0]['id']}").json()
    assert task["data"] == {"сумма": 1000, "ндс": "20%"} and task["files"][0]["name"] == "счёт.png"
    assert task["form"][0] == {"name": "сумма", "label": "Сумма", "type": "number", "required": True}
    assert client.get(f"/api/tasks/{task['id']}/files/{task['files'][0]['id']}").content == b"\x89PNG fake"
    bad = client.post(f"/api/tasks/{task['id']}/complete", json={"decision": "Подтвердить", "values": {"сумма": "abc"}})
    assert bad.status_code == 422
    assert client.post(f"/api/tasks/{task['id']}/complete",
                       json={"decision": "Подтвердить", "values": {"сумма": "1 250,50"}}).status_code == 200
    th.join(10)
    assert box["res"].status == "success" and box["res"].outputs == {"итог": 1250.5}
    assert client.post(f"/api/tasks/{task['id']}/complete", json={"decision": "Подтвердить"}).status_code == 409


def test_task_on_complete_starts_process(client):
    target = make_process(client, "После задачи", SIMPLE)
    r = client.post("/api/agent/tasks", json={"title": "Согласовать", "decisions": ["Да", "Нет"],
                                              "on_complete_process": target["name"]})
    tid = r.json()["id"]
    done = client.post(f"/api/tasks/{tid}/complete", json={"decision": "Нет", "comment": "дорого"}).json()
    job = client.get(f"/api/jobs/{done['completed_job_id']}").json()
    assert job["inputs"]["задача"]["decision"] == "Нет" and job["inputs"]["задача"]["comment"] == "дорого"
    assert client.get("/api/tasks/count").json()["pending"] >= 0


def test_task_timeout_branch(client):
    d = proc([("s", "core.start"), ("t", "human.task", {"title": "Срочно", "fields": "", "timeout": 0.002,
                                                        "result": "р"}),
              ("late", "core.set_variable", {"name": "итог", "value": "{{ р['status'] }}"})],
             [("s", "out", "t"), ("t", "timeout", "late")], outputs=["итог"])
    res = run_process(d, None, Context(orchestrator=OrchestratorClient(client, "r", None)))
    assert res.outputs == {"итог": "expired"}


# ================================================================ триггеры
def test_webhook_trigger_with_signature(client):
    p = make_process(client, "Вебхук", SIMPLE)
    client.put("/api/secrets/hook_key", json={"name": "hook_key", "value": "k3y"})
    t = client.post("/api/triggers", json={"name": "CRM", "kind": "webhook", "process_id": p["id"],
                                           "config": {"secret_name": "hook_key", "input_var": "заявка"},
                                           "inputs": {"n": 7}}).json()
    body = json.dumps({"id": 42}).encode()
    anon = TestClient(app)
    assert anon.post(t["webhook_path"], content=body).status_code == 401
    sig = hmac.new(b"k3y", body, hashlib.sha256).hexdigest()
    r = anon.post(t["webhook_path"] + "?source=crm", content=body, headers={"X-Signature": f"sha256={sig}"})
    assert r.status_code == 202, r.text
    job = client.get(f"/api/jobs/{r.json()['job_id']}").json()
    assert job["inputs"] == {"n": 7, "заявка": {"id": 42}, "параметры": {"source": "crm"}}
    assert job["source"] == "trigger"
    assert anon.post("/api/hooks/неверный", json={}).status_code == 404


def test_file_trigger(client, tmp_path):
    p = make_process(client, "Папка", SIMPLE)
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "выписка.txt").write_text("x")
    (tmp_path / "in" / "пропустить.tmp").write_text("x")
    t = client.post("/api/triggers", json={"name": "Выписки", "kind": "file", "process_id": p["id"],
                                           "config": {"folder": str(tmp_path / "in"), "pattern": "*.txt",
                                                      "min_age_seconds": 0, "move_to": str(tmp_path / "взято")}}).json()
    r = client.post(f"/api/triggers/{t['id']}/check").json()
    assert r["created"] == 1 and r["last_error"] is None
    assert (tmp_path / "взято" / "выписка.txt").exists()
    assert client.post(f"/api/triggers/{t['id']}/check").json()["created"] == 0
    jobs = client.get(f"/api/jobs?process_id={p['id']}").json()
    assert jobs[0]["inputs"]["файл"] == str(tmp_path / "взято" / "выписка.txt")
    bad = client.post("/api/triggers", json={"name": "x", "kind": "file", "process_id": p["id"], "config": {}})
    assert bad.status_code == 422


def test_email_trigger(client, monkeypatch, tmp_path):
    import imaplib

    m = EmailMessage()
    m["From"], m["Subject"] = "fns@nalog.ru", "Решение"
    m.set_content("текст")
    m.add_attachment(b"<x/>", maintype="application", subtype="xml", filename="r.xml")
    raw, stored = m.as_bytes(), []

    class FakeIMAP:
        def __init__(self, *a): ...
        def login(self, u, pwd): stored.append(pwd)
        def select(self, *a): return "OK", [b"1"]
        def logout(self): ...
        def uid(self, cmd, *a):
            if cmd == "SEARCH":
                return "OK", [b"7"]
            if cmd == "FETCH":
                return "OK", [(b"7 (BODY[] {1}", raw), b")"]
            stored.append(cmd)
            return "OK", [b""]
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    p = make_process(client, "Почта", SIMPLE)
    client.put("/api/secrets/mail_pwd", json={"name": "mail_pwd", "value": "p@ss"})
    t = client.post("/api/triggers", json={"name": "ФНС", "kind": "email", "process_id": p["id"], "config": {
        "host": "imap.bank.ru", "username": "fns@bank.ru", "password_secret": "mail_pwd",
        "attachments_dir": str(tmp_path / "вл")}}).json()
    assert client.post(f"/api/triggers/{t['id']}/check").json()["created"] == 1
    assert stored == ["p@ss", "STORE"]
    job = client.get(f"/api/jobs?process_id={p['id']}").json()[0]
    assert job["inputs"]["письмо"]["subject"] == "Решение"
    assert Path(job["inputs"]["письмо"]["attachments"][0]["path"]).read_bytes() == b"<x/>"


# ================================================================ Vault
def test_vault_secret_reference(client, monkeypatch):
    from orchestrator import services, vault
    from orchestrator.models import SessionLocal

    calls = []

    def handle(self, req):
        calls.append(str(req.url))
        if req.headers.get("X-Vault-Token") != "hvs.test":
            return httpx.Response(403)
        if req.url.path == "/v1/secret/data/bank/abs":
            return httpx.Response(200, json={"data": {"data": {"password": "AbsPa55"}, "metadata": {}}})
        return httpx.Response(404)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    monkeypatch.setenv("RPA_VAULT_ADDR", "https://vault.bank.local:8200")
    monkeypatch.setenv("RPA_VAULT_TOKEN", "hvs.test")
    vault._cache.clear()
    client.put("/api/secrets/abs_pwd", json={"name": "abs_pwd", "value": "vault:secret/data/bank/abs#password"})
    client.put("/api/secrets/abs_bad", json={"name": "abs_bad", "value": "vault:secret/data/bank/abs#нет"})
    d = proc([("s", "core.start"), ("a", "core.set_variable", {"name": "p", "value": "{{ secret('abs_pwd') }}"})],
             [("s", "out", "a")])
    db = SessionLocal()
    try:
        secrets, _ = services.runtime(db, d)
        assert secrets == {"abs_pwd": "AbsPa55"} and len(calls) == 1
        services.runtime(db, d)
        assert len(calls) == 1  # кэш
        with pytest.raises(RuntimeError, match="секрет «abs_bad»: Vault: в secret/data/bank/abs нет поля"):
            services.runtime(db, proc([("s", "core.start"), ("a", "core.set_variable",
                                                             {"name": "p", "value": "{{ secret('abs_bad') }}"})],
                                      [("s", "out", "a")]))
    finally:
        db.close()


# ================================================================ самовосстановление
PAGE = """<html><body><h1>Вход</h1>
<input id="user-login" placeholder="Логин"><input id="user-password" type="password" placeholder="Пароль">
<button id="submit-btn" onclick="document.title='вошёл:'+document.getElementById('user-login').value">Войти</button>
<button id="help">Помощь</button></body></html>"""


def test_self_healing_web_real_browser():
    url = "data:text/html;charset=utf-8," + quote(PAGE)
    d = proc([("s", "core.start"), ("o", "web.open", {"headless": True, "url": url}),
              ("f", "web.fill", {"selector": "#login", "value": "robot", "timeout": 3}, {"label": "Ввести логин"}),
              ("c", "web.click", {"selector": "#btnSubmit", "timeout": 3}, {"label": "Войти"}),
              ("t", "web.evaluate", {"script": "() => document.title", "result": "title"}),
              ("x", "web.close")],
             [("s", "out", "o"), ("o", "out", "f"), ("f", "out", "c"), ("c", "out", "t"), ("t", "out", "x")],
             outputs=["title"], settings={"self_healing": True, "heal_after_seconds": 1})
    ctx = Context()
    res = run_process(d, None, ctx)
    assert res.status == "success", res.error
    assert res.outputs == {"title": "вошёл:robot"}
    assert [(f["node"], f["old"], f["new"]) for f in ctx.selector_fixes] == [
        ("f", "#login", "#user-login"), ("c", "#btnSubmit", "#submit-btn")]
    d["settings"] = {}
    assert run_process(d, None, Context()).status == "failed"  # без настройки — честная ошибка


LABELED = """<html><body><form onsubmit="document.title='вошёл:'+document.getElementById('user-login').value;return false">
<label for="user-login">Логин</label><input id="user-login" name="username">
<label for="user-password">Пароль</label><input id="user-password" name="password" type="password">
<button type="submit">Войти</button></form></body></html>"""


def test_self_healing_uses_field_label():
    """Редизайн переименовал id полей; поле узнаётся по подписи <label> («Логин»), как его узнаёт человек."""
    url = "data:text/html;charset=utf-8," + quote(LABELED)
    d = proc([("s", "core.start"), ("o", "web.open", {"headless": True, "url": url}),
              ("f", "web.fill", {"selector": "#username", "value": "robot", "timeout": 3}, {"label": "Логин"}),
              ("p", "web.fill", {"selector": "#password", "value": "x", "timeout": 3}, {"label": "Пароль"}),
              ("c", "web.click", {"selector": 'role=button[name="Войти"]', "timeout": 3}),
              ("t", "web.evaluate", {"script": "() => document.title", "result": "title"}),
              ("x", "web.close")],
             [("s", "out", "o"), ("o", "out", "f"), ("f", "out", "p"), ("p", "out", "c"), ("c", "out", "t"), ("t", "out", "x")],
             outputs=["title"], settings={"self_healing": True, "heal_after_seconds": 1})
    ctx = Context()
    res = run_process(d, None, ctx)
    assert res.status == "success", res.error
    assert res.outputs == {"title": "вошёл:robot"}
    assert [(f["old"], f["new"]) for f in ctx.selector_fixes] == [("#username", "#user-login"), ("#password", "#user-password")]


def test_healing_ai_fallback(monkeypatch):
    from rpa_engine import healing, llm

    cands = [{"sel": "#a", "tag": "button", "text": "Сохранить черновик"},
             {"sel": "#b", "tag": "button", "text": "Отправить в банк"}]
    best, _ = healing.choose("#doPay", "", cands, "click")
    assert best is None
    monkeypatch.setattr(llm, "chat", lambda conn, prompt, **kw: '{"index": 1, "reason": "оплата = отправка"}')
    best, reason = healing.choose("#doPay", "Оплатить", cands, "click", {"provider": "openai"})
    assert best["sel"] == "#b" and reason.startswith("ИИ:")


def test_self_healing_desktop(monkeypatch):
    from rpa_engine.blocks import desktop

    monkeypatch.setattr(desktop, "find", lambda sel, action="find", text="": (
        {"name": "Равно"} if "id=Equals" in sel else None))
    monkeypatch.setattr(desktop, "inspect_tree", lambda app, window, depth=6, limit=1500: [
        {"depth": 1, "role": "AXButton", "id": "Equals", "name": "Равно",
         "selector": "app=Calculator; role=button; id=Equals"},
        {"depth": 1, "role": "AXButton", "id": "Clear", "name": "Сброс",
         "selector": "app=Calculator; role=button; id=Clear"}])
    ctx = Context()
    ctx.settings = {"self_healing": True}
    el = desktop.wait_for(ctx, "app=Calculator; role=button; id=Equal", 0.1, "click")
    assert el == {"name": "Равно"} and ctx.selector_fixes[0]["new"] == "app=Calculator; role=button; id=Equals"


def test_selector_fix_apply(client):
    d = proc([("s", "core.start"), ("c", "web.click", {"selector": "#old"})], [("s", "out", "c")])
    p = make_process(client, "Селекторы", d)
    job = client.post(f"/api/processes/{p['id']}/run", json={}).json()
    assert client.post(f"/api/agent/jobs/{job['id']}/selector-fixes",
                       json={"node": "c", "old": "#old", "new": "#new", "reason": "сходство 90%"}).status_code == 201
    client.post(f"/api/agent/jobs/{job['id']}/selector-fixes", json={"node": "c", "old": "#old", "new": "#new"})
    fixes = client.get(f"/api/selector-fixes?process_id={p['id']}").json()
    assert len(fixes) == 1 and fixes[0]["hits"] == 2
    assert client.post(f"/api/selector-fixes/{fixes[0]['id']}/apply").json()["status"] == "applied"
    proc_now = client.get(f"/api/processes/{p['id']}").json()
    assert proc_now["definition"]["nodes"][1]["params"]["selector"] == "#new" and proc_now["version"] == 2


# ================================================================ КриптоПро, ГОСТ-TLS, Фокус, СМЭВ
def script(path: Path, body: str) -> str:
    path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_cryptopro_sign_and_verify(tmp_path, monkeypatch):
    log = tmp_path / "args.json"
    monkeypatch.setenv("RPA_CRYPTCP", script(tmp_path / "cryptcp", f"""
import json, os, sys
a = sys.argv[1:]
json.dump(a, open({str(log)!r}, "w"))
if a[0] == "-signf":
    d = a[a.index("-dir") + 1]
    open(os.path.join(d, os.path.basename(a[-1]) + ".sgn"), "wb").write(b"SIG")
    print("[ErrorCode: 0x00000000]")
elif a[0] == "-vsignf":
    ok = open(a[-1], "rb").read() == b"report"
    print("[ErrorCode: 0x00000000]" if ok else "Signature verification error [ErrorCode: 0x200001f9]")
    sys.exit(0 if ok else 1)
"""))
    (tmp_path / "отчёт.xml").write_bytes(b"report")
    d = proc([("s", "core.start"),
              ("sg", "crypto.sign", {"file": str(tmp_path / "отчёт.xml"), "thumbprint": "AB CD EF", "pin": "pin",
                                     "result": "подпись"}),
              ("v", "crypto.verify", {"file": str(tmp_path / "отчёт.xml"), "signature": "{{ подпись }}"}),
              ("ok", "core.set_variable", {"name": "r", "value": "верна"}),
              ("bad", "core.set_variable", {"name": "r", "value": "неверна"})],
             [("s", "out", "sg"), ("sg", "out", "v"), ("v", "valid", "ok"), ("v", "invalid", "bad")],
             outputs=["r", "подпись"])
    res = run_process(d, None, Context(secrets={"pin": "1234"}))
    assert res.status == "success", res.error
    assert res.outputs["r"] == "верна" and res.outputs["подпись"].endswith("отчёт.xml.sgn")
    (tmp_path / "отчёт.xml").write_bytes(b"tampered")
    res = run_process(d, None, Context(secrets={"pin": "1234"}))
    assert res.outputs["r"] == "неверна"


def test_gost_tls_via_curl(tmp_path, monkeypatch):
    monkeypatch.setenv("RPA_GOST_CURL", script(tmp_path / "curl", """
import json, sys
a = sys.argv[1:]
body = sys.stdin.buffer.read()
open(a[a.index("-D") + 1], "w").write("HTTP/1.1 100 Continue\\r\\n\\r\\nHTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\n\\r\\n")
heads = [a[i + 1] for i, x in enumerate(a) if x == "-H"]
open(a[a.index("-o") + 1], "w").write(json.dumps({"method": a[a.index("-X") + 1], "url": a[a.index("-X") + 2],
    "body": body.decode(), "auth": [h for h in heads if h.lower().startswith("authorization")], "extra": a[-1]}))
"""))
    d = proc([("s", "core.start"),
              ("r", "http.request", {"method": "POST", "url": "https://gost.bank.ru/api", "query": '{"a": "1"}',
                                     "headers": '{"Authorization": "Bearer t"}', "body": '{"x": 1}',
                                     "tls": "ГОСТ (КриптоПро)", "curl_args": "--cert-type=CSP", "result": "о"})],
             [("s", "out", "r")])
    ctx = Context()
    res = run_process(d, None, ctx)
    assert res.status == "success", res.error
    j = ctx.vars["о"]["json"]
    assert ctx.vars["о"]["status"] == 200 and j["method"] == "POST" and j["url"] == "https://gost.bank.ru/api?a=1"
    assert json.loads(j["body"]) == {"x": 1} and j["auth"] == ["authorization: Bearer t"] and j["extra"] == "--cert-type=CSP"


def test_kontur_focus(monkeypatch):
    seen = {}

    def handle(self, req):
        seen.update(dict(req.url.params), path=req.url.path)
        if req.url.params.get("inn") == "7707083893":
            return httpx.Response(200, json=[{"inn": "7707083893", "ogrn": "1027700132195", "UL": {
                "legalName": {"short": "ПАО СБЕРБАНК", "full": "ПАО «Сбербанк России»"},
                "status": {"statusString": "Действующее"}, "heads": [{"fio": "Греф Герман Оскарович"}]}}])
        return httpx.Response(200, json=[])
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    d = proc([("s", "core.start"), ("f", "kontur.focus", {"inn": "{{ инн }}", "result": "ф"}),
              ("y", "core.set_variable", {"name": "r", "value": "{{ ф['name'] }} / {{ ф['head'] }} / {{ ф['active'] }}"}),
              ("n", "core.set_variable", {"name": "r", "value": "нет"})],
             [("s", "out", "f"), ("f", "found", "y"), ("f", "not_found", "n")], outputs=["r"])
    res = run_process(d, {"инн": "7707083893"}, Context(secrets={"kontur_focus_key": "K"}))
    assert res.outputs == {"r": "ПАО СБЕРБАНК / Греф Герман Оскарович / True"}
    assert seen["key"] == "K" and seen["path"] == "/api3/req"
    assert run_process(d, {"инн": "500100732259"}, Context(secrets={"kontur_focus_key": "K"})).outputs == {"r": "нет"}


def test_smev_file_exchange(tmp_path):
    out_dir, in_dir = tmp_path / "out", tmp_path / "in"
    in_dir.mkdir()

    def adapter():
        for _ in range(100):
            files = list(out_dir.glob("*.xml")) if out_dir.exists() else []
            if files:
                mid = files[0].stem
                (in_dir / f"resp_{mid}.xml").write_text(f"<Response><MessageID>{mid}</MessageID><ok/></Response>")
                return
            time.sleep(0.02)
    threading.Thread(target=adapter).start()
    d = proc([("s", "core.start"),
              ("q", "smev.request", {"request": "<Request><MessageID>{message_id}</MessageID></Request>",
                                     "out_dir": str(out_dir), "in_dir": str(in_dir), "wait": 0.1, "result": "отв"})],
             [("s", "out", "q")])
    ctx = Context()
    res = run_process(d, None, ctx)
    assert res.status == "success", res.error
    assert "<ok/>" in ctx.vars["отв"]["response"] and not ctx.vars["отв"]["fault"]
    sent = next(out_dir.glob("*.xml")).read_text()
    assert ctx.vars["отв"]["message_id"] in sent


def test_server_debug_is_admin_only_by_default(client, monkeypatch):
    name = f"dev{time.time_ns()}"
    assert client.post("/api/users", json={"username": name, "password": "Passw0rd!x", "role": "developer"}).status_code == 201
    token = client.post("/api/auth/login", json={"username": name, "password": "Passw0rd!x"}).json()["token"]
    dev = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    assert dev.post("/api/debug", json={"definition": SIMPLE}).status_code == 403
    monkeypatch.setenv("RPA_SERVER_DEBUG", "developer")
    assert dev.post("/api/debug", json={"definition": SIMPLE}).status_code == 201
    monkeypatch.setenv("RPA_SERVER_DEBUG", "off")
    assert client.post("/api/debug", json={"definition": SIMPLE}).status_code == 403
