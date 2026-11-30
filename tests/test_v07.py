"""0.7: защита ПДн в платформе, ИИ-разбор ошибок, ИИ-помощник в дизайнере."""
import datetime as dt
import json
import os
import tempfile
from urllib.parse import quote

import pytest

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ.setdefault("RPA_DATABASE_URL", f"sqlite:///{_db.name}")
os.environ.setdefault("RPA_TOKEN", "test-token")
os.environ.setdefault("RPA_SECRET_KEY", "test-secret-key")

from fastapi.testclient import TestClient  # noqa: E402

from orchestrator.main import app  # noqa: E402
from orchestrator.models import Artifact, Job, JobLog, QueueItem, SessionLocal, WorkQueue  # noqa: E402
from orchestrator.privacy import erase_subject, mask_obj, mask_pii, purge_expired  # noqa: E402

AUTH = {"Authorization": "Bearer test-token"}
SIMPLE = {"nodes": [{"id": "s", "type": "core.start", "params": {}},
                    {"id": "f", "type": "files.read_text", "label": "Прочитать реестр", "params": {"path": "/нет/реестр.txt", "result": "t"}},
                    {"id": "e", "type": "core.end", "params": {}}],
          "edges": [{"source": "s", "sourceHandle": "out", "target": "f"}, {"source": "f", "sourceHandle": "out", "target": "e"}]}


@pytest.fixture(scope="module")
def client():
    with TestClient(app, headers=AUTH) as c:
        yield c


# ---------------------------------------------------------------- маски
def test_mask_rules():
    assert mask_pii("Паспорт 45 10 123456, СНИЛС 112-233-445 95") == "Паспорт <паспорт>, СНИЛС <СНИЛС>"
    assert mask_pii("карта 4276380012345679 и 4276 3800 1234 5678") == "карта <карта *5679> и 4276 3800 1234 5678"  # вторая не проходит Луна
    assert mask_pii("ИНН 500100732259, ИНН орг 7707083893") == "ИНН <ИНН>, ИНН орг 7707083893"
    assert mask_pii("счёт 40817810099910004312; +7 (495) 123-45-67; a@b.ru") == "счёт <счёт *4312>; <телефон>; <почта>"
    assert mask_pii("Платёжное поручение № 4517 на 1 250 000,00 от 01.12.2026") == "Платёжное поручение № 4517 на 1 250 000,00 от 01.12.2026"
    assert mask_pii("Иванов Иван Иванович", strict=True) == "<ФИО>" and mask_pii("Иванов Иван Иванович", strict=False) == "Иванов Иван Иванович"
    assert mask_obj({"a": ["тел 89161234567", 5]}) == {"a": ["тел <телефон>", 5]}


def _job(client, defn=SIMPLE, name="ПДн-тест"):
    r = client.post("/api/processes", json={"name": name, "definition": defn})
    pid = r.json()["id"] if r.status_code == 201 else next(p["id"] for p in client.get("/api/processes").json() if p["name"] == name)
    return pid, client.post(f"/api/processes/{pid}/run", json={"inputs": {"клиент": "Петрова Анна Сергеевна", "паспорт": "4510 123456"}}).json()["id"]


def test_logs_masked_on_write_and_viewer_masks(client):
    pid, jid = _job(client)
    client.post(f"/api/agent/jobs/{jid}/logs", json={"entries": [{"level": "info", "message": "Клиент: паспорт 4510 123456, тел +7 916 123-45-67"}]})
    client.post(f"/api/agent/jobs/{jid}/finish", json={"status": "failed", "error": "СНИЛС 112-233-445 95 не найден", "failed_node": "f"})
    logs = client.get(f"/api/jobs/{jid}/logs").json()
    assert "123456" not in json.dumps(logs, ensure_ascii=False) and "<телефон>" in logs[-1]["message"]
    assert client.get(f"/api/jobs/{jid}").json()["error"] == "СНИЛС <СНИЛС> не найден"
    assert client.get(f"/api/jobs/{jid}").json()["inputs"]["паспорт"] == "4510 123456"  # администратор/разработчик видит как есть
    client.post("/api/users", json={"username": "pii-viewer", "password": "pass-12345", "role": "viewer"})
    tok = client.post("/api/auth/login", json={"username": "pii-viewer", "password": "pass-12345"}, headers={}).json()["token"]
    seen = client.get(f"/api/jobs/{jid}", headers={"Authorization": f"Bearer {tok}"}).json()["inputs"]
    assert seen == {"клиент": "<ФИО>", "паспорт": "<паспорт>"}


def test_erase_subject_and_retention(client):
    pid, jid = _job(client, name="ПДн-удаление")
    db = SessionLocal()
    try:
        db.add(JobLog(job_id=jid, level="info", message="Анкета Петрова Анна Сергеевна загружена"))
        db.add(Artifact(job_id=jid, name="s.png", content_type="image/png", data=b"x"))
        q = WorkQueue(name="анкеты-пдн")
        db.add(q)
        db.commit()
        db.add(QueueItem(queue_id=q.id, reference="Петрова Анна Сергеевна", data={"тел": "8 916 123 45 67"}, status="done",
                         finished_at=dt.datetime.utcnow() - dt.timedelta(days=40)))
        db.commit()
        dry = erase_subject(db, "Петрова Анна Сергеевна", dry_run=True)
        assert dry["logs"] >= 1 and dry["jobs"] >= 1 and dry["queue_items"] == 1 and dry["artifacts"] == 1
        assert db.get(Job, jid).inputs["клиент"] == "Петрова Анна Сергеевна"  # проверка ничего не меняет
    finally:
        db.close()
    r = client.post("/api/privacy/erase", json={"value": "Петрова Анна Сергеевна"}).json()
    assert r["dry_run"] is False and r["artifacts"] == 1
    assert client.get(f"/api/jobs/{jid}").json()["inputs"]["клиент"] == "<удалено>"
    assert client.get(f"/api/jobs/{jid}/artifacts").json() == []
    r2 = client.post("/api/privacy/erase", json={"value": "+7 916 123-45-67"}).json()  # 8 916… в очереди — тот же номер
    assert r2["queue_items"] == 1
    audit = client.get("/api/audit").json()
    rows = audit if isinstance(audit, list) else audit.get("items", [])
    assert "Петрова" not in json.dumps(rows, ensure_ascii=False)
    # сроки хранения
    db = SessionLocal()
    try:
        j = db.get(Job, jid)
        j.status, j.finished_at = "success", dt.datetime.utcnow() - dt.timedelta(days=40)
        db.add(JobLog(job_id=jid, level="info", message="старое"))
        db.commit()
        os.environ["RPA_RETENTION_DAYS"] = "30"
        stats = purge_expired(db)
        assert stats["logs"] >= 1 and stats["jobs"] >= 1
        assert db.get(Job, jid).inputs == {}
    finally:
        os.environ.pop("RPA_RETENTION_DAYS", None)
        db.close()


def test_screenshot_blur_real_browser():
    from playwright.sync_api import sync_playwright

    from rpa_engine import pii

    html = ("<html><body><p id=a>Клиент: паспорт 45 10 123456, тел. +7 916 123-45-67</p>"
            "<p id=b>Сумма 12 500,00</p><input id=i value='4276380012345679'></body></html>")
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page()
        page.goto("data:text/html;charset=utf-8," + quote(html))
        n = page.evaluate(pii.BLUR_JS)
        assert n == 3 and page.locator("span[data-rpa-pii]").count() == 2
        assert page.locator("#b span").count() == 0  # суммы не трогаем
        page.evaluate(pii.UNBLUR_JS)
        assert page.locator("[data-rpa-pii], [data-rpa-pii-input]").count() == 0
        assert page.inner_text("#a") == "Клиент: паспорт 45 10 123456, тел. +7 916 123-45-67"
        assert pii.screenshot(page)[:4] == b"\x89PNG"
        b.close()


# ---------------------------------------------------------------- разбор ошибок
def test_explain_rules_without_ai(client, monkeypatch):
    from orchestrator import assist

    monkeypatch.setattr(assist, "_conn_or_none", lambda db: None)
    pid, jid = _job(client, name="Разбор-правила")
    client.post(f"/api/agent/jobs/{jid}/finish", json={"status": "failed", "failed_node": "f",
                                                       "error": "FileNotFoundError: [Errno 2] No such file or directory: '/нет/реестр.txt'"})
    r = client.post(f"/api/jobs/{jid}/explain").json()
    assert r["source"] == "rules" and "Файл не найден" in r["cause"] and r["node"]["label"] == "Прочитать реестр"
    assert assist.rules_explain("Locator.click: Timeout 30000ms exceeded.\nwaiting for locator(\"#pay\")")["cause"].startswith("Элемент не найден")
    assert "переменн" in assist.rules_explain("NameError: name 'сумма' is not defined")["fix"]


def test_explain_ai_and_apply(client, monkeypatch):
    from orchestrator import assist
    from rpa_engine import llm

    seen = {}

    def fake_chat(conn, prompt, system="", **kw):
        seen["prompt"] = prompt
        return json.dumps({"cause": "Путь указывает на несуществующую папку", "fix": "Используйте переменную реестр",
                           "params": {"path": "{{ реестр }}", "nonexistent": 1}, "confidence": "высокая"}, ensure_ascii=False)

    monkeypatch.setattr(assist, "_conn_or_none", lambda db: {"provider": "test"})
    monkeypatch.setattr(llm, "chat", fake_chat)
    pid, jid = _job(client, name="Разбор-ИИ")
    client.post(f"/api/agent/jobs/{jid}/logs", json={"entries": [{"level": "info", "message": "клиент паспорт 4510 123456"}]})
    client.post(f"/api/agent/jobs/{jid}/finish", json={"status": "failed", "failed_node": "f", "error": "No such file or directory"})
    r = client.post(f"/api/jobs/{jid}/explain").json()
    assert r["source"] == "ai" and r["params"] == {"path": "{{ реестр }}"}  # чужие параметры отброшены
    assert "4510 123456" not in seen["prompt"] and "Петрова" not in seen["prompt"]  # ПДн и входные данные в модель не уходят
    v = client.post(f"/api/jobs/{jid}/explain/apply", json={"params": r["params"]}).json()
    proc = client.get(f"/api/processes/{pid}").json()
    assert v["version"] == proc["version"] == 2
    assert next(n for n in proc["definition"]["nodes"] if n["id"] == "f")["params"]["path"] == "{{ реестр }}"
    assert client.post(f"/api/jobs/{jid}/explain/apply", json={"params": {"bogus": 1}}).status_code == 422


# ---------------------------------------------------------------- помощник в дизайнере
def test_assist_modifies_definition(client, monkeypatch):
    from orchestrator import api_extra
    from rpa_engine import llm

    new = json.loads(json.dumps(SIMPLE))
    new["nodes"].insert(1, {"id": "chk", "type": "bank.validate", "label": "Проверить ИНН",
                            "params": {"kind": "inn", "value": "{{ инн }}"}})
    new["edges"] = [{"source": "s", "sourceHandle": "out", "target": "chk"}, {"source": "chk", "sourceHandle": "out", "target": "f"},
                    {"source": "f", "sourceHandle": "out", "target": "e"}]
    monkeypatch.setattr(api_extra, "_conn", lambda db, name, provider="": {"provider": "test"})
    monkeypatch.setattr(llm, "chat", lambda conn, prompt, system="", **kw: json.dumps(
        {"reply": "Добавил проверку ИНН перед чтением реестра", "definition": new}, ensure_ascii=False))
    pid, _ = _job(client, name="Помощник")
    r = client.post(f"/api/processes/{pid}/assist", json={"message": "добавь проверку ИНН", "definition": SIMPLE}).json()
    assert r["reply"].startswith("Добавил") and r["changes"]["added"] == ["Проверить ИНН"] and r["changes"]["removed"] == []
    assert {n["id"] for n in r["definition"]["nodes"]} == {"s", "chk", "f", "e"}
    monkeypatch.setattr(llm, "chat", lambda conn, prompt, system="", **kw: '{"reply": "Блок читает текстовый файл.", "definition": null}')
    q = client.post(f"/api/processes/{pid}/assist", json={"message": "что делает блок?", "definition": SIMPLE}).json()
    assert q["definition"] is None and q["changes"] is None
