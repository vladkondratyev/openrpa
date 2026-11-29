"""0.4: метрики Prometheus, аудит в SIEM."""
from __future__ import annotations

import json
import os
import socket
import socketserver
import tempfile
import threading
import time

import pytest

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ.setdefault("RPA_DATABASE_URL", f"sqlite:///{_db.name}")
os.environ.setdefault("RPA_TOKEN", "test-token")
os.environ.setdefault("RPA_SECRET_KEY", "test-secret-key")

from fastapi.testclient import TestClient  # noqa: E402

from orchestrator.main import app  # noqa: E402
from orchestrator.observability import SIEM, cef, iter_metric_names  # noqa: E402

AUTH = {"Authorization": "Bearer test-token"}


@pytest.fixture(scope="module")
def client():
    with TestClient(app, headers=AUTH) as c:
        yield c


SIMPLE = {"nodes": [{"id": "s", "type": "core.start", "params": {}}, {"id": "e", "type": "core.end", "params": {}}],
          "edges": [{"source": "s", "sourceHandle": "out", "target": "e"}]}


# ---------------------------------------------------------------- метрики
def test_metrics_requires_token(client):
    r = client.get("/metrics", headers={"Authorization": ""})
    assert r.status_code == 401


def test_metrics_content(client):
    p = client.post("/api/processes", json={"name": f"metrics-{time.time_ns()}", "definition": SIMPLE,
                                            "minutes_saved": 7}).json()
    client.post(f"/api/processes/{p['id']}/run", json={})
    client.post("/api/agent/heartbeat", json={"name": "metrics-robot", "os": "linux", "tags": []})
    r = client.get("/metrics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    names = set(iter_metric_names(r.text))
    for n in ("gebrpa_info", "gebrpa_jobs", "gebrpa_robots", "gebrpa_robot_up", "gebrpa_job_queue_wait_seconds",
              "gebrpa_human_tasks_pending", "gebrpa_saved_minutes_total", "gebrpa_siem_queue"):
        assert n in names, n
    assert 'gebrpa_jobs{status="queued"}' in r.text
    assert 'gebrpa_robot_up{robot="metrics-robot",os="linux"} 1' in r.text
    # каждая метрика объявлена один раз
    assert r.text.count("# TYPE gebrpa_robot_up gauge") == 1


def test_metrics_dedicated_token(client, monkeypatch):
    monkeypatch.setenv("RPA_METRICS_TOKEN", "prom-secret")
    assert client.get("/metrics", headers={"Authorization": "Bearer prom-secret"}).status_code == 200
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401


# ---------------------------------------------------------------- SIEM
def test_cef_escaping():
    import datetime as dt
    ev = {"id": 5, "ts": dt.datetime(2026, 11, 30), "ts_ms": 1, "username": "a=b", "action": "auth.failed",
          "entity": "user", "entity_id": "", "details": {"x": "1|2\n3"}}
    line = cef(ev)
    assert line.startswith("CEF:0|GebRPA|Orchestrator|")
    assert "|auth.failed|auth.failed|7|" in line
    assert "suser=a\\=b" in line and "\\n" in line and "\n" not in line


class _Collect(socketserver.BaseRequestHandler):
    got: list = []

    def handle(self):
        if isinstance(self.request, tuple):  # UDP
            _Collect.got.append(self.request[0].decode())
            return
        buf = b""
        while True:
            chunk = self.request.recv(65536)
            if not chunk:
                break
            buf += chunk
            while b" " in buf:  # RFC 6587: длина пробел сообщение
                size, rest = buf.split(b" ", 1)
                if len(rest) < int(size):
                    break
                _Collect.got.append(rest[:int(size)].decode())
                buf = rest[int(size):]


def _wait(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("kind,fmt", [("udp", "cef"), ("tcp", "json")])
def test_audit_forwarded_to_siem(client, monkeypatch, kind, fmt):
    server_cls = socketserver.ThreadingUDPServer if kind == "udp" else socketserver.ThreadingTCPServer
    srv = server_cls(("127.0.0.1", 0), _Collect)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Collect.got = []
    monkeypatch.setenv("RPA_SIEM_URL", f"{kind}://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv("RPA_SIEM_FORMAT", fmt)
    try:
        r = client.post("/api/auth/login", json={"username": f"intruder-{kind}", "password": "x"}, headers={})
        assert r.status_code == 401
        assert _wait(lambda: any(f"intruder-{kind}" in m for m in _Collect.got)), _Collect.got
        msg = next(m for m in _Collect.got if f"intruder-{kind}" in m)
        assert msg.startswith("<86>1 ") and " gebrpa - audit - " in msg
        if fmt == "cef":
            assert "CEF:0|GebRPA|Orchestrator|" in msg and "act=auth.failed" in msg
        else:
            body = json.loads(msg.split(" audit - ", 1)[1])
            assert body["action"] == "auth.failed" and body["username"] == f"intruder-{kind}"
    finally:
        monkeypatch.delenv("RPA_SIEM_URL")
        SIEM.close()
        srv.shutdown()
        srv.server_close()


def test_siem_down_does_not_block_api(client, monkeypatch):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # на этом порту никто не слушает
    monkeypatch.setenv("RPA_SIEM_URL", f"tcp://127.0.0.1:{port}")
    t = time.time()
    r = client.post("/api/auth/login", json={"username": "nobody", "password": "x"}, headers={})
    assert r.status_code == 401 and time.time() - t < 2
    assert SIEM.backlog() >= 0
    monkeypatch.delenv("RPA_SIEM_URL")


# ---------------------------------------------------------------- MCP
def rpc(client, method, params=None, mid=1, headers=None):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}},
                    headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


CALC = {"variables": [{"name": "n", "default": 1}], "outputs": ["x"],
        "nodes": [{"id": "s", "type": "core.start", "params": {}},
                  {"id": "a", "type": "core.set_variable", "params": {"name": "x", "value": "{{ n * 2 }}"}},
                  {"id": "e", "type": "core.end", "params": {}}],
        "edges": [{"source": "s", "sourceHandle": "out", "target": "a"},
                  {"source": "a", "sourceHandle": "out", "target": "e"}]}


def test_mcp_protocol(client):
    init = rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "test", "version": "1"}})["result"]
    assert init["protocolVersion"] == "2025-06-18" and init["capabilities"]["tools"] is not None
    assert init["serverInfo"]["name"] == "gebrpa"
    r = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202
    tools = {t["name"]: t for t in rpc(client, "tools/list")["result"]["tools"]}
    assert {"list_processes", "get_process", "run_process", "get_job", "cancel_job", "add_queue_items"} <= set(tools)
    assert tools["run_process"]["annotations"]["destructiveHint"] is True
    assert tools["list_processes"]["annotations"]["readOnlyHint"] is True
    assert rpc(client, "nope")["error"]["code"] == -32601
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                       headers={"Authorization": ""}).status_code == 401


def test_mcp_tools_and_permissions(client):
    name = f"Удвоить число {time.time_ns()}"
    client.post("/api/processes", json={"name": name, "description": "умножает n на 2", "definition": CALC})
    found = rpc(client, "tools/call", {"name": "list_processes", "arguments": {"query": "удвоить"}})["result"]
    assert not found["isError"] and any(p["name"] == name for p in found["structuredContent"]["processes"])
    info = rpc(client, "tools/call", {"name": "get_process", "arguments": {"process": name}})["result"]["structuredContent"]
    assert info["inputs"] == [{"name": "n", "default": 1}] and info["outputs"] == ["x"]
    bad = rpc(client, "tools/call", {"name": "run_process", "arguments": {"process": name, "inputs": {"zzz": 1}}})["result"]
    assert bad["isError"] and "zzz" in bad["content"][0]["text"]
    queued = rpc(client, "tools/call", {"name": "run_process",
                                        "arguments": {"process": name, "inputs": {"n": 4}, "wait": False, "tags": ["nobody"]}})
    job_id = queued["result"]["structuredContent"]["job_id"]
    got = rpc(client, "tools/call", {"name": "get_job", "arguments": {"job_id": job_id}})["result"]["structuredContent"]
    assert got["status"] == "queued"
    cancel = rpc(client, "tools/call", {"name": "cancel_job", "arguments": {"job_id": job_id}})["result"]["structuredContent"]
    assert cancel["status"] == "cancelled"
    audit = client.get("/api/audit").json()
    rows = audit if isinstance(audit, list) else audit.get("items", [])
    assert any(r["action"] == "mcp.run" for r in rows)
    # наблюдатель может смотреть, но не запускать
    client.post("/api/users", json={"username": "mcp-viewer", "password": "pass-12345", "role": "viewer"})
    tok = client.post("/api/auth/login", json={"username": "mcp-viewer", "password": "pass-12345"}, headers={}).json()["token"]
    vh = {"Authorization": f"Bearer {tok}"}
    assert not rpc(client, "tools/call", {"name": "list_robots", "arguments": {}}, headers=vh)["result"]["isError"]
    denied = rpc(client, "tools/call", {"name": "run_process", "arguments": {"process": name}}, headers=vh)["result"]
    assert denied["isError"] and "оператор" in denied["content"][0]["text"]


@pytest.fixture(scope="module")
def live_server(client):
    import uvicorn
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    threading.Thread(target=server.run, daemon=True).start()
    assert _wait(lambda: server.started, 10)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True


def test_mcp_end_to_end_stdio_with_robot(client, live_server):
    import subprocess
    import sys
    from rpa_robot.agent import Agent

    name = f"MCP сквозной {time.time_ns()}"
    client.post("/api/processes", json={"name": name, "definition": CALC})
    agent = Agent(live_server, "mcp-robot", ["mcp-e2e"], token="test-token", poll_interval=0.2)
    threading.Thread(target=agent.run_forever, daemon=True).start()
    bridge = subprocess.Popen([sys.executable, "-m", "orchestrator", "mcp-stdio", "--server", live_server,
                               "--token", "test-token"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, cwd=os.path.dirname(os.path.dirname(__file__)))
    try:
        def send(msg):
            bridge.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            bridge.stdin.flush()

        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        assert json.loads(bridge.stdout.readline())["result"]["serverInfo"]["name"] == "gebrpa"
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "run_process", "arguments": {"process": name, "inputs": {"n": 21}, "tags": ["mcp-e2e"],
                                                 "timeout_seconds": 30}}})
        res = json.loads(bridge.stdout.readline())
        out = res["result"]["structuredContent"]
        assert res["id"] == 2 and out["status"] == "success", res
        assert out["outputs"] == {"x": 42} and out["robot"] == "mcp-robot"
    finally:
        agent.stop_event.set()
        bridge.stdin.close()
        bridge.wait(timeout=10)


# ---------------------------------------------------------------- видеозапись
def _web_proc(record, fail):
    nodes = [{"id": "s", "type": "core.start", "params": {}},
             {"id": "o", "type": "web.open", "params": {"headless": True,
                                                         "url": "data:text/html,<h1 style='font-size:80px'>GebRPA</h1>"}},
             {"id": "w", "type": "core.delay", "params": {"seconds": 0.6}},
             {"id": "c", "type": "web.close", "params": {}},
             {"id": "f", "type": "core.fail", "params": {"message": "проверка записи"}} if fail else
             {"id": "f", "type": "core.end", "params": {}}]
    edges = [{"source": a, "sourceHandle": "out", "target": b} for a, b in (("s", "o"), ("o", "w"), ("w", "c"), ("c", "f"))]
    if fail:
        nodes.append({"id": "e", "type": "core.end", "params": {}})
    return {"settings": {"record_video": record}, "nodes": nodes, "edges": edges}


@pytest.mark.parametrize("record,fail,expect", [("always", False, True), ("on_failure", False, False),
                                                 ("on_failure", True, True), ("off", True, False)])
def test_run_video(record, fail, expect):
    pytest.importorskip("playwright")
    from rpa_engine import Context, run_process
    got = []
    ctx = Context(artifact=lambda name, data, ctype, node: got.append((name, data, ctype, node)))
    res = run_process(_web_proc(record, fail), None, ctx)
    assert res.status == ("failed" if fail else "success"), res.error
    videos = [g for g in got if g[2].startswith("video/")]
    if expect:
        assert len(videos) == 1 and videos[0][0] == "browser-1.webm"
        assert videos[0][1][:4] == b"\x1a\x45\xdf\xa3" and len(videos[0][1]) > 1000  # WebM (EBML)
        assert videos[0][3] == "c"  # привязано к блоку, где закрыт браузер
    else:
        assert not videos
    assert "_recordings" not in ctx.resources


def test_screen_command_per_platform(monkeypatch):
    from pathlib import Path
    from rpa_engine import recording
    monkeypatch.setattr(recording, "_mac_screen_index", lambda ff: "3")
    win = recording.screen_command("ffmpeg", Path("o.mp4"), "win32")
    assert win[win.index("-f") + 1] == "gdigrab" and "desktop" in win
    mac = recording.screen_command("ffmpeg", Path("o.mp4"), "darwin")
    assert "avfoundation" in mac and "3:none" in mac
    lin = recording.screen_command("ffmpeg", Path("o.mp4"), "linux", display=":99")
    assert "x11grab" in lin and ":99" in lin and lin[-1] == "o.mp4"


def test_screen_recording_without_ffmpeg_is_a_warning(monkeypatch):
    from rpa_engine import Context, recording, run_process
    monkeypatch.setattr(recording, "ffmpeg_path", lambda: None)
    logs = []
    ctx = Context(log=lambda level, msg, node: logs.append((level, msg)))
    d = {"settings": {"record_video": "always", "record_screen": True},
         "nodes": [{"id": "s", "type": "core.start", "params": {}}, {"id": "e", "type": "core.end", "params": {}}],
         "edges": [{"source": "s", "sourceHandle": "out", "target": "e"}]}
    assert run_process(d, None, ctx).status == "success"
    assert any("ffmpeg не найден" in m for _, m in logs)
