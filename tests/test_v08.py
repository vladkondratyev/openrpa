"""0.8: окружения dev/test/prod и «четыре глаза», сравнение версий, резервная копия, прогноз SLA, контроль после внедрения."""
import base64
import datetime as dt
import io
import json
import os
import tempfile
import zipfile

import pytest

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ.setdefault("RPA_DATABASE_URL", f"sqlite:///{_db.name}")
os.environ.setdefault("RPA_TOKEN", "test-token")
os.environ.setdefault("RPA_SECRET_KEY", "test-secret-key")

from fastapi.testclient import TestClient  # noqa: E402

from orchestrator.main import app  # noqa: E402
from orchestrator.models import QueueItem, SessionLocal, WorkQueue  # noqa: E402

AUTH = {"Authorization": "Bearer test-token"}


def proc(msg):
    return {"nodes": [{"id": "s", "type": "core.start", "params": {}},
                      {"id": "l", "type": "core.log", "label": "Сообщение", "params": {"message": msg}},
                      {"id": "e", "type": "core.end", "params": {}}],
            "edges": [{"source": "s", "sourceHandle": "out", "target": "l"}, {"source": "l", "sourceHandle": "out", "target": "e"}],
            "variables": [{"name": "a", "default": 1}]}


@pytest.fixture(scope="module")
def client():
    with TestClient(app, headers=AUTH) as c:
        yield c


def _user(client, name, role="developer"):
    client.post("/api/users", json={"username": name, "password": "pass-12345", "role": role})
    tok = client.post("/api/auth/login", json={"username": name, "password": "pass-12345"}, headers={}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def test_environments_and_four_eyes(client):
    anna, boris = _user(client, "rel-anna"), _user(client, "rel-boris")
    pid = client.post("/api/processes", json={"name": "Выкладка", "definition": proc("v1")}, headers=anna).json()["id"]
    p = client.get(f"/api/processes/{pid}").json()
    client.put(f"/api/processes/{pid}", json={"name": "Выкладка", "description": "", "definition": proc("v2")}, headers=anna)
    # без выкладок всё как раньше: запуск берёт последнюю версию
    j = client.post(f"/api/processes/{pid}/run", json={}).json()
    assert j["environment"] == "dev" and j["process_version"] == 2
    # тест — без подтверждения (RPA_FOUR_EYES=prod по умолчанию)
    r = client.post(f"/api/processes/{pid}/releases", json={"env": "test", "version": 1}, headers=anna).json()
    assert r["status"] == "approved" and client.get(f"/api/processes/{pid}").json()["test_version"] == 1
    # прод — заявка, автор подтвердить не может
    r = client.post(f"/api/processes/{pid}/releases", json={"env": "prod", "comment": "в прод"}, headers=anna).json()
    assert r["status"] == "pending" and r["version"] == 1  # по умолчанию в прод — то, что в тесте
    assert client.post(f"/api/releases/{r['id']}/approve", json={}, headers=anna).status_code == 403
    assert any(x["id"] == r["id"] for x in client.get("/api/releases").json())
    ok = client.post(f"/api/releases/{r['id']}/approve", json={"comment": "проверил"}, headers=boris).json()
    assert ok["status"] == "approved" and ok["decided_by"] == "rel-boris"
    env = client.get(f"/api/processes/{pid}/environments").json()
    assert env == {**env, "dev": 2, "test": 1, "prod": 1} and env["last"]["prod"]["requested_by"] == "rel-anna"
    # автоматические запуски и API без окружения — прод; дизайнер — dev; явное test
    assert client.post(f"/api/processes/{pid}/run", json={}).json()["process_version"] == 1
    j = client.post(f"/api/processes/{pid}/run", json={"env": "dev"}).json()
    assert j["process_version"] == 2 and j["environment"] == "dev"
    from orchestrator import services
    from orchestrator.models import Process

    db = SessionLocal()
    try:
        job = services.create_job(db, db.get(Process, pid), {}, [], None, "schedule")
        assert job.environment == "prod" and json.dumps(job.definition, ensure_ascii=False).count("v1") == 1
    finally:
        db.close()
    # отклонение и повторная заявка заменяет старую
    r1 = client.post(f"/api/processes/{pid}/releases", json={"env": "prod", "version": 2}, headers=anna).json()
    r2 = client.post(f"/api/processes/{pid}/releases", json={"env": "prod", "version": 2, "comment": "ещё раз"}, headers=boris).json()
    assert client.get(f"/api/releases/{r1['id']}").json()["status"] == "cancelled"
    detail = client.get(f"/api/releases/{r2['id']}").json()
    assert detail["diff_from"] == 1 and detail["diff"]["changed"][0]["params"] == [{"name": "message", "old": "v1", "new": "v2"}]
    rej = client.post(f"/api/releases/{r2['id']}/reject", json={"comment": "нет тестов"}, headers=anna).json()
    assert rej["status"] == "rejected" and client.get(f"/api/processes/{pid}").json()["prod_version"] == 1
    assert client.post(f"/api/processes/{pid}/releases", json={"env": "prod", "version": 1}).status_code == 409  # уже там


def test_robot_env_tags(client):
    client.post("/api/agent/heartbeat", json={"name": "prod-robot", "tags": ["env=prod"], "os": "linux"})
    pid = client.post("/api/processes", json={"name": "Метки окружений", "definition": proc("x")}).json()["id"]
    os.environ["RPA_FOUR_EYES"] = "off"
    try:
        client.post(f"/api/processes/{pid}/releases", json={"env": "prod", "version": 1})
    finally:
        os.environ.pop("RPA_FOUR_EYES")
    assert "env=prod" in client.post(f"/api/processes/{pid}/run", json={}).json()["required_tags"]


def test_diff():
    from orchestrator.releases import diff

    a, b = proc("старое"), proc("новое")
    b["nodes"].insert(2, {"id": "n", "type": "core.delay", "label": "Пауза", "params": {"seconds": 1}})
    b["edges"] = [{"source": "s", "sourceHandle": "out", "target": "l"}, {"source": "l", "sourceHandle": "out", "target": "n"},
                  {"source": "n", "sourceHandle": "out", "target": "e"}]
    b["variables"] = [{"name": "a", "default": 2}, {"name": "b", "default": 0}]
    d = diff(a, b)
    assert [x["label"] for x in d["added"]] == ["Пауза"] and d["removed"] == []
    assert d["changed"][0]["params"][0] == {"name": "message", "old": "старое", "new": "новое"}
    assert d["edges_removed"] == ["Сообщение —out→ core.end"] and len(d["edges_added"]) == 2
    assert d["variables"] == {"added": ["b"], "removed": [], "changed": ["a"]} and not d["empty"]
    assert diff(a, a)["empty"]


def test_backup_restore_other_key(client, monkeypatch):
    client.put("/api/secrets/bank_password", json={"name": "bank_password", "value": "S3cr3t!"})
    pid = client.post("/api/processes", json={"name": "Для архива", "definition": proc("архив")}).json()["id"]
    client.post("/api/schedules", json={"process_id": pid, "cron": "0 9 * * 1-5"})
    client.post("/api/queues", json={"name": "Архивная очередь", "max_parallel": 2})
    assert client.post("/api/backup", json={"passphrase": "short"}).status_code == 422
    r = client.post("/api/backup", json={"passphrase": "very-long-passphrase"})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    raw = z.read("backup.json").decode()
    assert "S3cr3t!" not in raw and json.loads(z.read("manifest.json"))["secrets"] == "encrypted"
    data = json.loads(raw)
    assert any(p["name"] == "Для архива" for p in data["processes"]) and data["users"] and "token" not in json.dumps(data["users"])
    # восстановление в пустую базу с ДРУГИМ ключом шифрования сервера
    from orchestrator import security
    from orchestrator.backup import restore_backup
    from orchestrator.models import Base, Secret
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    eng = create_engine(f"sqlite:///{tempfile.NamedTemporaryFile(suffix='.db', delete=False).name}")
    Base.metadata.create_all(eng)
    db2 = sessionmaker(bind=eng)()
    monkeypatch.setenv("RPA_SECRET_KEY", "another-server-key")
    monkeypatch.setattr(security, "_fernet", None)
    with pytest.raises(Exception):
        restore_backup(db2, r.content, "wrong-passphrase!!")
    dry = restore_backup(db2, r.content, "very-long-passphrase", dry_run=True)
    assert dry["result"]["processes"]["created"] >= 1 and db2.execute(select(Secret)).first() is None
    res = restore_backup(db2, r.content, "very-long-passphrase")
    assert res["result"]["secrets"]["created"] >= 1 and res["result"]["schedules"]["created"] >= 1
    s = db2.execute(select(Secret).where(Secret.name == "bank_password")).scalar_one()
    assert security.decrypt(s.value_enc) == "S3cr3t!"  # перешифрован ключом нового сервера
    again = restore_backup(db2, r.content, "very-long-passphrase")
    assert again["result"]["processes"]["created"] == 0 and again["result"]["secrets"]["skipped"] >= 1
    monkeypatch.setattr(security, "_fernet", None)
    db2.close()
    # через API — тоже работает, base64
    api = client.post("/api/restore", json={"archive_b64": base64.b64encode(r.content).decode(),
                                            "passphrase": "very-long-passphrase", "dry_run": True}).json()
    assert api["dry_run"] and api["result"]["processes"]["skipped"] >= 1


def test_queue_forecast():
    from orchestrator.api_extra import queue_forecast

    db = SessionLocal()
    try:
        q = WorkQueue(name="Прогноз", sla_minutes=10, max_parallel=1)
        db.add(q)
        db.commit()
        now = dt.datetime.utcnow()
        for i in range(10):  # 10 элементов за 10 минут — 1 в минуту
            db.add(QueueItem(queue_id=q.id, status="done", started_at=now - dt.timedelta(minutes=10 - i),
                             finished_at=now - dt.timedelta(minutes=9 - i)))
        for i in range(30):
            db.add(QueueItem(queue_id=q.id, status="new", created_at=now - dt.timedelta(minutes=2)))
        db.commit()
        f = queue_forecast(q, db, {"new": 30, "done": 10}, now)
        assert 25 <= f["eta_minutes"] <= 35 and f["at_risk"] and f["need_parallel"] >= 4
        assert queue_forecast(q, db, {"done": 10}, now) is None
    finally:
        db.close()


def test_drift_after_robot(client, monkeypatch):
    import time

    monkeypatch.setenv("RPA_DISCOVERY_K", "1")
    chain = [("OUTLOOK.EXE", "Входящие"), ("1cv8.exe", "Платёжное поручение № #"), ("EXCEL.EXE", "*.xlsx")]

    def events(t0, reps):
        ev, t = [], t0
        for _ in range(reps):
            for app, title in chain:
                ev.append({"user": "u-aaaaaaaaaaaaaaaa", "ts": t, "duration": 40, "app": app, "title": title})
                t += 40
            t += 30
        return ev

    client.delete("/api/discovery/events")
    client.post("/api/discovery/events", json={"events": events(time.time() - 3 * 86400, 10)})
    r = client.post("/api/discovery/draft", json={"name": "Дрейф", "hours_per_month": 3, "count_per_day": 10, "avg_seconds": 120,
                                                  "steps": [{"app": a, "title": t} for a, t in chain]}).json()
    jid = client.post(f"/api/processes/{r['id']}/run", json={}).json()["id"]
    client.post(f"/api/agent/jobs/{jid}/finish", json={"status": "success"})
    client.post("/api/discovery/events", json={"events": events(time.time() + 5, 10)})  # после робота — снова руками
    row = next(x for x in client.get("/api/discovery/impact").json() if x["process_id"] == r["id"])
    assert row["runs"] == 1 and row["after_hours"] and row["drift"] is True
