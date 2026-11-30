"""Сквозной прогон КАЖДОГО шаблона из templates/ на тестовых данных.

Внешний мир подменён «стендом»: ЦБ РФ, ЕГРЮЛ, Telegram, Yandex Cloud (YandexGPT, Vision,
SpeechKit, Переводчик, Трекер, Мессенджер, Диск, Object Storage), 1С OData, CRM, почта
IMAP/SMTP, SQL (SQLite), очереди оркестратора и модели ИИ. Excel, CSV, Word, PDF, XML,
файлы, выражения и логика графа выполняются по-настоящему. Экранные блоки (web, desktop,
vision) — заглушки: им нужен живой экран.

Новый шаблон без сценария здесь — падение теста: так шаблоны не устаревают молча.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import smtplib
import sys
import imaplib
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import httpx
import openpyxl
import pytest

from rpa_engine import Context, banking, ocr, run_process
from rpa_engine.registry import get_block

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = sorted((ROOT / "templates").glob("*/*.json"))
YA_KEY = "AQVNfakefakefakefakefakefakefakefake12"
TODAY = dt.date.today()


# ================================================================ помощники для данных
def valid_account(bik: str, prefix: str = "40702810") -> str:
    """Счёт с правильным ключом для БИК (ключ — 9-я цифра)."""
    for tail in range(1, 10_000):
        base = f"{prefix}0{tail:011d}"
        for d in "0123456789":
            acc = base[:8] + d + base[9:]
            if banking.check_account(acc, bik):
                return acc
    raise AssertionError("не подобрать счёт")


BIK = "044525225"
ACC_OK = valid_account(BIK)
ACC_OK2 = valid_account(BIK, "40817810")
ACC_BAD = ACC_OK[:8] + str((int(ACC_OK[8]) + 1) % 10) + ACC_OK[9:]
INN_OK, INN_OK2, INN_FL, INN_BAD = "7707083893", "7736207543", "500100732259", "7707083894"


def write_xlsx(path: Path, sheet: str, rows: List[Dict[str, Any]]) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    keys = list(rows[0].keys())
    ws.append(keys)
    for r in rows:
        ws.append([r.get(k) for k in keys])
    wb.save(path)
    return path


def read_xlsx(path: Path, sheet: str) -> List[List[Any]]:
    wb = openpyxl.load_workbook(path)
    return [list(r) for r in wb[sheet].iter_rows(values_only=True)]


def write_csv(path: Path, rows: List[Dict[str, Any]], delim: str = ";") -> Path:
    keys = list(rows[0].keys())
    lines = [delim.join(keys)] + [delim.join(str(r[k]) for k in keys) for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return path


def statement_1c(path: Path, account: str, docs: List[Dict[str, Any]]) -> Path:
    path.write_bytes(banking.build_1c_payments(docs, account).encode("cp1251"))
    return path


def make_pdf(path: Path, text: str) -> Path:
    """Минимальный PDF с текстовым слоем (кириллица через ToUnicode) — для pypdf."""
    chars = sorted(set(text.replace("\n", "")))
    assert len(chars) < 250
    code = {c: i + 1 for i, c in enumerate(chars)}
    lines = text.split("\n")
    stream = "BT /F1 11 Tf 40 800 Td 14 TL\n" + "".join(
        "<" + "".join(f"{code[c]:02X}" for c in ln) + "> Tj T*\n" for ln in lines) + "ET"
    bf = []
    for i in range(0, len(chars), 90):
        part = chars[i:i + 90]
        bf.append(f"{len(part)} beginbfchar\n" + "\n".join(f"<{code[c]:02X}> <{ord(c):04X}>" for c in part)
                  + "\nendbfchar")
    cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /T def "
            "1 begincodespacerange <00> <FF> endcodespacerange\n" + "\n".join(bf) +
            "\nendcmap CMapName currentdict /CMap defineresource pop end end")
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> "
            "/Contents 5 0 R >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode 6 0 R >>",
            f"<< /Length {len(stream.encode())} >>\nstream\n{stream}\nendstream",
            f"<< /Length {len(cmap.encode())} >>\nstream\n{cmap}\nendstream"]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)
    return path


def make_docx(path: Path, paragraphs: List[str]) -> Path:
    import docx

    d = docx.Document()
    for p in paragraphs:
        d.add_paragraph(p)
    d.save(path)
    return path


def mail(subject: str, text: str, sender: str = "client@mail.ru",
         attachments: Tuple[Tuple[str, bytes], ...] = ()) -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, "robot@bank.ru", subject
    m["Date"] = "Sat, 28 Nov 2026 10:00:00 +0300"
    m.set_content(text)
    for name, data in attachments:
        m.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    return m.as_bytes()


# ================================================================ стенд
class World:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.http_log: List[Tuple[str, str]] = []
        self.telegram: List[str] = []
        self.tracker: List[Dict[str, Any]] = []
        self.messenger: List[str] = []
        self.disk: List[str] = []
        self.s3: List[str] = []
        self.crm: List[Any] = []
        self.onec_created: List[Dict[str, Any]] = []
        self.onec_rows: List[Dict[str, Any]] = []
        self.inbox: List[bytes] = []
        self.sent: List[EmailMessage] = []
        self.queues: Dict[str, List[Dict[str, Any]]] = {}
        self.finished: List[Tuple[int, str, Dict[str, Any]]] = []
        self.ui_calls: List[str] = []
        self.web_table: List[Dict[str, Any]] = []
        self.ocr_text = ""
        self.egrul: Dict[str, List[Dict[str, Any]]] = {}
        self.key_rates = [(TODAY - dt.timedelta(days=40), 21.0), (TODAY, 19.0)]
        self.sites = {"ok.example": 200, "down.example": 503}
        self.api_items = [{"id": i, "name": f"Сделка {i}"} for i in range(1, 6)]
        self.db_url = f"sqlite:///{tmp / 'abs.db'}"
        self.tasks: List[Dict[str, Any]] = []
        self.task_answers: List[Tuple[str, Dict[str, Any], str]] = []
        self.focus: Dict[str, Any] = {}
        self.crm_checks: List[Any] = []
        self._ids = 0

    # ---------- HTTP ----------
    def handle(self, request: httpx.Request) -> httpx.Response:
        url, host, path = str(request.url), request.url.host, request.url.path
        self.http_log.append((request.method, url))
        body = request.read()

        def js() -> Any:
            return json.loads(body or b"{}")

        def ok(data: Any = None, status: int = 200) -> httpx.Response:
            return httpx.Response(status, json={} if data is None else data)

        if host == "www.cbr.ru" and "XML_daily" in path:
            xml = (f'<?xml version="1.0" encoding="windows-1251"?><ValCurs Date="{TODAY:%d.%m.%Y}" name="Foreign">'
                   '<Valute><NumCode>840</NumCode><CharCode>USD</CharCode><Nominal>1</Nominal><Name>Доллар</Name>'
                   '<Value>92,50</Value></Valute><Valute><NumCode>978</NumCode><CharCode>EUR</CharCode>'
                   '<Nominal>1</Nominal><Name>Евро</Name><Value>100,10</Value></Valute><Valute><NumCode>156'
                   '</NumCode><CharCode>CNY</CharCode><Nominal>10</Nominal><Name>Юань</Name><Value>127,00</Value>'
                   '</Valute></ValCurs>')
            return httpx.Response(200, content=xml.encode("cp1251"))
        if host == "www.cbr.ru" and "DailyInfo" in path:
            krs = "".join(f"<KR><DT>{d.isoformat()}T00:00:00+03:00</DT><Rate>{r}</Rate></KR>" for d, r in self.key_rates)
            return httpx.Response(200, content=(
                '<?xml version="1.0"?><soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
                f'<soap:Body><KeyRateXMLResponse xmlns="http://web.cbr.ru/"><KeyRateXMLResult><KeyRate>{krs}'
                '</KeyRate></KeyRateXMLResult></KeyRateXMLResponse></soap:Body></soap:Envelope>').encode())
        if host == "egrul.nalog.ru":
            if request.method == "POST":
                q = httpx.QueryParams(body.decode())["query"]
                return ok({"t": q})
            return ok({"rows": self.egrul.get(path.rsplit("/", 1)[-1], [])})
        if host == "api.telegram.org":
            if path.endswith("sendMessage"):
                self.telegram.append(js()["text"])
            else:
                self.telegram.append("[файл] " + body.decode("utf-8", "ignore"))
            return ok({"ok": True})
        if host == "llm.api.cloud.yandex.net":
            assert request.headers["Authorization"] == f"Api-Key {YA_KEY}", request.headers["Authorization"]
            data = js()
            assert data["modelUri"].startswith("gpt://b1gfolder/"), data["modelUri"]
            return ok({"result": {"alternatives": [{"message": {"role": "assistant",
                                                                "text": self.llm(data["messages"][-1]["text"])}}]}})
        if host == "llm.fake":
            prompt = js()["messages"][-1]["content"]
            return ok({"choices": [{"message": {"content": self.llm(prompt if isinstance(prompt, str) else "")}}]})
        if host == "ocr.api.cloud.yandex.net":
            assert request.headers["Authorization"] == f"Api-Key {YA_KEY}"
            ents = [{"name": k, "text": v} for k, v in {
                "number": "4509 235857", "surname": "ИВАНОВ", "name": "ИВАН", "middle_name": "ИВАНОВИЧ",
                "birth_date": "01.02.1985", "gender": "МУЖ", "birth_place": "Г. МОСКВА",
                "issued_by": "ОТДЕЛОМ УФМС", "issue_date": "10.03.2015", "subdivision": "770-001"}.items()]
            return ok({"result": {"textAnnotation": {"width": 100, "height": 100, "blocks": [], "entities": ents,
                                                     "fullText": "ПАСПОРТ РОССИЙСКАЯ ФЕДЕРАЦИЯ"}}})
        if host == "translate.api.cloud.yandex.net":
            return ok({"translations": [{"text": "ПЕРЕВОД: " + js()["texts"][0]}]})
        if host == "stt.api.cloud.yandex.net":
            return ok({"result": "здравствуйте заблокируйте мою карту я её потерял"})
        if host == "api.tracker.yandex.net":
            self.tracker.append(js())
            return ok({"key": f"{js()['queue']}-{len(self.tracker)}"}, 201)
        if host == "botapi.messenger.yandex.net":
            self.messenger.append(js()["text"])
            return ok({"ok": True})
        if host == "cloud-api.yandex.net":
            if path.endswith("/upload"):
                self.disk.append(request.url.params["path"])
                return ok({"href": "https://uploader.fake/put"})
            return ok({"public_url": "https://disk.yandex.ru/d/x"})
        if host == "uploader.fake":
            return httpx.Response(201)
        if host == "storage.yandexcloud.net":
            self.s3.append(path)
            return httpx.Response(200, headers={"ETag": '"x"'})
        if host == "1c-srv":
            if request.method == "GET":
                return ok({"value": self.onec_rows})
            self.onec_created.append(js())
            return ok({"Ref_Key": "guid-1"}, 201)
        if host == "focus-api.kontur.ru":
            inn = request.url.params.get("inn")
            return ok([self.focus[inn]] if inn in self.focus else [])
        if host == "crm.bank.local" and path.endswith("/check"):
            self.crm_checks.append(js())
            return ok({"ok": True})
        if host == "crm.bank.local":
            self.crm.append(js())
            return ok({"id": len(self.crm)}, 201)
        if host in self.sites:
            return httpx.Response(self.sites[host], text="ok")
        if host == "no-route.example":
            raise httpx.ConnectError("нет маршрута")
        if host == "api.example":
            page, limit = int(request.url.params["page"]), int(request.url.params["limit"])
            assert request.headers["Authorization"] == "Bearer api-secret"
            return ok({"items": self.api_items[(page - 1) * limit: page * limit]})
        raise AssertionError(f"Стенд: неожиданный запрос {request.method} {url}")

    # ---------- модель ИИ ----------
    def llm(self, prompt: str) -> str:
        if "Отнеси текст к одной категории" in prompt:
            text = prompt.rsplit("Текст:", 1)[-1].lower()
            return "блокировка карты" if "карт" in text else "другое"
        if "Извлеки поля" in prompt:
            return json.dumps({"фио": "Иванов Иван Иванович", "инн": INN_FL, "доход": 150000, "сумма": 1000000,
                               "срок": 36, "телефон": "+79990000000"}, ensure_ascii=False)
        if "Перескажи кратко" in prompt:
            return "1. Главное\n2. Сроки\n3. Суммы"
        if "Обращение клиента" in prompt:
            return "Здравствуйте! Мы разберёмся. Служба заботы о клиентах"
        return "ок"

    # ---------- очереди оркестратора ----------
    def queue_add(self, name: str, payload: List[Dict[str, Any]]) -> int:
        q = self.queues.setdefault(name, [])
        for p in payload:
            self._ids += 1
            q.append(dict(p, id=self._ids))
        return len(payload)

    def queue_next(self, name: str) -> Any:
        q = self.queues.get(name) or []
        return q.pop(0) if q else None

    def queue_finish(self, item_id: int, status: str, **kw: Any) -> None:
        self.finished.append((item_id, status, kw))

    def run_process(self, *a: Any, **kw: Any) -> Dict[str, Any]:
        return {"status": "success"}

    # ---------- задачи сотрудникам: решения берутся из task_answers по порядку ----------
    def task_create(self, task: Dict[str, Any]) -> int:
        self.tasks.append(task)
        return len(self.tasks)

    def task_get(self, task_id: int) -> Dict[str, Any]:
        task = self.tasks[task_id - 1]
        decision, values, comment = (self.task_answers.pop(0) if self.task_answers
                                     else (task["decisions"][0], {}, ""))
        return {"id": task_id, "status": "done", "decision": decision, "values": {**task["data"], **values},
                "user": "оператор", "comment": comment, "data": task["data"]}

    def task_cancel(self, task_id: int) -> Dict[str, Any]:
        return {"id": task_id, "status": "expired"}


class FakeIMAP:
    world: World

    def __init__(self, *a: Any, **kw: Any) -> None:
        pass

    def starttls(self, *a: Any) -> None: ...
    def login(self, *a: Any) -> None: ...
    def select(self, *a: Any) -> Tuple[str, list]: return "OK", [b"1"]
    def expunge(self) -> None: ...
    def logout(self) -> None: ...

    def uid(self, cmd: str, *args: Any) -> Tuple[str, list]:
        if cmd == "SEARCH":
            return "OK", [" ".join(str(i + 1) for i in range(len(self.world.inbox))).encode()]
        if cmd == "FETCH":
            raw = self.world.inbox[int(args[0]) - 1]
            return "OK", [(b"1 (BODY[] {%d}" % len(raw), raw), b")"]
        return "OK", [b""]


class FakeSMTP:
    world: World

    def __init__(self, *a: Any, **kw: Any) -> None: ...
    def starttls(self, *a: Any, **kw: Any) -> None: ...
    def login(self, *a: Any) -> None: ...
    def quit(self) -> None: ...

    def send_message(self, msg: EmailMessage) -> None:
        self.world.sent.append(msg)


UI_RESULTS = {"desktop.get_text": "15", "web.get_text": "текст", "vision.ocr": "текст"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.mp = monkeypatch
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, req: w.handle(req))
    FakeIMAP.world = FakeSMTP.world = w
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    monkeypatch.setattr(imaplib, "IMAP4", FakeIMAP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr("time.sleep", lambda s: None)
    # SQL: любые подключения процессов → SQLite стенда
    from sqlalchemy import create_engine

    from rpa_engine.blocks import data as data_blocks
    engine = create_engine(w.db_url, future=True)
    monkeypatch.setattr(data_blocks, "_engine", lambda ctx, p: engine)
    # OCR Tesseract → текст «скана» из стенда (Yandex Vision идёт через HTTP-стенд)
    real_recognize = ocr.recognize

    def recognize(image, engine_="tesseract", *a, **kw):
        if engine_ == "tesseract":
            return {"text": w.ocr_text, "words": [], "entities": {}}
        return real_recognize(image, engine_, *a, **kw)
    monkeypatch.setattr(ocr, "recognize", recognize)
    # экранные блоки — заглушки
    from rpa_engine import catalog
    for b in catalog():
        if b["type"].split(".")[0] in ("web", "desktop", "vision"):
            bdef = get_block(b["type"])
            outs = [o["name"] for o in b["outputs"]]

            def stub(ctx, p, _t=b["type"], _outs=outs):
                w.ui_calls.append(_t)
                if p.get("result"):
                    ctx.vars[p["result"]] = w.web_table if _t == "web.extract_table" else UI_RESULTS.get(_t, True)
                return _outs[0] if _outs and _outs[0] != "out" else None
            monkeypatch.setattr(bdef, "func", stub)
    yield w
    engine.dispose()


def run_template(w: World, slug: str, inputs: Dict[str, Any], secrets: Dict[str, str] = None):
    path = next(p for p in TEMPLATES if p.stem == slug)
    definition = json.loads(path.read_text(encoding="utf-8"))["definition"]
    logs: List[Tuple[str, str]] = []
    base_secrets = {s: "secret-" + s for s in ("telegram_bot", "yandex_oauth", "yandex_bot", "imap_password",
                                               "smtp_password", "onec_password", "abs_db_password", "crm_token",
                                               "scoring_db_password", "dwh_password", "yandex_s3_secret",
                                               "portal_password", "api_token", "kontur_focus_key", "token_pin")}
    base_secrets["api_token"] = "api-secret"
    ctx = Context(log=lambda lvl, msg, node: logs.append((lvl, f"{node}: {msg}")), secrets={**base_secrets, **(secrets or {})},
                  orchestrator=w, config={"ai": {
                      "llm": {"name": "llm", "provider": "openai", "base_url": "http://llm.fake/v1", "model": "m",
                              "is_default": True},
                      "yandex": {"name": "yandex", "provider": "yandexgpt", "api_key": YA_KEY,
                                 "folder_id": "b1gfolder"}}})
    res = run_process(definition, inputs, ctx)
    assert res.status == "success", f"{slug}: {res.error}\n" + "\n".join(m for _, m in logs[-15:])
    return res, ctx, logs


def sql(w: World, *statements: str, rows: Dict[str, List[tuple]] = None) -> None:
    import sqlite3

    con = sqlite3.connect(w.db_url.replace("sqlite:///", ""))
    for s in statements:
        con.execute(s)
    for table, values in (rows or {}).items():
        for v in values:
            con.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(v))})", v)
    con.commit()
    con.close()


# ================================================================ сценарии
SCENARIOS: Dict[str, Callable[[World, Path], None]] = {}


def scenario(slug: str):
    def deco(fn):
        SCENARIOS[slug] = fn
        return fn
    return deco


# ---------------------------------------------------------------- банк
@scenario("cbr_rates_daily")
def _(w, d):
    run_template(w, "cbr_rates_daily", {"журнал": str(d / "курсы.xlsx"), "чат": "1"})
    assert read_xlsx(d / "курсы.xlsx", "Курсы")[0][1:] == [92.5, 100.1, 12.7]
    assert "USD 92.5" in w.telegram[0]


@scenario("key_rate_monitor")
def _(w, d):
    res, ctx, _ = run_template(w, "key_rate_monitor", {"чат": "0/0/1", "организация": "org"})
    assert ctx.vars["изменилась"] and "21.0% → 19.0%" in w.messenger[0]
    assert w.tracker[0]["queue"] == "ALM"
    w.key_rates = [(TODAY - dt.timedelta(days=20), 19.0)]
    w.messenger.clear()
    run_template(w, "key_rate_monitor", {"чат": "0/0/1", "организация": "org"})
    assert not w.messenger


DOCS = [
    {"Номер": "1", "Сумма": 1500.0, "Получатель": "ООО Ромашка", "ПолучательИНН": INN_OK, "ПолучательСчет": ACC_OK,
     "Плательщик": "АО Банк", "НазначениеПлатежа": "Оплата по договору 1"},
    {"Номер": "2", "Сумма": 250000.0, "Получатель": "ООО Ромашка", "ПолучательИНН": INN_OK, "ПолучательСчет": ACC_OK,
     "Плательщик": "АО Банк", "НазначениеПлатежа": "Предоставление займа по договору 7"},
    {"Номер": "3", "Сумма": 400000.0, "Получатель": "ООО Ромашка", "ПолучательИНН": INN_OK, "ПолучательСчет": ACC_OK,
     "Плательщик": "АО Банк", "НазначениеПлатежа": "Оплата услуг"},
    {"Номер": "4", "Сумма": 900000.0, "Получатель": "ИП Петров", "ПолучательИНН": INN_FL, "ПолучательСчет": ACC_OK2,
     "Плательщик": "АО Банк", "НазначениеПлатежа": "Оплата оборудования"},
]


@scenario("statement_1c_registry")
def _(w, d):
    st = statement_1c(d / "kl_to_1c.txt", ACC_OK2, DOCS)
    res, _, _ = run_template(w, "statement_1c_registry", {"файл_выписки": str(st), "отчёт": str(d / "р.xlsx")})
    assert len(read_xlsx(d / "р.xlsx", "Операции")) == 5
    assert res.outputs["обороты"][0]["Получатель"] == "ИП Петров"


@scenario("payments_reconciliation")
def _(w, d):
    st = statement_1c(d / "kl_to_1c.txt", ACC_OK2, DOCS[:3])
    w.onec_rows = [{"Number": "1", "СуммаДокумента": 1500.0}, {"Number": "2", "СуммаДокумента": 250001.0},
                   {"Number": "9", "СуммаДокумента": 10.0}]
    res, _, _ = run_template(w, "payments_reconciliation", {"выписка": str(st), "odata_1c": "http://1c-srv/odata",
                                                             "отчёт": str(d / "с.xlsx"), "бухгалтер": "b@bank.ru"})
    rec = res.outputs["сверка"]
    assert [len(rec[k]) for k in ("matched", "mismatched", "only_left", "only_right")] == [1, 1, 1, 1]
    assert w.sent and w.sent[0].get_payload()[1].get_filename() == "с.xlsx"


@scenario("counterparty_egrul_check")
def _(w, d):
    f = write_xlsx(d / "к.xlsx", "Лист1", [{"ИНН": INN_OK}, {"ИНН": INN_OK2}, {"ИНН": INN_BAD}])
    w.egrul = {INN_OK: [{"n": "ПАО СБЕРБАНК", "i": INN_OK, "o": "1027700132195", "g": "Греф Г.О."}]}
    run_template(w, "counterparty_egrul_check", {"файл": str(f)})
    rows = read_xlsx(f, "Проверка")
    assert [r[4] for r in rows] == ["действует", "не найден в ЕГРЮЛ", "неверная контрольная сумма ИНН"]


@scenario("aml_screening_115fz")
def _(w, d):
    sql(w, "CREATE TABLE clients (client_id INT, full_name TEXT, inn TEXT, active INT)",
        rows={"clients": [(1, "Иванов Иван Иванович", INN_FL, 1), (2, "ООО Ромашка", INN_OK, 1)]})
    lst = write_csv(d / "перечень.csv", [{"ФИО": "ИВАНОВ ИВАН ИВАНОВИЧ", "ИНН": ""}, {"ФИО": "Сидоров", "ИНН": "1"}])
    res, _, _ = run_template(w, "aml_screening_115fz", {"перечень": str(lst), "организация": "org"})
    assert len(res.outputs["совпадения"]) == 1 and len(w.queues["Комплаенс: совпадения"]) == 1
    assert w.tracker[0]["queue"] == "AML"


@scenario("passport_onboarding")
def _(w, d):
    w.inbox = [mail("паспорт клиента", "во вложении", attachments=(("скан.jpg", b"\xff\xd8\xff\xe0fakejpeg"),))]
    import rpa_engine.blocks.email_ as email_blocks  # noqa: F401
    defin = json.loads(next(p for p in TEMPLATES if p.stem == "passport_onboarding").read_text())["definition"]
    mail_node = next(n for n in defin["nodes"] if n["id"] == "mail")
    assert mail_node["params"]["attachments_dir"]
    # каталог вложений в шаблоне — Windows-путь; на стенде подменяем его через входную переменную не выйдет,
    # поэтому проверяем шаблон с перенаправленной папкой
    defin_path = d / "passport.json"
    mail_node["params"]["attachments_dir"] = str(d / "входящие")
    defin_path.write_text(json.dumps(defin, ensure_ascii=False))
    ctx = Context(secrets={"imap_password": "x", "crm_token": "t"}, orchestrator=w, config={"ai": {
        "yandex": {"name": "yandex", "provider": "yandexgpt", "api_key": YA_KEY, "folder_id": "b1gfolder"}}})
    res = run_process(defin, {"crm": "https://crm.bank.local"}, ctx)
    assert res.status == "success", res.error
    assert w.crm and w.crm[0]["surname"] == "Иванов" and w.crm[0]["series_number"] == "4509235857"


@scenario("fns_decisions_queue")
def _(w, d):
    xml = ('<?xml version="1.0" encoding="utf-8"?><Файл><Документ><РешПриост НомРешПриост="123-45" '
           f'ДатаРешПриост="25.11.2026"><СвНП><НПЮЛ ИННЮЛ="{INN_OK}"/></СвНП></РешПриост></Документ></Файл>')
    w.inbox = [mail("Решение", "см. вложение", "fns@nalog.ru", (("RPO_1.xml", xml.encode()),))]
    defin = json.loads(next(p for p in TEMPLATES if p.stem == "fns_decisions_queue").read_text())["definition"]
    next(n for n in defin["nodes"] if n["id"] == "mail")["params"]["attachments_dir"] = str(d / "фнс")
    res = run_process(defin, {}, Context(secrets={"imap_password": "x"}, orchestrator=w))
    assert res.status == "success", res.error
    item = w.queues["Решения ФНС"][0]
    assert item["data"]["ИНН"] == INN_OK and item["data"]["номер"] == "123-45" and item["priority"] == 100


@scenario("abs_citrix_payments")
def _(w, d):
    w.queue_add("Платежи в АБС", [{"data": {"счёт": ACC_OK, "бик": BIK, "сумма": 100.5, "назначение": "x"}},
                                  {"data": {"счёт": ACC_OK, "бик": BIK, "сумма": 7.0, "назначение": "y"}}])
    run_template(w, "abs_citrix_payments", {})
    assert [s for _, s, _ in w.finished] == ["done", "done"]
    assert "vision.click_text" in w.ui_calls


@scenario("loan_applications_ai")
def _(w, d):
    sql(w, "CREATE TABLE applications (fio, inn, income, amount, term, phone, source)")
    (d / "анкеты").mkdir()
    make_pdf(d / "анкеты" / "заявка1.pdf", "Анкета заёмщика\nФИО: Иванов Иван Иванович\nИНН 500100732259")
    run_template(w, "loan_applications_ai", {"папка": str(d / "анкеты"), "чат": "1"})
    import sqlite3
    rows = sqlite3.connect(w.db_url.replace("sqlite:///", "")).execute("SELECT fio, inn FROM applications").fetchall()
    assert rows == [("Иванов Иван Иванович", INN_FL)]
    assert (d / "анкеты" / "обработано" / "заявка1.pdf").exists()
    assert "Обработано анкет: 1" in w.telegram[0]


@scenario("client_requests_triage")
def _(w, d):
    w.inbox = [mail("Срочно", "Заблокируйте мою карту, я её потерял"), mail("Вопрос", "Какие часы работы?")]
    run_template(w, "client_requests_triage", {"организация": "org"})
    assert [t["queue"] for t in w.tracker] == ["CARDS", "SUPPORT"]
    assert "CARDS-1" in w.sent[0]["Subject"] and w.sent[0]["To"] == "client@mail.ru"


@scenario("overdue_notifications")
def _(w, d):
    sql(w, "CREATE TABLE v_overdue (contract, client_name, email, overdue_amount, overdue_days)",
        rows={"v_overdue": [("К-1", "Петров П.П.", "p@mail.ru", 12500.5, 10), ("К-2", "Без почты", None, 1, 10),
                            ("К-3", "Давно", "d@mail.ru", 1, 90)]})
    run_template(w, "overdue_notifications", {"журнал": str(d / "журнал.xlsx")})
    assert len(w.sent) == 1 and "двенадцать тысяч пятьсот" in w.sent[0].get_content().lower()
    assert read_xlsx(d / "журнал.xlsx", "Отправлено")[0][1] == "К-1"


@scenario("payroll_payments_file")
def _(w, d):
    f = write_xlsx(d / "реестр.xlsx", "Выплаты", [
        {"Получатель": "Иванов", "ИНН": INN_FL, "Счёт": ACC_OK2, "БИК": BIK, "Сумма": 50000, "Назначение": "Зарплата"},
        {"Получатель": "Петров", "ИНН": INN_FL, "Счёт": ACC_OK2, "БИК": BIK, "Сумма": 60000, "Назначение": "Зарплата"}])
    run_template(w, "payroll_payments_file", {"реестр": str(f), "счёт_банка": ACC_OK, "папка": str(d), "чат": "c"})
    parsed = banking.parse_1c_statement((d / "1c_to_kl.txt").read_bytes())
    assert [doc["Сумма"] for doc in parsed["documents"]] == [50000.0, 60000.0]
    assert w.disk and "110000" in w.messenger[0]


@scenario("regulatory_report_s3")
def _(w, d):
    sql(w, "CREATE TABLE balances (branch, product, balance, dt)",
        rows={"balances": [("Москва", "Вклады", 100.0, 2025), ("Москва", "Кредиты", 50.0, 2025)]})
    run_template(w, "regulatory_report_s3", {"файл": str(d / "остатки.xlsx"), "чат": "c"},
                 secrets={"yandex_s3_secret": "s3secret"})
    assert w.s3 and w.s3[0].startswith("/bank-reports/daily/")
    assert "X-Amz-Signature" in w.telegram[0]


@scenario("supplier_invoices_ocr")
def _(w, d):
    (d / "сканы").mkdir()
    (d / "сканы" / "счёт1.png").write_bytes(b"\x89PNGfake")
    (d / "сканы" / "счёт2.png").write_bytes(b"\x89PNGfake2")
    w.ocr_text = (f"Поставщик ООО Ромашка ИНН {INN_OK}\nБИК {BIK}\nСчёт на оплату № 15 от 20.11.2026\n"
                  "Итого: 12 000,00\nВ том числе НДС 2 000,00")
    run_template(w, "supplier_invoices_ocr", {"папка": str(d / "сканы"), "odata_1c": "http://1c-srv/odata"})
    assert len(w.onec_created) == 2 and w.onec_created[0]["СуммаДокумента"] == 12000.0
    w.onec_created.clear()
    w.ocr_text = "Счёт на оплату без номера"
    run_template(w, "supplier_invoices_ocr", {"папка": str(d / "сканы"), "odata_1c": "http://1c-srv/odata"})
    assert not w.onec_created and len(w.queues["Проверка документов"]) == 2


@scenario("requisites_bulk_check")
def _(w, d):
    f = write_xlsx(d / "получатели.xlsx", "Получатели", [
        {"Получатель": "А", "ИНН": INN_OK, "Счёт": ACC_OK, "БИК": BIK, "Сумма": 1},
        {"Получатель": "Б", "ИНН": INN_BAD, "Счёт": ACC_OK, "БИК": BIK, "Сумма": 2},
        {"Получатель": "В", "ИНН": INN_OK2, "Счёт": ACC_BAD, "БИК": BIK, "Сумма": 3}])
    res, _, _ = run_template(w, "requisites_bulk_check", {"реестр": str(f), "файл_ошибок": str(d / "ош.csv")})
    assert [r[5] for r in read_xlsx(f, "Получатели")] == ["Статус", "ОК", "ошибка: ИНН", "ошибка: счёт/БИК"]
    assert [e["Получатель"] for e in res.outputs["ошибки"]] == ["Б", "В"]
    assert "ключ счёта" in (d / "ош.csv").read_text(encoding="utf-8-sig")


@scenario("fx_revaluation")
def _(w, d):
    f = write_xlsx(d / "ост.xlsx", "Остатки", [
        {"Счёт": "40702840...1", "Валюта": "USD", "Остаток": 1000, "Рублей_прошлая": 90000},
        {"Счёт": "40702156...2", "Валюта": "CNY", "Остаток": 10000, "Рублей_прошлая": 127000},
        {"Счёт": "40702810...3", "Валюта": "RUB", "Остаток": 5, "Рублей_прошлая": None}])
    res, _, _ = run_template(w, "fx_revaluation", {"файл": str(f), "дата": "", "чат": "c"})
    assert res.outputs["итого"] == 2500.0
    assert read_xlsx(f, "Переоценка")[1][4] == 92500.0
    assert "+2500.00" in w.telegram[0]


@scenario("aml_statement_flags")
def _(w, d):
    st = statement_1c(d / "kl.txt", ACC_OK2, DOCS)
    res, _, _ = run_template(w, "aml_statement_flags", {"выписка": str(st), "отчёт": str(d / "aml.xlsx"),
                                                        "порог": 600000, "стоп_слова": "займ, вексель"})
    reasons = {f["Номер"]: f["Причины"] for f in res.outputs["флаги"]}
    # 1–3 — один получатель за день на 651 500 ₽ (дробление), 2 — «займ», 4 — крупная
    assert set(reasons) == {"1", "2", "3", "4"}
    assert "дробление" in reasons["1"] and "займ" in reasons["2"] and reasons["4"] == "крупная операция"
    assert len(w.queues["Комплаенс: операции"]) == 4 and w.queues["Комплаенс: операции"][1]["reference"] == "2"


@scenario("atm_cash_limits")
def _(w, d):
    f = write_csv(d / "atm.csv", [
        {"Банкомат": "ATM-1", "Адрес": "Тверская, 1", "Остаток": 150000, "Минимум": 300000, "Максимум": 2000000},
        {"Банкомат": "ATM-2", "Адрес": "Арбат, 5", "Остаток": 900000, "Минимум": 300000, "Максимум": 2000000}])
    res, _, _ = run_template(w, "atm_cash_limits", {"выгрузка": str(f), "заявка_файл": str(d / "заявка.csv"),
                                                    "чат": "c"})
    assert [m["Банкомат"] for m in res.outputs["мало"]] == ["ATM-1"]
    assert "1 850 000" in w.telegram[0] and "ATM-1" in (d / "заявка.csv").read_text(encoding="utf-8-sig")


@scenario("deposit_interest_accrual")
def _(w, d):
    f = write_xlsx(d / "вклады.xlsx", "Вклады", [
        {"Договор": "В-1", "Клиент": "Иванов", "Сумма": 1_000_000, "Ставка": 18, "Капитализация": "нет"},
        {"Договор": "В-2", "Клиент": "Петрова", "Сумма": 500_000, "Ставка": 20, "Капитализация": "да"}])
    res, _, logs = run_template(w, "deposit_interest_accrual", {"файл": str(f), "начало": "2026-11-01",
                                                                "конец": "2026-11-30", "итог_абс": "23000"})
    simple = round(1_000_000 * 0.18 * 30 / 365, 2)
    assert read_xlsx(f, "Начисления")[1][5] == simple
    assert res.outputs["итого"] > simple and abs(res.outputs["расхождение"]) > 1
    assert any("Расхождение с АБС" in m for _, m in logs)


@scenario("complaint_answers_yandexgpt")
def _(w, d):
    f = write_csv(d / "обр.csv", [{"Номер": "101", "Тема": "Комиссия", "Текст": "Почему списали комиссию?"},
                                  {"Номер": "102", "Тема": "Карта", "Текст": "Не приходит карта"}])
    res, _, _ = run_template(w, "complaint_answers_yandexgpt", {"обращения": str(f), "результат": str(d / "о.csv"),
                                                               "подключение": ""})
    assert [c["Черновик ответа"] for c in res.outputs["черновики"]] == ["Здравствуйте! Мы разберёмся. "
                                                                       "Служба заботы о клиентах"] * 2


@scenario("voice_requests_speechkit")
def _(w, d):
    (d / "ivr").mkdir()
    (d / "ivr" / "звонок1.ogg").write_bytes(b"OggS-fake")
    run_template(w, "voice_requests_speechkit", {"папка": str(d / "ivr"), "организация": "org"})
    assert w.tracker[0]["queue"] == "CARDS" and "потерял" in w.tracker[0]["description"]
    assert (d / "ivr" / "архив" / "звонок1.ogg").exists()


@scenario("foreign_letters_translate")
def _(w, d):
    w.inbox = [mail("Payment request", "Please confirm the payment of USD 10,000", "ops@bank.cn")]
    run_template(w, "foreign_letters_translate", {"операционист": "ved@bank.ru"})
    body = w.sent[0].get_content()
    assert "ПЕРЕВОД: Payment request" in body and "1. Главное" in body


@scenario("rate_change_letters_word")
def _(w, d):
    f = write_xlsx(d / "кл.xlsx", "Клиенты", [{"Клиент": "Иванов И.И.", "Договор": "КД-7", "Ставка": 21.5,
                                               "Платёж": 15300.25}])
    run_template(w, "rate_change_letters_word", {"шаблон": str(d / "tpl" / "шаблон.docx"), "клиенты": str(f),
                                                 "папка": str(d / "письма"), "дата": "01.01.2027"})
    import docx
    text = "\n".join(p.text for p in docx.Document(d / "письма" / "уведомление_КД-7.docx").paragraphs)
    assert "Иванов И.И." in text and "21.5%" in text and "15300.25" in text and "Пятнадцать тысяч" in text


@scenario("statement_daily_summary")
def _(w, d):
    docs = [dict(DOCS[0], ПолучательСчет=ACC_OK2, ПлательщикСчет=ACC_OK, Плательщик="ООО Клиент"), dict(DOCS[3], ПолучательСчет=ACC_OK)]
    st = statement_1c(d / "kl.txt", ACC_OK2, docs)  # первый — входящий, второй — наш платёж
    res, _, _ = run_template(w, "statement_daily_summary", {"выписка": str(st), "счёт": ACC_OK2, "чат": "c"})
    assert res.outputs == {"поступило": 1500.0, "списано": 900000.0}
    assert "900 000.00" in w.telegram[0] and "ИП Петров" in w.telegram[0]


@scenario("approved_invoices_payments")
def _(w, d):
    good = {"номер": "1", "сумма": 1000, "получатель": "ООО Ромашка", "инн": INN_OK, "счёт": ACC_OK, "бик": BIK}
    w.queue_add("Счета к оплате", [{"data": good}, {"data": dict(good, номер="2", инн=INN_BAD)},
                                   {"data": dict(good, номер="3", сумма=50)}])
    res, _, _ = run_template(w, "approved_invoices_payments", {"счёт_банка": ACC_OK2, "файл": str(d / "pp.txt")})
    assert [s for _, s, _ in w.finished] == ["done", "failed", "done"] and w.finished[1][2]["business"]
    assert len(banking.parse_1c_statement((d / "pp.txt").read_bytes())["documents"]) == 2


# ---------------------------------------------------------------- общие и бэк-офис
@scenario("calculator_macos")
def _(w, d):
    run_template(w, "calculator_macos", {})
    assert "desktop.click" in w.ui_calls


@scenario("web_portal_login")
def _(w, d):
    w.web_table = [{"Номер": 1, "Сумма": 10}, {"Номер": 2, "Сумма": 20}]
    res, _, _ = run_template(w, "web_portal_login", {"портал": "https://p", "логин": "r", "файл": str(d / "в.xlsx")})
    assert len(read_xlsx(d / "в.xlsx", "Данные")) == 3


@scenario("inbox_folder_sorter")
def _(w, d):
    inc = d / "входящие"
    inc.mkdir()
    for name in ("акт.pdf", "реестр.xlsx", "скан.JPG", "письмо.docx", "архив.zip", "readme"):
        (inc / name).write_text("x")
    res, _, _ = run_template(w, "inbox_folder_sorter", {"входящие": str(inc), "разобрано": str(d / "разобрано")})
    assert (d / "разобрано" / "Сканы" / "скан.JPG").exists() and (d / "разобрано" / "Прочее" / "readme").exists()
    assert not list(inc.iterdir()) and len(res.outputs["журнал"]) == 6


@scenario("branches_csv_consolidation")
def _(w, d):
    (d / "ф").mkdir()
    write_csv(d / "ф" / "Москва.csv", [{"Продукт": "Вклады", "Сумма": "1 000,50"}, {"Продукт": "Кредиты", "Сумма": "200"}])
    write_csv(d / "ф" / "Казань.csv", [{"Продукт": "Вклады", "Сумма": "300"}])
    res, _, _ = run_template(w, "branches_csv_consolidation", {"папка": str(d / "ф"), "отчёт": str(d / "свод.xlsx")})
    assert res.outputs["по_филиалам"][0] == {"Филиал": "Москва", "сумма": 1200.5, "количество": 2}
    assert read_xlsx(d / "свод.xlsx", "Продукты")[1][:2] == ["Вклады", 1300.5]


@scenario("excel_reconcile")
def _(w, d):
    a = write_xlsx(d / "a.xlsx", "Лист", [{"Номер": "1", "Сумма": 10}, {"Номер": "2", "Сумма": 20}, {"Номер": "3", "Сумма": 5}])
    b = write_xlsx(d / "b.xlsx", "Лист", [{"Номер": "1", "Сумма": 10}, {"Номер": "2", "Сумма": 25}, {"Номер": "4", "Сумма": 1}])
    res, _, _ = run_template(w, "excel_reconcile", {"файл_а": str(a), "файл_б": str(b), "ключ": "Номер",
                                                    "поле_суммы": "Сумма", "результат": str(d / "итог.xlsx")})
    assert read_xlsx(d / "итог.xlsx", "Расхождения")[1] == ["2", 20, 25, -5]
    assert len(res.outputs["сверка"]["only_right"]) == 1


@scenario("site_availability_monitor")
def _(w, d):
    res, _, _ = run_template(w, "site_availability_monitor", {
        "сайты": "https://ok.example/health, https://down.example/, https://no-route.example/", "порог_мс": 5000,
        "чат": "c"})
    assert len(res.outputs["проблемы"]) == 2 and "Недоступно 2 из 3" in w.telegram[0]
    assert "нет связи" in w.telegram[0]


@scenario("rest_api_to_excel")
def _(w, d):
    res, _, _ = run_template(w, "rest_api_to_excel", {"api": "https://api.example/deals", "размер": 2,
                                                      "файл": str(d / "api.xlsx")})
    assert len(res.outputs["записи"]) == 5 and len(read_xlsx(d / "api.xlsx", "Данные")) == 6


@scenario("email_attachments_archive")
def _(w, d):
    w.inbox = [mail("Акт", "акт", "buh@partner.ru", (("акт.pdf", b"%PDF-1"), ("счёт.xlsx", b"x"))),
               mail("Без вложений", "текст", "a@b.ru")]
    res, _, _ = run_template(w, "email_attachments_archive", {"архив": str(d / "архив")})
    assert (d / "архив" / "buh@partner.ru" / "2026-11-28" / "акт.pdf").exists()
    assert len(res.outputs["реестр"]) == 2


@scenario("log_errors_digest")
def _(w, d):
    (d / "logs").mkdir()
    (d / "logs" / "app.log").write_text(
        "2026-11-28 01:00 INFO start\n2026-11-28 02:00 ERROR [db] ConnectionTimeout: no answer\n"
        "2026-11-28 02:05 ERROR [db] ConnectionTimeout: no answer\n2026-11-28 03:00 FATAL OutOfMemory\n")
    (d / "logs" / "api.log").write_text("ok\n")
    res, _, _ = run_template(w, "log_errors_digest", {"папка": str(d / "logs"), "отчёт": str(d / "о.csv"), "чат": "c"})
    assert res.outputs["по_типам"][0] == {"Тип": "ConnectionTimeout", "сумма": 2.0, "количество": 2}
    assert "Ошибок за ночь: 3" in w.telegram[0]


@scenario("xml_registry_to_excel")
def _(w, d):
    (d / "р.xml").write_text('<?xml version="1.0" encoding="utf-8"?><Реестр><Сотрудник Нпп="1"><ФИО>Иванов</ФИО>'
                             '<Сумма>100.50</Сумма><Счёт><Номер>408</Номер></Счёт></Сотрудник><Сотрудник Нпп="2">'
                             '<ФИО>Петров</ФИО><Сумма>200</Сумма><Счёт><Номер>409</Номер></Счёт></Сотрудник></Реестр>',
                             encoding="utf-8")
    res, _, _ = run_template(w, "xml_registry_to_excel", {"файл": str(d / "р.xml"), "путь": ".//Сотрудник",
                                                          "отчёт": str(d / "р.xlsx")})
    assert res.outputs["строки"][0] == {"Нпп": "1", "ФИО": "Иванов", "Сумма": "100.50", "Счёт.Номер": "408"}
    assert len(read_xlsx(d / "р.xlsx", "Реестр")) == 3


@scenario("contract_expiry_reminders")
def _(w, d):
    f = write_xlsx(d / "д.xlsx", "Договоры", [
        {"Номер": "Д-1", "Контрагент": "ООО А", "Окончание": dt.datetime.combine(TODAY + dt.timedelta(days=10),
                                                                                 dt.time()), "Ответственный": "a@co.ru"},
        {"Номер": "Д-2", "Контрагент": "ООО Б", "Окончание": (TODAY + dt.timedelta(days=90)).strftime("%d.%m.%Y"),
         "Ответственный": "b@co.ru"},
        {"Номер": "Д-3", "Контрагент": "ООО В", "Окончание": (TODAY - dt.timedelta(days=3)).isoformat(),
         "Ответственный": "c@co.ru"}])
    res, _, _ = run_template(w, "contract_expiry_reminders", {"реестр": str(f), "за_дней": 30,
                                                              "руководитель": "boss@co.ru"})
    assert [m["To"] for m in w.sent] == ["a@co.ru", "boss@co.ru"]
    assert "через 10 дн." in w.sent[0]["Subject"] and "Д-3" in w.sent[1].get_content()


@scenario("pdf_invoices_regex")
def _(w, d):
    (d / "pdf").mkdir()
    make_pdf(d / "pdf" / "с1.pdf", f"ООО Ромашка ИНН {INN_OK}\nСчёт на оплату № 15-А от 20.11.2026\nИтого: 12 345,67")
    make_pdf(d / "pdf" / "с2.pdf", "Коммерческое предложение")
    res, _, _ = run_template(w, "pdf_invoices_regex", {"папка": str(d / "pdf"), "отчёт": str(d / "с.xlsx")})
    assert res.outputs["счета"] == [{"номер": "15-А", "дата": "20.11.2026", "инн": INN_OK, "сумма": 12345.67,
                                     "файл": "с1.pdf"}]
    assert res.outputs["не_распознано"] == [{"файл": "с2.pdf"}]


@scenario("documents_ai_digest")
def _(w, d):
    (d / "docs").mkdir()
    make_docx(d / "docs" / "записка.docx", ["Служебная записка", "Прошу согласовать закупку"])
    make_docx(d / "docs" / "протокол.docx", ["Протокол совещания"])
    run_template(w, "documents_ai_digest", {"папка": str(d / "docs"), "кому": "dir@co.ru"})
    assert "Дайджест документов" in w.sent[0]["Subject"] and "■ записка.docx" in w.sent[0].get_content()


# ---------------------------------------------------------------- 0.3
@scenario("invoice_ocr_human_review")
def _(w, d):
    (d / "сканы").mkdir()
    (d / "сканы" / "плохой.png").write_bytes(b"\x89PNGbad")
    w.ocr_text = "Счёт на оплату без номера\nИтого: 500,00"
    w.task_answers = [("Подтвердить", {"number": "77", "total": 512.5}, "")]
    run_template(w, "invoice_ocr_human_review", {"папка": str(d / "сканы"), "odata_1c": "http://1c-srv/odata"})
    task = w.tasks[0]
    assert task["files"][0]["name"] == "плохой.png" and task["data"]["total"] == 500.0
    assert "number" in task["description"] and task["form"][0]["required"]
    assert w.onec_created == [{"НомерВходящегоДокумента": "77", "СуммаДокумента": 512.5, "Комментарий": "RPA: плохой.png"}]
    w.task_answers = [("Не счёт — пропустить", {}, "реклама")]
    w.onec_created.clear()
    run_template(w, "invoice_ocr_human_review", {"папка": str(d / "сканы"), "odata_1c": "http://1c-srv/odata"})
    assert not w.onec_created


@scenario("large_payment_approval")
def _(w, d):
    f = write_xlsx(d / "реестр.xlsx", "Платежи", [
        {"Получатель": "ООО А", "ИНН": INN_OK, "Счёт": ACC_OK, "БИК": BIK, "Сумма": 5_000_000, "Назначение": "Оборудование"},
        {"Получатель": "ООО Б", "ИНН": INN_OK2, "Счёт": ACC_OK, "БИК": BIK, "Сумма": 2_000_000, "Назначение": "Аренда"},
        {"Получатель": "ИП В", "ИНН": INN_FL, "Счёт": ACC_OK2, "БИК": BIK, "Сумма": 10_000, "Назначение": "Услуги"}])
    w.task_answers = [("Согласовать", {}, ""), ("Отклонить", {}, "нет договора")]
    res, _, _ = run_template(w, "large_payment_approval", {"реестр": str(f), "порог": 1_000_000, "счёт_банка": ACC_OK2,
                                                           "файл": str(d / "pp.txt"), "файл_отклонённых": str(d / "откл.csv")})
    assert [t["assignee_role"] for t in w.tasks] == ["admin", "admin"] and w.tasks[0]["priority"] == 10
    assert [doc["Сумма"] for doc in banking.parse_1c_statement((d / "pp.txt").read_bytes())["documents"]] == [10000.0, 5000000.0]
    assert res.outputs["отклонено"][0]["Причина"] == "нет договора"


@scenario("counterparty_focus_webhook")
def _(w, d):
    w.focus = {INN_OK: {"inn": INN_OK, "UL": {"legalName": {"short": "ПАО СБЕРБАНК"}, "status": {"statusString": "Действующее"}}},
               INN_OK2: {"inn": INN_OK2, "UL": {"legalName": {"short": "ООО ЗАКРЫВАЕТСЯ"},
                                                "status": {"statusString": "В стадии ликвидации", "dissolving": True}}}}
    cases = [(INN_OK, "одобрен"), (INN_OK2, "отказ"), (INN_FL, "не найден в ЕГРЮЛ"), (INN_BAD, "неверный ИНН")]
    w.task_answers = [("Запретить", {"основание": "ликвидация"}, "")]
    for inn, want in cases:
        res, _, _ = run_template(w, "counterparty_focus_webhook", {"запрос": {"inn": inn}, "crm": "https://crm.bank.local"})
        assert res.outputs == {"итог": want}, inn
    assert [c["result"] for c in w.crm_checks] == [c[1] for c in cases]
    assert "В стадии ликвидации" in w.tasks[0]["title"]


@scenario("signed_reports_send")
def _(w, d):
    fake = d / "cryptcp"
    fake.write_text(f"""#!{sys.executable}
import os, sys
a = sys.argv[1:]
if a[0] == "-signf":
    open(os.path.join(a[a.index("-dir") + 1], os.path.basename(a[-1]) + ".sgn"), "wb").write(b"SIG")
print("[ErrorCode: 0x00000000]")
""")
    fake.chmod(0o755)
    w.mp.setenv("RPA_CRYPTCP", str(fake))
    (d / "отч").mkdir()
    (d / "отч" / "f101.xml").write_text("<f101/>")
    (d / "отч" / "f102.xml").write_text("<f102/>")
    run_template(w, "signed_reports_send", {"папка": str(d / "отч"), "отпечаток": "ab" * 20, "кому": "cbr@cbr.ru"})
    names = sorted(p.get_filename() for p in w.sent[0].iter_attachments())
    assert names == ["f101.xml", "f101.xml.sgn", "f102.xml", "f102.xml.sgn"]


# ================================================================ отрасли
def ddmm(days: int) -> str:
    return (dt.date.today() + dt.timedelta(days=days)).strftime("%d.%m.%Y")


@scenario("insurance_claims_triage")
def _(w, d):
    ub = write_xlsx(d / "уб.xlsx", "Убытки", [
        {"Номер": "У-1", "Полис": "П-1", "Дата события": "10.03.2026", "Сумма": 50000},
        {"Номер": "У-2", "Полис": "П-1", "Дата события": "11.03.2026", "Сумма": 250000},
        {"Номер": "У-3", "Полис": "П-2", "Дата события": "01.01.2027", "Сумма": 1000},
        {"Номер": "У-4", "Полис": "П-9", "Дата события": "01.02.2026", "Сумма": 1000}])
    pol = write_xlsx(d / "пол.xlsx", "Полисы", [{"Полис": "П-1", "Начало": "01.01.2026", "Окончание": "31.12.2026"},
                                                {"Полис": "П-2", "Начало": "01.01.2026", "Окончание": "31.12.2026"}])
    res, _, _ = run_template(w, "insurance_claims_triage", {"убытки_файл": str(ub), "полисы_файл": str(pol), "порог": 100000,
                                                            "результат": str(d / "итог.xlsx")})
    assert res.outputs["итог"] == {"к_выплате": 1, "эксперту": 1, "отказ": 2}
    assert [r[-1] for r in read_xlsx(d / "итог.xlsx", "Отказ")[1:]] == ["событие вне срока полиса", "полис не найден"]


@scenario("insurance_policy_renewals")
def _(w, d):
    pol = write_xlsx(d / "пол.xlsx", "Полисы", [
        {"Полис": "П-1", "Клиент": "Клиент 1", "Окончание": ddmm(10), "Email": "c1@example.ru"},
        {"Полис": "П-2", "Клиент": "Клиент 2", "Окончание": ddmm(90), "Email": "c2@example.ru"},
        {"Полис": "П-3", "Клиент": "Клиент 3", "Окончание": ddmm(-5), "Email": "c3@example.ru"}])
    res, _, _ = run_template(w, "insurance_policy_renewals", {"полисы_файл": str(pol), "дней": 30, "список": str(d / "сп.csv")})
    assert [m["To"] for m in w.sent] == ["c1@example.ru"] and "П-1" in w.sent[0]["Subject"]
    assert len(res.outputs["к_продлению"]) == 1


@scenario("marketplace_sales_report")
def _(w, d):
    (d / "in").mkdir()
    write_csv(d / "in" / "ozon_1.csv", [{"Артикул": "A1", "Цена": "100", "Количество": "2", "Статус": "Доставлен"},
                                        {"Артикул": "A2", "Цена": "50", "Количество": "1", "Статус": "Отменён"}])
    write_csv(d / "in" / "wb_1.csv", [{"Артикул": "A1", "Цена": "100,5", "Количество": "1", "Статус": "Доставлен"}])
    res, _, _ = run_template(w, "marketplace_sales_report", {"папка": str(d / "in"), "отчёт": str(d / "сводка.xlsx")})
    assert {r["Площадка"]: r["сумма"] for r in res.outputs["по_площадкам"]} == {"ozon": 200.0, "wb": 100.5}
    assert read_xlsx(d / "сводка.xlsx", "По артикулам")[1][:2] == ["A1", 300.5]


@scenario("retail_stock_reorder")
def _(w, d):
    st = write_xlsx(d / "ост.xlsx", "Остатки", [
        {"Артикул": "A1", "Товар": "Бумага", "Остаток": 5, "Минимум": 20, "Поставщик Email": "s1@example.ru"},
        {"Артикул": "A2", "Товар": "Ручки", "Остаток": 100, "Минимум": 20, "Поставщик Email": "s1@example.ru"},
        {"Артикул": "A3", "Товар": "Скрепки", "Остаток": 0, "Минимум": 10, "Поставщик Email": "s2@example.ru"}])
    res, _, _ = run_template(w, "retail_stock_reorder", {"остатки_файл": str(st)})
    assert sorted(m["To"] for m in w.sent) == ["s1@example.ru", "s2@example.ru"]
    assert "A1 Бумага — 35 шт." in w.sent[0].get_content() and "Ручки" not in w.sent[0].get_content()


@scenario("logistics_delay_notify")
def _(w, d):
    csv = write_csv(d / "ст.csv", [{"Номер": "О-1", "Статус": "В пути", "План": ddmm(1), "Прогноз": ddmm(3), "Email": "a@example.ru"},
                                   {"Номер": "О-2", "Статус": "В пути", "План": ddmm(2), "Прогноз": ddmm(2), "Email": "b@example.ru"},
                                   {"Номер": "О-3", "Статус": "Доставлено", "План": ddmm(-2), "Прогноз": ddmm(-1), "Email": "c@example.ru"}])
    res, _, logs = run_template(w, "logistics_delay_notify", {"статусы": str(csv)})
    assert [m["To"] for m in w.sent] == ["a@example.ru"] and any("Задержек: 1 из 3" in m for _, m in logs)


@scenario("logistics_carriers_check")
def _(w, d):
    tr = write_xlsx(d / "р.xlsx", "Рейсы", [
        {"Рейс": "Р-1", "ИНН": "0010100004", "Счёт": "40702810900000000001", "БИК": "044525000"},
        {"Рейс": "Р-2", "ИНН": "0010100005", "Счёт": "40702810900000000001", "БИК": "044525000"}])
    res, _, _ = run_template(w, "logistics_carriers_check", {"реестр": str(tr), "результат": str(d / "итог.xlsx")})
    errs = {e["Рейс"]: e["Ошибка"] for e in res.outputs["ошибки"]}
    assert "ИНН" in errs["Р-2"] and len(read_xlsx(d / "итог.xlsx", "Ошибки")) == len(errs) + 1


@scenario("manufacturing_plan_fact")
def _(w, d):
    pl = write_xlsx(d / "п.xlsx", "План", [{"Участок": "Цех 1", "Изделие": "И-1", "План": 100}, {"Участок": "Цех 2", "Изделие": "И-2", "План": 50}])
    fa = write_xlsx(d / "ф.xlsx", "Факт", [{"Участок": "Цех 1", "Изделие": "И-1", "Выпуск": 98}, {"Участок": "Цех 2", "Изделие": "И-2", "Выпуск": 40}])
    res, _, _ = run_template(w, "manufacturing_plan_fact", {"план": str(pl), "факт": str(fa), "допуск": 5, "отчёт": str(d / "пф.xlsx"),
                                                            "кому": "head@example.ru"})
    assert [o["Изделие"] for o in res.outputs["отклонения"]] == ["И-2"] and res.outputs["отклонения"][0]["Отклонение, %"] == -20.0
    assert "Цех 2 / И-2: -20.0%" in w.sent[0].get_body().get_content()


@scenario("manufacturing_purchase_approval")
def _(w, d):
    rq = write_xlsx(d / "з.xlsx", "Заявки", [
        {"Номер": "З-1", "Позиция": "Подшипники", "Сумма": 50000, "Инициатор": "Цех 1", "Обоснование": "ремонт"},
        {"Номер": "З-2", "Позиция": "Станок", "Сумма": 900000, "Инициатор": "Цех 2", "Обоснование": "замена"},
        {"Номер": "З-3", "Позиция": "Пресс", "Сумма": 700000, "Инициатор": "Цех 2", "Обоснование": "модернизация"}])
    w.task_answers = [("Согласовать", {}, ""), ("Отклонить", {}, "нет бюджета")]
    res, _, _ = run_template(w, "manufacturing_purchase_approval", {"заявки_файл": str(rq), "лимит": 300000, "реестр": str(d / "р.xlsx")})
    assert [o["Номер"] for o in res.outputs["отклонено"]] == ["З-3"] and res.outputs["отклонено"][0]["Причина"] == "нет бюджета"
    assert len(read_xlsx(d / "р.xlsx", "Одобрено")) == 3 and len(w.tasks) == 2


@scenario("utilities_meter_anomalies")
def _(w, d):
    csv = write_csv(d / "п.csv", [{"Счёт": "1", "Предыдущее": "100", "Текущее": "110", "Норма": "15"},
                                  {"Счёт": "2", "Предыдущее": "100", "Текущее": "90", "Норма": "15"},
                                  {"Счёт": "3", "Предыдущее": "100", "Текущее": "200", "Норма": "15"},
                                  {"Счёт": "4", "Предыдущее": "100", "Текущее": "", "Норма": "15"}])
    res, _, _ = run_template(w, "utilities_meter_anomalies", {"показания": str(csv), "множитель": 3, "результат": str(d / "р.xlsx")})
    assert [p["Причина"] for p in res.outputs["на_проверку"]] == ["меньше предыдущих", "скачок потребления", "нет показаний"]


@scenario("utilities_debtors_notices")
def _(w, d):
    db = write_xlsx(d / "д.xlsx", "Должники", [{"Лицевой счёт": "ЛС-1", "Долг": 1500.5, "Email": "a@example.ru"},
                                               {"Лицевой счёт": "ЛС-2", "Долг": 300, "Email": "b@example.ru"}])
    res, _, _ = run_template(w, "utilities_debtors_notices", {"должники_файл": str(db), "минимум": 1000, "срок": "25.12.2026",
                                                              "реестр": str(d / "р.csv")})
    assert [m["To"] for m in w.sent] == ["a@example.ru"] and "одна тысяча пятьсот" in w.sent[0].get_content().lower()
    assert len(res.outputs["отправлено"]) == 1


@scenario("telecom_tariff_requests")
def _(w, d):
    csv = write_csv(d / "з.csv", [{"Заявка": "1", "Номер": "+7 (900) 000-00-01", "Тариф": "Оптимум", "Долг": "0"},
                                  {"Заявка": "2", "Номер": "12345", "Тариф": "Оптимум", "Долг": "0"},
                                  {"Заявка": "3", "Номер": "79000000003", "Тариф": "Супер", "Долг": "0"},
                                  {"Заявка": "4", "Номер": "79000000004", "Тариф": "Базовый", "Долг": "150"}])
    res, _, _ = run_template(w, "telecom_tariff_requests", {"заявки": str(csv), "тарифы": "Базовый, Оптимум, Максимум",
                                                            "отклонённые": str(d / "о.csv")})
    assert [x["data"]["номер"] for x in w.queues["Смена тарифа"]] == ["79000000001"]
    assert [o["Причина"] for o in res.outputs["отклонено"]] == ["неверный номер", "нет такого тарифа", "есть задолженность"]


@scenario("telecom_churn_watchlist")
def _(w, d):
    us = write_xlsx(d / "п.xlsx", "Абоненты", [{"Абонент": "А-1", "Прошлый месяц": 100, "Текущий месяц": 20},
                                               {"Абонент": "А-2", "Прошлый месяц": 100, "Текущий месяц": 90},
                                               {"Абонент": "А-3", "Прошлый месяц": 10, "Текущий месяц": 4}])
    res, _, _ = run_template(w, "telecom_churn_watchlist", {"потребление": str(us), "падение": 50, "список": str(d / "у.xlsx"),
                                                            "кому": "sales@example.ru"})
    assert [r["Абонент"] for r in res.outputs["риск"]] == ["А-1", "А-3"] and "2 абонентов" in w.sent[0]["Subject"]


@scenario("clinic_appointment_reminders")
def _(w, d):
    ap = write_xlsx(d / "з.xlsx", "Записи", [{"Номер": "1", "Дата": ddmm(1), "Время": "10:00", "Кабинет": "12", "Email": "p1@example.ru"},
                                             {"Номер": "2", "Дата": ddmm(2), "Время": "11:00", "Кабинет": "5", "Email": "p2@example.ru"}])
    res, _, _ = run_template(w, "clinic_appointment_reminders", {"расписание": str(ap), "журнал_файл": str(d / "ж.csv")})
    assert [m["To"] for m in w.sent] == ["p1@example.ru"] and "кабинет 12" in w.sent[0].get_content()
    assert len(res.outputs["журнал"]) == 1


@scenario("clinic_lab_results_routing")
def _(w, d):
    csv = write_csv(d / "р.csv", [{"Карта": "К-1", "Показатель": "Гемоглобин", "Значение": "100", "Мин": "120", "Макс": "160", "Врач": "Терапевт"},
                                  {"Карта": "К-2", "Показатель": "Глюкоза", "Значение": "5", "Мин": "3.3", "Макс": "5.5", "Врач": "Терапевт"}])
    w.task_answers = [("Повторить анализ", {}, "")]
    res, _, _ = run_template(w, "clinic_lab_results_routing", {"результаты": str(csv), "журнал": str(d / "ж.csv")})
    assert len(w.tasks) == 1 and "К-1" in w.tasks[0]["title"] and res.outputs["рассмотрено"][0]["Решение"] == "Повторить анализ"


@scenario("gov_citizen_requests")
def _(w, d):
    w.inbox = [mail("Яма на дороге", "Прошу отремонтировать асфальт", "a@example.ru"), mail("Вопрос", "Когда выдадут справку", "b@example.ru")]
    res, _, _ = run_template(w, "gov_citizen_requests", {"реестр_файл": str(d / "р.csv")})
    assert [r["Тема"] for r in res.outputs["реестр"]] == ["Дороги", "Прочее"]
    assert res.outputs["реестр"][0]["Срок ответа"] == ddmm(30)


@scenario("gov_assignments_control")
def _(w, d):
    asg = write_xlsx(d / "п.xlsx", "Поручения", [
        {"Номер": "1", "Содержание": "Отчёт", "Исполнитель": "Отдел 1", "Email": "o1@example.ru", "Срок": ddmm(-2), "Статус": "В работе"},
        {"Номер": "2", "Содержание": "Справка", "Исполнитель": "Отдел 2", "Email": "o2@example.ru", "Срок": ddmm(2), "Статус": "В работе"},
        {"Номер": "3", "Содержание": "План", "Исполнитель": "Отдел 3", "Email": "o3@example.ru", "Срок": ddmm(20), "Статус": "В работе"},
        {"Номер": "4", "Содержание": "Акт", "Исполнитель": "Отдел 4", "Email": "o4@example.ru", "Срок": ddmm(-9), "Статус": "Исполнено"}])
    res, _, _ = run_template(w, "gov_assignments_control", {"поручения": str(asg), "дней": 3, "руководитель": "head@example.ru"})
    assert [m["To"] for m in w.sent] == ["o1@example.ru", "o2@example.ru", "head@example.ru"]
    assert "просрочено 1, истекает 1" in w.sent[-1]["Subject"]


@scenario("hr_vacation_reminders")
def _(w, d):
    g = write_xlsx(d / "г.xlsx", "График", [
        {"Сотрудник": "Сотрудник 1", "Начало": ddmm(14), "Дней": 14, "Email": "e1@example.ru", "Руководитель Email": "h@example.ru"},
        {"Сотрудник": "Сотрудник 2", "Начало": ddmm(20), "Дней": 7, "Email": "e2@example.ru", "Руководитель Email": "h@example.ru"}])
    res, _, _ = run_template(w, "hr_vacation_reminders", {"график": str(g), "за_дней": 14, "журнал_файл": str(d / "ж.csv")})
    assert [m["To"] for m in w.sent] == ["e1@example.ru"] and w.sent[0]["Cc"] == "h@example.ru"


@scenario("accounting_payment_calendar")
def _(w, d):
    iv = write_xlsx(d / "с.xlsx", "Счета", [{"Счёт": "1", "Контрагент": "ООО «Ромашка»", "Сумма": 1000, "Срок": ddmm(-3), "Статус": "Не оплачен"},
                                            {"Счёт": "2", "Контрагент": "ООО «Ромашка»", "Сумма": 500, "Срок": ddmm(10), "Статус": "Не оплачен"},
                                            {"Счёт": "3", "Контрагент": "АО «Василёк»", "Сумма": 700, "Срок": ddmm(10), "Статус": "Оплачен"}])
    res, _, _ = run_template(w, "accounting_payment_calendar", {"счета": str(iv), "календарь": str(d / "к.xlsx")})
    assert [с["Счёт"] for с in res.outputs["просрочено"]] == ["1"]
    assert read_xlsx(d / "к.xlsx", "По контрагентам")[1] == ["ООО «Ромашка»", 1500, 2]



@scenario("retail_price_check")
def _(w, d):
    acc = write_xlsx(d / "у.xlsx", "Товары", [{"Артикул": "A1", "Товар": "Чай", "Закупка": 100, "Розница": 150},
                                             {"Артикул": "A2", "Товар": "Кофе", "Закупка": 200, "Розница": 230}])
    pr = write_xlsx(d / "п.xlsx", "Прайс", [{"Артикул": "A1", "Цена": 130}, {"Артикул": "A2", "Цена": 200}])
    res, _, _ = run_template(w, "retail_price_check", {"учёт": str(acc), "прайс": str(pr), "мин_наценка": 20, "результат": str(d / "р.xlsx")})
    assert [r["Артикул"] for r in res.outputs["низкая_наценка"]] == ["A1", "A2"]
    assert read_xlsx(d / "р.xlsx", "Изменились цены")[1] == ["A1", "Чай", 100, 130]


@scenario("retail_returns_analysis")
def _(w, d):
    ret = write_csv(d / "в.csv", [{"Артикул": "A1", "Комментарий": "Пришёл сломанный"}, {"Артикул": "A1", "Комментарий": "не подошёл размер"},
                                  {"Артикул": "A2", "Комментарий": "передумал"}])
    sold = write_csv(d / "п.csv", [{"Артикул": "A1", "Продано": "10"}, {"Артикул": "A2", "Продано": "100"}])
    res, _, _ = run_template(w, "retail_returns_analysis", {"возвраты": str(ret), "продажи": str(sold), "порог": 10, "отчёт": str(d / "о.xlsx")})
    assert res.outputs["проблемные"] == [{"Артикул": "A1", "Возвратов": 2, "Продано": 10, "Доля, %": 20.0}]
    assert {r[0] for r in read_xlsx(d / "о.xlsx", "По причинам")[1:]} == {"Брак", "Размер", "Другое"}


@scenario("retail_marketplace_stock_feed")
def _(w, d):
    st = write_xlsx(d / "о.xlsx", "Остатки", [{"Артикул": "A1", "Остаток": 10, "Снят с продажи": ""},
                                             {"Артикул": "A2", "Остаток": 1, "Снят с продажи": ""},
                                             {"Артикул": "A3", "Остаток": 50, "Снят с продажи": "да"}])
    (d / "out").mkdir()
    run_template(w, "retail_marketplace_stock_feed", {"остатки_файл": str(st), "резерв": 2, "площадки_список": "ozon, wb", "папка": str(d / "out")})
    txt = (d / "out" / "остатки_wb.csv").read_text(encoding="utf-8-sig")
    assert "A1;8" in txt and "A2;0" in txt and "A3;0" in txt and (d / "out" / "остатки_ozon.csv").exists()


@scenario("logistics_freight_invoices")
def _(w, d):
    tr = write_xlsx(d / "р.xlsx", "Рейсы", [{"Рейс": "Р-1", "Тариф": 50000}, {"Рейс": "Р-2", "Тариф": 30000}])
    iv = write_xlsx(d / "с.xlsx", "Счета", [{"Счёт": "1", "Рейс": "Р-1", "Сумма": 50000}, {"Счёт": "2", "Рейс": "Р-2", "Сумма": 32000},
                                           {"Счёт": "3", "Рейс": "Р-1", "Сумма": 50000}, {"Счёт": "4", "Рейс": "Р-9", "Сумма": 1000}])
    res, _, _ = run_template(w, "logistics_freight_invoices", {"рейсы_файл": str(tr), "счета_файл": str(iv), "результат": str(d / "и.xlsx")})
    assert res.outputs["итог"] == {"к_оплате": 1, "расхождения": 3}
    assert [r[-1] for r in read_xlsx(d / "и.xlsx", "Расхождения")[1:]] == ["сумма выше тарифа на 2000.00", "рейс выставлен повторно", "рейс не найден в реестре"]


@scenario("logistics_fleet_documents")
def _(w, d):
    dc = write_xlsx(d / "д.xlsx", "Документы", [
        {"Объект": "А001АА00", "Документ": "ОСАГО", "Действует до": ddmm(5), "Ответственный Email": "f1@example.ru"},
        {"Объект": "Водитель 2", "Документ": "Медсправка", "Действует до": ddmm(-1), "Ответственный Email": "f2@example.ru"},
        {"Объект": "А002АА00", "Документ": "Техосмотр", "Действует до": ddmm(60), "Ответственный Email": "f3@example.ru"}])
    res, _, _ = run_template(w, "logistics_fleet_documents", {"документы_файл": str(dc), "дней": 14, "руководитель": "head@example.ru"})
    assert [m["To"] for m in w.sent] == ["f1@example.ru", "head@example.ru"] and "просрочено 1, истекает 1" in w.sent[-1]["Subject"]


@scenario("logistics_waybills_check")
def _(w, d):
    wb = write_xlsx(d / "т.xlsx", "Накладные", [
        {"Номер": "1", "Дата": "01.12.2026", "Грузоотправитель": "ООО «Ромашка»", "Грузополучатель": "ООО «Лютик»", "ИНН получателя": "0010100004",
         "Госномер": "А001АА00", "Вес, т": 10, "Грузоподъёмность, т": 20},
        {"Номер": "2", "Дата": "01.12.2026", "Грузоотправитель": "ООО «Ромашка»", "Грузополучатель": "", "ИНН получателя": "0010100005",
         "Госномер": "А001АА00", "Вес, т": 25, "Грузоподъёмность, т": 20}])
    res, _, _ = run_template(w, "logistics_waybills_check", {"реестр": str(wb), "результат": str(d / "р.xlsx")})
    assert res.outputs["ошибки"][0]["Замечания"] == "Грузополучатель; ИНН получателя неверный; перегруз"


@scenario("accounting_receivables_aging")
def _(w, d):
    ar = write_xlsx(d / "с.xlsx", "Счета", [{"Счёт": "1", "Покупатель": "ООО «Ромашка»", "Сумма": 1000, "Срок оплаты": ddmm(-10), "Статус": "Не оплачен", "Email": "a@example.ru"},
                                           {"Счёт": "2", "Покупатель": "ООО «Ромашка»", "Сумма": 500, "Срок оплаты": ddmm(-100), "Статус": "Не оплачен", "Email": "a@example.ru"},
                                           {"Счёт": "3", "Покупатель": "АО «Василёк»", "Сумма": 700, "Срок оплаты": ddmm(5), "Статус": "Не оплачен", "Email": "b@example.ru"},
                                           {"Счёт": "4", "Покупатель": "АО «Василёк»", "Сумма": 900, "Срок оплаты": ddmm(-5), "Статус": "Оплачен", "Email": "b@example.ru"}])
    res, _, _ = run_template(w, "accounting_receivables_aging", {"счета": str(ar), "отчёт": str(d / "д.xlsx")})
    assert {r["Срок"]: r["сумма"] for r in res.outputs["по_срокам"]} == {"1–30": 1000.0, "более 90": 500.0, "не просрочен": 700.0}
    assert [m["To"] for m in w.sent] == ["a@example.ru"] and "№ 2 на 500" in w.sent[0].get_content()


@scenario("accounting_reconciliation_act")
def _(w, d):
    our = write_xlsx(d / "н.xlsx", "Документы", [{"Документ": "УПД 1", "Сумма": 100}, {"Документ": "УПД 2", "Сумма": 200}, {"Документ": "УПД 3", "Сумма": 50}])
    th = write_xlsx(d / "к.xlsx", "Документы", [{"Документ": "упд1", "Сумма": 100}, {"Документ": "УПД 2", "Сумма": 210}, {"Документ": "УПД 4", "Сумма": 70}])
    res, _, _ = run_template(w, "accounting_reconciliation_act", {"учёт": str(our), "акт": str(th), "результат": str(d / "р.xlsx")})
    assert [r[-1] for r in read_xlsx(d / "р.xlsx", "Расхождения")[1:]] == ["разные суммы", "нет у контрагента", "нет в нашем учёте"]
    assert res.outputs["сальдо"] == {"у_нас": 350.0, "у_контрагента": 380.0}


@scenario("hr_probation_end")
def _(w, d):
    pb = write_xlsx(d / "и.xlsx", "Испытание", [{"Сотрудник": "Сотрудник 1", "Должность": "Аналитик", "Руководитель": "Отдел 1", "Окончание": ddmm(10)},
                                                {"Сотрудник": "Сотрудник 2", "Должность": "Инженер", "Руководитель": "Отдел 2", "Окончание": ddmm(40)}])
    w.task_answers = [("Пройден", {"comment": "ок"}, "")]
    res, _, _ = run_template(w, "hr_probation_end", {"сотрудники": str(pb), "за_дней": 14, "реестр": str(d / "р.csv")})
    assert len(w.tasks) == 1 and res.outputs["решения"][0]["Решение"] == "Пройден"



def plus_workdays(days: int, n: int) -> str:
    d = dt.date.today() + dt.timedelta(days=days)
    while n > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d.strftime("%d.%m.%Y")


@scenario("insurance_premium_matching")
def _(w, d):
    st = write_csv(d / "в.csv", [{"Назначение": "Премия по полису ОСГ-123456", "Сумма": "5000"},
                                 {"Назначение": "оплата осг-777777", "Сумма": "900"},
                                 {"Назначение": "Взнос без номера", "Сумма": "100"}])
    pr = write_xlsx(d / "п.xlsx", "Премии", [{"Полис": "ОСГ-123456", "Премия": 4000}, {"Полис": "ОСГ-777777", "Премия": 1000}])
    res, _, _ = run_template(w, "insurance_premium_matching", {"выписка": str(st), "премии": str(pr), "результат": str(d / "р.xlsx")})
    assert res.outputs["итог"] == {"разнесено": 1, "разбор": 2}
    assert [r[-1] for r in read_xlsx(d / "р.xlsx", "Разбор")[1:]] == ["недоплата 100.0", "полис не найден в назначении"]


@scenario("insurance_agent_commissions")
def _(w, d):
    sl = write_xlsx(d / "п.xlsx", "Полисы", [
        {"Полис": "1", "Вид": "КАСКО", "Премия": 10000, "Оплачен": "да", "Агент": "Агент 1", "Агент Email": "a1@example.ru"},
        {"Полис": "2", "Вид": "ОСАГО", "Премия": 8000, "Оплачен": "да", "Агент": "Агент 1", "Агент Email": "a1@example.ru"},
        {"Полис": "3", "Вид": "КАСКО", "Премия": 20000, "Оплачен": "нет", "Агент": "Агент 2", "Агент Email": "a2@example.ru"}])
    res, _, _ = run_template(w, "insurance_agent_commissions", {"продажи": str(sl), "ставки_по_видам": "ОСАГО=5, КАСКО=12", "отчёт": str(d / "к.xlsx")})
    assert res.outputs["сводка"][0]["сумма"] == 1600.0 and [m["To"] for m in w.sent] == ["a1@example.ru"]


@scenario("insurance_claim_status_notify")
def _(w, d):
    snap = d / "снимок.json"
    rows = [{"Номер": "У-1", "Статус": "Документы приняты", "Комментарий": "", "Email": "c1@example.ru"},
            {"Номер": "У-2", "Статус": "Нужны документы", "Комментарий": "Пришлите справку", "Email": "c2@example.ru"}]
    st = write_xlsx(d / "с.xlsx", "Убытки", rows)
    run_template(w, "insurance_claim_status_notify", {"статусы": str(st), "снимок": str(snap)})
    assert len(w.sent) == 2
    rows[0]["Статус"] = "Решение о выплате"
    write_xlsx(st, "Убытки", rows)
    w.sent.clear()
    res, _, _ = run_template(w, "insurance_claim_status_notify", {"статусы": str(st), "снимок": str(snap)})
    assert [m["To"] for m in w.sent] == ["c1@example.ru"] and "Решение о выплате" in w.sent[0]["Subject"]


@scenario("insurance_reinsurance_bordereau")
def _(w, d):
    pl = write_xlsx(d / "п.xlsx", "Полисы", [
        {"Полис": "1", "Вид": "Имущество", "Начало": "15.10.2026", "Страховая сумма": 200000000, "Премия": 400000},
        {"Полис": "2", "Вид": "Имущество", "Начало": "15.10.2026", "Страховая сумма": 10000000, "Премия": 20000},
        {"Полис": "3", "Вид": "КАСКО", "Начало": "15.10.2026", "Страховая сумма": 90000000, "Премия": 100000}])
    res, _, _ = run_template(w, "insurance_reinsurance_bordereau", {"портфель": str(pl), "виды": "Имущество, Грузы", "период_с": "01.10.2026",
                                                                    "период_по": "31.12.2026", "удержание": 50000000, "результат": str(d / "б.xlsx")})
    assert res.outputs["итог"] == {"полисов": 1, "премия": 300000.0}


@scenario("manufacturing_material_shortage")
def _(w, d):
    pl = write_xlsx(d / "п.xlsx", "План", [{"Изделие": "И-1", "Количество": 10}, {"Изделие": "И-2", "Количество": 5}])
    bom = write_xlsx(d / "н.xlsx", "Нормы", [{"Изделие": "И-1", "Материал": "Сталь", "Норма": 2}, {"Изделие": "И-2", "Материал": "Сталь", "Норма": 1},
                                             {"Изделие": "И-1", "Материал": "Краска", "Норма": 0.5}])
    st = write_xlsx(d / "о.xlsx", "Остатки", [{"Материал": "Сталь", "Остаток": 20}, {"Материал": "Краска", "Остаток": 10}])
    res, _, _ = run_template(w, "manufacturing_material_shortage", {"план": str(pl), "спецификации": str(bom), "остатки": str(st), "результат": str(d / "д.xlsx")})
    assert res.outputs["дефицит"] == [{"Материал": "Сталь", "Потребность": 25.0, "Остаток": 20.0, "Заказать": 5.0}]


@scenario("manufacturing_supplier_delays")
def _(w, d):
    po = write_xlsx(d / "з.xlsx", "Заказы", [
        {"Заказ": "З-1", "Материал": "Сталь", "Дата поставки": ddmm(-3), "Статус": "Ожидается", "Критично": "да", "Поставщик Email": "s1@example.ru"},
        {"Заказ": "З-2", "Материал": "Краска", "Дата поставки": ddmm(-1), "Статус": "Ожидается", "Критично": "", "Поставщик Email": "s2@example.ru"},
        {"Заказ": "З-3", "Материал": "Болты", "Дата поставки": ddmm(5), "Статус": "Ожидается", "Критично": "да", "Поставщик Email": "s3@example.ru"}])
    run_template(w, "manufacturing_supplier_delays", {"заказы": str(po), "снабжение": "supply@example.ru"})
    assert [m["To"] for m in w.sent] == ["s1@example.ru", "s2@example.ru", "supply@example.ru"] and "просрочки поставок: 1" in w.sent[-1]["Subject"]


@scenario("manufacturing_defects_report")
def _(w, d):
    qc = write_xlsx(d / "о.xlsx", "Контроль", [{"Участок": "Цех 1", "Проверено": 100, "Брак": 1, "Причина": "Размер"},
                                              {"Участок": "Цех 2", "Проверено": 100, "Брак": 5, "Причина": "Покрытие"}])
    res, _, _ = run_template(w, "manufacturing_defects_report", {"журнал": str(qc), "допуск": 2, "отчёт": str(d / "б.xlsx"), "кому": "p@example.ru"})
    assert [x["Участок"] for x in res.outputs["превышение"]] == ["Цех 2"] and "Цех 2: 5.0%" in w.sent[0].get_body().get_content()


@scenario("manufacturing_maintenance_plan")
def _(w, d):
    eq = write_xlsx(d / "о.xlsx", "Оборудование", [
        {"Инв. номер": "001", "Наименование": "Станок 1", "Наработка, ч": 1050, "Наработка на последнем ТО, ч": 0, "Интервал ТО, ч": 1000},
        {"Инв. номер": "002", "Наименование": "Станок 2", "Наработка, ч": 920, "Наработка на последнем ТО, ч": 0, "Интервал ТО, ч": 1000},
        {"Инв. номер": "003", "Наименование": "Станок 3", "Наработка, ч": 100, "Наработка на последнем ТО, ч": 0, "Интервал ТО, ч": 1000}])
    w.task_answers = [("Выполнено", {}, ""), ("Перенести", {}, "")]
    res, _, _ = run_template(w, "manufacturing_maintenance_plan", {"оборудование": str(eq), "порог": 90, "журнал": str(d / "ж.csv")})
    assert len(w.tasks) == 2 and w.tasks[0]["title"].startswith("СРОЧНО") and not w.tasks[1]["title"].startswith("СРОЧНО")


@scenario("utilities_payments_allocation")
def _(w, d):
    pay = write_csv(d / "п.csv", [{"Лицевой счёт": "100-1", "Сумма": "500,50"}, {"Лицевой счёт": "999", "Сумма": "10"}])
    ls = write_xlsx(d / "л.xlsx", "Счета", [{"Лицевой счёт": "1001", "Долг": 1000}])
    res, _, _ = run_template(w, "utilities_payments_allocation", {"реестр": str(pay), "счета": str(ls), "результат": str(d / "р.xlsx")})
    assert read_xlsx(d / "р.xlsx", "Сальдо")[1] == ["1001", 499.5] and len(res.outputs["разбор"]) == 1


@scenario("utilities_resident_requests")
def _(w, d):
    w.inbox = [mail("Протечка!", "Затопило ванную, ул. Тестовая, д. 5, кв. 12", "r1@example.ru"),
               mail("Квитанция", "Неверное начисление за воду", "r2@example.ru")]
    w.task_answers = [("Бригада выехала", {}, "")]
    res, _, _ = run_template(w, "utilities_resident_requests", {"реестр": str(d / "р.csv")})
    assert [z["Тип"] for z in res.outputs["заявки"]] == ["Авария", "Начисления"]
    assert len(w.tasks) == 1 and "ул. Тестовая, д. 5, кв. 12" in w.tasks[0]["description"]


@scenario("utilities_charges_check")
def _(w, d):
    ch = write_xlsx(d / "н.xlsx", "Начисления", [{"ЛС": "1", "Услуга": "ХВС", "Объём": 10, "Тариф": 50, "Начислено": 500},
                                                {"ЛС": "2", "Услуга": "ХВС", "Объём": 10, "Тариф": 45, "Начислено": 450},
                                                {"ЛС": "3", "Услуга": "ГВС", "Объём": 1, "Тариф": 1, "Начислено": 1}])
    tf = write_xlsx(d / "т.xlsx", "Тарифы", [{"Услуга": "ХВС", "Тариф": 50}])
    res, _, _ = run_template(w, "utilities_charges_check", {"начисления": str(ch), "тарифы": str(tf), "предел": 50000, "результат": str(d / "р.xlsx")})
    assert [o["Замечания"] for o in res.outputs["ошибки"]] == ["тариф 45 вместо 50.0; начислено ≠ объём × тариф", "нет тарифа"]


@scenario("utilities_outage_notices")
def _(w, d):
    pl = write_xlsx(d / "г.xlsx", "Работы", [{"Адрес дома": "Тестовая, 5", "Дата": ddmm(2), "С": "10:00", "До": "16:00", "Услуга": "ГВС", "Причина": "ремонт"},
                                            {"Адрес дома": "Тестовая, 7", "Дата": ddmm(20), "С": "10:00", "До": "16:00", "Услуга": "ХВС", "Причина": "ремонт"}])
    rs = write_xlsx(d / "ж.xlsx", "Жители", [{"Адрес дома": "Тестовая, 5", "Email": "r1@example.ru"}, {"Адрес дома": "Тестовая, 7", "Email": "r2@example.ru"}])
    run_template(w, "utilities_outage_notices", {"график": str(pl), "жители": str(rs), "за_дней": 3})
    assert [m["To"] for m in w.sent] == ["r1@example.ru"] and "ГВС" in w.sent[0]["Subject"]


@scenario("telecom_payments_reconcile")
def _(w, d):
    ag = write_csv(d / "а.csv", [{"Транзакция": "T1", "Сумма": "100"}, {"Транзакция": "T2", "Сумма": "200"}, {"Транзакция": "T3", "Сумма": "50"}])
    bl = write_csv(d / "б.csv", [{"Транзакция": "T1", "Сумма": "100"}, {"Транзакция": "T2", "Сумма": "250"}, {"Транзакция": "T4", "Сумма": "10"}])
    res, _, _ = run_template(w, "telecom_payments_reconcile", {"реестр_агента": str(ag), "биллинг": str(bl), "результат": str(d / "р.csv")})
    assert [(r["Транзакция"], r["Причина"]) for r in res.outputs["расхождения"]] == [("T2", "разные суммы"), ("T3", "не зачислено"), ("T4", "нет в реестре агента")]


@scenario("telecom_connection_requests")
def _(w, d):
    rq = write_csv(d / "з.csv", [{"Заявка": "1", "Адрес": "ул. Тестовая, д. 5", "Email": "a@example.ru"},
                                 {"Заявка": "2", "Адрес": "ул. Новая, д. 1", "Email": "b@example.ru"}])
    cv = write_xlsx(d / "п.xlsx", "Дома", [{"Адрес": "улица Тестовая, дом 5"}])
    res, _, _ = run_template(w, "telecom_connection_requests", {"заявки": str(rq), "покрытие": str(cv)})
    assert [x["data"]["Заявка"] for x in w.queues["Подключения"]] == ["1"] and [m["To"] for m in w.sent] == ["b@example.ru"]


@scenario("telecom_number_porting")
def _(w, d):
    rq = write_csv(d / "м.csv", [{"Заявление": "1", "Номер": "8 900 000-00-01", "ФИО в договоре": "Тестов Т.Т.", "ФИО в заявлении": "тестов т.т.", "Долг": "0"},
                                 {"Заявление": "2", "Номер": "+79000000001", "ФИО в договоре": "Тестов Т.Т.", "ФИО в заявлении": "Тестов Т.Т.", "Долг": "0"},
                                 {"Заявление": "3", "Номер": "79000000003", "ФИО в договоре": "Тестов Т.Т.", "ФИО в заявлении": "Иной И.И.", "Долг": "0"},
                                 {"Заявление": "4", "Номер": "123", "ФИО в договоре": "А", "ФИО в заявлении": "А", "Долг": "0"}])
    res, _, _ = run_template(w, "telecom_number_porting", {"заявления": str(rq), "отклонённые": str(d / "о.csv")})
    assert [x["data"]["номер"] for x in w.queues["Перенос номера"]] == ["79000000001"]
    assert [o["Причина"] for o in res.outputs["отклонено"]] == ["повторная заявка", "данные абонента не совпадают", "неверный номер"]


@scenario("telecom_debt_suspension")
def _(w, d):
    db = write_xlsx(d / "д.xlsx", "Абоненты", [{"Договор": "Д-1", "Долг": 500, "Дней долга": 5, "Предупреждён": "", "Email": "a@example.ru"},
                                              {"Договор": "Д-2", "Долг": 900, "Дней долга": 45, "Предупреждён": "да", "Email": "b@example.ru"},
                                              {"Договор": "Д-3", "Долг": 0, "Дней долга": 0, "Предупреждён": "", "Email": "c@example.ru"}])
    w.task_answers = [("Приостановить", {}, "")]
    run_template(w, "telecom_debt_suspension", {"долги": str(db), "дней": 30})
    assert [m["To"] for m in w.sent] == ["a@example.ru"] and [x["data"]["договор"] for x in w.queues["Приостановка услуг"]] == ["Д-2"]


@scenario("clinic_oms_registry_check")
def _(w, d):
    rg = write_xlsx(d / "р.xlsx", "Случаи", [
        {"Случай": "1", "Полис": "1234567890123456", "СНИЛС": "112-233-445 95", "Код услуги": "B01", "Врач": "Терапевт", "Дата начала": "01.11.2026", "Дата окончания": "05.11.2026", "Диагноз МКБ": "J06"},
        {"Случай": "2", "Полис": "12345", "СНИЛС": "112-233-445 96", "Код услуги": "B01", "Врач": "Терапевт", "Дата начала": "01.11.2026", "Дата окончания": "05.11.2026", "Диагноз МКБ": "J06"},
        {"Случай": "3", "Полис": "1234567890123456", "СНИЛС": "", "Код услуги": "B01", "Врач": "", "Дата начала": "01.11.2026", "Дата окончания": "05.11.2026", "Диагноз МКБ": "J06"}])
    res, _, _ = run_template(w, "clinic_oms_registry_check", {"реестр": str(rg), "ошибки_файл": str(d / "о.csv")})
    assert [(o["Случай"], o["Замечания"]) for o in res.outputs["ошибки"]] == [("2", "полис не 16 цифр; СНИЛС неверный"), ("3", "Врач; повтор случая")]


@scenario("clinic_dms_guarantee_requests")
def _(w, d):
    ap = write_xlsx(d / "з.xlsx", "Записи", [{"Полис ДМС": "D1", "Код услуги": "A01", "Дата": ddmm(3), "Страховщик Email": "ins1@example.ru", "Гарантийное письмо": ""},
                                            {"Полис ДМС": "D2", "Код услуги": "A02", "Дата": ddmm(3), "Страховщик Email": "ins1@example.ru", "Гарантийное письмо": ""},
                                            {"Полис ДМС": "D3", "Код услуги": "A03", "Дата": ddmm(3), "Страховщик Email": "ins2@example.ru", "Гарантийное письмо": "есть"}])
    run_template(w, "clinic_dms_guarantee_requests", {"записи": str(ap)})
    assert [m["To"] for m in w.sent] == ["ins1@example.ru"] and "(2)" in w.sent[0]["Subject"]


@scenario("clinic_no_show_report")
def _(w, d):
    ap = write_xlsx(d / "з.xlsx", "Записи", [{"Пациент": "Пациент 1", "Телефон": "+70000000001", "Врач": "Терапевт", "Дата": "01.11.2026", "Статус": "Не пришёл"},
                                            {"Пациент": "Пациент 2", "Телефон": "+70000000002", "Врач": "Терапевт", "Дата": "02.11.2026", "Статус": "Принят"}])
    res, _, _ = run_template(w, "clinic_no_show_report", {"записи": str(ap), "отчёт": str(d / "о.xlsx")})
    assert res.outputs["доли"] == [{"Врач": "Терапевт", "Записей": 2, "Неявок": 1, "Доля, %": 50.0}]
    assert read_xlsx(d / "о.xlsx", "Обзвон")[1][0] == "Пациент 1"


@scenario("clinic_drug_stock_control")
def _(w, d):
    st = write_xlsx(d / "с.xlsx", "Остатки", [{"Позиция": "Шприцы", "Остаток": 5, "Минимум": 20, "Годен до": ddmm(400)},
                                             {"Позиция": "Бинт", "Остаток": 50, "Минимум": 10, "Годен до": ddmm(30)}])
    res, _, _ = run_template(w, "clinic_drug_stock_control", {"склад": str(st), "дней": 60, "результат": str(d / "р.xlsx")})
    assert res.outputs["к_закупке"][0]["Заказать"] == 35 and read_xlsx(d / "р.xlsx", "Истекает срок")[1][0] == "Бинт"


@scenario("gov_interagency_requests")
def _(w, d):
    rq = write_xlsx(d / "ж.xlsx", "Запросы", [
        {"Номер": "М-1", "Ведомство": "Ведомство 1", "Отправлен": ddmm(-20), "Ответ получен": "", "Ответственный Email": "o1@example.ru"},
        {"Номер": "М-2", "Ведомство": "Ведомство 2", "Отправлен": ddmm(0), "Ответ получен": "", "Ответственный Email": "o2@example.ru"},
        {"Номер": "М-3", "Ведомство": "Ведомство 3", "Отправлен": ddmm(-20), "Ответ получен": ddmm(-15), "Ответственный Email": "o3@example.ru"}])
    res, _, _ = run_template(w, "gov_interagency_requests", {"журнал": str(rq), "рабочих_дней": 5, "руководитель": "head@example.ru"})
    assert [m["To"] for m in w.sent] == ["o1@example.ru", "head@example.ru"]
    assert res.outputs["просрочено"][0]["Срок"] == plus_workdays(-20, 5)


@scenario("gov_contracts_control")
def _(w, d):
    ct = write_xlsx(d / "к.xlsx", "Контракты", [
        {"Номер": "К-1", "Поставщик": "ООО «Ромашка»", "Статус": "Исполняется", "Срок исполнения": ddmm(5), "Дата приёмки": "", "Дата оплаты": ""},
        {"Номер": "К-2", "Поставщик": "АО «Василёк»", "Статус": "Принят", "Срок исполнения": ddmm(-30), "Дата приёмки": ddmm(-20), "Дата оплаты": ""},
        {"Номер": "К-3", "Поставщик": "ООО «Лютик»", "Статус": "Принят", "Срок исполнения": ddmm(-30), "Дата приёмки": ddmm(-20), "Дата оплаты": ddmm(-15)}])
    res, _, _ = run_template(w, "gov_contracts_control", {"контракты": str(ct), "дней": 10, "дней_оплаты": 7, "кому": "c@example.ru"})
    assert [к["Номер"] for к in res.outputs["оплата"]] == ["К-2"] and res.outputs["оплата"][0]["Просрочено"] == "да"
    assert "исполнение 1, к оплате 1" in w.sent[0]["Subject"] and "К-2 — до " in w.sent[0].get_content()


@scenario("gov_applications_completeness")
def _(w, d):
    ap = write_csv(d / "з.csv", [{"Номер": "1", "Услуга": "Справка", "Документы": "Паспорт", "Email": "a@example.ru"},
                                 {"Номер": "2", "Услуга": "Субсидия", "Документы": "паспорт, выписка ЕГРН", "Email": "b@example.ru"}])
    res, _, _ = run_template(w, "gov_applications_completeness", {"заявления": str(ap),
                                                                   "перечни": "Субсидия: паспорт + справка о доходах + выписка ЕГРН; Справка: паспорт"})
    assert [x["data"]["заявление"] for x in w.queues["Заявления"]] == ["1"] and res.outputs["неполные"][0]["Недостаёт"] == "справка о доходах"
    assert [m["To"] for m in w.sent] == ["b@example.ru"]


@scenario("gov_reports_consolidation")
def _(w, d):
    (d / "in").mkdir()
    write_xlsx(d / "in" / "Отдел 1.xlsx", "Отчёт", [{"Показатель": "Обращения", "Значение": 10}, {"Показатель": "Ответы", "Значение": 8}])
    write_xlsx(d / "in" / "Отдел 2.xlsx", "Отчёт", [{"Показатель": "Обращения", "Значение": 5}, {"Показатель": "Ответы", "Значение": 5}])
    res, _, _ = run_template(w, "gov_reports_consolidation", {"папка": str(d / "in"), "подразделения": "Отдел 1, Отдел 2, Отдел 3",
                                                              "свод_файл": str(d / "свод.xlsx"), "кому": "h@example.ru"})
    assert res.outputs["не_сдали"] == ["Отдел 3"] and read_xlsx(d / "свод.xlsx", "Свод")[1][:2] == ["Обращения", 15]


@scenario("retail_promo_effect")
def _(w, d):
    rows = [{"Дата": f"{day:02d}.11.2026", "Артикул": "A1", "Количество": "2" if day < 15 else "5", "Выручка": "200" if day < 15 else "400"}
            for day in range(1, 29)]
    sl = write_csv(d / "п.csv", rows)
    res, _, _ = run_template(w, "retail_promo_effect", {"продажи": str(sl), "до_с": "01.11.2026", "акция_с": "15.11.2026", "акция_по": "28.11.2026",
                                                        "отчёт": str(d / "э.xlsx")})
    e = res.outputs["эффект"][0]
    assert (e["В день до"], e["В день в акции"], e["Прирост, %"]) == (2.0, 5.0, 150.0)


@scenario("logistics_route_loading")
def _(w, d):
    od = write_xlsx(d / "з.xlsx", "Заказы", [{"Заказ": "1", "Зона": "Север", "Адрес": "А", "Вес, кг": 800},
                                            {"Заказ": "2", "Зона": "Север", "Адрес": "Б", "Вес, кг": 300},
                                            {"Заказ": "3", "Зона": "Север", "Адрес": "В", "Вес, кг": 500},
                                            {"Заказ": "4", "Зона": "Юг", "Адрес": "Г", "Вес, кг": 100}])
    tr = write_xlsx(d / "м.xlsx", "Машины", [{"Машина": "М-1", "Зона": "Север", "Грузоподъёмность, кг": 1000},
                                            {"Машина": "М-2", "Зона": "Север", "Грузоподъёмность, кг": 500}])
    res, _, _ = run_template(w, "logistics_route_loading", {"заказы": str(od), "машины": str(tr), "результат": str(d / "р.xlsx")})
    assert [z["Заказ"] for z in res.outputs["не_вошли"]] == ["2", "4"]
    assert [(r[-1], r[0]) for r in read_xlsx(d / "р.xlsx", "Маршрутные листы")[1:]] == [("М-1", "1"), ("М-2", "3")]


@scenario("accounting_expense_reports_check")
def _(w, d):
    ex = write_xlsx(d / "а.xlsx", "Расходы", [{"Сотрудник": "С1", "Статья": "Гостиница", "Сумма": 6000, "Дней": 1, "Чек": "да"},
                                             {"Сотрудник": "С1", "Статья": "Такси", "Сумма": 2500, "Дней": 1, "Чек": "нет"},
                                             {"Сотрудник": "С2", "Статья": "Суточные", "Сумма": 2800, "Дней": 3, "Чек": ""}])
    res, _, _ = run_template(w, "accounting_expense_reports_check", {"отчёты": str(ex), "лимиты_по_статьям": "Гостиница=7000, Такси=1500",
                                                                     "суточные": 700, "результат": str(d / "р.xlsx")})
    assert [n["Замечания"] for n in res.outputs["нарушения"]] == ["выше лимита 1500; нет чека", "суточные выше нормы"]


# ================================================================ тесты
def test_every_template_has_scenario():
    missing = sorted({p.stem for p in TEMPLATES} - set(SCENARIOS))
    assert not missing, f"Нет сценария прогона для шаблонов: {missing}"


@pytest.mark.parametrize("slug", sorted(SCENARIOS))
def test_template_runs(slug, world, tmp_path):
    SCENARIOS[slug](world, tmp_path)
