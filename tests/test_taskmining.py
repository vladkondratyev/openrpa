"""Модуль task mining: обезличивание на рабочем месте, журнал, k-анонимность, выгрузка, черновик процесса."""
import datetime as dt
import json
import os
import tempfile
import time

import pytest

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ.setdefault("RPA_DATABASE_URL", f"sqlite:///{_db.name}")
os.environ.setdefault("RPA_TOKEN", "test-token")
os.environ.setdefault("RPA_SECRET_KEY", "test-secret-key")

from gebrpa_taskmining.agent import Collector, Config, Journal, is_paused, pause, resume
from gebrpa_taskmining.privacy import Policy, mask_title, pseudonym, to_contract


def test_mask_modes():
    t = "Иванов Иван Иванович — Карточка клиента № 4517 от 29.11.2026"
    assert mask_title(t) == "<ФИО> — Карточка клиента № # от #"
    assert mask_title("Реестр платежей.xlsx - Excel", "strict") == "*.xlsx - Excel"
    assert mask_title("Реестр платежей.xlsx - Excel", "masked") == "Реестр платежей.xlsx - Excel"
    assert mask_title("https://lk.bank.ru/client/12345?id=9 — Chrome") == "lk.bank.ru — Chrome"
    assert mask_title(r"C:\Users\ivanova\Documents\x.docx", "strict") == r"C:\Users\*\Documents\*.docx"
    assert mask_title("Письмо от Анна Смирнова") == "Письмо от <ФИО>"
    assert mask_title("что угодно", "app_only") == ""


def test_pseudonym_is_stable_and_salted():
    a = pseudonym("CORP\\Ivanova", "s1")
    assert a == pseudonym("corp\\ivanova", "s1") and a != pseudonym("corp\\ivanova", "s2")
    assert a.startswith("u-") and "ivanova" not in a


def test_policy_excludes_and_work_hours():
    pol = Policy(include_apps=["excel*", "1cv8*", "chrome*"])
    assert pol.step("Telegram.exe", "Чат") is None
    assert pol.step("KeePass.exe", "База") is None
    assert pol.step("WINWORD.EXE", "Договор") is None  # не в списке разрешённых
    assert pol.step("chrome.exe", "Новая вкладка — Инкогнито") is None
    assert pol.step("EXCEL.EXE", "Реестр.xlsx") == {"app": "EXCEL.EXE", "title": "*.xlsx"}
    monday_9 = dt.datetime(2026, 11, 30, 9, 0)
    assert pol.in_work_time(monday_9) and not pol.in_work_time(monday_9.replace(hour=21))
    assert not pol.in_work_time(dt.datetime(2026, 11, 29, 12, 0))  # воскресенье


def test_contract_rejects_extra_and_raw_user():
    e = to_contract({"user": "u-0123456789abcdef", "ts": 1, "duration": 2, "app": "a", "title": "t", "keys": "secret"})
    assert set(e) == {"user", "ts", "duration", "app", "title"}
    with pytest.raises(ValueError):
        to_contract({"user": "ivanova", "ts": 1, "duration": 2})


def test_collector_pause_and_policy(tmp_path):
    seq = iter([("EXCEL.EXE", "a.xlsx")] * 3 + [("Telegram.exe", "Чат")] * 2 + [("EXCEL.EXE", "a.xlsx")] * 2)
    clock = iter(time.mktime(dt.datetime(2026, 11, 30, 10, 0, s * 2).timetuple()) for s in range(7))
    col = Collector("u-0123456789abcdef", Policy(), probe=lambda: next(seq), clock=lambda: next(clock))
    for _ in range(7):
        col.tick()
    col._close(col.last_seen)
    ev = col.flush()
    assert [(e["app"], e["title"], e["duration"]) for e in ev] == [("EXCEL.EXE", "*.xlsx", 6.0), ("EXCEL.EXE", "*.xlsx", 2.0)]
    pause(tmp_path, 1)
    assert is_paused(tmp_path)
    resume(tmp_path)
    assert not is_paused(tmp_path)


def test_journal_keeps_what_was_sent(tmp_path):
    j = Journal(tmp_path)
    j.add([{"user": "u-0123456789abcdef", "ts": 1, "duration": 3, "app": "x", "title": "y", "extra": 1}])
    assert j.pending()[0] == {"user": "u-0123456789abcdef", "ts": 1.0, "duration": 3.0, "app": "x", "title": "y"}
    j.mark_sent(j.pending())
    assert j.pending() == [] and [s for s, _ in j.recent()] == ["отправлено"]
    j.wipe()
    assert j.recent() == []


def test_config_random_salt(tmp_path):
    c = Config.create(tmp_path, "http://x", "t", None, Policy())
    assert c.data["salt_source"] == "random" and len(c.data["salt"]) == 64
    assert Config(tmp_path).user == c.user


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient

    from orchestrator.main import app

    with TestClient(app, headers={"Authorization": "Bearer test-token"}) as c:
        yield c


def _ev(user, title, t, app="1cv8.exe", d=30):
    return {"user": user, "ts": t, "duration": d, "app": app, "title": title}


def test_k_anonymity_export_draft_forget(client, monkeypatch):
    monkeypatch.setenv("RPA_DISCOVERY_K", "2")
    client.delete("/api/discovery/events")
    t = time.time() - 3600
    a, b = "u-aaaaaaaaaaaaaaaa", "u-bbbbbbbbbbbbbbbb"
    ev = [_ev(a, "Платёжное поручение № #", t), _ev(b, "Платёжное поручение № #", t),
          _ev(a, "Карточка ООО Ромашка", t + 40)]
    assert client.post("/api/discovery/events", json={"events": ev}).status_code == 200
    xes = client.get("/api/discovery/export?fmt=xes&days=1")
    assert xes.status_code == 200 and "Платёжное поручение" in xes.text
    assert "Ромашка" not in xes.text and "(окно скрыто)" in xes.text and a not in xes.text
    csv_ = client.get("/api/discovery/export?fmt=csv&days=1").text
    assert csv_.startswith("case_id,activity") and "Ромашка" not in csv_
    an = client.get("/api/discovery/analysis?days=1").json()
    assert an["hidden_titles"] == 1 and an["k"] == 2
    r = client.post("/api/discovery/draft", json={"name": "Черновик из майнинга", "avg_seconds": 300,
                                                   "steps": [{"app": "OUTLOOK.EXE", "title": "Входящие"},
                                                             {"app": "1cv8.exe", "title": "Платёжное поручение № #"}]})
    assert r.status_code == 201
    proc = client.get(f"/api/processes/{r.json()['id']}").json()
    types = [n["type"] for n in proc["definition"]["nodes"]]
    assert types == ["core.start", "core.log", "core.log", "core.end"] and proc["minutes_saved"] == 5
    assert "1С" in json.dumps(proc["definition"], ensure_ascii=False)
    monkeypatch.setenv("RPA_DISCOVERY_TOKEN", "tm-only")
    tm = {"Authorization": "Bearer tm-only"}
    assert client.post("/api/discovery/events", json={"events": [_ev(b, "x", t)]}, headers=tm).status_code == 200
    assert client.post("/api/agent/claim", json={}, headers=tm).status_code == 401  # задачи роботов этим токеном не забрать
    assert client.get("/api/discovery/analysis", headers=tm).status_code == 401
    assert client.post("/api/discovery/forget", json={"user": "ivanova"}, headers=tm).status_code == 422
    assert client.post("/api/discovery/forget", json={"user": a}, headers=tm).json()["deleted"] == 2
