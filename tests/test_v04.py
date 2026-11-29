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
