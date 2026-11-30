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
    assert mask_title("Выписка от ООО «Вектор» — Outlook") == "Выписка от ООО «*» — Outlook"
    assert mask_title('Договор с АО "Гранит" и ИП Соколова А.В.') == 'Договор с АО «*» и ИП <ФИО>'
    assert mask_title("Карточка контрагента — 1С") == "Карточка контрагента — 1С"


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
    assert types == ["core.start", "email.read", "desktop.activate", "core.end"] and proc["minutes_saved"] == 5
    assert client.get("/api/discovery/impact").json()[0]["before_hours"] == 0
    monkeypatch.setenv("RPA_DISCOVERY_TOKEN", "tm-only")
    tm = {"Authorization": "Bearer tm-only"}
    assert client.post("/api/discovery/events", json={"events": [_ev(b, "x", t)]}, headers=tm).status_code == 200
    assert client.post("/api/agent/claim", json={}, headers=tm).status_code == 401  # задачи роботов этим токеном не забрать
    assert client.get("/api/discovery/analysis", headers=tm).status_code == 401
    assert client.post("/api/discovery/forget", json={"user": "ivanova"}, headers=tm).status_code == 422
    assert client.post("/api/discovery/forget", json={"user": a}, headers=tm).json()["deleted"] == 2


# ---------------------------------------------------------------- 1.1: действия, варианты, черновик, эффект
def test_actions_clean_and_watcher():
    from gebrpa_taskmining.actions import ActionWatcher, clean

    assert clean("button", "Провести № 45", "strict") == {"role": "button", "name": "Провести № #"}
    assert clean("listitem", "ООО Ромашка 7707083893", "strict") == {"role": "listitem", "name": ""}  # данные — без подписи
    assert clean("secret", "Пароль", "strict") is None
    assert clean("button", "Провести", "app_only") == {"role": "button", "name": ""}

    class Probe:
        def __init__(self):
            self.states = iter([False, True, True, False, True, False, True])
            self.els = iter([("button", "Провести"), ("secret", ""), ("edit", "Сумма")])

        def pressed(self):
            return next(self.states)

        def cursor(self):
            return 1, 2

        def element_at(self, x, y):
            return next(self.els)

    out = []
    clock = iter(range(0, 100, 5))
    w = ActionWatcher(Probe(), Policy(), current=lambda: ("1cv8.exe", "Платёжное поручение"), emit=out.append,
                      clock=lambda: next(clock))
    for _ in range(7):
        w.poll()
    assert [(e["role"], e["name"]) for e in out] == [("button", "Провести"), ("edit", "Сумма")]  # пароль пропущен
    assert all(e["kind"] == "action" and e["app"] == "1cv8.exe" for e in out)


def test_contract_actions():
    e = to_contract({"user": "u-0123456789abcdef", "ts": 1, "duration": 0, "app": "a", "title": "t",
                     "kind": "action", "role": "button", "name": "Провести", "value": "secret"})
    assert e["kind"] == "action" and e["name"] == "Провести" and "value" not in e
    with pytest.raises(ValueError):
        to_contract({"user": "u-0123456789abcdef", "ts": 1, "duration": 0, "kind": "action", "role": "keystroke"})


def test_managed_policy(tmp_path, monkeypatch):
    pol = tmp_path / "policy.json"
    pol.write_text(json.dumps({"server": "https://rpa.bank", "token": "t", "salt": "org", "actions": True,
                               "policy": {"title_mode": "app_only", "include_apps": ["excel*"]}}))
    monkeypatch.setenv("GEBRPA_TM_POLICY", str(pol))
    c = Config(tmp_path / "user")
    assert c.managed and c.data["server"] == "https://rpa.bank" and c.data["salt_source"] == "organization"
    assert c.policy.title_mode == "app_only" and c.data["actions"] is True
    c.data["policy"] = {"title_mode": "masked"}  # пользователь попробовал ослабить
    c.save()
    assert Config(tmp_path / "user").policy.title_mode == "app_only"  # политика организации главнее


def test_autostart_files(tmp_path, monkeypatch):
    import sys as _sys

    from gebrpa_taskmining import autostart

    monkeypatch.setattr(_sys, "platform", "darwin")
    msg = autostart.autostart("install", tmp_path / "agent", home=tmp_path, dry=True)
    plist = (tmp_path / "Library/LaunchAgents/ru.gebrpa.taskmining.plist").read_text()
    assert "Установлен" in msg or "установлен" in msg
    assert "<string>run</string>" in plist and "WorkingDirectory" in plist
    autostart.autostart("remove", tmp_path / "agent", home=tmp_path, dry=True)
    assert not (tmp_path / "Library/LaunchAgents/ru.gebrpa.taskmining.plist").exists()
    monkeypatch.setattr(_sys, "platform", "linux")
    autostart.autostart("install", tmp_path / "agent", home=tmp_path, dry=True)
    assert "ExecStart=" in (tmp_path / ".config/systemd/user/gebrpa-taskmining.service").read_text()


def _chain_events(user, t0, reps, chain, extra_every=0):
    ev, t = [], t0
    for r in range(reps):
        for k, (app, title, role, name) in enumerate(chain):
            if role:
                ev.append({"user": user, "ts": t, "duration": 0, "app": app, "title": title, "kind": "action",
                           "role": role, "name": name})
                t += 3
            else:
                ev.append({"user": user, "ts": t, "duration": 30, "app": app, "title": title})
                t += 30
            if extra_every and r % extra_every == 0 and k == 1:
                ev.append({"user": user, "ts": t, "duration": 20, "app": "chrome.exe", "title": "lk.bank.ru — Банк"})
                t += 20
        t += 60
    return ev


CHAIN = [("OUTLOOK.EXE", "Входящие — Outlook", "", ""), ("1cv8.exe", "Платёжное поручение № # — 1С", "", ""),
         ("1cv8.exe", "Платёжное поручение № # — 1С", "edit", "Сумма"),
         ("1cv8.exe", "Платёжное поручение № # — 1С", "button", "Провести"), ("EXCEL.EXE", "*.xlsx - Excel", "", "")]


def test_actions_analysis_variants_draft_impact(client, monkeypatch):
    from rpa_engine.runner import validate

    monkeypatch.setenv("RPA_DISCOVERY_K", "2")
    client.delete("/api/discovery/events")
    t0 = time.time() - 2 * 86400
    ev = []
    for u in ("u-aaaaaaaaaaaaaaaa", "u-bbbbbbbbbbbbbbbb"):
        ev += _chain_events(u, t0, 12, CHAIN, extra_every=3)
    assert client.post("/api/discovery/events", json={"events": ev}).status_code == 200
    a = client.get("/api/discovery/analysis?days=7&min_count=5").json()
    assert a["actions"] > 0
    top = a["sequences"][0]
    keys = [(s["app"], s["role"], s["name"]) for s in top["steps"]]
    assert ("1cv8.exe", "button", "Провести") in keys and ("1cv8.exe", "edit", "Сумма") in keys
    assert 0 < top["automatability"]["score"] <= 100 and top["automatability"]["reasons"]
    assert any("кнопка «Провести»" in n["label"] for n in a["map"]["nodes"])
    v = client.post("/api/discovery/variants", json={"steps": [{"app": c[0], "title": c[1], "role": c[2], "name": c[3]} for c in CHAIN]}).json()
    assert v["instances"] >= 20 and v["variants"] >= 2
    assert any(r["main"] for r in v["rows"]) and any(r["extra"] for r in v["rows"])  # вариант с заходом в банк-клиент
    steps = [{"app": c[0], "title": c[1], "role": c[2], "name": c[3]} for c in CHAIN] + \
            [{"app": "chrome.exe", "title": "lk.bank.ru — Банк-клиент", "role": "", "name": ""},
             {"app": "chrome.exe", "title": "lk.bank.ru — Банк-клиент", "role": "button", "name": "Отправить"}]
    r = client.post("/api/discovery/draft", json={"name": "Платежи из почты", "steps": steps, "hours_per_month": 12,
                                                  "count_per_day": 6, "avg_seconds": 150}).json()
    d = client.get(f"/api/processes/{r['id']}").json()["definition"]
    types = [n["type"] for n in d["nodes"]]
    assert types == ["core.start", "email.read", "desktop.activate", "desktop.set_text", "desktop.click",
                     "excel.open", "excel.read_table", "web.open", "web.click", "core.end"], types
    assert validate(d) == []
    sel = {n["type"]: n["params"] for n in d["nodes"]}
    assert sel["desktop.click"]["selector"] == "app=1cv8; role=button; name=Провести"
    assert sel["web.open"]["url"] == "https://lk.bank.ru" and sel["web.click"]["selector"] == 'role=button[name="Отправить"]'
    assert {v["name"] for v in d["variables"]} >= {"почтовый_сервер", "файл_excel"}
    assert "secret('mail_password')" in sel["email.read"]["password"]
    imp = client.get("/api/discovery/impact").json()
    row = next(x for x in imp if x["process_id"] == r["id"])
    assert row["before_hours"] == 12 and row["runs"] == 0 and row["after_hours"] is None


def test_draft_ai(client, monkeypatch):
    from orchestrator import api_extra

    seen = {}

    def fake(conn, prompt):
        seen["prompt"] = prompt
        return {"name": "Из ИИ", "definition": {"nodes": [{"id": "s", "type": "core.start", "params": {}},
                                                          {"id": "e", "type": "core.end", "params": {}}],
                                                "edges": [{"source": "s", "sourceHandle": "out", "target": "e"}]}}

    monkeypatch.setattr(api_extra, "generate_process", fake)
    monkeypatch.setattr(api_extra, "_conn", lambda db, name, provider="": {"provider": "test"})
    r = client.post("/api/discovery/draft", json={"name": "Из ИИ", "ai": True, "count_per_day": 4,
                                                  "steps": [{"app": "1cv8.exe", "title": "", "role": "button", "name": "Провести"}]})
    assert r.status_code == 201 and "кнопка «Провести»" in seen["prompt"] and "4" in seen["prompt"]
