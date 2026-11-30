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


# ---------------------------------------------------------------- SSO: OIDC
import base64 as _b64  # noqa: E402
import hashlib as _hl  # noqa: E402
from urllib.parse import parse_qs, urlparse  # noqa: E402


def _b64u(b: bytes) -> str:
    return _b64.urlsafe_b64encode(b).rstrip(b"=").decode()


class FakeIdP:
    ISS = "https://sso.test/realms/corp"

    def __init__(self, kind="RSA"):
        from cryptography.hazmat.primitives.asymmetric import ec, rsa
        self.kind = kind
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048) if kind == "RSA" \
            else ec.generate_private_key(ec.SECP256R1())
        pub = self.key.public_key().public_numbers()
        if kind == "RSA":
            self.jwk = {"kty": "RSA", "kid": "k1", "n": _b64u(pub.n.to_bytes(256, "big")), "e": _b64u(pub.e.to_bytes(3, "big"))}
        else:
            self.jwk = {"kty": "EC", "kid": "k1", "crv": "P-256", "x": _b64u(pub.x.to_bytes(32, "big")),
                        "y": _b64u(pub.y.to_bytes(32, "big"))}
        self.claims = {}
        self.alg = "RS256" if kind == "RSA" else "ES256"
        self.token_form = None

    def sign(self, claims, alg=None, key=None):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, padding, utils
        alg = alg or self.alg
        head = _b64u(json.dumps({"alg": alg, "kid": "k1"}).encode())
        body = _b64u(json.dumps(claims).encode())
        data = f"{head}.{body}".encode()
        key = key or self.key
        if alg == "none":
            return f"{head}.{body}."
        if alg == "RS256":
            sig = key.sign(data, padding.PKCS1v15(), hashes.SHA256())
        else:
            r, s = utils.decode_dss_signature(key.sign(data, ec.ECDSA(hashes.SHA256())))
            sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return f"{head}.{body}.{_b64u(sig)}"

    def install(self, monkeypatch):
        import orchestrator.sso as sso

        class R:
            def __init__(self, data, status=200):
                self._d, self.status_code, self.text = data, status, json.dumps(data)

            def json(self):
                return self._d

            def raise_for_status(self):
                pass

        def get(url, **kw):
            if url.endswith("/.well-known/openid-configuration"):
                return R({"issuer": self.ISS, "authorization_endpoint": self.ISS + "/auth",
                          "token_endpoint": self.ISS + "/token", "jwks_uri": self.ISS + "/certs",
                          "token_endpoint_auth_methods_supported": ["client_secret_basic"]})
            if url.endswith("/certs"):
                return R({"keys": [self.jwk]})
            raise AssertionError(url)

        def post(url, data=None, auth=None, **kw):
            self.token_form, self.token_auth = data, auth
            return R({"id_token": self.make_token(), "access_token": "at"})

        monkeypatch.setattr(sso.httpx, "get", get)
        monkeypatch.setattr(sso.httpx, "post", post)
        sso._cache.clear()
        monkeypatch.setenv("RPA_OIDC_ISSUER", self.ISS)
        monkeypatch.setenv("RPA_OIDC_CLIENT_ID", "gebrpa")
        monkeypatch.setenv("RPA_OIDC_CLIENT_SECRET", "s3cret")
        monkeypatch.setenv("RPA_OIDC_ROLES", "CN=RPA-Dev,OU=Groups,DC=corp=developer;RPA-Admins=admin")
        monkeypatch.delenv("RPA_OIDC_DEFAULT_ROLE", raising=False)

    def make_token(self):
        return self.token_factory()


def _oidc_login(client, idp, claims_patch=None, sign=None, tamper_state=False):
    r = client.get("/api/auth/oidc/start", headers={}, follow_redirects=False)
    assert r.status_code == 302, r.text
    q = {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}
    assert q["code_challenge_method"] == "S256" and q["redirect_uri"].endswith("/api/auth/oidc/callback")
    claims = {"iss": idp.ISS, "aud": "gebrpa", "exp": time.time() + 300, "iat": time.time(), "nonce": q["nonce"],
              "sub": "u-1", "preferred_username": "ivanova", "name": "Иванова Анна",
              "groups": ["CN=RPA-Dev,OU=Groups,DC=corp", "Everyone"]}
    claims.update(claims_patch or {})
    idp.token_factory = lambda: (sign or idp.sign)(claims)
    state = "forged" if tamper_state else q["state"]
    cb = client.get(f"/api/auth/oidc/callback?code=abc&state={state}", headers={}, follow_redirects=False)
    return q, cb


@pytest.mark.parametrize("kind", ["RSA", "EC"])
def test_oidc_login_flow(client, monkeypatch, kind):
    idp = FakeIdP(kind)
    idp.install(monkeypatch)
    assert client.get("/api/auth/sso", headers={}).json()["providers"][0]["kind"] == "oidc"
    q, cb = _oidc_login(client, idp)
    assert cb.status_code == 302 and cb.headers["location"].startswith("/#/sso/sso_"), cb.text
    # PKCE: верификатор соответствует challenge, секрет клиента — в Basic
    assert _b64u(_hl.sha256(idp.token_form["code_verifier"].encode()).digest()) == q["code_challenge"]
    assert idp.token_auth == ("gebrpa", "s3cret")
    code = cb.headers["location"].split("/#/sso/")[1]
    ex = client.post("/api/auth/sso/exchange", json={"code": code}, headers={})
    assert ex.status_code == 200 and ex.json()["user"]["role"] == "developer"
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {ex.json()['token']}"}).json()
    assert me["username"] == "ivanova" and me["role"] == "developer"
    # код одноразовый
    assert client.post("/api/auth/sso/exchange", json={"code": code}, headers={}).status_code == 401


@pytest.mark.parametrize("case", ["alg_none", "foreign_key", "wrong_aud", "expired", "wrong_nonce", "wrong_iss",
                                  "state", "no_role"])
def test_oidc_rejects(client, monkeypatch, case):
    from cryptography.hazmat.primitives.asymmetric import rsa
    idp = FakeIdP("RSA")
    idp.install(monkeypatch)
    patch, sign = {}, None
    if case == "alg_none":
        sign = lambda c: idp.sign(c, alg="none")  # noqa: E731
    elif case == "foreign_key":
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        sign = lambda c: idp.sign(c, key=other)  # noqa: E731
    elif case == "wrong_aud":
        patch = {"aud": "another-app"}
    elif case == "expired":
        patch = {"exp": time.time() - 3600}
    elif case == "wrong_nonce":
        patch = {"nonce": "attacker"}
    elif case == "wrong_iss":
        patch = {"iss": "https://evil.test"}
    elif case == "no_role":
        patch = {"groups": ["Everyone"]}
    _, cb = _oidc_login(client, idp, patch, sign, tamper_state=(case == "state"))
    assert cb.status_code in (400, 401, 403), (case, cb.status_code, cb.text)
    assert "/#/sso/" not in cb.headers.get("location", "")


def test_map_role():
    from orchestrator.sso import map_role
    m = "CN=RPA-Admins,OU=G,DC=corp=admin;rpa-ops=operator;RPA-Dev=developer"
    assert map_role(["CN=RPA-Admins,OU=G,DC=corp"], m, "") == "admin"
    assert map_role(["RPA-OPS", "rpa-dev"], m, "") == "developer"  # сильнейшая роль, регистр не важен
    assert map_role("rpa-ops", m, "") == "operator"
    assert map_role([], m, "viewer") == "viewer"
    assert map_role([], m, "") is None


# ---------------------------------------------------------------- SSO: SAML
def _saml_idp(tmp_path):
    import datetime as dt
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "idp.test")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(dt.datetime(2020, 1, 1)).not_valid_after(dt.datetime(2040, 1, 1))
            .sign(key, hashes.SHA256()))
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
    cert_b64 = "".join(cert_pem.strip().splitlines()[1:-1])
    meta = tmp_path / "idp.xml"
    meta.write_text(f"""<?xml version="1.0"?>
<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata" entityID="https://idp.test/saml">
 <md:IDPSSODescriptor protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">
  <md:KeyDescriptor use="signing"><ds:KeyInfo xmlns:ds="http://www.w3.org/2000/09/xmldsig#"><ds:X509Data>
   <ds:X509Certificate>{cert_b64}</ds:X509Certificate></ds:X509Data></ds:KeyInfo></md:KeyDescriptor>
  <md:SingleSignOnService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect" Location="https://idp.test/sso"/>
 </md:IDPSSODescriptor></md:EntityDescriptor>""")
    return meta, key_pem, cert_pem


def _saml_response(request_id, key_pem, cert_pem, sign=True, user="petrov", groups=("RPA-Ops",)):
    import datetime as dt
    import uuid
    from onelogin.saml2.utils import OneLogin_Saml2_Utils
    now = dt.datetime.utcnow()
    fmt = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    acs, sp = "http://rpa.test/api/auth/saml/acs", "http://rpa.test/api/auth/saml/metadata"
    aid = "_" + uuid.uuid4().hex
    attrs = "".join(f"<saml:AttributeValue>{g}</saml:AttributeValue>" for g in groups)
    assertion = f"""<saml:Assertion xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="{aid}" Version="2.0" IssueInstant="{fmt(now)}">
<saml:Issuer>https://idp.test/saml</saml:Issuer>
<saml:Subject><saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified">{user}</saml:NameID>
<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer"><saml:SubjectConfirmationData InResponseTo="{request_id}" NotOnOrAfter="{fmt(now + dt.timedelta(minutes=5))}" Recipient="{acs}"/></saml:SubjectConfirmation></saml:Subject>
<saml:Conditions NotBefore="{fmt(now - dt.timedelta(minutes=1))}" NotOnOrAfter="{fmt(now + dt.timedelta(minutes=5))}"><saml:AudienceRestriction><saml:Audience>{sp}</saml:Audience></saml:AudienceRestriction></saml:Conditions>
<saml:AuthnStatement AuthnInstant="{fmt(now)}" SessionIndex="{aid}"><saml:AuthnContext><saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:Password</saml:AuthnContextClassRef></saml:AuthnContext></saml:AuthnStatement>
<saml:AttributeStatement><saml:Attribute Name="http://schemas.xmlsoap.org/claims/Group">{attrs}</saml:Attribute></saml:AttributeStatement>
</saml:Assertion>"""
    if sign:
        assertion = OneLogin_Saml2_Utils.add_sign(assertion, key_pem, cert_pem).decode()
        assertion = assertion.replace('<?xml version="1.0"?>', "").strip()
    resp = f"""<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="_{uuid.uuid4().hex}" Version="2.0" IssueInstant="{fmt(now)}" Destination="{acs}" InResponseTo="{request_id}">
<saml:Issuer>https://idp.test/saml</saml:Issuer><samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>{assertion}</samlp:Response>"""
    return _b64.b64encode(resp.encode()).decode()


def _saml_start(client):
    import zlib
    r = client.get("/api/auth/saml/start", headers={}, follow_redirects=False)
    assert r.status_code == 302, r.text
    req = parse_qs(urlparse(r.headers["location"]).query)["SAMLRequest"][0]
    xml = zlib.decompress(_b64.b64decode(req), -15).decode()
    import re
    return re.search(r'ID="([^"]+)"', xml).group(1)


def test_saml_login_replay_and_unsigned(client, monkeypatch, tmp_path):
    pytest.importorskip("onelogin.saml2")
    import orchestrator.sso as sso
    meta, key_pem, cert_pem = _saml_idp(tmp_path)
    sso._cache.clear()
    monkeypatch.setenv("RPA_SAML_IDP_METADATA", str(meta))
    monkeypatch.setenv("RPA_SAML_ROLES", "RPA-Ops=operator")
    monkeypatch.setenv("RPA_PUBLIC_URL", "http://rpa.test")
    md = client.get("/api/auth/saml/metadata", headers={})
    assert md.status_code == 200 and b"AssertionConsumerService" in md.content
    rid = _saml_start(client)
    good = _saml_response(rid, key_pem, cert_pem)
    r = client.post("/api/auth/saml/acs", data={"SAMLResponse": good}, headers={}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/#/sso/"), r.text
    tok = client.post("/api/auth/sso/exchange", json={"code": r.headers["location"].split("/#/sso/")[1]}, headers={}).json()
    assert tok["user"]["username"] == "petrov" and tok["user"]["role"] == "operator"
    # повтор того же ответа
    again = client.post("/api/auth/saml/acs", data={"SAMLResponse": good}, headers={}, follow_redirects=False)
    assert again.status_code == 401
    # неподписанное утверждение
    rid2 = _saml_start(client)
    bad = client.post("/api/auth/saml/acs", data={"SAMLResponse": _saml_response(rid2, key_pem, cert_pem, sign=False)},
                      headers={}, follow_redirects=False)
    assert bad.status_code == 401
    # ответ не на наш запрос
    stray = client.post("/api/auth/saml/acs", data={"SAMLResponse": _saml_response("_unknown", key_pem, cert_pem)},
                        headers={}, follow_redirects=False)
    assert stray.status_code == 401


# ---------------------------------------------------------------- отладка на роботе
def test_debug_on_robot(client, live_server):
    from rpa_robot.agent import Agent
    agent = Agent(live_server, "dbg-robot", ["dbg"], token="test-token", poll_interval=0.2)
    threading.Thread(target=agent.run_forever, daemon=True).start()
    assert _wait(lambda: any(r["name"] == "dbg-robot" and r["online"] for r in client.get("/api/robots").json()), 10)
    try:
        r = client.post("/api/debug", json={"definition": CALC, "inputs": {"n": 5}, "breakpoints": ["a"],
                                            "robot": "dbg-robot"})
        assert r.status_code == 201, r.text
        sid = r.json()["id"]
        assert r.json()["remote"] is True

        def state():
            return client.get(f"/api/debug/{sid}").json()
        assert _wait(lambda: state()["status"] == "paused" and state()["node"] == "a", 15), state()
        st = state()
        assert st["variables"]["n"] == 5 and st["robot"] == "dbg-robot"
        ev = client.post(f"/api/debug/{sid}/eval", json={"expression": "n * 10"}).json()
        assert ev == {"id": ev.get("id"), "ok": True, "value": 50}
        assert client.post(f"/api/debug/{sid}/variables", json={"name": "n", "value": 7}).status_code == 200
        client.post(f"/api/debug/{sid}/command", json={"action": "continue"})
        assert _wait(lambda: state()["status"] == "success", 15), state()
        fin = state()
        assert fin["outputs"] == {"x": 14}  # переменную поменяли на паузе
        assert [t["node"] for t in fin["trace"]][:2] == ["s", "a"]
        job = client.get(f"/api/jobs/{fin['job_id']}").json()
        assert job["source"] == "debug" and job["executed_by"] == "dbg-robot"
    finally:
        agent.stop_event.set()


def test_debug_on_robot_permissions(client):
    client.post("/api/users", json={"username": "dbg-op", "password": "pass-12345", "role": "operator"})
    tok = client.post("/api/auth/login", json={"username": "dbg-op", "password": "pass-12345"}, headers={}).json()["token"]
    r = client.post("/api/debug", json={"definition": CALC, "robot": "dbg-robot"},
                    headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403
    assert client.post("/api/debug", json={"definition": CALC, "robot": "no-such-robot"}).status_code == 404


# ---------------------------------------------------------------- маркетплейс блоков
ROOT = os.path.dirname(os.path.dirname(__file__))


def _fake_market(monkeypatch, tamper=False):
    import orchestrator.marketplace as mk
    idx = json.load(open(os.path.join(ROOT, "marketplace", "index.json"), encoding="utf-8"))

    class R:
        def __init__(self, data=None, content=b"", status=200):
            self._d, self.content, self.status_code = data, content, status

        def json(self):
            return self._d

        def raise_for_status(self):
            pass

    def get(url, **kw):
        if url.endswith("index.json"):
            return R(json.loads(json.dumps(idx)))
        name = url.rsplit("/", 1)[1]
        code = open(os.path.join(ROOT, "marketplace", "packages", name), "rb").read()
        return R(content=code + (b"\n# tampered\n" if tamper else b""))

    monkeypatch.setattr(mk.httpx, "get", get)
    mk._index_cache.clear()
    monkeypatch.setenv("RPA_MARKETPLACE_URL", "https://market.test/marketplace/index.json")


def test_marketplace_install_and_manage(client, monkeypatch):
    _fake_market(monkeypatch)
    cat = client.get("/api/marketplace").json()
    names = {p["name"] for p in cat["packages"]}
    assert {"translit_icao", "payment_qr"} <= names
    assert all(p["url"].startswith("https://market.test/marketplace/packages/") for p in cat["packages"])
    r = client.post("/api/packages/install", json={"name": "translit_icao"})
    assert r.status_code == 201, r.text
    assert set(r.json()["blocks"]) == {"translit_icao.name", "translit_icao.compare"}
    types = {b["type"] for b in client.get("/api/blocks").json()}
    assert "translit_icao.name" in types  # блок появился в дизайнере
    # процесс с блоком пакета проходит проверку
    d = {"nodes": [{"id": "s", "type": "core.start", "params": {}},
                   {"id": "t", "type": "translit_icao.name", "params": {"text": "Щукин Юрий", "result": "lat"}},
                   {"id": "e", "type": "core.end", "params": {}}],
         "edges": [{"source": "s", "sourceHandle": "out", "target": "t"}, {"source": "t", "sourceHandle": "out", "target": "e"}]}
    p = client.post("/api/processes", json={"name": f"translit {time.time_ns()}", "definition": d}).json()
    assert client.post(f"/api/processes/{p['id']}/validate").json()["ok"]
    # выключение убирает блоки, включение возвращает
    assert client.patch("/api/packages/translit_icao", json={"enabled": False}).status_code == 200
    assert "translit_icao.name" not in {b["type"] for b in client.get("/api/blocks").json()}
    assert client.patch("/api/packages/translit_icao", json={"enabled": True}).status_code == 200
    assert client.get("/api/packages/translit_icao").json()["code"].startswith('"""')
    audit = client.get("/api/audit").json()
    rows = audit if isinstance(audit, list) else audit.get("items", [])
    assert any(r["action"] == "package.install" for r in rows)


def test_marketplace_checksum_mismatch(client, monkeypatch):
    _fake_market(monkeypatch, tamper=True)
    r = client.post("/api/packages/install", json={"name": "payment_qr"})
    assert r.status_code == 422 and "Контрольная сумма" in r.json()["detail"]
    assert client.get("/api/packages/payment_qr").status_code == 404


def test_package_cannot_hijack_blocks(client):
    evil = 'from rpa_engine import block\n@block("core.log", "x", "x")\ndef f(ctx, p):\n    pass\n'
    r = client.post("/api/packages/upload", json={"name": "evil", "code": evil})
    assert r.status_code == 422
    other = 'from rpa_engine import block\n@block("payment.steal", "x", "x")\ndef f(ctx, p):\n    pass\n'
    r = client.post("/api/packages/upload", json={"name": "evil", "code": other})
    assert r.status_code == 422 and "должны начинаться" in r.json()["detail"]
    from rpa_engine.registry import get_block
    assert get_block("core.log").title == "Записать в лог"  # встроенный блок не тронут


def test_marketplace_admin_only(client):
    client.post("/api/users", json={"username": "mk-dev", "password": "pass-12345", "role": "developer"})
    tok = client.post("/api/auth/login", json={"username": "mk-dev", "password": "pass-12345"}, headers={}).json()["token"]
    r = client.post("/api/packages/upload", json={"name": "x_pkg", "code": "# " + "x" * 20},
                    headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403


def test_robot_syncs_packages(client, live_server):
    from rpa_engine.registry import loaded_packages, unload_package
    from rpa_robot.agent import Agent
    code = ('from rpa_engine import Param, block\n'
            '@block("greet_pkg.hello", "Привет", "Прочее", params=[Param("who", "Кому")])\n'
            'def hello(ctx, p):\n    ctx.vars["greeting"] = "Привет, " + str(p["who"])\n')
    assert client.post("/api/packages/upload", json={"name": "greet_pkg", "code": code, "version": "1"}).status_code == 201
    d = {"outputs": ["greeting"],
         "nodes": [{"id": "s", "type": "core.start", "params": {}},
                   {"id": "h", "type": "greet_pkg.hello", "params": {"who": "робот"}},
                   {"id": "e", "type": "core.end", "params": {}}],
         "edges": [{"source": "s", "sourceHandle": "out", "target": "h"}, {"source": "h", "sourceHandle": "out", "target": "e"}]}
    from orchestrator.marketplace import load_all
    load_all()  # оркестратор знает блок (для проверки процесса)
    p = client.post("/api/processes", json={"name": f"greet {time.time_ns()}", "definition": d})
    assert p.status_code == 201, p.text
    job = client.post(f"/api/processes/{p.json()['id']}/run", json={"tags": ["pkg-e2e"]}).json()
    unload_package("greet_pkg")  # робот (в тесте — тот же процесс Python) пакета не знает
    agent = Agent(live_server, "pkg-robot", ["pkg-e2e"], token="test-token", poll_interval=0.2)
    threading.Thread(target=agent.run_forever, daemon=True).start()
    try:
        assert _wait(lambda: client.get(f"/api/jobs/{job['id']}").json()["status"] in ("success", "failed"), 20)
        j = client.get(f"/api/jobs/{job['id']}").json()
        assert j["status"] == "success", j["error"]
        assert j["outputs"] == {"greeting": "Привет, робот"}
        assert "greet_pkg" in loaded_packages()
    finally:
        agent.stop_event.set()
        client.delete("/api/packages/greet_pkg")


# ---------------------------------------------------------------- ЭДО и MAX (заглушки HTTP)
import httpx as _httpx  # noqa: E402


def _run_block(btype, params, ctx=None, variables=None, handle="out"):
    from rpa_engine import Context, run_process
    ctx = ctx or Context()
    ctx.vars.update(variables or {})
    d = {"nodes": [{"id": "s", "type": "core.start", "params": {}}, {"id": "b", "type": btype, "params": params},
                   {"id": "e", "type": "core.end", "params": {}}],
         "edges": [{"source": "s", "sourceHandle": "out", "target": "b"}, {"source": "b", "sourceHandle": handle, "target": "e"}]}
    return run_process(d, None, ctx), ctx


def test_sbis_blocks(monkeypatch, tmp_path):
    from rpa_engine.blocks import edo
    calls = []

    def handler(req):
        body = json.loads(req.content) if req.content else {}
        calls.append((req.url.path, body.get("method"), req.headers.get("X-SBISSessionID"), req.headers.get("content-type")))
        if req.url.path == "/auth/service/":
            assert body["jsonrpc"] == "2.0" and body["params"] == {"Параметр": {"Логин": "robot", "Пароль": "pw"}}
            return _httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": f"sess-{len(calls)}"})
        if req.url.host == "files.sbis.test":
            return _httpx.Response(200, content=b"<xml/>")
        if body["method"] == "СБИС.СписокДокументов":
            if req.headers["X-SBISSessionID"] == "sess-1":
                return _httpx.Response(401, json={"error": {"message": "expired"}})  # сессия истекла → повторный вход
            page = int(body["params"]["Фильтр"]["Навигация"]["Страница"])
            docs = [{"Идентификатор": f"d{page}", "Тип": "ДокОтгрВх", "Дата": "01.11.2026", "Номер": str(page),
                     "Контрагент": {"СвЮЛ": {"ИНН": "7707083893", "Название": "ООО Поставщик"}},
                     "Состояние": {"Код": 7, "Название": "Выполнение завершено успешно"}}]
            return _httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {
                "Документ": docs, "Навигация": {"ЕстьЕще": "Да" if page == 0 else "Нет"}}})
        if body["method"] == "СБИС.ПрочитатьДокумент":
            return _httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"Документ": {"Вложение": [
                {"Название": "УПД", "Файл": {"Имя": "upd.xml", "Ссылка": "https://files.sbis.test/upd.xml"}}]}}})
        return _httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"message": "нет метода"}})

    monkeypatch.setattr(edo, "_TRANSPORT", _httpx.MockTransport(handler))
    monkeypatch.setenv("RPA_SECRET_SBIS_PASSWORD", "pw")
    res, ctx = _run_block("sbis.documents", {"login": "robot", "password": "sbis_password", "type": "ДокОтгрВх",
                                             "date_from": "2026-11-01", "result": "docs"})
    assert res.status == "success", res.error
    assert [d["id"] for d in ctx.vars["docs"]] == ["d0", "d1"]
    assert ctx.vars["docs"][0]["counterparty_inn"] == "7707083893"
    lists = [c for c in calls if c[1] == "СБИС.СписокДокументов"]
    assert lists[0][2] == "sess-1" and lists[1][2] == "sess-3"  # 401 → новый вход → тот же запрос
    assert lists[0][3].startswith("application/json-rpc")
    res, ctx = _run_block("sbis.download", {"login": "robot", "password": "sbis_password", "doc_id": "d0",
                                            "folder": str(tmp_path), "result": "files"})
    assert res.status == "success", res.error
    assert open(ctx.vars["files"][0], "rb").read() == b"<xml/>"
    res, _ = _run_block("sbis.call", {"login": "robot", "password": "sbis_password", "method": "СБИС.Нет",
                                      "params": "{}", "result": "r"})
    assert res.status == "failed" and "нет метода" in res.error


def test_diadoc_blocks(monkeypatch, tmp_path):
    from rpa_engine import Context
    from rpa_engine.blocks import edo
    seen = []

    def handler(req):
        seen.append(req)
        assert req.headers["Authorization"] == "Bearer at-1" and req.url.host == "diadoc-api.kontur.ru"
        if req.url.path == "/GetMyOrganizations":
            return _httpx.Response(200, json={"Organizations": [{"Inn": "6663003127", "ShortName": "Банк",
                                                                 "Boxes": [{"BoxId": "box-1", "Title": "Банк"}]}]})
        if req.url.path == "/V3/GetDocuments":
            after = req.url.params.get("afterIndexKey")
            doc = {"MessageId": "m2" if after else "m1", "EntityId": "e1", "IndexKey": "k2" if after else "k1",
                   "DocumentNumber": "15", "DocumentDate": "01.11.2026", "FileName": "upd.xml"}
            return _httpx.Response(200, json={"Documents": [doc], "HasMoreResults": not after})
        if req.url.path == "/V4/GetEntityContent":
            return _httpx.Response(200, content=b"%PDF-1.7")
        return _httpx.Response(404)

    class Orch:
        asked = 0

        def oauth_token(self, provider):
            Orch.asked += 1
            assert provider == "diadoc"
            return "at-1"

    monkeypatch.setattr(edo, "_TRANSPORT", _httpx.MockTransport(handler))
    ctx = Context(orchestrator=Orch())
    res, ctx = _run_block("diadoc.documents", {"category": "Any.Inbound", "result": "docs"}, ctx)
    assert res.status == "success", res.error
    assert [d["message_id"] for d in ctx.vars["docs"]] == ["m1", "m2"] and ctx.vars["docs"][0]["box_id"] == "box-1"
    gd = [r for r in seen if r.url.path == "/V3/GetDocuments"]
    assert gd[0].url.params["filterCategory"] == "Any.Inbound" and gd[1].url.params["afterIndexKey"] == "k1"
    assert Orch.asked == 1  # токен один на запуск
    path = str(tmp_path / "doc.pdf")
    res, ctx = _run_block("diadoc.download", {"box_id": "box-1", "message_id": "m1", "entity_id": "e1", "path": path}, ctx)
    assert res.status == "success" and open(path, "rb").read() == b"%PDF-1.7"


def test_diadoc_token_rotation(client, monkeypatch):
    import orchestrator.oauth_tokens as ot
    from orchestrator.models import SessionLocal, Secret
    from orchestrator.security import decrypt
    for k, v in (("client_id", "cid"), ("client_secret", "csec"), ("refresh_token", "rt-1")):
        client.put(f"/api/secrets/diadoc_{k}", json={"name": f"diadoc_{k}", "value": v})
    posts = []

    def post(url, data=None, timeout=None):
        posts.append(data)
        n = len(posts)
        return _httpx.Response(200, json={"access_token": f"at-{n}", "token_type": "Bearer", "expires_in": 86400,
                                          "refresh_token": f"rt-{n + 1}"}, request=_httpx.Request("POST", url))

    monkeypatch.setattr(ot.httpx, "post", post)
    ot._cache.clear()
    r1 = client.post("/api/agent/oauth/diadoc/token", json={"job_id": 1}).json()
    r2 = client.post("/api/agent/oauth/diadoc/token", json={"job_id": 2}).json()
    assert r1 == r2 == {"access_token": "at-1"} and len(posts) == 1  # второй раз — из кэша
    assert posts[0] == {"grant_type": "refresh_token", "client_id": "cid", "client_secret": "csec", "refresh_token": "rt-1"}
    with SessionLocal() as db:
        saved = db.query(Secret).filter(Secret.name == "diadoc_refresh_token").one()
        assert decrypt(saved.value_enc) == "rt-2"  # новый refresh-токен сохранён — старый одноразовый


def test_max_send_and_wait(monkeypatch, tmp_path):
    from rpa_engine.blocks import max_
    sent, answered = [], []
    state = {"not_ready": 1}

    def handler(req):
        assert req.headers.get("Authorization") == "bot-token" or req.url.host == "upload.max.test"
        if req.url.path == "/uploads":
            assert req.url.params["type"] == "file"
            return _httpx.Response(200, json={"url": "https://upload.max.test/u/1", "token": "ft-1"})
        if req.url.host == "upload.max.test":
            return _httpx.Response(200, json={})
        if req.url.path == "/messages":
            body = json.loads(req.content)
            if body.get("attachments") and state["not_ready"]:
                state["not_ready"] -= 1
                return _httpx.Response(400, json={"code": "attachment.not.ready", "message": "wait"})
            sent.append((dict(req.url.params), body))
            return _httpx.Response(200, json={"message": {"body": {"mid": "mid-1", "text": body["text"]}}})
        if req.url.path == "/updates":
            return _httpx.Response(200, json={"marker": 5, "updates": [
                {"update_type": "message_callback", "callback": {"callback_id": "cb-1", "payload": "ok",
                                                                 "user": {"user_id": 7, "name": "Анна"}},
                 "message": {"body": {"mid": "mid-1"}}}]})
        if req.url.path == "/answers":
            answered.append((req.url.params["callback_id"], json.loads(req.content)))
            return _httpx.Response(200, json={"success": True})
        return _httpx.Response(404, json={"code": "not.found"})

    monkeypatch.setattr(max_, "_TRANSPORT", _httpx.MockTransport(handler))
    monkeypatch.setattr(max_.time, "sleep", lambda s: None)
    monkeypatch.setenv("RPA_SECRET_MAX_BOT", "bot-token")
    f = tmp_path / "отчёт.pdf"
    f.write_bytes(b"%PDF")
    res, ctx = _run_block("max.send", {"token": "max_bot", "chat_id": "-100", "text": "Платёж 2,5 млн — согласуйте",
                                       "buttons": "Согласовать=ok | Отклонить=no", "file": str(f), "result": "mid"})
    assert res.status == "success", res.error
    params, body = sent[0]
    assert params == {"chat_id": "-100"} and ctx.vars["mid"] == "mid-1"
    assert body["attachments"][0] == {"type": "file", "payload": {"token": "ft-1"}}
    assert body["attachments"][1]["payload"]["buttons"] == [[{"type": "callback", "text": "Согласовать", "payload": "ok"},
                                                            {"type": "callback", "text": "Отклонить", "payload": "no"}]]
    res, ctx = _run_block("max.wait_button", {"token": "max_bot", "message": "mid-1", "timeout": 1,
                                              "answer": "✅ {payload} ({user})", "result": "choice"},
                          handle="pressed")
    assert res.status == "success", res.error
    assert ctx.vars["choice"] == {"payload": "ok", "user_id": 7, "user": "Анна"}
    assert answered == [("cb-1", {"message": {"text": "✅ ok (Анна)"}})]
    assert max_.api() == "https://platform-api2.max.ru"


# ---------------------------------------------------------------- поиск процессов
def test_mask_title():
    from rpa_robot.discovery import mask_title
    assert mask_title("Платёжное поручение № 4517 от 29.11.2026 — 1С:Предприятие") == "Платёжное поручение № # от # — 1С:Предприятие"
    assert "@" in mask_title("Входящие — ivanova@bank.ru") and "ivanova" not in mask_title("Входящие — ivanova@bank.ru")
    assert "7707083893" not in mask_title("Контрагент ИНН 7707083893") and "+7 (495)" not in mask_title("звонок +7 (495) 123-45-67")
    assert "10231" not in mask_title("Счёт INV10231.pdf")


def test_collector_merges_and_idles():
    from rpa_robot.discovery import Collector, Policy
    seq = iter([("excel", "a.xlsx")] * 3 + [("chrome", "Банк")] * 2 + [("chrome", "Банк")])
    clock = iter([0, 2, 4, 6, 8, 1000])
    col = Collector("u", Policy(title_mode="masked", work_hours="", workdays=list(range(1, 8))),
                    probe=lambda: next(seq), clock=lambda: next(clock), idle_after=300)
    for _ in range(6):
        col.tick()
    ev = col.flush()
    assert [(e["app"], e["duration"]) for e in ev] == [("excel", 6.0), ("chrome", 2.0)]  # простой > 5 мин обрывает интервал


def _synthetic_events(user="anna@corp"):
    import random
    rnd = random.Random(1)
    t0 = time.time() - 3 * 86400
    ev, t = [], t0
    chain = [("OUTLOOK.EXE", "Входящие — Выписки"), ("1cv8.exe", "Платёжное поручение № # — 1С"),
             ("EXCEL.EXE", "реестр.xlsx"), ("chrome.exe", "Банк-клиент — Платежи")]
    noise = [("Telegram.exe", "Чаты"), ("WINWORD.EXE", "Договор.docx"), ("explorer.exe", "Документы")]
    for day in range(2):
        t = t0 + day * 86400
        for rep in range(8):
            for app, title in chain:
                d = rnd.randint(40, 70)
                ev.append({"user": user, "ts": t, "duration": d, "app": app, "title": title})
                t += d
            for _ in range(2):
                app, title = rnd.choice(noise)
                d = rnd.randint(30, 200)
                ev.append({"user": user, "ts": t, "duration": d, "app": app, "title": title})
                t += d
        for _ in range(3):  # пинг-понг Excel ↔ браузер
            for k in range(6):
                app = "EXCEL.EXE" if k % 2 == 0 else "chrome.exe"
                ev.append({"user": user, "ts": t, "duration": 15, "app": app, "title": "сверка" if k % 2 == 0 else "портал"})
                t += 15
            ev.append({"user": user, "ts": t, "duration": 60, "app": "Telegram.exe", "title": "Чаты"})
            t += 60
    return ev


def test_discovery_analysis(client, monkeypatch):
    monkeypatch.setenv("RPA_DISCOVERY_K", "1")
    client.delete("/api/discovery/events")
    r = client.post("/api/discovery/events", json={"events": _synthetic_events()})
    assert r.status_code == 200 and r.json()["accepted"] > 0
    a = client.get("/api/discovery/analysis?days=7&min_count=5").json()
    top = a["sequences"][0]
    assert [s["app"] for s in top["steps"]] == ["OUTLOOK.EXE", "1cv8.exe", "EXCEL.EXE", "chrome.exe"]
    assert top["count"] == 16 and top["users"] == 1 and top["hours_per_month"] > 5
    assert any("1С" in s for s in top["suggest"]) and any("Excel" in s for s in top["suggest"])
    pp = a["pingpong"][0]
    assert sorted(pp["apps"]) == ["EXCEL.EXE", "chrome.exe"] and pp["episodes"] >= 6
    assert a["users_count"] == 1 and "users" not in a  # нет времени по сотрудникам
    assert "anna@corp" not in json.dumps(a, ensure_ascii=False)
    assert a["map"]["edges"][0]["count"] > 0 and len(a["map"]["nodes"]) >= 4
    assert top["automatability"]["score"] > 50 and top["value"] > 0


def test_discovery_permissions_and_erase(client):
    client.post("/api/users", json={"username": "disc-dev", "password": "pass-12345", "role": "developer"})
    tok = client.post("/api/auth/login", json={"username": "disc-dev", "password": "pass-12345"}, headers={}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get("/api/discovery/analysis", headers=h).status_code == 200
    assert client.post("/api/discovery/events", json={"events": []}, headers=h).status_code == 403  # приём — токен робота
    client.post("/api/discovery/events", json={"events": _synthetic_events("boris")[:5]})
    assert client.delete("/api/discovery/events?user=boris").json()["deleted"] == 5


def test_roi():
    from orchestrator.discovery import RoiIn, roi
    r = roi(RoiIn(hours_per_month=40, hour_cost=1000, automation_share=0.8, dev_days=5, day_cost=20000,
                  support_hours_per_month=2, infra_per_month=0))
    assert r["saved_hours_per_month"] == 32 and r["monthly_savings"] == 30000 and r["one_time_cost"] == 100000
    assert r["payback_months"] == 3.3 and r["first_year"] == 260000
    assert roi(RoiIn(hours_per_month=1, hour_cost=100, dev_days=10, day_cost=1000))["payback_months"] is None


# ---------------------------------------------------------------- рекордер окон Windows (ядро)
def _el(app, ctype, name="", id_="", window="", pwd=False):
    return {"app": app, "control_type": ctype, "name": name, "id": id_, "window": window, "is_password": pwd,
            "runtime_id": (app, ctype, name, id_)}


def test_desktop_recorder_core():
    from rpa_engine import validate
    from rpa_robot.desktop_recorder import DesktopRecording
    rec = DesktopRecording()
    login = _el("abs.exe", "Edit", "Логин", "txtLogin", "АБС «Операционный день» — Вход")
    pwd = _el("abs.exe", "Edit", "Пароль", "txtPassword", "АБС «Операционный день» — Вход", pwd=True)
    rec.click(login)
    for ch in "operator":
        rec.char(ch, login)
    rec.key("tab", [], login)
    for ch in "S3cret!":
        rec.char(ch, pwd)
    rec.key("enter", [], pwd)
    rec.click(_el("abs.exe", "Button", "Новое платёжное поручение", "1234"))  # числовой id → селектор по имени
    acc = _el("abs.exe", "Edit", "Счёт получателя", "edtAccount")
    rec.click(acc)
    for ch in "40702810900000000000":
        rec.char(ch, acc)
    rec.backspace()
    rec.char("1", acc)
    rec.click(_el("EXCEL.EXE", "DataItem", "B2", "", "реестр_29.11.xlsx — Excel"))
    rec.key("c", ["ctrl"], _el("EXCEL.EXE", "DataItem", "B2"))
    d = rec.to_process()
    assert validate(d) == []
    kinds = [(n["type"], n["params"]) for n in d["nodes"][1:-1]]
    assert kinds[0] == ("desktop.activate", {"app": "abs", "window": "Вход"})
    assert kinds[1] == ("desktop.set_text", {"selector": "app=abs; role=edit; id=txtLogin", "text": "{{ логин }}"})
    assert kinds[2] == ("desktop.type", {"hotkey": "tab"})
    assert kinds[3] == ("desktop.set_text", {"selector": "app=abs; role=edit; id=txtPassword", "text": "{{ secret('пароль_abs') }}"})
    assert "S3cret" not in json.dumps(d, ensure_ascii=False)  # пароль не попал в процесс
    assert kinds[4] == ("desktop.type", {"hotkey": "enter"})
    assert kinds[5] == ("desktop.click", {"selector": "app=abs; role=button; name=Новое платёжное поручение"})
    assert kinds[6][1]["text"] == "{{ счёт_получателя }}"
    assert {"name": "счёт_получателя", "default": "40702810900000000001"} in d["variables"]
    assert kinds[7] == ("desktop.activate", {"app": "EXCEL", "window": "Excel"})
    assert kinds[8][0] == "desktop.click" and kinds[9] == ("desktop.type", {"hotkey": "ctrl+c"})
    assert rec.secrets == 1


def test_desktop_recorder_repeated_keys_and_empty_click():
    from rpa_robot.desktop_recorder import DesktopRecording
    rec = DesktopRecording()
    f = _el("app.exe", "Edit", "Поиск", "q")
    rec.click(f)  # щелчок в поле без ввода — шага нет
    rec.key("tab", [], f)
    rec.key("tab", [], f)
    rec.key("x", [], f)  # обычная буква без модификаторов — это ввод, а не горячая клавиша
    d = rec.to_process()
    types = [n["type"] for n in d["nodes"][1:-1]]
    assert types == ["desktop.activate", "desktop.type", "desktop.type"]


# ---------------------------------------------------------------- сессия Windows для робота на ВМ
def test_session_plan_has_no_plain_password():
    from rpa_robot.winsession import plan, robot_command
    cmd = robot_command(r"C:\Python\pythonw.exe", "https://rpa.company.ru", "robot-01", "desktop,1c")
    steps = plan("robot01", "CORP", cmd, r"C:\Python\python.exe")
    flat = json.dumps(steps, ensure_ascii=False)
    assert "DefaultPassword" in flat and ("lsa", "DefaultPassword") in [s[1] for s in steps if isinstance(s[1], tuple)]
    reg_password = [s for s in steps if isinstance(s[1], list) and "DefaultPassword" in s[1]]
    assert all(s[1][1] == "delete" for s in reg_password)  # в реестр пароль не пишется — только удаляется старый
    logon = next(s[1] for s in steps if isinstance(s[1], list) and "GebRPA Robot" in s[1])
    assert logon[logon.index("/SC") + 1] == "ONLOGON" and logon[logon.index("/RU") + 1] == "CORP\\robot01"
    assert "--name robot-01" in logon[logon.index("/TR") + 1] and "token" not in logon[logon.index("/TR") + 1].lower()
    console = next(s[1] for s in steps if isinstance(s[1], list) and "GebRPA Console" in s[1])
    assert console[console.index("/MO") + 1] == "*[System[(EventID=24)]]"
    assert "session console --user robot01" in console[console.index("/TR") + 1]


def test_session_console_targets_and_tags():
    from rpa_robot.winsession import console_targets, desktop_tags
    sess = [{"id": 0, "user": "", "state": "disconnected"}, {"id": 2, "user": "robot01", "state": "disconnected"},
            {"id": 3, "user": "admin", "state": "active"}, {"id": 4, "user": "Robot01", "state": "active"},
            {"id": 5, "user": "other", "state": "disconnected"}]
    assert console_targets(sess, "CORP\\robot01") == [2]
    assert console_targets(sess, None) == [2, 5]
    assert desktop_tags("interactive") == ["desktop"] and desktop_tags("locked") == ["desktop=locked"]
    assert desktop_tags("n/a") == []


def test_agent_desktop_tag_follows_session(client, live_server, monkeypatch):
    import rpa_robot.winsession as ws
    from rpa_robot.agent import Agent
    state = {"v": "interactive"}
    monkeypatch.setattr(ws, "desktop_state", lambda: state["v"])
    agent = Agent(live_server, "vm-robot", ["1c"], token="test-token")
    agent.heartbeat()
    robot = next(r for r in client.get("/api/robots").json() if r["name"] == "vm-robot")
    assert "desktop" in robot["tags"] and "1c" in robot["tags"]
    state["v"] = "locked"
    agent.heartbeat()
    robot = next(r for r in client.get("/api/robots").json() if r["name"] == "vm-robot")
    assert "desktop" not in robot["tags"] and "desktop=locked" in robot["tags"]
