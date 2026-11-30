"""Генератор галереи шаблонов процессов (templates/*/*.json).

    python tools/build_templates.py

Каждый шаблон — готовый граф блоков с понятными подписями и заглушками
параметров; после создания процесса из шаблона остаётся подставить свои
адреса, пути, селекторы и имена секретов.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rpa_engine import validate  # noqa: E402


class Flow:
    """Построитель графа: цепочка блоков с ветками."""

    def __init__(self) -> None:
        self.nodes: List[Dict[str, Any]] = [{"id": "start", "type": "core.start", "params": {}}]
        self.edges: List[Dict[str, Any]] = []
        self.pos: Dict[str, Tuple[int, int]] = {"start": (0, 0)}

    def node(self, nid: str, type_: str, label: str, col: int, row: int, **params: Any) -> str:
        self.nodes.append({"id": nid, "type": type_, "label": label, "params": params})
        self.pos[nid] = (col, row)
        return nid

    def link(self, src: str, dst: str, handle: str = "out") -> None:
        self.edges.append({"id": f"e{len(self.edges)}", "source": src, "sourceHandle": handle, "target": dst})

    def chain(self, *ids: str) -> None:
        for a, b in zip(ids, ids[1:]):
            self.link(a, b)

    def build(self, variables: List[Dict[str, Any]], outputs: List[str]) -> Dict[str, Any]:
        for n in self.nodes:
            c, r = self.pos[n["id"]]
            n["position"] = {"x": 40 + c * 330, "y": 40 + r * 170}
        return {"variables": variables, "outputs": outputs, "nodes": self.nodes, "edges": self.edges}


def end(f: Flow, col: int, row: int, nid: str = "end") -> str:
    return f.node(nid, "core.end", "Готово", col, row)


TEMPLATES: List[Dict[str, Any]] = []


def template(group: str, slug: str, name: str, category: str, description: str, minutes: int,
             tags: List[str], requires: Optional[List[str]] = None):
    def deco(fn):
        TEMPLATES.append({"group": group, "slug": slug, "name": name, "category": category,
                          "description": description, "minutes_saved": minutes, "tags": tags,
                          "requires": requires or [], "definition": fn()})
        return fn
    return deco


# ================================================================ БАНК
@template("bank", "cbr_rates_daily", "Курсы валют ЦБ РФ в Excel и Telegram", "Банк",
          "Каждое утро загружает официальные курсы Банка России, дописывает строку в журнал курсов "
          "Excel и отправляет сводку USD/EUR/CNY в чат казначейства.", 10, ["ЦБ РФ", "казначейство", "Excel"])
def _():
    f = Flow()
    f.node("rates", "bank.cbr_rates", "Курсы ЦБ на сегодня", 1, 0, result="rates")
    f.node("book", "excel.open", "Журнал курсов", 2, 0, path="{{ журнал }}", book="курсы", create=True)
    f.node("row", "excel.append_row", "Добавить строку", 3, 0, book="курсы", sheet="Курсы",
           values="[rates['date'], rates['rates']['USD']['per_unit'], rates['rates']['EUR']['per_unit'], "
                  "rates['rates']['CNY']['per_unit']]")
    f.node("save", "excel.save", "Сохранить", 4, 0, book="курсы")
    f.node("msg", "notify.telegram", "Сводка в Telegram", 1, 1, token="telegram_bot", chat_id="{{ чат }}",
           text="Курсы ЦБ на {{ rates['date'] }}:\nUSD {{ rates['rates']['USD']['per_unit'] }}\n"
                "EUR {{ rates['rates']['EUR']['per_unit'] }}\nCNY {{ rates['rates']['CNY']['per_unit'] }}")
    end(f, 2, 1)
    f.chain("start", "rates", "book", "row", "save", "msg", "end")
    return f.build([{"name": "журнал", "default": "D:\\Казначейство\\курсы_цб.xlsx"},
                    {"name": "чат", "default": "-1001234567890"}], ["rates"])


@template("bank", "key_rate_monitor", "Мониторинг ключевой ставки ЦБ", "Банк",
          "Проверяет ключевую ставку Банка России и при изменении сообщает в Яндекс Мессенджер и "
          "создаёт задачу в Трекере на пересмотр ставок по продуктам.", 15, ["ЦБ РФ", "ALM", "Яндекс"])
def _():
    f = Flow()
    f.node("kr", "bank.cbr_key_rate", "Ключевая ставка за 30 дней", 1, 0, days=30, result="ставки")
    f.node("calc", "core.python", "Сравнить с прошлым значением", 2, 0,
           code="текущая = ставки[-1]['rate'] if ставки else None\n"
                "прошлая = next((s['rate'] for s in reversed(ставки) if s['rate'] != текущая), текущая)\n"
                "изменилась = текущая != прошлая and ставки[-1]['date'] >= str(today() - datetime.timedelta(days=1))")
    f.node("if", "core.if", "Изменилась?", 3, 0, condition="изменилась")
    f.node("msg", "yandex.messenger", "Сообщение в Мессенджер", 4, 0, token="yandex_bot", chat_id="{{ чат }}",
           text="Ключевая ставка изменена: {{ прошлая }}% → {{ текущая }}%")
    f.node("task", "yandex.tracker_issue", "Задача в Трекер", 5, 0, token="yandex_oauth", org_id="{{ организация }}",
           queue="ALM", summary="Пересмотреть ставки: ключевая {{ текущая }}%",
           description="Банк России изменил ключевую ставку с {{ прошлая }}% до {{ текущая }}%.")
    f.node("same", "core.log", "Без изменений", 3, 1, message="Ставка без изменений: {{ текущая }}%")
    end(f, 6, 0)
    f.chain("start", "kr", "calc", "if")
    f.link("if", "msg", "true")
    f.chain("msg", "task", "end")
    f.link("if", "same", "false")
    f.link("same", "end")
    return f.build([{"name": "чат", "default": "0/0/xxxxxxxx"}, {"name": "организация", "default": "bpf..."}],
                   ["текущая"])


@template("bank", "statement_1c_registry", "Выписка 1С → реестр операций Excel", "Банк",
          "Разбирает выписку в формате 1CClientBankExchange (kl_to_1c.txt), выгружает операции в Excel и "
          "считает обороты по контрагентам.", 30, ["1С", "выписка", "Excel"])
def _():
    f = Flow()
    f.node("read", "bank.read_1c", "Прочитать выписку", 1, 0, path="{{ файл_выписки }}", result="выписка")
    f.node("ops", "core.python", "Операции в таблицу", 2, 0,
           code="операции = [{'Дата': d.get('Дата'), 'Номер': d.get('Номер'), 'Сумма': d.get('Сумма'),\n"
                "             'Плательщик': d.get('Плательщик'), 'Получатель': d.get('Получатель'),\n"
                "             'ИНН получателя': d.get('ПолучательИНН'), 'Назначение': d.get('НазначениеПлатежа')}\n"
                "            for d in выписка['documents']]")
    f.node("grp", "table.group_sum", "Обороты по получателям", 3, 0, rows="операции", by="Получатель", sum="Сумма",
           result="обороты")
    f.node("book", "excel.open", "Новая книга", 4, 0, path="{{ отчёт }}", book="реестр", create=True)
    f.node("t1", "excel.write_table", "Лист «Операции»", 1, 1, book="реестр", sheet="Операции", rows="операции")
    f.node("t2", "excel.write_table", "Лист «Обороты»", 2, 1, book="реестр", sheet="Обороты", rows="обороты")
    f.node("save", "excel.save", "Сохранить", 3, 1, book="реестр")
    end(f, 4, 1)
    f.chain("start", "read", "ops", "grp", "book", "t1", "t2", "save", "end")
    return f.build([{"name": "файл_выписки", "default": "D:\\Обмен\\kl_to_1c.txt"},
                    {"name": "отчёт", "default": "D:\\Отчёты\\реестр_операций.xlsx"}], ["обороты"])


@template("bank", "payments_reconciliation", "Сверка платежей: выписка банка ↔ реестр 1С", "Банк",
          "Сверяет операции из выписки клиент-банка с реестром оплат из 1С по номеру документа и сумме. "
          "Расхождения — в Excel и письмом бухгалтеру.", 90, ["сверка", "1С", "почта"])
def _():
    f = Flow()
    f.node("st", "bank.read_1c", "Выписка банка", 1, 0, path="{{ выписка }}", result="выписка")
    f.node("reg", "onec.query", "Реестр оплат из 1С", 2, 0, base_url="{{ odata_1c }}", username="robot",
           password="onec_password", entity="Document_ПлатежноеПоручениеИсходящее",
           filter="Date ge datetime'{{ (today() - datetime.timedelta(days=1)).isoformat() }}T00:00:00'",
           select="Number,Date,СуммаДокумента", result="реестр")
    f.node("cmp", "table.compare", "Сверить", 3, 0, left="выписка['documents']", right="реестр",
           key="Номер|Number", value="Сумма|СуммаДокумента", tolerance=0.01, result="сверка")
    f.node("if", "core.if", "Есть расхождения?", 4, 0,
           condition="сверка['mismatched'] or сверка['only_left'] or сверка['only_right']")
    f.node("book", "excel.open", "Отчёт о расхождениях", 1, 1, path="{{ отчёт }}", book="сверка", create=True)
    f.node("w1", "excel.write_table", "Расхождения сумм", 2, 1, book="сверка", sheet="Суммы",
           rows="[{'Номер': m['key'], 'Банк': m['left']['Сумма'], '1С': m['right']['СуммаДокумента'], "
                "'Разница': m['difference']} for m in сверка['mismatched']]")
    f.node("w2", "excel.write_table", "Нет в 1С", 3, 1, book="сверка", sheet="Нет в 1С", rows="сверка['only_left']")
    f.node("save", "excel.save", "Сохранить", 4, 1, book="сверка")
    f.node("mail", "email.send", "Письмо бухгалтеру", 5, 1, host="smtp.yandex.ru", port=465, security="ssl",
           username="robot@bank.ru", password="smtp_password", sender="robot@bank.ru", to="{{ бухгалтер }}",
           subject="Расхождения сверки за {{ today().strftime('%d.%m.%Y') }}",
           body="Расхождений сумм: {{ len(сверка['mismatched']) }}, нет в 1С: {{ len(сверка['only_left']) }}, "
                "нет в банке: {{ len(сверка['only_right']) }}. Отчёт во вложении.",
           attachments="{{ отчёт }}")
    f.node("ok", "core.log", "Всё сошлось", 4, 2, message="Сверка без расхождений: {{ len(сверка['matched']) }} документов")
    end(f, 6, 1)
    f.chain("start", "st", "reg", "cmp", "if")
    f.link("if", "book", "true")
    f.chain("book", "w1", "w2", "save", "mail", "end")
    f.link("if", "ok", "false")
    f.link("ok", "end")
    return f.build([{"name": "выписка", "default": "D:\\Обмен\\kl_to_1c.txt"},
                    {"name": "odata_1c", "default": "http://1c-srv/buh/odata/standard.odata"},
                    {"name": "отчёт", "default": "D:\\Сверки\\сверка.xlsx"},
                    {"name": "бухгалтер", "default": "buh@bank.ru"}], ["сверка"])


@template("bank", "counterparty_egrul_check", "Проверка контрагентов по ЕГРЮЛ (KYC)", "Банк",
          "Берёт список ИНН из Excel, проверяет контрольные суммы, получает сведения ЕГРЮЛ/ЕГРИП и отмечает "
          "ликвидированные и несуществующие компании.", 120, ["KYC", "ФНС", "контрагенты"])
def _():
    f = Flow()
    f.node("book", "excel.open", "Список контрагентов", 1, 0, path="{{ файл }}", book="контрагенты")
    f.node("rows", "excel.read_table", "Прочитать таблицу", 2, 0, book="контрагенты", sheet="Лист1", result="список")
    f.node("loop", "core.for_each", "По каждому ИНН", 3, 0, collection="список", item="к")
    f.node("inn", "bank.validate", "ИНН корректен?", 3, 1, kind="inn", value="{{ к['ИНН'] }}")
    f.node("egrul", "bank.egrul", "Запрос в ЕГРЮЛ", 4, 1, query="{{ к['ИНН'] }}", result="сведения")
    f.node("delay", "core.delay", "Пауза (лимиты ФНС)", 5, 1, seconds=2)
    f.node("okrow", "excel.append_row", "Результат", 6, 1, book="контрагенты", sheet="Проверка",
           values="[к['ИНН'], сведения[0]['name'], сведения[0]['ogrn'], сведения[0]['director'], "
                  "'ПРЕКРАЩЕНА ' + сведения[0]['terminated'] if сведения[0]['terminated'] else 'действует']")
    f.node("nf", "excel.append_row", "Не найден", 4, 2, book="контрагенты", sheet="Проверка",
           values="[к['ИНН'], '', '', '', 'не найден в ЕГРЮЛ']")
    f.node("bad", "excel.append_row", "Ошибка в ИНН", 3, 2, book="контрагенты", sheet="Проверка",
           values="[к['ИНН'], '', '', '', 'неверная контрольная сумма ИНН']")
    f.node("save", "excel.save", "Сохранить", 4, 0, book="контрагенты")
    end(f, 5, 0)
    f.chain("start", "book", "rows", "loop")
    f.link("loop", "inn", "body")
    f.link("inn", "egrul", "valid")
    f.link("inn", "bad", "invalid")
    f.link("egrul", "delay", "found")
    f.link("egrul", "nf", "not_found")
    f.link("delay", "okrow")
    f.link("loop", "save", "done")
    f.link("save", "end")
    return f.build([{"name": "файл", "default": "D:\\KYC\\контрагенты.xlsx"}], [])


@template("bank", "aml_screening_115fz", "Скрининг клиентов по перечням (115-ФЗ)", "Банк",
          "Ежедневно сверяет клиентов из базы с перечнем Росфинмониторинга и стоп-листами банка: точное "
          "совпадение по ИНН и нечёткое по ФИО. Совпадения — в очередь комплаенс-контроля и задачу в Трекер.",
          180, ["AML", "115-ФЗ", "комплаенс", "очереди"])
def _():
    f = Flow()
    f.node("cl", "db.query", "Клиенты из АБС", 1, 0, connection="postgresql+psycopg://rpa:{password}@abs-db/abs",
           password="abs_db_password", sql="SELECT client_id, full_name AS name, inn FROM clients WHERE active",
           result="клиенты")
    f.node("lst", "files.read_csv", "Перечень (CSV)", 2, 0, path="{{ перечень }}", delimiter=";", result="перечень")
    f.node("scr", "bank.screen", "Сверка с перечнем", 3, 0, subjects="клиенты", watchlist="перечень",
           list_name_field="ФИО", list_inn_field="ИНН", threshold=0.9, result="совпадения")
    f.node("q", "queue.add", "В очередь комплаенса", 4, 0, queue="Комплаенс: совпадения", many=True,
           data="{{ совпадения }}", priority=10)
    f.node("task", "yandex.tracker_issue", "Задача контролёру", 5, 0, token="yandex_oauth",
           org_id="{{ организация }}", queue="AML", summary="Совпадения с перечнем: {{ len(совпадения) }}",
           description="Проверьте элементы очереди «Комплаенс: совпадения».")
    f.node("clean", "core.log", "Совпадений нет", 4, 1, message="Проверено клиентов: {{ len(клиенты) }}, совпадений нет")
    end(f, 6, 0)
    f.chain("start", "cl", "lst", "scr")
    f.link("scr", "q", "hits")
    f.chain("q", "task", "end")
    f.link("scr", "clean", "clean")
    f.link("clean", "end")
    return f.build([{"name": "перечень", "default": "D:\\AML\\перечень_рфм.csv"},
                    {"name": "организация", "default": "bpf..."}], ["совпадения"])


@template("bank", "passport_onboarding", "Открытие счёта: распознавание паспорта", "Банк",
          "Забирает сканы паспортов из почтового ящика отделений, распознаёт поля по шаблону «Паспорт РФ» "
          "(с проверкой MRZ), проверяет ИНН и создаёт анкету клиента через API. Сомнительные случаи — в очередь "
          "ручной проверки.", 12, ["OCR", "паспорт", "онбординг", "очереди"], ["Tesseract или Yandex Vision"])
def _():
    f = Flow()
    f.node("mail", "email.read", "Письма с паспортами", 1, 0, host="imap.yandex.ru", username="onboarding@bank.ru",
           password="imap_password", criteria='UNSEEN SUBJECT "паспорт"', attachments_dir="D:\\Онбординг\\входящие",
           result="письма")
    f.node("files", "core.python", "Список вложений", 2, 0,
           code="сканы = [a['path'] for m in письма for a in m['attachments'] "
                "if a['name'].lower().endswith(('.jpg', '.jpeg', '.png', '.pdf'))]")
    f.node("loop", "core.for_each", "По каждому скану", 3, 0, collection="сканы", item="скан")
    f.node("ocr", "ocr.extract", "Паспорт РФ", 3, 1, file="{{ скан }}", template="passport_rf", engine="yandex",
           yandex="yandex", result="паспорт")
    f.node("api", "http.request", "Создать анкету", 4, 1, method="POST", url="{{ crm }}/api/clients",
           headers="{\"Authorization\": \"Bearer {{ secret('crm_token') }}\"}", body_type="json",
           body="{{ паспорт['fields'] }}", result="анкета")
    f.node("review", "queue.add", "На ручную проверку", 4, 2, queue="Проверка документов",
           data="{{ {'файл': скан, 'распознано': паспорт['fields'], 'нет': паспорт['missing'], "
                "'ошибки': паспорт['errors']} }}", reference="{{ скан }}")
    end(f, 4, 0)
    f.chain("start", "mail", "files", "loop")
    f.link("loop", "ocr", "body")
    f.link("ocr", "api", "ok")
    f.link("ocr", "review", "review")
    f.link("api", "review", "error")
    f.link("loop", "end", "done")
    return f.build([{"name": "crm", "default": "https://crm.bank.local"}], [])


@template("bank", "fns_decisions_queue", "Решения ФНС о приостановлении операций", "Банк",
          "Читает входящие решения и запросы ФНС/ФССП (XML во вложениях), извлекает ИНН, номер и дату решения "
          "и ставит в очередь на исполнение с наивысшим приоритетом и SLA.", 25, ["ФНС", "311-П", "очереди"])
def _():
    f = Flow()
    f.node("mail", "email.read", "Входящие от ФНС", 1, 0, host="imap.bank.local", port=993,
           username="fns@bank.ru", password="imap_password", criteria='UNSEEN FROM "nalog"',
           attachments_dir="D:\\ФНС\\входящие", move_to="Обработано", result="письма")
    f.node("files", "core.python", "XML-вложения", 2, 0,
           code="файлы = [a['path'] for m in письма for a in m['attachments'] if a['name'].lower().endswith('.xml')]")
    f.node("loop", "core.for_each", "По каждому файлу", 3, 0, collection="файлы", item="файл")
    f.node("xml", "data.parse_xml", "Разобрать XML", 3, 1, source="{{ файл }}", result="док")
    f.node("map", "core.python", "Ключевые реквизиты", 4, 1,
           code="import re\nтекст = json.dumps(док, ensure_ascii=False)\n"
                "def найти(шаблон):\n    m = re.search(шаблон, текст)\n    return m.group(1) if m else None\n"
                "решение = {'файл': файл, 'ИНН': найти(r'\"@ИННЮЛ\": \"(\\d{10})\"') or найти(r'\"@ИННФЛ\": \"(\\d{12})\"'),\n"
                "           'номер': найти(r'\"@НомРеш\\w*\": \"([^\"]+)\"'), 'дата': найти(r'\"@ДатаРеш\\w*\": \"([^\"]+)\"')}")
    f.node("q", "queue.add", "В очередь исполнения", 5, 1, queue="Решения ФНС", data="{{ решение }}",
           reference="{{ решение['номер'] }}", priority=100)
    end(f, 4, 0)
    f.chain("start", "mail", "files", "loop")
    f.link("loop", "xml", "body")
    f.chain("xml", "map", "q")
    f.link("loop", "end", "done")
    return f.build([], [])


@template("bank", "abs_citrix_payments", "Ввод платёжек в АБС через Citrix", "Банк",
          "Робот-исполнитель очереди: берёт платёж, в сессии Citrix открывает форму АБС, находит поля по "
          "надписям (OCR) и образцам кнопок, вводит реквизиты, сохраняет скриншот и закрывает элемент. "
          "При сбое элемент вернётся в очередь.", 6, ["Citrix", "АБС", "Vision", "очереди"],
          ["Tesseract", "pyautogui", "OpenCV"])
def _():
    f = Flow()
    f.node("act", "desktop.activate", "Окно Citrix", 1, 0, window="Citrix Workspace|АБС")
    f.node("next", "queue.next", "Следующий платёж", 2, 0, queue="Платежи в АБС", item="item")
    f.node("new", "vision.click_image", "Кнопка «Новый документ»", 3, 0, image="образцы/новый_документ.png",
           confidence=0.85, timeout=20)
    f.node("w1", "vision.wait_text", "Форма открылась", 4, 0, text="Платёжное поручение", timeout=30)
    f.node("acc", "vision.click_text", "Поле «Счёт получателя»", 5, 0, text="Счёт получателя", offset="220,0")
    f.node("t1", "vision.type", "Ввести счёт", 5, 1, text="{{ item['data']['счёт'] }}", hotkey="tab")
    f.node("bik", "vision.click_text", "Поле «БИК»", 4, 1, text="БИК", offset="160,0")
    f.node("t2", "vision.type", "Ввести БИК", 3, 1, text="{{ item['data']['бик'] }}", hotkey="tab")
    f.node("sum", "vision.click_text", "Поле «Сумма»", 2, 1, text="Сумма", offset="160,0")
    f.node("t3", "vision.type", "Ввести сумму", 1, 1, text="{{ '%.2f' % item['data']['сумма'] }}", hotkey="tab")
    f.node("pur", "vision.type", "Назначение платежа", 1, 2, text="{{ item['data']['назначение'] }}")
    f.node("save", "vision.type", "Сохранить (F2)", 2, 2, hotkey="f2")
    f.node("w2", "vision.wait_text", "Документ сохранён", 3, 2, text="сохранен", timeout=20)
    f.node("shot", "vision.screenshot", "Скриншот", 4, 2, name="платёж_{{ item['id'] }}.png")
    f.node("done", "queue.complete", "Платёж введён", 5, 2, item="item")
    f.node("fail", "queue.fail", "Ошибка ввода", 3, 3, item="item", error="{{ last_error }}")
    f.node("esc", "vision.type", "Закрыть форму", 4, 3, hotkey="esc")
    end(f, 0, 1)
    f.chain("start", "act", "next")
    f.link("next", "new", "item")
    f.link("next", "end", "empty")
    f.link("new", "w1")
    f.link("w1", "acc", "found")
    f.chain("acc", "t1", "bik", "t2", "sum", "t3", "pur", "save", "w2")
    f.link("w2", "shot", "found")
    f.chain("shot", "done")
    f.link("w2", "fail", "not_found")
    f.link("new", "fail", "error")
    f.link("w1", "fail", "not_found")
    f.link("fail", "esc")
    f.link("esc", "next")
    f.link("done", "next")
    return f.build([], [])


@template("bank", "loan_applications_ai", "Кредитные заявки: извлечение данных ИИ", "Банк",
          "Разбирает PDF-анкеты заёмщиков из папки: ИИ извлекает ФИО, ИНН, доход, сумму и срок, робот "
          "проверяет ИНН, записывает заявку в базу скоринга и уведомляет кредитный отдел.", 20,
          ["ИИ", "кредиты", "PDF", "SQL"], ["Подключение в «Модели ИИ»"])
def _():
    f = Flow()
    f.node("ls", "files.list", "Новые анкеты", 1, 0, folder="{{ папка }}", pattern="*.pdf", result="анкеты")
    f.node("arch", "files.create_folder", "Папка архива", 1, 1, path="{{ os.path.join(папка, 'обработано') }}")
    f.node("loop", "core.for_each", "По каждой анкете", 2, 0, collection="анкеты", item="анкета")
    f.node("txt", "docs.pdf_text", "Текст PDF", 2, 1, path="{{ анкета }}", result="текст")
    f.node("ai", "ai.extract", "Извлечь поля (ИИ)", 3, 1, text="{{ текст }}", files="",
           fields="фио: ФИО заёмщика\nинн: ИНН заёмщика\nдоход: ежемесячный доход, руб\n"
                  "сумма: запрошенная сумма кредита, руб\nсрок: срок кредита, месяцев\nтелефон: контактный телефон",
           result="заявка")
    f.node("inn", "bank.validate", "ИНН корректен?", 4, 1, kind="inn", value="{{ заявка['инн'] }}")
    f.node("db", "db.execute", "В базу скоринга", 5, 1, connection="postgresql+psycopg://rpa:{password}@scoring/db",
           password="scoring_db_password",
           sql="INSERT INTO applications (fio, inn, income, amount, term, phone, source) "
               "VALUES (:фио, :инн, :доход, :сумма, :срок, :телефон, 'rpa')", params="{{ заявка }}")
    f.node("mv", "files.move", "В архив", 6, 1, source="{{ анкета }}", target="{{ os.path.join(папка, 'обработано') }}")
    f.node("bad", "queue.add", "На проверку менеджеру", 4, 2, queue="Заявки: ручная проверка",
           data="{{ dict(заявка, файл=анкета) }}", reference="{{ анкета }}")
    f.node("note", "notify.telegram", "Сводка кредитному отделу", 3, 0, token="telegram_bot", chat_id="{{ чат }}",
           text="Обработано анкет: {{ len(анкеты) }}")
    end(f, 4, 0)
    f.chain("start", "ls", "arch", "loop")
    f.link("loop", "txt", "body")
    f.chain("txt", "ai", "inn")
    f.link("inn", "db", "valid")
    f.link("inn", "bad", "invalid")
    f.link("db", "mv")
    f.link("loop", "note", "done")
    f.link("note", "end")
    return f.build([{"name": "папка", "default": "D:\\Кредиты\\анкеты"}, {"name": "чат", "default": "-100123"}], [])


@template("bank", "client_requests_triage", "Обращения клиентов: классификация и задачи", "Банк",
          "Читает почту контакт-центра, ИИ определяет тему обращения (YandexGPT/GigaChat/Claude), робот создаёт "
          "задачу в Яндекс Трекере нужной очереди и отправляет клиенту подтверждение с номером.", 8,
          ["ИИ", "контакт-центр", "Яндекс Трекер", "почта"], ["Подключение в «Модели ИИ»"])
def _():
    f = Flow()
    f.node("mail", "email.read", "Новые обращения", 1, 0, host="imap.yandex.ru", username="support@bank.ru",
           password="imap_password", criteria="UNSEEN", limit=50, result="письма")
    f.node("loop", "core.for_each", "По каждому письму", 2, 0, collection="письма", item="письмо")
    f.node("cls", "ai.classify", "Тема обращения", 2, 1, text="{{ письмо['subject'] }}\n{{ письмо['text'] }}",
           categories="блокировка карты\nоспаривание операции\nзапрос выписки или справки\nкредиты и ипотека\n"
                      "жалоба на обслуживание\nдругое", result="тема")
    f.node("map", "core.set_variable", "Очередь Трекера", 3, 1, name="очередь",
           value="{{ {'блокировка карты': 'CARDS', 'оспаривание операции': 'DISPUTE', "
                 "'кредиты и ипотека': 'LOANS'}.get(тема, 'SUPPORT') }}")
    f.node("task", "yandex.tracker_issue", "Задача в Трекер", 4, 1, token="yandex_oauth", org_id="{{ организация }}",
           queue="{{ очередь }}", summary="[{{ тема }}] {{ письмо['subject'] }}",
           description="От: {{ письмо['from'] }}\n\n{{ письмо['text'][:5000] }}", result="задача")
    f.node("reply", "email.send", "Подтверждение клиенту", 5, 1, host="smtp.yandex.ru", port=465, security="ssl",
           username="support@bank.ru", password="smtp_password", sender="support@bank.ru", to="{{ письмо['from'] }}",
           subject="Обращение {{ задача }} зарегистрировано",
           body="Здравствуйте!\n\nВаше обращение зарегистрировано под номером {{ задача }} "
                "(тема: {{ тема }}). Мы ответим в течение одного рабочего дня.\n\nБанк")
    end(f, 3, 0)
    f.chain("start", "mail", "loop")
    f.link("loop", "cls", "body")
    f.chain("cls", "map", "task", "reply")
    f.link("loop", "end", "done")
    return f.build([{"name": "организация", "default": "bpf..."}], [])


@template("bank", "overdue_notifications", "Уведомления о просроченной задолженности", "Банк",
          "Выбирает из АБС клиентов с просрочкой, формирует персональные письма по шаблону с суммой "
          "прописью и ведёт журнал отправки в Excel.", 60, ["взыскание", "SQL", "почта"])
def _():
    f = Flow()
    f.node("q", "db.query", "Просрочка из АБС", 1, 0, connection="mssql+pyodbc://rpa:{password}@abs/ABS?driver=ODBC+Driver+18+for+SQL+Server",
           password="abs_db_password",
           sql="SELECT contract, client_name, email, overdue_amount, overdue_days FROM v_overdue "
               "WHERE overdue_days BETWEEN :d1 AND :d2 AND email IS NOT NULL",
           params="{\"d1\": 5, \"d2\": 30}", result="должники")
    f.node("book", "excel.open", "Журнал", 2, 0, path="{{ журнал }}", book="журнал", create=True)
    f.node("loop", "core.for_each", "По каждому клиенту", 3, 0, collection="должники", item="д")
    f.node("words", "bank.amount_words", "Сумма прописью", 3, 1, amount="{{ д['overdue_amount'] }}", result="прописью")
    f.node("text", "text.template", "Текст письма", 4, 1, result="письмо",
           template="Уважаемый(ая) {{ д['client_name'] }}!\n\nПо договору {{ д['contract'] }} образовалась "
                    "просроченная задолженность {{ '%.2f' % д['overdue_amount'] }} руб. ({{ прописью }}), "
                    "срок просрочки {{ д['overdue_days'] }} дн.\nПросим погасить задолженность в ближайшее время.")
    f.node("send", "email.send", "Отправить", 5, 1, host="smtp.bank.local", port=587, security="starttls",
           username="collect@bank.ru", password="smtp_password", sender="collect@bank.ru", to="{{ д['email'] }}",
           subject="Просроченная задолженность по договору {{ д['contract'] }}", body="{{ письмо }}")
    f.node("log", "excel.append_row", "Отметка в журнале", 6, 1, book="журнал", sheet="Отправлено",
           values="[str(now())[:16], д['contract'], д['email'], д['overdue_amount']]")
    f.node("save", "excel.save", "Сохранить журнал", 4, 0, book="журнал")
    end(f, 5, 0)
    f.chain("start", "q", "book", "loop")
    f.link("loop", "words", "body")
    f.chain("words", "text", "send", "log")
    f.link("loop", "save", "done")
    f.link("save", "end")
    return f.build([{"name": "журнал", "default": "D:\\Взыскание\\журнал.xlsx"}], [])


@template("bank", "payroll_payments_file", "Реестр выплат Excel → платёжки 1С → Яндекс Диск", "Банк",
          "Читает реестр выплат из Excel, проверяет ключ счёта по БИК, формирует файл платёжных поручений "
          "1CClientBankExchange, кладёт его на Яндекс Диск и сообщает в Мессенджер.", 45,
          ["платежи", "1С", "Яндекс Диск"])
def _():
    f = Flow()
    f.node("book", "excel.open", "Реестр выплат", 1, 0, path="{{ реестр }}", book="реестр")
    f.node("rows", "excel.read_table", "Строки реестра", 2, 0, book="реестр", sheet="Выплаты", result="выплаты")
    f.node("chk", "core.python", "Проверить счета", 3, 0,
           code="from rpa_engine.banking import check_account, check_inn\n"
                "ошибки = [в for в in выплаты if not check_account(в['Счёт'], в['БИК']) or not check_inn(в['ИНН'])]\n"
                "платежи = [{'Сумма': в['Сумма'], 'Получатель': в['Получатель'], 'ПолучательИНН': в['ИНН'],\n"
                "            'ПолучательСчет': в['Счёт'], 'ПолучательБИК': в['БИК'],\n"
                "            'НазначениеПлатежа': в['Назначение']} for в in выплаты if в not in ошибки]")
    f.node("if", "core.if", "Есть ошибки?", 4, 0, condition="ошибки")
    f.node("stop", "core.fail", "Остановить", 4, 1, message="Ошибки в реквизитах: {{ [о['Получатель'] for о in ошибки] }}")
    f.node("file", "bank.write_1c", "Файл платёжек", 5, 0, payments="платежи", account="{{ счёт_банка }}",
           path="{{ os.path.join(папка, '1c_to_kl.txt') }}")
    f.node("disk", "yadisk.upload", "На Яндекс Диск", 6, 0, token="yandex_oauth", file="{{ os.path.join(папка, '1c_to_kl.txt') }}",
           path="disk:/Платежи/{{ today().isoformat() }}/")
    f.node("msg", "yandex.messenger", "Сообщить", 6, 1, token="yandex_bot", chat_id="{{ чат }}",
           text="Сформировано платёжек: {{ len(платежи) }} на сумму {{ sum(п['Сумма'] for п in платежи) }} руб.")
    end(f, 7, 1)
    f.chain("start", "book", "rows", "chk", "if")
    f.link("if", "stop", "true")
    f.link("if", "file", "false")
    f.chain("file", "disk", "msg", "end")
    return f.build([{"name": "реестр", "default": "D:\\Выплаты\\реестр.xlsx"},
                    {"name": "счёт_банка", "default": "40702810900000000001"},
                    {"name": "папка", "default": "D:\\Выплаты"}, {"name": "чат", "default": "0/0/xxx"}], [])


@template("bank", "regulatory_report_s3", "Ежедневная отчётность в Object Storage", "Банк",
          "Собирает данные отчёта SQL-запросом, сохраняет в Excel, загружает в Yandex Object Storage и "
          "отправляет временную ссылку в Telegram.", 40, ["отчётность", "SQL", "Yandex Object Storage"])
def _():
    f = Flow()
    f.node("q", "db.query", "Данные отчёта", 1, 0, connection="postgresql+psycopg://rpa:{password}@dwh/dwh",
           password="dwh_password",
           sql="SELECT branch, product, SUM(balance) AS balance FROM balances WHERE dt = CURRENT_DATE - 1 "
               "GROUP BY branch, product ORDER BY branch", result="данные")
    f.node("book", "excel.open", "Книга", 2, 0, path="{{ файл }}", book="отчёт", create=True)
    f.node("w", "excel.write_table", "Таблица", 3, 0, book="отчёт", sheet="Остатки", rows="данные")
    f.node("save", "excel.save", "Сохранить", 4, 0, book="отчёт")
    f.node("up", "s3.upload", "В Object Storage", 1, 1, access_key="YCAJ...", secret_key="yandex_s3_secret",
           bucket="bank-reports", file="{{ файл }}", key="daily/{{ today().isoformat() }}/остатки.xlsx", result="ключ")
    f.node("link", "s3.link", "Временная ссылка", 2, 1, access_key="YCAJ...", secret_key="yandex_s3_secret",
           bucket="bank-reports", key="{{ ключ }}", expires=86400, result="ссылка")
    f.node("tg", "notify.telegram", "Ссылка в Telegram", 3, 1, token="telegram_bot", chat_id="{{ чат }}",
           text="Отчёт об остатках за вчера: {{ ссылка }}")
    end(f, 4, 1)
    f.chain("start", "q", "book", "w", "save", "up", "link", "tg", "end")
    return f.build([{"name": "файл", "default": "D:\\Отчёты\\остатки.xlsx"}, {"name": "чат", "default": "-100123"}], [])


@template("bank", "supplier_invoices_ocr", "Счета поставщиков: OCR → 1С", "Банк",
          "Распознаёт счета на оплату из папки сканов по шаблону «Счёт на оплату», проверяет ИНН и БИК и "
          "создаёт документ «Счёт поставщика» в 1С через OData. Сомнительные — на проверку.", 10,
          ["OCR", "1С", "АХО"], ["Tesseract"])
def _():
    f = Flow()
    f.node("ls", "files.list", "Сканы счетов", 1, 0, folder="{{ папка }}", pattern="*.*", result="сканы")
    f.node("loop", "core.for_each", "По каждому", 2, 0, collection="сканы", item="скан")
    f.node("ocr", "ocr.extract", "Счёт на оплату", 2, 1, file="{{ скан }}", template="invoice", engine="tesseract",
           ai_fallback=False, result="счёт")
    f.node("one", "onec.create", "Документ в 1С", 3, 1, base_url="{{ odata_1c }}", username="robot",
           password="onec_password", entity="Document_СчетНаОплатуПоставщика",
           data="{{ {'НомерВходящегоДокумента': счёт['fields']['number'], "
                "'СуммаДокумента': счёт['fields']['total'], 'Комментарий': 'RPA: ' + скан} }}")
    f.node("rev", "queue.add", "На проверку", 3, 2, queue="Проверка документов",
           data="{{ {'файл': скан, 'распознано': счёт['fields'], 'нет': счёт['missing']} }}", reference="{{ скан }}")
    end(f, 3, 0)
    f.chain("start", "ls", "loop")
    f.link("loop", "ocr", "body")
    f.link("ocr", "one", "ok")
    f.link("ocr", "rev", "review")
    f.link("one", "rev", "error")
    f.link("loop", "end", "done")
    return f.build([{"name": "папка", "default": "D:\\Сканы\\счета"},
                    {"name": "odata_1c", "default": "http://1c-srv/buh/odata/standard.odata"}], [])


# ================================================================ ОБЩИЕ
@template("general", "calculator_macos", "Калькулятор macOS по селекторам", "Примеры",
          "Демонстрация Desktop-блоков: запускает Калькулятор, нажимает кнопки по идентификаторам элементов "
          "(Accessibility) и читает результат с экрана.", 1, ["Desktop", "macOS"])
def _():
    return json.loads((ROOT / "examples" / "calculator_selectors.json").read_text(encoding="utf-8"))


@template("general", "web_portal_login", "Вход на портал и выгрузка таблицы", "Примеры",
          "Открывает портал, входит под учётной записью робота (пароль — из хранилища секретов), "
          "забирает таблицу и сохраняет в Excel. При ошибке входа — скриншот.", 15, ["Web", "Excel"])
def _():
    f = Flow()
    f.node("open", "web.open", "Открыть браузер", 1, 0, url="{{ портал }}/login", headless=True)
    f.node("login", "web.fill", "Логин", 2, 0, selector="#username", value="{{ логин }}")
    f.node("pwd", "web.fill", "Пароль", 3, 0, selector="#password", value="{{ secret('portal_password') }}")
    f.node("go", "web.click", "Войти", 4, 0, selector="role=button[name=\"Войти\"]")
    f.node("tbl", "web.extract_table", "Таблица", 1, 1, selector="table", result="строки")
    f.node("book", "excel.open", "Книга", 2, 1, path="{{ файл }}", book="выгрузка", create=True)
    f.node("w", "excel.write_table", "Записать", 3, 1, book="выгрузка", sheet="Данные", rows="строки")
    f.node("save", "excel.save", "Сохранить", 4, 1, book="выгрузка")
    f.node("shot", "web.screenshot", "Скриншот ошибки", 4, 2, path="ошибка_входа.png")
    f.node("close", "web.close", "Закрыть браузер", 5, 1)
    end(f, 6, 1)
    f.chain("start", "open", "login", "pwd", "go", "tbl", "book", "w", "save", "close", "end")
    f.link("go", "shot", "error")
    f.link("shot", "close")
    return f.build([{"name": "портал", "default": "https://portal.example.com"},
                    {"name": "логин", "default": "robot"}, {"name": "файл", "default": "выгрузка.xlsx"}], ["строки"])

# ================================================================ БАНК: дополнительные
@template("bank", "requisites_bulk_check", "Проверка реквизитов получателей (ИНН, счёт, БИК)", "Банк",
          "Проверяет реестр получателей из Excel до отправки платежей: контрольные суммы ИНН и ключ счёта по БИК. "
          "Ставит статус в каждой строке, ошибки выгружает в отдельный CSV для операциониста.", 40,
          ["реквизиты", "платежи", "Excel"])
def _():
    f = Flow()
    f.node("book", "excel.open", "Реестр получателей", 1, 0, path="{{ реестр }}", book="реестр")
    f.node("rows", "excel.read_table", "Строки", 2, 0, book="реестр", sheet="Получатели", result="получатели")
    f.node("init", "core.set_variable", "Список ошибок", 3, 0, name="ошибки", value="{{ [] }}")
    f.node("loop", "core.for_each", "По каждому получателю", 4, 0, collection="получатели", item="п", index="i")
    f.node("inn", "bank.validate", "ИНН верный?", 4, 1, kind="inn", value="{{ п['ИНН'] }}")
    f.node("acc", "bank.validate", "Счёт по БИК верный?", 5, 1, kind="account", value="{{ п['Счёт'] }}",
           bik="{{ п['БИК'] }}")
    f.node("ok", "excel.write_cell", "Статус «ОК»", 6, 1, book="реестр", sheet="Получатели", cell="F{{ i + 2 }}",
           value="ОК")
    f.node("bad_inn", "core.python", "Ошибка ИНН", 4, 2,
           code="ошибки.append(dict(п, Ошибка='неверный ИНН'))\nстатус = 'ошибка: ИНН'")
    f.node("bad_acc", "core.python", "Ошибка счёта", 5, 2,
           code="ошибки.append(dict(п, Ошибка='ключ счёта не сходится с БИК'))\nстатус = 'ошибка: счёт/БИК'")
    f.node("mark", "excel.write_cell", "Статус ошибки", 6, 2, book="реестр", sheet="Получатели",
           cell="F{{ i + 2 }}", value="{{ статус }}")
    f.node("head", "excel.write_cell", "Заголовок «Статус»", 1, 3, book="реестр", sheet="Получатели", cell="F1",
           value="Статус")
    f.node("save", "excel.save", "Сохранить реестр", 2, 3, book="реестр")
    f.node("csv", "files.write_csv", "Ошибки в CSV", 3, 3, path="{{ файл_ошибок }}", rows="ошибки")
    f.node("log", "core.log", "Итог", 4, 3,
           message="Проверено {{ len(получатели) }}, ошибок {{ len(ошибки) }}")
    end(f, 5, 3)
    f.chain("start", "book", "rows", "init", "loop")
    f.link("loop", "inn", "body")
    f.link("inn", "acc", "valid")
    f.link("acc", "ok", "valid")
    f.link("inn", "bad_inn", "invalid")
    f.link("acc", "bad_acc", "invalid")
    f.link("bad_inn", "mark")
    f.link("bad_acc", "mark")
    f.link("loop", "head", "done")
    f.chain("head", "save", "csv", "log", "end")
    return f.build([{"name": "реестр", "default": "D:\\Платежи\\получатели.xlsx"},
                    {"name": "файл_ошибок", "default": "D:\\Платежи\\ошибки_реквизитов.csv"}], ["ошибки"])


@template("bank", "fx_revaluation", "Переоценка валютных остатков по курсу ЦБ", "Банк",
          "Берёт валютные остатки по счетам из Excel, загружает курсы Банка России на дату, считает рублёвый "
          "эквивалент и курсовую разницу к прошлой переоценке, пишет лист «Переоценка» и итог в Telegram.", 45,
          ["ЦБ РФ", "валюта", "бухгалтерия", "Excel"])
def _():
    f = Flow()
    f.node("rates", "bank.cbr_rates", "Курсы ЦБ", 1, 0, date="{{ дата }}", result="курсы")
    f.node("book", "excel.open", "Остатки", 2, 0, path="{{ файл }}", book="остатки")
    f.node("rows", "excel.read_table", "Счета", 3, 0, book="остатки", sheet="Остатки", result="счета")
    f.node("calc", "core.python", "Переоценка", 4, 0,
           code="переоценка = []\n"
                "for с in счета:\n"
                "    курс = курсы['rates'][с['Валюта']]['per_unit'] if с['Валюта'] != 'RUB' else 1.0\n"
                "    руб = round(float(с['Остаток']) * курс, 2)\n"
                "    было = float(с.get('Рублей_прошлая') or руб)\n"
                "    переоценка.append({'Счёт': с['Счёт'], 'Валюта': с['Валюта'], 'Остаток': с['Остаток'],\n"
                "                       'Курс': курс, 'Рублей': руб, 'Курсовая разница': round(руб - было, 2)})\n"
                "итого = round(sum(п['Курсовая разница'] for п in переоценка), 2)")
    f.node("w", "excel.write_table", "Лист «Переоценка»", 1, 1, book="остатки", sheet="Переоценка",
           rows="переоценка")
    f.node("save", "excel.save", "Сохранить", 2, 1, book="остатки")
    f.node("tg", "notify.telegram", "Итог в Telegram", 3, 1, token="telegram_bot", chat_id="{{ чат }}",
           text="Переоценка на {{ курсы['date'] }}: счетов {{ len(переоценка) }}, "
                "курсовая разница {{ '%+.2f' % итого }} руб.")
    end(f, 4, 1)
    f.chain("start", "rates", "book", "rows", "calc", "w", "save", "tg", "end")
    return f.build([{"name": "файл", "default": "D:\\Бухгалтерия\\валютные_остатки.xlsx"},
                    {"name": "дата", "default": ""}, {"name": "чат", "default": "-1001234567890"}],
                   ["итого", "переоценка"])


@template("bank", "aml_statement_flags", "Выписка: операции с признаками для 115-ФЗ", "Банк",
          "Разбирает выписку 1CClientBankExchange и отмечает операции, требующие внимания: крупные (от 600 тыс.), "
          "дробление платежей одному получателю за день, «подозрительные» слова в назначении (заём, вексель, "
          "наличные). Отчёт — Excel, каждая операция — в очередь комплаенса.", 120,
          ["AML", "115-ФЗ", "выписка", "очереди"])
def _():
    f = Flow()
    f.node("read", "bank.read_1c", "Выписка", 1, 0, path="{{ выписка }}", result="выписка")
    f.node("rules", "core.python", "Правила контроля", 2, 0,
           code="import collections\n"
                "слова = [с.strip().lower() for с in стоп_слова.split(',') if с.strip()]\n"
                "def сумма(д):\n"
                "    return float(str(д.get('Сумма') or 0).replace(',', '.'))\n"
                "по_дням = collections.defaultdict(float)\n"
                "for д in выписка['documents']:\n"
                "    по_дням[(д.get('Дата'), д.get('ПолучательИНН'))] += сумма(д)\n"
                "флаги = []\n"
                "for д in выписка['documents']:\n"
                "    причины = []\n"
                "    if сумма(д) >= порог:\n"
                "        причины.append('крупная операция')\n"
                "    if сумма(д) < порог <= по_дням[(д.get('Дата'), д.get('ПолучательИНН'))]:\n"
                "        причины.append('дробление')\n"
                "    назн = str(д.get('НазначениеПлатежа') or '').lower()\n"
                "    причины += ['слово «%s» в назначении' % с for с in слова if с in назн]\n"
                "    if причины:\n"
                "        флаги.append({'Номер': д.get('Номер'), 'Дата': д.get('Дата'), 'Сумма': сумма(д),\n"
                "                      'Получатель': д.get('Получатель'), 'ИНН': д.get('ПолучательИНН'),\n"
                "                      'Назначение': д.get('НазначениеПлатежа'), 'Причины': '; '.join(причины)})")
    f.node("if", "core.if", "Есть операции?", 3, 0, condition="флаги")
    f.node("book", "excel.open", "Отчёт", 4, 0, path="{{ отчёт }}", book="aml", create=True)
    f.node("w", "excel.write_table", "Операции", 5, 0, book="aml", sheet="Контроль", rows="флаги")
    f.node("save", "excel.save", "Сохранить", 5, 1, book="aml")
    f.node("q", "queue.add", "В очередь комплаенса", 4, 1, queue="Комплаенс: операции", data="{{ флаги }}",
           many=True, reference="Номер", priority=5)
    f.node("none", "core.log", "Чисто", 3, 1, message="Операций с признаками нет")
    end(f, 3, 2)
    f.chain("start", "read", "rules", "if")
    f.link("if", "book", "true")
    f.chain("book", "w", "save", "q", "end")
    f.link("if", "none", "false")
    f.link("none", "end")
    return f.build([{"name": "выписка", "default": "D:\\Обмен\\kl_to_1c.txt"},
                    {"name": "отчёт", "default": "D:\\AML\\контроль_выписки.xlsx"},
                    {"name": "порог", "default": 600000},
                    {"name": "стоп_слова", "default": "заём, займ, вексель, наличн, без НДС за услуги"}],
                   ["флаги"])


@template("bank", "atm_cash_limits", "Контроль остатков наличных в банкоматах", "Банк",
          "Загружает выгрузку остатков по банкоматам (CSV из процессинга), находит устройства ниже минимального "
          "лимита, формирует заявку на инкассацию и сообщает в чат кассового узла.", 30,
          ["банкоматы", "инкассация", "CSV", "Telegram"])
def _():
    f = Flow()
    f.node("csv", "files.read_csv", "Остатки по банкоматам", 1, 0, path="{{ выгрузка }}", result="банкоматы")
    f.node("low", "table.filter", "Ниже лимита", 2, 0, rows="банкоматы",
           condition="float(row['Остаток']) < float(row['Минимум'])", result="мало")
    f.node("if", "core.if", "Нужна инкассация?", 3, 0, condition="мало")
    f.node("req", "core.python", "Заявка на подкрепление", 4, 0,
           code="заявка = [{'Банкомат': б['Банкомат'], 'Адрес': б['Адрес'], 'Остаток': б['Остаток'],\n"
                "           'Загрузить': int(float(б['Максимум']) - float(б['Остаток']))} for б in мало]\n"
                "всего = sum(з['Загрузить'] for з in заявка)")
    f.node("out", "files.write_csv", "Заявка CSV", 5, 0, path="{{ заявка_файл }}", rows="заявка")
    f.node("tg", "notify.telegram", "В чат кассового узла", 5, 1, token="telegram_bot", chat_id="{{ чат }}",
           text="Нужна инкассация: {{ len(заявка) }} банкоматов, всего {{ '{:,}'.format(всего).replace(',', ' ') }} руб.\n"
                "{{ chr(10).join(з['Банкомат'] + ' — ' + з['Адрес'] for з in заявка) }}",
           file="{{ заявка_файл }}")
    f.node("ok", "core.log", "Всё в норме", 3, 1, message="Все {{ len(банкоматы) }} банкоматов выше лимита")
    end(f, 4, 2)
    f.chain("start", "csv", "low", "if")
    f.link("if", "req", "true")
    f.chain("req", "out", "tg", "end")
    f.link("if", "ok", "false")
    f.link("ok", "end")
    return f.build([{"name": "выгрузка", "default": "D:\\Процессинг\\atm_остатки.csv"},
                    {"name": "заявка_файл", "default": "D:\\Процессинг\\заявка_инкассация.csv"},
                    {"name": "чат", "default": "-1001234567890"}], ["мало"])


@template("bank", "deposit_interest_accrual", "Начисление процентов по вкладам за месяц", "Банк",
          "Считает проценты по вкладам за период из Excel-реестра (простые и с капитализацией, по фактическим "
          "дням), формирует ведомость начислений и сверяет итог с суммой из АБС.", 60,
          ["вклады", "проценты", "Excel", "сверка"])
def _():
    f = Flow()
    f.node("book", "excel.open", "Реестр вкладов", 1, 0, path="{{ файл }}", book="вклады")
    f.node("rows", "excel.read_table", "Вклады", 2, 0, book="вклады", sheet="Вклады", result="вклады")
    f.node("calc", "core.python", "Расчёт процентов", 3, 0,
           code="import calendar\n"
                "с = datetime.date.fromisoformat(начало)\n"
                "по = datetime.date.fromisoformat(конец)\n"
                "дней = (по - с).days + 1\n"
                "база = 366 if calendar.isleap(с.year) else 365\n"
                "ведомость = []\n"
                "for в in вклады:\n"
                "    сумма, ставка = float(в['Сумма']), float(в['Ставка']) / 100\n"
                "    if str(в.get('Капитализация')).lower() in ('да', 'true', '1'):\n"
                "        проценты = сумма * ((1 + ставка / 12) ** (дней / (база / 12)) - 1)\n"
                "    else:\n"
                "        проценты = сумма * ставка * дней / база\n"
                "    ведомость.append({'Договор': в['Договор'], 'Клиент': в['Клиент'], 'Сумма': сумма,\n"
                "                      'Ставка, %': в['Ставка'], 'Дней': дней, 'Проценты': round(проценты, 2)})\n"
                "итого = round(sum(в['Проценты'] for в in ведомость), 2)\n"
                "расхождение = round(итого - float(итог_абс or итого), 2)")
    f.node("w", "excel.write_table", "Ведомость", 4, 0, book="вклады", sheet="Начисления", rows="ведомость")
    f.node("tot", "excel.append_row", "Итог", 5, 0, book="вклады", sheet="Начисления",
           values="['ИТОГО', '', '', '', '', итого]")
    f.node("save", "excel.save", "Сохранить", 5, 1, book="вклады")
    f.node("if", "core.if", "Сходится с АБС?", 4, 1, condition="abs(расхождение) < 1")
    f.node("ok", "core.log", "Сошлось", 3, 2, message="Начислено {{ итого }} руб., совпадает с АБС")
    f.node("diff", "core.log", "Расхождение", 4, 2, level="warning",
           message="Расхождение с АБС: {{ расхождение }} руб. (робот {{ итого }}, АБС {{ итог_абс }})")
    end(f, 5, 2)
    f.chain("start", "book", "rows", "calc", "w", "tot", "save", "if")
    f.link("if", "ok", "true")
    f.link("if", "diff", "false")
    f.link("ok", "end")
    f.link("diff", "end")
    return f.build([{"name": "файл", "default": "D:\\Вклады\\реестр_вкладов.xlsx"},
                    {"name": "начало", "default": "2026-11-01"}, {"name": "конец", "default": "2026-11-30"},
                    {"name": "итог_абс", "default": ""}], ["итого", "расхождение"])


@template("bank", "complaint_answers_yandexgpt", "Черновики ответов на обращения (YandexGPT)", "Банк",
          "Для каждого обращения из выгрузки CRM YandexGPT готовит вежливый черновик ответа в тоне банка, "
          "без обещаний и персональных данных. Черновики — в CSV для проверки сотрудником.", 10,
          ["YandexGPT", "ИИ", "контакт-центр"], ["Подключение YandexGPT в «Модели ИИ»"])
def _():
    f = Flow()
    f.node("csv", "files.read_csv", "Обращения", 1, 0, path="{{ обращения }}", result="обращения")
    f.node("init", "core.set_variable", "Черновики", 2, 0, name="черновики", value="{{ [] }}")
    f.node("loop", "core.for_each", "По каждому обращению", 3, 0, collection="обращения", item="о")
    f.node("gpt", "yandex.gpt", "Черновик ответа", 3, 1, connection="{{ подключение }}", model="yandexgpt/latest",
           temperature=0.3,
           system="Ты специалист поддержки банка. Отвечай вежливо и по делу, 3–6 предложений. Не обещай сроков и "
                  "компенсаций, не запрашивай данные карты и коды из SMS. Подпись: «Служба заботы о клиентах».",
           prompt="Обращение клиента №{{ о['Номер'] }} (тема: {{ о['Тема'] }}):\n{{ о['Текст'] }}",
           result="ответ")
    f.node("add", "core.python", "Сохранить черновик", 4, 1,
           code="черновики.append({'Номер': о['Номер'], 'Тема': о['Тема'], 'Черновик ответа': ответ})")
    f.node("err", "core.python", "Ошибка модели", 4, 2,
           code="черновики.append({'Номер': о['Номер'], 'Тема': о['Тема'], 'Черновик ответа': 'ОШИБКА: ' + last_error})")
    f.node("out", "files.write_csv", "Черновики в CSV", 4, 0, path="{{ результат }}", rows="черновики")
    end(f, 5, 0)
    f.chain("start", "csv", "init", "loop")
    f.link("loop", "gpt", "body")
    f.link("gpt", "add")
    f.link("gpt", "err", "error")
    f.link("loop", "out", "done")
    f.link("out", "end")
    return f.build([{"name": "обращения", "default": "D:\\CRM\\обращения.csv"},
                    {"name": "результат", "default": "D:\\CRM\\черновики_ответов.csv"},
                    {"name": "подключение", "default": ""}], ["черновики"])


@template("bank", "voice_requests_speechkit", "Голосовые обращения: SpeechKit → тема → Трекер", "Банк",
          "Распознаёт голосовые сообщения клиентов (OGG из мессенджеров и IVR) через Yandex SpeechKit, "
          "ИИ определяет тему, робот заводит задачу в Яндекс Трекере и переносит файл в архив.", 6,
          ["SpeechKit", "Яндекс Трекер", "ИИ", "контакт-центр"], ["Подключение YandexGPT в «Модели ИИ»"])
def _():
    f = Flow()
    f.node("ls", "files.list", "Голосовые", 1, 0, folder="{{ папка }}", pattern="*.ogg", result="записи")
    f.node("arch", "files.create_folder", "Папка архива", 2, 0, path="{{ os.path.join(папка, 'архив') }}")
    f.node("loop", "core.for_each", "По каждой записи", 3, 0, collection="записи", item="запись")
    f.node("stt", "yandex.speech_to_text", "Распознать речь", 3, 1, file="{{ запись }}", lang="ru-RU",
           format="oggopus", result="текст")
    f.node("cls", "ai.classify", "Тема", 4, 1, text="{{ текст }}",
           categories="блокировка карты\nоспаривание операции\nкредиты\nдругое", result="тема")
    f.node("task", "yandex.tracker_issue", "Задача", 5, 1, token="yandex_oauth", org_id="{{ организация }}",
           queue="{{ {'блокировка карты': 'CARDS', 'оспаривание операции': 'DISPUTE', 'кредиты': 'LOANS'}"
                 ".get(тема, 'SUPPORT') }}",
           summary="Голосовое обращение: {{ тема }}", description="Файл: {{ os.path.basename(запись) }}\n\n{{ текст }}",
           result="задача")
    f.node("mv", "files.move", "В архив", 6, 1, source="{{ запись }}", target="{{ os.path.join(папка, 'архив') }}")
    end(f, 4, 0)
    f.chain("start", "ls", "arch", "loop")
    f.link("loop", "stt", "body")
    f.chain("stt", "cls", "task", "mv")
    f.link("loop", "end", "done")
    return f.build([{"name": "папка", "default": "D:\\IVR\\голосовые"},
                    {"name": "организация", "default": "bpf..."}], [])


@template("bank", "foreign_letters_translate", "Письма иностранных банков: перевод и сводка", "Банк",
          "Читает письма корреспондентов на английском и китайском, переводит Яндекс Переводчиком, ИИ делает "
          "краткую сводку, операционист получает письмо с переводом и сводкой.", 15,
          ["Яндекс Переводчик", "ИИ", "почта", "ВЭД"], ["Подключение YandexGPT в «Модели ИИ»"])
def _():
    f = Flow()
    f.node("mail", "email.read", "Письма корреспондентов", 1, 0, host="imap.yandex.ru",
           username="correspondents@bank.ru", password="imap_password", criteria="UNSEEN", limit=30, result="письма")
    f.node("loop", "core.for_each", "По каждому письму", 2, 0, collection="письма", item="письмо")
    f.node("tr", "yandex.translate", "Перевести", 2, 1, text="{{ письмо['subject'] }}\n\n{{ письмо['text'] }}",
           target="ru", result="перевод")
    f.node("sum", "ai.summarize", "Сводка", 3, 1, text="{{ перевод }}",
           style="3 пункта: что просят, сроки, суммы и реквизиты", result="сводка")
    f.node("send", "email.send", "Операционисту", 4, 1, host="smtp.yandex.ru", port=465, security="ssl",
           username="correspondents@bank.ru", password="smtp_password", sender="correspondents@bank.ru",
           to="{{ операционист }}", subject="[Перевод] {{ письмо['subject'] }}",
           body="От: {{ письмо['from'] }}\n\nКратко:\n{{ сводка }}\n\nПеревод:\n{{ перевод }}")
    end(f, 3, 0)
    f.chain("start", "mail", "loop")
    f.link("loop", "tr", "body")
    f.chain("tr", "sum", "send")
    f.link("loop", "end", "done")
    return f.build([{"name": "операционист", "default": "ved@bank.ru"}], [])


@template("bank", "rate_change_letters_word", "Уведомления об изменении ставки (Word)", "Банк",
          "По списку клиентов из Excel формирует персональные уведомления об изменении процентной ставки в Word: "
          "ФИО, договор, новая ставка и платёж прописью. Если шаблона нет — робот создаст образец.", 90,
          ["Word", "кредиты", "документы"])
def _():
    f = Flow()
    f.node("tpl", "files.exists", "Шаблон есть?", 1, 0, path="{{ шаблон }}")
    f.node("mk", "core.python", "Создать образец шаблона", 1, 1,
           code="import docx\n"
                "д = docx.Document()\n"
                "д.add_paragraph('Уважаемый(ая) {клиент}!')\n"
                "д.add_paragraph('Сообщаем, что с {дата} ставка по договору № {договор} составит {ставка}% годовых.')\n"
                "д.add_paragraph('Ежемесячный платёж: {платёж} руб. ({прописью}).')\n"
                "д.add_paragraph('С уважением, Банк')\n"
                "os.makedirs(os.path.dirname(os.path.abspath(шаблон)), exist_ok=True)\n"
                "д.save(шаблон)")
    f.node("book", "excel.open", "Клиенты", 2, 0, path="{{ клиенты }}", book="клиенты")
    f.node("rows", "excel.read_table", "Строки", 3, 0, book="клиенты", sheet="Клиенты", result="список")
    f.node("dir", "files.create_folder", "Папка писем", 4, 0, path="{{ папка }}")
    f.node("loop", "core.for_each", "По каждому клиенту", 5, 0, collection="список", item="к")
    f.node("words", "bank.amount_words", "Платёж прописью", 5, 1, amount="{{ к['Платёж'] }}", result="прописью")
    f.node("doc", "docs.word_fill", "Уведомление", 6, 1, template="{{ шаблон }}",
           output="{{ os.path.join(папка, 'уведомление_' + str(к['Договор']) + '.docx') }}",
           values="{'клиент': к['Клиент'], 'договор': к['Договор'], 'ставка': к['Ставка'], "
                  "'платёж': '%.2f' % float(к['Платёж']), 'прописью': прописью, 'дата': дата}")
    f.node("log", "core.log", "Готово", 6, 0, message="Сформировано уведомлений: {{ len(список) }}")
    end(f, 7, 0)
    f.chain("start", "tpl")
    f.link("tpl", "book", "true")
    f.link("tpl", "mk", "false")
    f.link("mk", "book")
    f.chain("book", "rows", "dir", "loop")
    f.link("loop", "words", "body")
    f.link("words", "doc")
    f.link("loop", "log", "done")
    f.link("log", "end")
    return f.build([{"name": "шаблон", "default": "D:\\Шаблоны\\уведомление_ставка.docx"},
                    {"name": "клиенты", "default": "D:\\Кредиты\\изменение_ставки.xlsx"},
                    {"name": "папка", "default": "D:\\Кредиты\\уведомления"},
                    {"name": "дата", "default": "01.01.2027"}], [])


@template("bank", "statement_daily_summary", "Сводка по выписке за день в Telegram", "Банк",
          "Разбирает выписку 1С за день: поступления и списания, остаток, пять крупнейших операций. "
          "Короткая сводка — финансовому директору в Telegram.", 15, ["выписка", "1С", "Telegram", "казначейство"])
def _():
    f = Flow()
    f.node("read", "bank.read_1c", "Выписка", 1, 0, path="{{ выписка }}", result="выписка")
    f.node("calc", "core.python", "Итоги", 2, 0,
           code="def сумма(д):\n"
                "    return float(str(д.get('Сумма') or 0).replace(',', '.'))\n"
                "наш = счёт.strip()\n"
                "приход = [д for д in выписка['documents'] if д.get('ПолучательСчет') == наш]\n"
                "расход = [д for д in выписка['documents'] if д.get('ПлательщикСчет') == наш]\n"
                "поступило, списано = sum(map(сумма, приход)), sum(map(сумма, расход))\n"
                "крупные = sorted(выписка['documents'], key=сумма, reverse=True)[:5]")
    f.node("txt", "text.template", "Текст сводки", 3, 0, result="сводка",
           template="Выписка по счёту {{ счёт[-4:] }}:\n"
                    "Поступило: {{ '{:,.2f}'.format(поступило).replace(',', ' ') }} ({{ len(приход) }} оп.)\n"
                    "Списано: {{ '{:,.2f}'.format(списано).replace(',', ' ') }} ({{ len(расход) }} оп.)\n"
                    "Крупнейшие:\n{{ chr(10).join('• %s — %s' % (д.get('Сумма'), (д.get('Получатель') if д in расход "
                    "else д.get('Плательщик')) or '') for д in крупные) }}")
    f.node("tg", "notify.telegram", "В Telegram", 4, 0, token="telegram_bot", chat_id="{{ чат }}", text="{{ сводка }}")
    end(f, 5, 0)
    f.chain("start", "read", "calc", "txt", "tg", "end")
    return f.build([{"name": "выписка", "default": "D:\\Обмен\\kl_to_1c.txt"},
                    {"name": "счёт", "default": "40702810900000000001"},
                    {"name": "чат", "default": "-1001234567890"}], ["поступило", "списано"])


@template("bank", "approved_invoices_payments", "Согласованные счета из очереди → платёжки", "Банк",
          "Робот-исполнитель: забирает из очереди все согласованные счета, проверяет ИНН и счёт получателя, "
          "собирает файл платёжных поручений 1С. Счета с ошибками помечаются бизнес-исключением.", 20,
          ["очереди", "платежи", "1С"])
def _():
    f = Flow()
    f.node("init", "core.set_variable", "Пачка платежей", 1, 0, name="платежи", value="{{ [] }}")
    f.node("next", "queue.next", "Следующий счёт", 2, 0, queue="Счета к оплате", item="item")
    f.node("chk", "core.python", "Проверка реквизитов", 3, 0,
           code="from rpa_engine.banking import check_account, check_inn\n"
                "с = item['data']\n"
                "верно = check_inn(с['инн']) and check_account(с['счёт'], с['бик'])")
    f.node("if", "core.if", "Реквизиты верны?", 4, 0, condition="верно")
    f.node("add", "core.python", "В пачку", 5, 0,
           code="платежи.append({'Сумма': с['сумма'], 'Получатель': с['получатель'], 'ПолучательИНН': с['инн'],\n"
                "                'ПолучательСчет': с['счёт'], 'ПолучательБИК': с['бик'],\n"
                "                'НазначениеПлатежа': 'Оплата по счёту № %s' % с['номер']})")
    f.node("done", "queue.complete", "Принят в оплату", 6, 0, item="item")
    f.node("bad", "queue.fail", "Ошибка реквизитов", 4, 1, item="item", business=True,
           error="Неверный ИНН или счёт получателя {{ с['получатель'] }}")
    f.node("any", "core.if", "Есть платежи?", 2, 1, condition="платежи")
    f.node("file", "bank.write_1c", "Файл платёжек", 2, 2, payments="платежи", account="{{ счёт_банка }}",
           path="{{ файл }}")
    f.node("log", "core.log", "Итог", 3, 2, message="В файле платёжек: {{ len(платежи) }}")
    end(f, 4, 2)
    f.chain("start", "init", "next")
    f.link("next", "chk", "item")
    f.chain("chk", "if")
    f.link("if", "add", "true")
    f.chain("add", "done", "next")
    f.link("if", "bad", "false")
    f.link("bad", "next")
    f.link("next", "any", "empty")
    f.link("any", "file", "true")
    f.link("any", "end", "false")
    f.chain("file", "log", "end")
    return f.build([{"name": "счёт_банка", "default": "40702810900000000001"},
                    {"name": "файл", "default": "D:\\Платежи\\1c_to_kl.txt"}], ["платежи"])


# ================================================================ БЭК-ОФИС
@template("general", "inbox_folder_sorter", "Разбор папки «Входящие» по типам документов", "Бэк-офис",
          "Раскладывает файлы из общей папки по подпапкам: PDF, Excel, Word, сканы, архивы — и ведёт журнал "
          "перемещений в CSV. Удобно для сетевых папок отделений.", 20, ["файлы", "CSV"])
def _():
    f = Flow()
    f.node("ls", "files.list", "Файлы во входящих", 1, 0, folder="{{ входящие }}", pattern="*", result="файлы")
    f.node("init", "core.set_variable", "Журнал", 2, 0, name="журнал", value="{{ [] }}")
    f.node("loop", "core.for_each", "По каждому файлу", 3, 0, collection="файлы", item="файл")
    f.node("kind", "core.python", "Определить папку", 3, 1,
           code="расш = os.path.splitext(файл)[1].lower()\n"
                "папка = {'.pdf': 'PDF', '.xlsx': 'Excel', '.xls': 'Excel', '.csv': 'Excel', '.docx': 'Word',\n"
                "         '.doc': 'Word', '.jpg': 'Сканы', '.jpeg': 'Сканы', '.png': 'Сканы', '.tif': 'Сканы',\n"
                "         '.zip': 'Архивы', '.rar': 'Архивы', '.7z': 'Архивы'}.get(расш, 'Прочее')\n"
                "куда = os.path.join(разобрано, папка)")
    f.node("mk", "files.create_folder", "Создать папку", 4, 1, path="{{ куда }}")
    f.node("mv", "files.move", "Переместить", 5, 1, source="{{ файл }}", target="{{ куда }}", overwrite=True)
    f.node("log", "core.python", "В журнал", 6, 1,
           code="журнал.append({'Файл': os.path.basename(файл), 'Папка': папка, 'Время': str(now())[:19]})")
    f.node("csv", "files.write_csv", "Журнал CSV", 4, 0, path="{{ os.path.join(разобрано, 'журнал.csv') }}",
           rows="журнал")
    end(f, 5, 0)
    f.chain("start", "ls", "init", "loop")
    f.link("loop", "kind", "body")
    f.chain("kind", "mk", "mv", "log")
    f.link("loop", "csv", "done")
    f.link("csv", "end")
    return f.build([{"name": "входящие", "default": "\\\\fileserver\\Входящие"},
                    {"name": "разобрано", "default": "\\\\fileserver\\Разобрано"}], ["журнал"])


@template("general", "branches_csv_consolidation", "Сводный отчёт из CSV филиалов", "Бэк-офис",
          "Собирает однотипные CSV-выгрузки филиалов из папки в одну таблицу, считает итоги по филиалам и "
          "продуктам и сохраняет книгу Excel с тремя листами.", 60, ["CSV", "Excel", "отчётность"])
def _():
    f = Flow()
    f.node("ls", "files.list", "Файлы филиалов", 1, 0, folder="{{ папка }}", pattern="*.csv", result="файлы")
    f.node("init", "core.set_variable", "Все строки", 2, 0, name="все", value="{{ [] }}")
    f.node("loop", "core.for_each", "По каждому файлу", 3, 0, collection="файлы", item="файл")
    f.node("read", "files.read_csv", "Прочитать", 3, 1, path="{{ файл }}", result="строки")
    f.node("add", "core.python", "Добавить с именем филиала", 4, 1,
           code="филиал = os.path.splitext(os.path.basename(файл))[0]\n"
                "все.extend(dict(с, Филиал=филиал, Сумма=float(str(с['Сумма']).replace(' ', '').replace(',', '.')))\n"
                "           for с in строки)")
    f.node("g1", "table.group_sum", "Итоги по филиалам", 4, 0, rows="все", by="Филиал", sum="Сумма",
           result="по_филиалам")
    f.node("g2", "table.group_sum", "Итоги по продуктам", 5, 0, rows="все", by="Продукт", sum="Сумма",
           result="по_продуктам")
    f.node("book", "excel.open", "Книга", 1, 2, path="{{ отчёт }}", book="свод", create=True)
    f.node("w1", "excel.write_table", "Все строки", 2, 2, book="свод", sheet="Данные", rows="все")
    f.node("w2", "excel.write_table", "По филиалам", 3, 2, book="свод", sheet="Филиалы", rows="по_филиалам")
    f.node("w3", "excel.write_table", "По продуктам", 4, 2, book="свод", sheet="Продукты", rows="по_продуктам")
    f.node("save", "excel.save", "Сохранить", 5, 2, book="свод")
    end(f, 6, 2)
    f.chain("start", "ls", "init", "loop")
    f.link("loop", "read", "body")
    f.link("read", "add")
    f.link("loop", "g1", "done")
    f.chain("g1", "g2", "book", "w1", "w2", "w3", "save", "end")
    return f.build([{"name": "папка", "default": "D:\\Отчёты\\филиалы"},
                    {"name": "отчёт", "default": "D:\\Отчёты\\свод.xlsx"}], ["по_филиалам"])


@template("general", "excel_reconcile", "Сверка двух Excel-таблиц по ключу", "Бэк-офис",
          "Универсальная сверка: две книги, ключевое поле и поле суммы. Результат — книга с листами «Расхождения», "
          "«Только в А», «Только в Б» и сводка в журнале. Подходит для актов сверки, остатков, реестров.", 60,
          ["сверка", "Excel"])
def _():
    f = Flow()
    f.node("a", "excel.open", "Таблица А", 1, 0, path="{{ файл_а }}", book="a", values_only=True)
    f.node("ra", "excel.read_table", "Строки А", 2, 0, book="a", result="строки_а")
    f.node("b", "excel.open", "Таблица Б", 3, 0, path="{{ файл_б }}", book="b", values_only=True)
    f.node("rb", "excel.read_table", "Строки Б", 4, 0, book="b", result="строки_б")
    f.node("cmp", "table.compare", "Сверить", 5, 0, left="строки_а", right="строки_б", key="{{ ключ }}",
           value="{{ поле_суммы }}", tolerance=0.01, result="сверка")
    f.node("out", "excel.open", "Результат", 1, 1, path="{{ результат }}", book="итог", create=True)
    f.node("w1", "excel.write_table", "Расхождения", 2, 1, book="итог", sheet="Расхождения",
           rows="[{'Ключ': m['key'], 'А': m['left'].get(поле_суммы.split('|')[0]), "
                "'Б': m['right'].get(поле_суммы.split('|')[-1]), 'Разница': m['difference']} "
                "for m in сверка['mismatched']]")
    f.node("w2", "excel.write_table", "Только в А", 3, 1, book="итог", sheet="Только в А", rows="сверка['only_left']")
    f.node("w3", "excel.write_table", "Только в Б", 4, 1, book="итог", sheet="Только в Б", rows="сверка['only_right']")
    f.node("save", "excel.save", "Сохранить", 5, 1, book="итог")
    end(f, 6, 1)
    f.chain("start", "a", "ra", "b", "rb", "cmp", "out", "w1", "w2", "w3", "save", "end")
    return f.build([{"name": "файл_а", "default": "D:\\Сверка\\наши_данные.xlsx"},
                    {"name": "файл_б", "default": "D:\\Сверка\\данные_контрагента.xlsx"},
                    {"name": "ключ", "default": "Номер"}, {"name": "поле_суммы", "default": "Сумма"},
                    {"name": "результат", "default": "D:\\Сверка\\результат.xlsx"}], ["сверка"])


@template("general", "site_availability_monitor", "Мониторинг доступности сайтов и API", "ИТ",
          "Раз в несколько минут опрашивает список адресов (интернет-банк, API партнёров, СМЭВ-шлюз), "
          "замеряет время ответа и сообщает в Telegram только о недоступных.", 30, ["мониторинг", "HTTP", "Telegram"])
def _():
    f = Flow()
    f.node("init", "core.python", "Список адресов", 1, 0,
           code="адреса = [a.strip() for a in сайты.split(',') if a.strip()]\nпроблемы = []")
    f.node("loop", "core.for_each", "По каждому адресу", 2, 0, collection="адреса", item="адрес")
    f.node("t0", "core.python", "Засечь время", 2, 1, code="старт = now()")
    f.node("req", "http.request", "Запрос", 3, 1, url="{{ адрес }}", timeout=15, fail_on_error=False,
           result="ответ")
    f.node("chk", "core.python", "Проверить ответ", 4, 1,
           code="мс = int((now() - старт).total_seconds() * 1000)\n"
                "if ответ['status'] >= 400 or мс > порог_мс:\n"
                "    проблемы.append('%s — код %s, %d мс' % (адрес, ответ['status'], мс))")
    f.node("down", "core.python", "Нет связи", 3, 2, code="проблемы.append('%s — нет связи: %s' % (адрес, last_error))")
    f.node("if", "core.if", "Есть проблемы?", 3, 0, condition="проблемы")
    f.node("tg", "notify.telegram", "Тревога", 4, 0, token="telegram_bot", chat_id="{{ чат }}",
           text="⚠️ Недоступно {{ len(проблемы) }} из {{ len(адреса) }}:\n{{ chr(10).join(проблемы) }}")
    f.node("ok", "core.log", "Всё доступно", 4, 2, message="Все {{ len(адреса) }} адресов отвечают")
    end(f, 5, 0)
    f.chain("start", "init", "loop")
    f.link("loop", "t0", "body")
    f.chain("t0", "req", "chk")
    f.link("req", "down", "error")
    f.link("loop", "if", "done")
    f.link("if", "tg", "true")
    f.link("if", "ok", "false")
    f.link("tg", "end")
    f.link("ok", "end")
    return f.build([{"name": "сайты", "default": "https://online.bank.ru/health, https://api.partner.ru/ping"},
                    {"name": "порог_мс", "default": 5000}, {"name": "чат", "default": "-1001234567890"}],
                   ["проблемы"])


@template("general", "rest_api_to_excel", "Выгрузка из REST API в Excel (постранично)", "ИТ",
          "Забирает все записи из REST API с постраничной навигацией (page/limit), с токеном из хранилища "
          "секретов, и сохраняет в Excel. Шаблон для CRM, HR-систем, трекеров и маркетплейсов.", 30,
          ["API", "HTTP", "Excel"])
def _():
    f = Flow()
    f.node("init", "core.python", "Начальные значения", 1, 0, code="страница = 1\nзаписи = []\nещё = True")
    f.node("loop", "core.while", "Пока есть страницы", 2, 0, condition="ещё", max_iterations=500)
    f.node("req", "http.request", "Страница", 2, 1, url="{{ api }}",
           headers="{\"Authorization\": \"Bearer {{ secret('api_token') }}\"}",
           query="{\"page\": {{ страница }}, \"limit\": {{ размер }}}", result="ответ")
    f.node("acc", "core.python", "Накопить", 3, 1,
           code="пачка = ответ['json'].get('items') if isinstance(ответ['json'], dict) else ответ['json']\n"
                "записи.extend(пачка or [])\n"
                "ещё = len(пачка or []) >= int(размер)\n"
                "страница += 1")
    f.node("book", "excel.open", "Книга", 3, 0, path="{{ файл }}", book="api", create=True)
    f.node("w", "excel.write_table", "Записи", 4, 0, book="api", sheet="Данные", rows="записи")
    f.node("save", "excel.save", "Сохранить", 5, 0, book="api")
    end(f, 6, 0)
    f.chain("start", "init", "loop")
    f.link("loop", "req", "body")
    f.link("req", "acc")
    f.link("loop", "book", "done")
    f.chain("book", "w", "save", "end")
    return f.build([{"name": "api", "default": "https://crm.example.com/api/v1/deals"},
                    {"name": "размер", "default": 100}, {"name": "файл", "default": "выгрузка_api.xlsx"}], ["записи"])


@template("general", "email_attachments_archive", "Архив вложений из почты по отправителям", "Бэк-офис",
          "Забирает вложения из ящика (счета, акты, реестры), раскладывает по папкам «Отправитель/Дата» и "
          "ведёт реестр в CSV — чтобы ничего не терялось в почте.", 30, ["почта", "файлы", "CSV"])
def _():
    f = Flow()
    f.node("mail", "email.read", "Новые письма", 1, 0, host="imap.yandex.ru", username="docs@company.ru",
           password="imap_password", criteria="UNSEEN", limit=100,
           attachments_dir="{{ os.path.join(архив, '_входящие') }}", result="письма")
    f.node("init", "core.set_variable", "Реестр", 2, 0, name="реестр", value="{{ [] }}")
    f.node("loop", "core.for_each", "По каждому письму", 3, 0, collection="письма", item="письмо")
    f.node("sort", "core.python", "Разложить вложения", 3, 1,
           code="import shutil\n"
                "отправитель = re.sub(r'[^\\w.@-]+', '_', письмо['from'] or 'неизвестно')\n"
                "дата = (письмо.get('date') or str(today()))[:10]\n"
                "папка = os.path.join(архив, отправитель, дата)\n"
                "os.makedirs(папка, exist_ok=True)\n"
                "for вл in письмо['attachments']:\n"
                "    путь = os.path.join(папка, вл['name'])\n"
                "    shutil.move(вл['path'], путь)\n"
                "    реестр.append({'Дата': дата, 'Отправитель': письмо['from'], 'Тема': письмо['subject'],\n"
                "                   'Файл': вл['name'], 'Путь': путь})")
    f.node("csv", "files.write_csv", "Реестр CSV", 4, 0, path="{{ os.path.join(архив, 'реестр.csv') }}",
           rows="реестр")
    end(f, 5, 0)
    f.chain("start", "mail", "init", "loop")
    f.link("loop", "sort", "body")
    f.link("loop", "csv", "done")
    f.link("csv", "end")
    return f.build([{"name": "архив", "default": "D:\\Архив почты"}], ["реестр"])


@template("general", "log_errors_digest", "Сводка ошибок из логов приложений", "ИТ",
          "Просматривает лог-файлы за ночь, находит строки ERROR/FATAL, группирует по типу ошибки и присылает "
          "дежурному топ проблем. Полный список — в CSV.", 20, ["логи", "мониторинг", "Telegram"])
def _():
    f = Flow()
    f.node("ls", "files.list", "Лог-файлы", 1, 0, folder="{{ папка }}", pattern="*.log", result="логи")
    f.node("init", "core.set_variable", "Ошибки", 2, 0, name="ошибки", value="{{ [] }}")
    f.node("loop", "core.for_each", "По каждому логу", 3, 0, collection="логи", item="лог")
    f.node("read", "files.read_text", "Прочитать", 3, 1, path="{{ лог }}", result="текст")
    f.node("rx", "text.regex", "Строки с ошибками", 4, 1, text="{{ текст }}", mode="all", ignore_case=False,
           pattern=r"(?m)^[^\n]*?\b(?:ERROR|FATAL)\b\s*(?:\[[^\]\n]*\]\s*)?([\w.]+)",
           result="найдено")
    f.node("add", "core.python", "Собрать", 5, 1,
           code="ошибки.extend({'Лог': os.path.basename(лог), 'Тип': тип, 'Раз': 1} for тип in найдено)")
    f.node("grp", "table.group_sum", "По типам", 4, 0, rows="ошибки", by="Тип", sum="Раз", result="по_типам")
    f.node("csv", "files.write_csv", "CSV", 5, 0, path="{{ отчёт }}", rows="по_типам")
    f.node("if", "core.if", "Есть ошибки?", 6, 0, condition="ошибки")
    f.node("tg", "notify.telegram", "Дежурному", 6, 1, token="telegram_bot", chat_id="{{ чат }}",
           text="Ошибок за ночь: {{ len(ошибки) }}\n{{ chr(10).join('%s — %d' % (г['Тип'], г['количество']) "
                "for г in по_типам[:10]) }}")
    end(f, 7, 0)
    f.chain("start", "ls", "init", "loop")
    f.link("loop", "read", "body")
    f.chain("read", "rx", "add")
    f.link("loop", "grp", "done")
    f.chain("grp", "csv", "if")
    f.link("if", "tg", "true")
    f.link("if", "end", "false")
    f.link("tg", "end")
    return f.build([{"name": "папка", "default": "/var/log/app"}, {"name": "отчёт", "default": "ошибки.csv"},
                    {"name": "чат", "default": "-1001234567890"}], ["по_типам"])


@template("general", "xml_registry_to_excel", "XML-реестр → Excel", "Бэк-офис",
          "Преобразует XML-реестр (зарплатный проект, реестр платежей, выгрузка из госсистем) в таблицу Excel: "
          "каждая запись — строка, атрибуты и вложенные поля — столбцы.", 20, ["XML", "Excel"])
def _():
    f = Flow()
    f.node("xml", "data.parse_xml", "Разобрать XML", 1, 0, source="{{ файл }}", xpath="{{ путь }}", result="записи")
    f.node("flat", "core.python", "В плоскую таблицу", 2, 0,
           code="def плоско(d, префикс=''):\n"
                "    out = {}\n"
                "    for k, v in (d.items() if isinstance(d, dict) else [('значение', d)]):\n"
                "        ключ = (префикс + '.' if префикс else '') + str(k).lstrip('@')\n"
                "        if isinstance(v, dict):\n"
                "            out.update(плоско(v, ключ))\n"
                "        elif isinstance(v, list):\n"
                "            out[ключ] = '; '.join(json.dumps(x, ensure_ascii=False) if isinstance(x, dict) else str(x) for x in v)\n"
                "        else:\n"
                "            out[ключ] = v\n"
                "    return out\n"
                "строки = [плоско(з) for з in записи]")
    f.node("book", "excel.open", "Книга", 3, 0, path="{{ отчёт }}", book="xml", create=True)
    f.node("w", "excel.write_table", "Таблица", 4, 0, book="xml", sheet="Реестр", rows="строки")
    f.node("save", "excel.save", "Сохранить", 5, 0, book="xml")
    end(f, 6, 0)
    f.chain("start", "xml", "flat", "book", "w", "save", "end")
    return f.build([{"name": "файл", "default": "D:\\Реестры\\реестр.xml"},
                    {"name": "путь", "default": ".//Сотрудник"},
                    {"name": "отчёт", "default": "D:\\Реестры\\реестр.xlsx"}], ["строки"])


@template("general", "contract_expiry_reminders", "Напоминания об окончании договоров", "Бэк-офис",
          "Ежедневно смотрит реестр договоров в Excel и за N дней до окончания пишет ответственному: "
          "договор, контрагент, дата окончания. Просроченные — отдельным списком руководителю.", 30,
          ["договоры", "почта", "Excel"])
def _():
    f = Flow()
    f.node("book", "excel.open", "Реестр договоров", 1, 0, path="{{ реестр }}", book="договоры", values_only=True)
    f.node("rows", "excel.read_table", "Договоры", 2, 0, book="договоры", result="договоры")
    f.node("calc", "core.python", "Сроки", 3, 0,
           code="def дата(v):\n"
                "    if isinstance(v, datetime.datetime):\n"
                "        return v.date()\n"
                "    if isinstance(v, datetime.date):\n"
                "        return v\n"
                "    return datetime.datetime.strptime(str(v)[:10], '%d.%m.%Y' if '.' in str(v) else '%Y-%m-%d').date()\n"
                "for д in договоры:\n"
                "    д['осталось'] = (дата(д['Окончание']) - today()).days\n"
                "скоро = [д for д in договоры if 0 <= д['осталось'] <= int(за_дней)]\n"
                "просрочены = [д for д in договоры if д['осталось'] < 0]")
    f.node("loop", "core.for_each", "Каждому ответственному", 4, 0, collection="скоро", item="д")
    f.node("mail", "email.send", "Напоминание", 4, 1, host="smtp.company.ru", port=587, security="starttls",
           username="robot@company.ru", password="smtp_password", sender="robot@company.ru",
           to="{{ д['Ответственный'] }}", subject="Договор {{ д['Номер'] }} заканчивается через {{ д['осталось'] }} дн.",
           body="Договор {{ д['Номер'] }} с {{ д['Контрагент'] }} заканчивается {{ д['Окончание'] }}.\n"
                "Продлите его или подготовьте закрывающие документы.")
    f.node("if", "core.if", "Есть просроченные?", 5, 0, condition="просрочены")
    f.node("boss", "email.send", "Руководителю", 5, 1, host="smtp.company.ru", port=587, security="starttls",
           username="robot@company.ru", password="smtp_password", sender="robot@company.ru", to="{{ руководитель }}",
           subject="Просроченные договоры: {{ len(просрочены) }}",
           body="{{ chr(10).join('%s — %s, истёк %s' % (д['Номер'], д['Контрагент'], д['Окончание']) for д in просрочены) }}")
    end(f, 6, 0)
    f.chain("start", "book", "rows", "calc", "loop")
    f.link("loop", "mail", "body")
    f.link("loop", "if", "done")
    f.link("if", "boss", "true")
    f.link("if", "end", "false")
    f.link("boss", "end")
    return f.build([{"name": "реестр", "default": "D:\\Договоры\\реестр.xlsx"}, {"name": "за_дней", "default": 30},
                    {"name": "руководитель", "default": "head@company.ru"}], ["скоро", "просрочены"])


@template("general", "pdf_invoices_regex", "Реквизиты из PDF-счетов без ИИ", "Бэк-офис",
          "Извлекает из текстовых PDF-счетов номер, дату, ИНН и сумму регулярными выражениями — быстро, "
          "бесплатно и без внешних сервисов. Нераспознанные файлы попадают в отдельный список.", 5,
          ["PDF", "счета", "Excel"])
def _():
    f = Flow()
    f.node("ls", "files.list", "PDF-счета", 1, 0, folder="{{ папка }}", pattern="*.pdf", result="файлы")
    f.node("init", "core.python", "Таблицы", 2, 0, code="счета = []\nне_распознано = []")
    f.node("loop", "core.for_each", "По каждому файлу", 3, 0, collection="файлы", item="файл")
    f.node("txt", "docs.pdf_text", "Текст", 3, 1, path="{{ файл }}", result="текст")
    f.node("rx", "text.regex", "Реквизиты", 4, 1, text="{{ текст }}", mode="dict",
           pattern=r"^(?=(?:.*?ИНН\s*(?P<инн>\d{10,12}))?)"
                   r".*?Сч[её]т\D{0,20}№\s*(?P<номер>[\w\-/]+)\s+от\s+(?P<дата>[\d.]+)"
                   r".*?(?:Итого|Всего к оплате)\D{0,5}(?P<сумма>\d[\d\s]*[.,]\d{2})",
           result="рекв")
    f.node("add", "core.python", "Записать", 5, 1,
           code="if рекв:\n"
                "    рекв['сумма'] = float(рекв['сумма'].replace(' ', '').replace(',', '.'))\n"
                "    счета.append(dict(рекв, файл=os.path.basename(файл)))\n"
                "else:\n"
                "    не_распознано.append({'файл': os.path.basename(файл)})")
    f.node("book", "excel.open", "Книга", 4, 0, path="{{ отчёт }}", book="счета", create=True)
    f.node("w1", "excel.write_table", "Счета", 5, 0, book="счета", sheet="Счета", rows="счета")
    f.node("w2", "excel.write_table", "Не распознано", 6, 0, book="счета", sheet="Не распознано",
           rows="не_распознано")
    f.node("save", "excel.save", "Сохранить", 7, 0, book="счета")
    end(f, 8, 0)
    f.chain("start", "ls", "init", "loop")
    f.link("loop", "txt", "body")
    f.chain("txt", "rx", "add")
    f.link("loop", "book", "done")
    f.chain("book", "w1", "w2", "save", "end")
    return f.build([{"name": "папка", "default": "D:\\Счета\\pdf"}, {"name": "отчёт", "default": "D:\\Счета\\реестр.xlsx"}],
                   ["счета", "не_распознано"])


@template("general", "documents_ai_digest", "Дайджест документов для руководителя (ИИ)", "Бэк-офис",
          "Берёт новые Word-документы (служебные записки, протоколы, договоры), ИИ пересказывает каждый в "
          "3 пунктах, робот собирает дайджест и отправляет руководителю одним письмом.", 30,
          ["ИИ", "Word", "почта"], ["Подключение в «Модели ИИ»"])
def _():
    f = Flow()
    f.node("ls", "files.list", "Документы", 1, 0, folder="{{ папка }}", pattern="*.docx", result="документы")
    f.node("init", "core.set_variable", "Дайджест", 2, 0, name="пункты", value="{{ [] }}")
    f.node("loop", "core.for_each", "По каждому документу", 3, 0, collection="документы", item="док")
    f.node("txt", "docs.word_text", "Текст", 3, 1, path="{{ док }}", result="текст")
    f.node("sum", "ai.summarize", "Пересказ", 4, 1, text="{{ текст }}", style="3 коротких пункта", result="кратко")
    f.node("add", "core.python", "В дайджест", 5, 1,
           code="пункты.append('■ ' + os.path.basename(док) + '\\n' + кратко)")
    f.node("if", "core.if", "Есть документы?", 4, 0, condition="пункты")
    f.node("mail", "email.send", "Руководителю", 5, 0, host="smtp.company.ru", port=587, security="starttls",
           username="robot@company.ru", password="smtp_password", sender="robot@company.ru", to="{{ кому }}",
           subject="Дайджест документов за {{ today().strftime('%d.%m.%Y') }}: {{ len(пункты) }}",
           body="{{ (chr(10) * 2).join(пункты) }}")
    end(f, 6, 0)
    f.chain("start", "ls", "init", "loop")
    f.link("loop", "txt", "body")
    f.chain("txt", "sum", "add")
    f.link("loop", "if", "done")
    f.link("if", "mail", "true")
    f.link("if", "end", "false")
    f.link("mail", "end")
    return f.build([{"name": "папка", "default": "D:\\Документы\\на_подпись"},
                    {"name": "кому", "default": "director@company.ru"}], ["пункты"])


# ================================================================ 0.3: люди в контуре, триггеры, ЭП
@template("bank", "invoice_ocr_human_review", "Счета: OCR → проверка сотрудником → 1С", "Банк",
          "Распознаёт счета из папки. Если всё распознано и проверки сошлись — сразу документ в 1С. Если нет — "
          "задача сотруднику: скан рядом с формой, распознанные поля уже подставлены, сотрудник правит и "
          "подтверждает, робот продолжает с исправленными данными.", 10,
          ["OCR", "задачи", "1С", "человек в контуре"], ["Tesseract или Yandex Vision"])
def _():
    f = Flow()
    f.node("ls", "files.list", "Сканы счетов", 1, 0, folder="{{ папка }}", pattern="*.*", result="сканы")
    f.node("loop", "core.for_each", "По каждому", 2, 0, collection="сканы", item="скан")
    f.node("ocr", "ocr.extract", "Распознать счёт", 2, 1, file="{{ скан }}", template="invoice", engine="tesseract",
           result="счёт")
    f.node("auto", "core.set_variable", "Данные без правок", 3, 1, name="данные", value="{{ счёт['fields'] }}")
    f.node("task", "human.task", "Проверка сотрудником", 2, 2, title="Проверьте счёт {{ os.path.basename(скан) }}",
           description="Не распознано: {{ ', '.join(счёт['missing']) or '—' }}. Ошибки проверки: "
                       "{{ ', '.join(счёт['errors'].values()) or '—' }}",
           fields="number: Номер счёта *\ndate: Дата [date]\nsupplier_inn: ИНН поставщика *\n"
                  "total: Сумма к оплате [number] *\nvat: НДС [number]",
           values="счёт['fields']", files="{{ скан }}", decisions="Подтвердить\nНе счёт — пропустить",
           timeout=480, result="проверка")
    f.node("fixed", "core.set_variable", "Исправленные данные", 3, 2, name="данные", value="{{ проверка['values'] }}")
    f.node("one", "onec.create", "Документ в 1С", 4, 1, base_url="{{ odata_1c }}", username="robot",
           password="onec_password", entity="Document_СчетНаОплатуПоставщика",
           data="{{ {'НомерВходящегоДокумента': данные['number'], 'СуммаДокумента': данные['total'], "
                "'Комментарий': 'RPA: ' + os.path.basename(скан)} }}")
    f.node("skip", "core.log", "Пропущен", 3, 3, message="Сотрудник пропустил {{ скан }}: {{ проверка.get('comment') }}")
    end(f, 3, 0)
    f.chain("start", "ls", "loop")
    f.link("loop", "ocr", "body")
    f.link("ocr", "auto", "ok")
    f.link("auto", "one")
    f.link("ocr", "task", "review")
    f.link("task", "fixed", "done")
    f.link("fixed", "one")
    f.link("task", "skip", "rejected")
    f.link("loop", "end", "done")
    return f.build([{"name": "папка", "default": "D:\\Сканы\\счета"},
                    {"name": "odata_1c", "default": "http://1c-srv/buh/odata/standard.odata"}], [])


@template("bank", "large_payment_approval", "Согласование крупных платежей", "Банк",
          "Платежи из реестра выше порога уходят на согласование руководителю в раздел «Задачи» (с комментарием). "
          "Согласованные и мелкие попадают в файл платёжек 1С, отклонённые — в отдельный список.", 30,
          ["платежи", "согласование", "задачи", "1С"])
def _():
    f = Flow()
    f.node("book", "excel.open", "Реестр", 1, 0, path="{{ реестр }}", book="реестр")
    f.node("rows", "excel.read_table", "Платежи", 2, 0, book="реестр", sheet="Платежи", result="платежи")
    f.node("split", "core.python", "Разделить по порогу", 3, 0,
           code="крупные = [п for п in платежи if float(п['Сумма']) >= float(порог)]\n"
                "в_оплату = [п for п in платежи if float(п['Сумма']) < float(порог)]\nотклонено = []")
    f.node("loop", "core.for_each", "Каждый крупный", 4, 0, collection="крупные", item="п")
    f.node("ask", "human.task", "Согласовать", 4, 1, title="Согласовать платёж {{ п['Получатель'] }} на {{ п['Сумма'] }} ₽",
           description="Назначение: {{ п['Назначение'] }}", fields="комментарий: Комментарий [textarea]",
           decisions="Согласовать\nОтклонить", role="admin", priority=10, timeout=240, result="решение")
    f.node("ok", "core.python", "В оплату", 5, 1, code="в_оплату.append(п)")
    f.node("no", "core.python", "Отклонён", 5, 2,
           code="отклонено.append(dict(п, Причина=решение.get('comment') or решение.get('status') or 'отклонён'))")
    f.node("file", "bank.write_1c", "Файл платёжек", 5, 0, account="{{ счёт_банка }}", path="{{ файл }}",
           payments="[{'Сумма': п['Сумма'], 'Получатель': п['Получатель'], 'ПолучательИНН': п['ИНН'], "
                    "'ПолучательСчет': п['Счёт'], 'ПолучательБИК': п['БИК'], 'НазначениеПлатежа': п['Назначение']} "
                    "for п in в_оплату]")
    f.node("csv", "files.write_csv", "Отклонённые", 6, 0, path="{{ файл_отклонённых }}", rows="отклонено")
    end(f, 7, 0)
    f.chain("start", "book", "rows", "split", "loop")
    f.link("loop", "ask", "body")
    f.link("ask", "ok", "done")
    f.link("ask", "no", "rejected")
    f.link("ask", "no", "timeout")
    f.link("loop", "file", "done")
    f.chain("file", "csv", "end")
    return f.build([{"name": "реестр", "default": "D:\\Платежи\\реестр.xlsx"}, {"name": "порог", "default": 1000000},
                    {"name": "счёт_банка", "default": "40702810900000000001"},
                    {"name": "файл", "default": "D:\\Платежи\\1c_to_kl.txt"},
                    {"name": "файл_отклонённых", "default": "D:\\Платежи\\отклонено.csv"}], ["отклонено"])


@template("bank", "counterparty_focus_webhook", "Проверка контрагента в Контур.Фокусе (вебхук из CRM)", "Банк",
          "Запускается вебхуком из CRM при заведении контрагента: проверяет ИНН, запрашивает карточку в "
          "Контур.Фокусе и, если компания ликвидируется или не найдена, ставит задачу комплаенс-офицеру. "
          "Итог возвращается в CRM.", 15, ["KYC", "Контур.Фокус", "вебхук", "задачи"], ["Ключ API Контур.Фокуса"])
def _():
    f = Flow()
    f.node("inn", "bank.validate", "ИНН корректен?", 1, 0, kind="inn", value="{{ запрос['inn'] }}")
    f.node("focus", "kontur.focus", "Карточка в Фокусе", 2, 0, inn="{{ запрос['inn'] }}", result="фокус")
    f.node("if", "core.if", "Действующая?", 3, 0, condition="фокус['active']")
    f.node("ok", "core.set_variable", "Одобрено", 4, 0, name="итог", value="одобрен")
    f.node("task", "human.task", "Комплаенс", 3, 1, title="Контрагент {{ фокус['name'] }} — статус {{ фокус['status'] }}",
           description="ИНН {{ запрос['inn'] }}. Решите, можно ли работать с контрагентом.",
           fields="основание: Основание решения [textarea] *", decisions="Разрешить\nЗапретить", role="operator",
           result="решение")
    f.node("allow", "core.set_variable", "Разрешено вручную", 4, 1, name="итог", value="одобрен комплаенсом")
    f.node("deny", "core.set_variable", "Запрещено", 4, 2, name="итог", value="отказ")
    f.node("nf", "core.set_variable", "Не найден", 2, 1, name="итог", value="не найден в ЕГРЮЛ")
    f.node("bad", "core.set_variable", "Неверный ИНН", 1, 1, name="итог", value="неверный ИНН")
    f.node("crm", "http.request", "Ответ в CRM", 5, 0, method="POST", url="{{ crm }}/api/counterparties/check",
           headers="{\"Authorization\": \"Bearer {{ secret('crm_token') }}\"}", body_type="json",
           body="{{ {'inn': запрос['inn'], 'result': итог} }}", result="ответ")
    end(f, 6, 0)
    f.chain("start", "inn")
    f.link("inn", "focus", "valid")
    f.link("inn", "bad", "invalid")
    f.link("focus", "if", "found")
    f.link("focus", "nf", "not_found")
    f.link("if", "ok", "true")
    f.link("if", "task", "false")
    f.link("task", "allow", "done")
    f.link("task", "deny", "rejected")
    for n in ("ok", "allow", "deny", "nf", "bad"):
        f.link(n, "crm")
    f.link("crm", "end")
    return f.build([{"name": "запрос", "default": {"inn": "7707083893"}},
                    {"name": "crm", "default": "https://crm.bank.local"}], ["итог"])


@template("bank", "signed_reports_send", "Подписать отчётность (КриптоПро) и отправить", "Банк",
          "Подписывает файлы отчётности открепленной ЭП ГОСТ Р 34.10-2012 сертификатом ответственного, "
          "проверяет подписи и отправляет файлы вместе с .sgn письмом в регулятор или контрагенту.", 20,
          ["КриптоПро", "ЭП", "отчётность", "почта"], ["КриптоПро CSP на роботе"])
def _():
    f = Flow()
    f.node("ls", "files.list", "Файлы отчётности", 1, 0, folder="{{ папка }}", pattern="*.xml", result="файлы")
    f.node("init", "core.set_variable", "Вложения", 2, 0, name="вложения", value="{{ [] }}")
    f.node("loop", "core.for_each", "По каждому файлу", 3, 0, collection="файлы", item="файл")
    f.node("sign", "crypto.sign", "Подписать", 3, 1, file="{{ файл }}", thumbprint="{{ отпечаток }}", pin="token_pin",
           detached=True, result="подпись")
    f.node("check", "crypto.verify", "Проверить подпись", 4, 1, file="{{ файл }}", signature="{{ подпись }}")
    f.node("add", "core.python", "В письмо", 5, 1, code="вложения += [файл, подпись]")
    f.node("bad", "core.fail", "Подпись неверна", 4, 2, message="Подпись {{ подпись }} не прошла проверку")
    f.node("mail", "email.send", "Отправить", 4, 0, host="smtp.bank.local", port=587, security="starttls",
           username="reports@bank.ru", password="smtp_password", sender="reports@bank.ru", to="{{ кому }}",
           subject="Отчётность за {{ today().strftime('%d.%m.%Y') }}",
           body="Направляем файлы отчётности с электронной подписью ({{ len(файлы) }} шт.).",
           attachments="{{ вложения }}")
    end(f, 5, 0)
    f.chain("start", "ls", "init", "loop")
    f.link("loop", "sign", "body")
    f.link("sign", "check")
    f.link("check", "add", "valid")
    f.link("check", "bad", "invalid")
    f.link("loop", "mail", "done")
    f.link("mail", "end")
    return f.build([{"name": "папка", "default": "D:\\Отчётность\\к_отправке"},
                    {"name": "отпечаток", "default": "0000000000000000000000000000000000000000"},
                    {"name": "кому", "default": "reports@regulator.ru"}], [])

# ================================================================ ОТРАСЛИ (по два базовых сценария на направление)
MAIL = dict(host="smtp.company.local", port=587, security="starttls", username="robot@company.local",
            password="smtp_password", sender="robot@company.local")
DATE = ("def дата(x):\n"
        "    if hasattr(x, 'date'):\n        return x.date() if hasattr(x, 'hour') else x\n"
        "    return datetime.datetime.strptime(str(x)[:10], '%d.%m.%Y').date()\n")


def xl_read(f: Flow, nid: str, label: str, col: int, path: str, book: str, sheet: str, result: str, row: int = 0) -> None:
    f.node(nid + "_o", "excel.open", label, col, row, path=path, book=book)
    f.node(nid, "excel.read_table", label + ": строки", col + 1, row, book=book, sheet=sheet, result=result)
    f.link(nid + "_o", nid)


def xl_write(f: Flow, col: int, path: str, sheets: List[Tuple[str, str]], row: int = 0) -> Tuple[str, str]:
    f.node("out_o", "excel.open", "Книга результата", col, row, path=path, book="итог", create=True)
    prev = "out_o"
    for i, (sheet, rows) in enumerate(sheets):
        nid = f"out_w{i}"
        f.node(nid, "excel.write_table", f"Лист «{sheet}»", col + 1 + i, row, book="итог", sheet=sheet, rows=rows)
        f.link(prev, nid)
        prev = nid
    f.node("out_s", "excel.save", "Сохранить", col + 1 + len(sheets), row, book="итог")
    f.link(prev, "out_s")
    return "out_o", "out_s"


@template("industry", "insurance_claims_triage", "Убытки: первичная проверка и распределение", "Страхование",
          "Сверяет заявленные убытки с полисами: действует ли полис на дату события, превышает ли сумма порог. "
          "Простые случаи — к выплате, крупные — эксперту, без полиса или вне срока — в отказ с причиной.",
          25, ["убытки", "полисы", "Excel"])
def _():
    f = Flow()
    xl_read(f, "ub", "Реестр убытков", 1, "{{ убытки_файл }}", "уб", "Убытки", "убытки")
    xl_read(f, "pol", "Полисы", 3, "{{ полисы_файл }}", "пол", "Полисы", "полисы")
    f.node("cls", "core.python", "Распределить", 5, 0, code=DATE +
           "пол = {str(п['Полис']): п for п in полисы}\nк_выплате, эксперту, отказ = [], [], []\n"
           "for у in убытки:\n    п = пол.get(str(у['Полис']))\n"
           "    if not п:\n        отказ.append(dict(у, Причина='полис не найден'))\n        continue\n"
           "    if not (дата(п['Начало']) <= дата(у['Дата события']) <= дата(п['Окончание'])):\n"
           "        отказ.append(dict(у, Причина='событие вне срока полиса'))\n        continue\n"
           "    (эксперту if float(у['Сумма']) >= float(порог) else к_выплате).append(у)\n"
           "итог = {'к_выплате': len(к_выплате), 'эксперту': len(эксперту), 'отказ': len(отказ)}")
    a, b = xl_write(f, 1, "{{ результат }}", [("К выплате", "к_выплате"), ("Эксперту", "эксперту"), ("Отказ", "отказ")], row=1)
    end(f, 6, 1)
    f.chain("start", "ub_o")
    f.chain("ub", "pol_o")
    f.chain("pol", "cls", a)
    f.link(b, "end")
    return f.build([{"name": "убытки_файл", "default": "D:\\Убытки\\реестр.xlsx"}, {"name": "полисы_файл", "default": "D:\\Убытки\\полисы.xlsx"},
                    {"name": "порог", "default": 100000}, {"name": "результат", "default": "D:\\Убытки\\распределение.xlsx"}], ["итог"])


@template("industry", "insurance_policy_renewals", "Полисы: напоминания о пролонгации", "Страхование",
          "Находит полисы, которые заканчиваются в ближайшие N дней, отправляет клиентам письма с датой окончания "
          "и сохраняет список для агентов.", 30, ["пролонгация", "полисы", "почта"])
def _():
    f = Flow()
    xl_read(f, "pol", "Полисы", 1, "{{ полисы_файл }}", "пол", "Полисы", "полисы")
    f.node("sel", "core.python", "Истекают скоро", 3, 0, code=DATE +
           "граница = today() + datetime.timedelta(days=int(дней))\n"
           "к_продлению = [п for п in полисы if today() <= дата(п['Окончание']) <= граница and п.get('Email')]")
    f.node("loop", "core.for_each", "Каждый полис", 4, 0, collection="к_продлению", item="п")
    f.node("mail", "email.send", "Письмо клиенту", 4, 1, **MAIL, to="{{ п['Email'] }}",
           subject="Полис {{ п['Полис'] }} заканчивается {{ п['Окончание'] }}",
           body="Здравствуйте, {{ п['Клиент'] }}!\nСрок действия полиса {{ п['Полис'] }} заканчивается {{ п['Окончание'] }}. "
                "Чтобы продлить его без перерыва, ответьте на это письмо.")
    f.node("csv", "files.write_csv", "Список для агентов", 5, 0, path="{{ список }}", rows="к_продлению")
    end(f, 6, 0)
    f.chain("start", "pol_o")
    f.chain("pol", "sel", "loop")
    f.link("loop", "mail", "body")
    f.link("loop", "csv", "done")
    f.link("csv", "end")
    return f.build([{"name": "полисы_файл", "default": "D:\\Полисы\\портфель.xlsx"}, {"name": "дней", "default": 30},
                    {"name": "список", "default": "D:\\Полисы\\к_продлению.csv"}], ["к_продлению"])


@template("industry", "marketplace_sales_report", "Маркетплейсы: сводка продаж по товарам", "Ритейл",
          "Объединяет выгрузки заказов маркетплейсов (CSV), считает выручку и количество по артикулам "
          "и площадкам и сохраняет сводку в Excel.", 40, ["маркетплейсы", "продажи", "CSV", "Excel"])
def _():
    f = Flow()
    f.node("ls", "files.list", "Выгрузки заказов", 1, 0, folder="{{ папка }}", pattern="*.csv", result="файлы")
    f.node("init", "core.set_variable", "Заказы", 2, 0, name="заказы", value="{{ [] }}")
    f.node("loop", "core.for_each", "Каждый файл", 3, 0, collection="файлы", item="файл")
    f.node("rd", "files.read_csv", "Прочитать", 3, 1, path="{{ файл }}", result="строки")
    f.node("add", "core.python", "Добавить", 4, 1, code="площадка = os.path.basename(файл).split('_')[0]\n"
           "заказы += [dict(с, Площадка=площадка, Выручка=float(str(с['Цена']).replace(',', '.')) * int(с['Количество'])) for с in строки "
           "if с.get('Статус') != 'Отменён']")
    f.node("sku", "table.group_sum", "По артикулам", 4, 0, rows="заказы", by="Артикул", sum="Выручка", result="по_артикулам")
    f.node("mp", "table.group_sum", "По площадкам", 5, 0, rows="заказы", by="Площадка", sum="Выручка", result="по_площадкам")
    a, b = xl_write(f, 1, "{{ отчёт }}", [("По артикулам", "по_артикулам"), ("По площадкам", "по_площадкам")], row=2)
    end(f, 5, 2)
    f.chain("start", "ls", "init", "loop")
    f.link("loop", "rd", "body")
    f.link("rd", "add")
    f.link("loop", "sku", "done")
    f.chain("sku", "mp", a)
    f.link(b, "end")
    return f.build([{"name": "папка", "default": "D:\\Маркетплейсы\\выгрузки"}, {"name": "отчёт", "default": "D:\\Маркетплейсы\\сводка.xlsx"}],
                   ["по_площадкам"])


@template("industry", "retail_stock_reorder", "Остатки ниже минимума: заявка поставщику", "Ритейл",
          "Сравнивает остатки склада с минимальным запасом, рассчитывает объём дозаказа и отправляет заявки "
          "поставщикам — по письму на каждого.", 30, ["склад", "закупки", "почта", "Excel"])
def _():
    f = Flow()
    xl_read(f, "st", "Остатки", 1, "{{ остатки_файл }}", "ост", "Остатки", "остатки")
    f.node("calc", "core.python", "Что дозаказать", 3, 0, code=
           "заявки = {}\nfor т in остатки:\n    if float(т['Остаток']) < float(т['Минимум']):\n"
           "        кол = int(float(т['Минимум']) * 2 - float(т['Остаток']))\n"
           "        заявки.setdefault(т['Поставщик Email'], []).append(f\"{т['Артикул']} {т['Товар']} — {кол} шт.\")\n"
           "поставщики = sorted(заявки)")
    f.node("loop", "core.for_each", "Каждый поставщик", 4, 0, collection="поставщики", item="кому")
    f.node("mail", "email.send", "Заявка", 4, 1, **MAIL, to="{{ кому }}", subject="Заявка на поставку от {{ today().strftime('%d.%m.%Y') }}",
           body="Просим поставить:\n{{ '\\n'.join(заявки[кому]) }}")
    end(f, 5, 0)
    f.chain("start", "st_o")
    f.chain("st", "calc", "loop")
    f.link("loop", "mail", "body")
    f.link("loop", "end", "done")
    return f.build([{"name": "остатки_файл", "default": "D:\\Склад\\остатки.xlsx"}], ["заявки"])


@template("industry", "logistics_delay_notify", "Доставка: уведомления о задержках", "Логистика",
          "Берёт выгрузку статусов отправлений, находит задержки против плановой даты и пишет клиентам "
          "с новой датой; сводку задержек — в журнал.", 30, ["доставка", "статусы", "почта", "CSV"])
def _():
    f = Flow()
    f.node("rd", "files.read_csv", "Статусы отправлений", 1, 0, path="{{ статусы }}", result="отправления")
    f.node("sel", "core.python", "Задержки", 2, 0, code=DATE +
           "задержки = [о for о in отправления if о['Статус'] != 'Доставлено' and дата(о['Прогноз']) > дата(о['План'])]")
    f.node("loop", "core.for_each", "Каждая задержка", 3, 0, collection="задержки", item="о")
    f.node("mail", "email.send", "Письмо клиенту", 3, 1, **MAIL, to="{{ о['Email'] }}",
           subject="Отправление {{ о['Номер'] }}: новая дата доставки",
           body="Отправление {{ о['Номер'] }} задерживается. Ожидаемая дата доставки — {{ о['Прогноз'] }} (план был {{ о['План'] }}).")
    f.node("log", "core.log", "Сводка", 4, 0, message="Задержек: {{ len(задержки) }} из {{ len(отправления) }}")
    end(f, 5, 0)
    f.chain("start", "rd", "sel", "loop")
    f.link("loop", "mail", "body")
    f.link("loop", "log", "done")
    f.link("log", "end")
    return f.build([{"name": "статусы", "default": "D:\\Логистика\\статусы.csv"}], ["задержки"])


@template("industry", "logistics_carriers_check", "Перевозчики: проверка реквизитов в реестре рейсов", "Логистика",
          "Проверяет ИНН и банковские реквизиты перевозчиков в реестре рейсов перед оплатой: ошибки — на "
          "отдельный лист с причиной, корректные — к оплате.", 20, ["перевозчики", "ИНН", "оплата", "Excel"])
def _():
    f = Flow()
    xl_read(f, "tr", "Реестр рейсов", 1, "{{ реестр }}", "рейсы", "Рейсы", "рейсы")
    f.node("chk", "core.python", "Проверить реквизиты", 3, 0, code=
           "from rpa_engine.banking import check_inn, check_account\nк_оплате, ошибки = [], []\n"
           "for р in рейсы:\n    причины = []\n    if not check_inn(р['ИНН']):\n        причины.append('ИНН')\n"
           "    if not check_account(р['Счёт'], р['БИК']):\n        причины.append('счёт/БИК')\n"
           "    (ошибки.append(dict(р, Ошибка=', '.join(причины))) if причины else к_оплате.append(р))")
    a, b = xl_write(f, 1, "{{ результат }}", [("К оплате", "к_оплате"), ("Ошибки", "ошибки")], row=1)
    end(f, 5, 1)
    f.chain("start", "tr_o")
    f.chain("tr", "chk", a)
    f.link(b, "end")
    return f.build([{"name": "реестр", "default": "D:\\Логистика\\рейсы.xlsx"}, {"name": "результат", "default": "D:\\Логистика\\к_оплате.xlsx"}], ["ошибки"])


@template("industry", "manufacturing_plan_fact", "Производство: план-факт выпуска", "Производство",
          "Сравнивает план и факт выпуска по участкам, находит отклонения больше допустимого процента "
          "и отправляет начальнику производства сводку с отчётом.", 30, ["план-факт", "выпуск", "Excel", "почта"])
def _():
    f = Flow()
    xl_read(f, "pl", "План", 1, "{{ план }}", "план", "План", "план_строки")
    xl_read(f, "fa", "Факт", 3, "{{ факт }}", "факт", "Факт", "факт_строки")
    f.node("cmp", "core.python", "Отклонения", 5, 0, code=
           "факт_по = {(с['Участок'], с['Изделие']): float(с['Выпуск']) for с in факт_строки}\nотклонения = []\n"
           "for с in план_строки:\n    ф = факт_по.get((с['Участок'], с['Изделие']), 0.0)\n"
           "    п = float(с['План'])\n    пр = round((ф - п) / п * 100, 1) if п else 0\n"
           "    if abs(пр) > float(допуск):\n        отклонения.append({'Участок': с['Участок'], 'Изделие': с['Изделие'], 'План': п, 'Факт': ф, 'Отклонение, %': пр})")
    a, b = xl_write(f, 1, "{{ отчёт }}", [("Отклонения", "отклонения")], row=1)
    f.node("mail", "email.send", "Сводка", 4, 1, **MAIL, to="{{ кому }}", subject="План-факт: отклонений {{ len(отклонения) }}",
           body="{{ '\\n'.join(f\"{о['Участок']} / {о['Изделие']}: {о['Отклонение, %']}%\" for о in отклонения) or 'Отклонений нет' }}",
           attachments="{{ [отчёт] }}")
    end(f, 5, 1)
    f.chain("start", "pl_o")
    f.chain("pl", "fa_o")
    f.chain("fa", "cmp", a)
    f.chain(b, "mail", "end")
    return f.build([{"name": "план", "default": "D:\\Производство\\план.xlsx"}, {"name": "факт", "default": "D:\\Производство\\факт.xlsx"},
                    {"name": "допуск", "default": 5}, {"name": "отчёт", "default": "D:\\Производство\\план_факт.xlsx"},
                    {"name": "кому", "default": "production@company.local"}], ["отклонения"])


@template("industry", "manufacturing_purchase_approval", "Закупки: согласование заявок", "Производство",
          "Заявки на закупку до лимита одобряются сразу, крупные уходят на согласование руководителю в разделе "
          "«Задачи»; итоговый реестр — в Excel.", 25, ["закупки", "согласование", "задачи", "Excel"])
def _():
    f = Flow()
    xl_read(f, "rq", "Заявки", 1, "{{ заявки_файл }}", "заявки", "Заявки", "заявки")
    f.node("init", "core.python", "Подготовить", 3, 0, code="одобрено, отклонено = [], []\n"
           "крупные = [з for з in заявки if float(з['Сумма']) > float(лимит)]\n"
           "одобрено = [з for з in заявки if float(з['Сумма']) <= float(лимит)]")
    f.node("loop", "core.for_each", "Каждая крупная", 4, 0, collection="крупные", item="з")
    f.node("ask", "human.task", "Согласовать", 4, 1, title="Закупка {{ з['Номер'] }}: {{ з['Позиция'] }} на {{ з['Сумма'] }} ₽",
           description="Инициатор: {{ з['Инициатор'] }}. Обоснование: {{ з['Обоснование'] }}", fields="комментарий: Комментарий [textarea]",
           decisions="Согласовать\nОтклонить", role="operator", result="решение")
    f.node("ok", "core.python", "Одобрено", 5, 1, code="одобрено.append(з)")
    f.node("no", "core.python", "Отклонено", 5, 2, code="отклонено.append(dict(з, Причина=решение.get('comment') or 'отклонено'))")
    a, b = xl_write(f, 1, "{{ реестр }}", [("Одобрено", "одобрено"), ("Отклонено", "отклонено")], row=3)
    end(f, 5, 3)
    f.chain("start", "rq_o")
    f.chain("rq", "init", "loop")
    f.link("loop", "ask", "body")
    f.link("ask", "ok", "done")
    f.link("ask", "no", "rejected")
    f.link("ask", "no", "timeout")
    f.link("loop", a, "done")
    f.link(b, "end")
    return f.build([{"name": "заявки_файл", "default": "D:\\Закупки\\заявки.xlsx"}, {"name": "лимит", "default": 300000},
                    {"name": "реестр", "default": "D:\\Закупки\\реестр.xlsx"}], ["отклонено"])


@template("industry", "utilities_meter_anomalies", "ЖКХ: проверка показаний счётчиков", "Энергетика и ЖКХ",
          "Проверяет показания приборов учёта: меньше прошлых, скачок потребления выше порога или пропуск — "
          "в список на проверку контролёру, остальные — к начислению.", 35, ["показания", "счётчики", "CSV", "Excel"])
def _():
    f = Flow()
    f.node("rd", "files.read_csv", "Показания", 1, 0, path="{{ показания }}", result="показания_строки")
    f.node("chk", "core.python", "Проверить", 2, 0, code=
           "к_начислению, на_проверку = [], []\nfor п in показания_строки:\n"
           "    if not str(п.get('Текущее') or '').strip():\n        на_проверку.append(dict(п, Причина='нет показаний'))\n        continue\n"
           "    тек, прош = float(п['Текущее']), float(п['Предыдущее'])\n"
           "    if тек < прош:\n        на_проверку.append(dict(п, Причина='меньше предыдущих'))\n"
           "    elif прош and (тек - прош) > float(п.get('Норма') or 0) * float(множитель):\n"
           "        на_проверку.append(dict(п, Причина='скачок потребления'))\n    else:\n        к_начислению.append(dict(п, Расход=тек - прош))")
    a, b = xl_write(f, 1, "{{ результат }}", [("К начислению", "к_начислению"), ("На проверку", "на_проверку")], row=1)
    end(f, 4, 1)
    f.chain("start", "rd", "chk", a)
    f.link(b, "end")
    return f.build([{"name": "показания", "default": "D:\\ЖКХ\\показания.csv"}, {"name": "множитель", "default": 3},
                    {"name": "результат", "default": "D:\\ЖКХ\\проверка.xlsx"}], ["на_проверку"])


@template("industry", "utilities_debtors_notices", "ЖКХ: уведомления должникам", "Энергетика и ЖКХ",
          "Формирует уведомления должникам с суммой цифрами и прописью и сроком оплаты, отправляет по почте "
          "и сохраняет реестр отправленных.", 30, ["задолженность", "уведомления", "почта", "Excel"])
def _():
    f = Flow()
    xl_read(f, "db", "Должники", 1, "{{ должники_файл }}", "долг", "Должники", "должники")
    f.node("sel", "core.python", "Отобрать", 3, 0, code="к_отправке = [д for д in должники if float(д['Долг']) >= float(минимум) and д.get('Email')]\nотправлено = []")
    f.node("loop", "core.for_each", "Каждый должник", 4, 0, collection="к_отправке", item="д")
    f.node("words", "bank.amount_words", "Сумма прописью", 4, 1, amount="{{ д['Долг'] }}", result="прописью")
    f.node("mail", "email.send", "Уведомление", 5, 1, **MAIL, to="{{ д['Email'] }}", subject="Задолженность по лицевому счёту {{ д['Лицевой счёт'] }}",
           body="По лицевому счёту {{ д['Лицевой счёт'] }} задолженность {{ д['Долг'] }} ₽ ({{ прописью }}). Просим оплатить до {{ срок }}.")
    f.node("mark", "core.python", "В реестр", 6, 1, code="отправлено.append({'Лицевой счёт': д['Лицевой счёт'], 'Долг': д['Долг'], 'Отправлено': today().strftime('%d.%m.%Y')})")
    f.node("csv", "files.write_csv", "Реестр отправленных", 5, 0, path="{{ реестр }}", rows="отправлено")
    end(f, 6, 0)
    f.chain("start", "db_o")
    f.chain("db", "sel", "loop")
    f.link("loop", "words", "body")
    f.chain("words", "mail", "mark")
    f.link("loop", "csv", "done")
    f.link("csv", "end")
    return f.build([{"name": "должники_файл", "default": "D:\\ЖКХ\\должники.xlsx"}, {"name": "минимум", "default": 1000},
                    {"name": "срок", "default": "25-го числа"}, {"name": "реестр", "default": "D:\\ЖКХ\\уведомления.csv"}], ["отправлено"])


@template("industry", "telecom_tariff_requests", "Телеком: заявки на смену тарифа", "Телеком",
          "Проверяет заявки абонентов на смену тарифа (формат номера, существование тарифа, отсутствие долга) и ставит "
          "корректные в очередь на исполнение роботами; остальные — в CSV с причиной.", 20, ["абоненты", "тарифы", "очереди"])
def _():
    f = Flow()
    f.node("rd", "files.read_csv", "Заявки", 1, 0, path="{{ заявки }}", result="заявки_строки")
    f.node("chk", "core.python", "Проверить", 2, 0, code=
           "тарифы_список = [т.strip() for т in str(тарифы).split(',')]\nк_исполнению, отклонено = [], []\n"
           "for з in заявки_строки:\n    номер = re.sub(r'\\D', '', str(з['Номер']))\n"
           "    if not re.fullmatch(r'7\\d{10}', номер):\n        отклонено.append(dict(з, Причина='неверный номер'))\n"
           "    elif з['Тариф'] not in тарифы_список:\n        отклонено.append(dict(з, Причина='нет такого тарифа'))\n"
           "    elif float(з.get('Долг') or 0) > 0:\n        отклонено.append(dict(з, Причина='есть задолженность'))\n"
           "    else:\n        к_исполнению.append({'номер': номер, 'тариф': з['Тариф'], 'заявка': з['Заявка']})")
    f.node("q", "queue.add", "В очередь", 3, 0, queue="Смена тарифа", data="{{ к_исполнению }}", many=True)
    f.node("csv", "files.write_csv", "Отклонённые", 4, 0, path="{{ отклонённые }}", rows="отклонено")
    end(f, 5, 0)
    f.chain("start", "rd", "chk", "q", "csv", "end")
    return f.build([{"name": "заявки", "default": "D:\\Телеком\\заявки.csv"}, {"name": "тарифы", "default": "Базовый, Оптимум, Максимум"},
                    {"name": "отклонённые", "default": "D:\\Телеком\\отклонено.csv"}], ["отклонено"])


@template("industry", "telecom_churn_watchlist", "Телеком: абоненты в зоне риска оттока", "Телеком",
          "Сравнивает потребление абонентов за два месяца, отбирает тех, у кого оно упало сильнее порога, "
          "и формирует список удержания для отдела продаж.", 25, ["отток", "абоненты", "Excel", "почта"])
def _():
    f = Flow()
    xl_read(f, "us", "Потребление", 1, "{{ потребление }}", "потр", "Абоненты", "абоненты")
    f.node("sel", "core.python", "Риск оттока", 3, 0, code=
           "риск = []\nfor а in абоненты:\n    было, стало = float(а['Прошлый месяц']), float(а['Текущий месяц'])\n"
           "    if было and (было - стало) / было * 100 >= float(падение):\n"
           "        риск.append(dict(а, **{'Падение, %': round((было - стало) / было * 100)}))\n"
           "риск.sort(key=lambda а: -а['Падение, %'])")
    a, b = xl_write(f, 1, "{{ список }}", [("Удержание", "риск")], row=1)
    f.node("mail", "email.send", "Отделу продаж", 4, 1, **MAIL, to="{{ кому }}", subject="Список удержания: {{ len(риск) }} абонентов",
           body="Абоненты с падением потребления от {{ падение }}% — во вложении.", attachments="{{ [список] }}")
    end(f, 5, 1)
    f.chain("start", "us_o")
    f.chain("us", "sel", a)
    f.chain(b, "mail", "end")
    return f.build([{"name": "потребление", "default": "D:\\Телеком\\потребление.xlsx"}, {"name": "падение", "default": 50},
                    {"name": "список", "default": "D:\\Телеком\\удержание.xlsx"}, {"name": "кому", "default": "sales@company.local"}], ["риск"])


@template("industry", "clinic_appointment_reminders", "Клиника: напоминания о записи на приём", "Медицина",
          "За день до приёма отправляет пациентам напоминание о времени и кабинете — без диагнозов и медицинских "
          "сведений в письме; ведёт журнал отправленных.", 30, ["запись", "напоминания", "почта", "Excel"])
def _():
    f = Flow()
    xl_read(f, "ap", "Расписание", 1, "{{ расписание }}", "расп", "Записи", "записи")
    f.node("sel", "core.python", "Завтра", 3, 0, code=DATE + "завтра = [з for з in записи if дата(з['Дата']) == today() + datetime.timedelta(days=1) and з.get('Email')]\nжурнал = []")
    f.node("loop", "core.for_each", "Каждая запись", 4, 0, collection="завтра", item="з")
    f.node("mail", "email.send", "Напоминание", 4, 1, **MAIL, to="{{ з['Email'] }}", subject="Напоминание о приёме {{ з['Дата'] }}",
           body="Напоминаем: вы записаны на приём {{ з['Дата'] }} в {{ з['Время'] }}, кабинет {{ з['Кабинет'] }}. "
                "Если планы изменились, ответьте на это письмо.")
    f.node("mark", "core.python", "В журнал", 5, 1, code="журнал.append({'Запись': з['Номер'], 'Отправлено': now().strftime('%d.%m.%Y %H:%M')})")
    f.node("csv", "files.write_csv", "Журнал", 5, 0, path="{{ журнал_файл }}", rows="журнал")
    end(f, 6, 0)
    f.chain("start", "ap_o")
    f.chain("ap", "sel", "loop")
    f.link("loop", "mail", "body")
    f.link("mail", "mark")
    f.link("loop", "csv", "done")
    f.link("csv", "end")
    return f.build([{"name": "расписание", "default": "D:\\Клиника\\записи.xlsx"}, {"name": "журнал_файл", "default": "D:\\Клиника\\напоминания.csv"}], ["журнал"])


@template("industry", "clinic_lab_results_routing", "Клиника: результаты анализов вне нормы — врачу", "Медицина",
          "Сверяет результаты анализов с референсными значениями; при выходе за пределы ставит задачу лечащему "
          "врачу, остальные отмечает как просмотренные.", 25, ["анализы", "задачи", "CSV"])
def _():
    f = Flow()
    f.node("rd", "files.read_csv", "Результаты", 1, 0, path="{{ результаты }}", result="результаты_строки")
    f.node("sel", "core.python", "Вне нормы", 2, 0, code=
           "вне_нормы = [р for р in результаты_строки if not float(р['Мин']) <= float(р['Значение']) <= float(р['Макс'])]\nрассмотрено = []")
    f.node("loop", "core.for_each", "Каждый результат", 3, 0, collection="вне_нормы", item="р")
    f.node("task", "human.task", "Врачу", 3, 1, title="Анализ {{ р['Показатель'] }} вне нормы — карта {{ р['Карта'] }}",
           description="Значение {{ р['Значение'] }} при норме {{ р['Мин'] }}–{{ р['Макс'] }}. Врач: {{ р['Врач'] }}",
           fields="решение: Решение [textarea]", decisions="Принято\nПовторить анализ", role="operator", result="решение")
    f.node("mark", "core.python", "Отметить", 4, 1, code="рассмотрено.append(dict(р, Решение=решение.get('decision')))")
    f.node("csv", "files.write_csv", "Журнал", 4, 0, path="{{ журнал }}", rows="рассмотрено")
    end(f, 5, 0)
    f.chain("start", "rd", "sel", "loop")
    f.link("loop", "task", "body")
    f.link("task", "mark", "done")
    f.link("task", "mark", "rejected")
    f.link("loop", "csv", "done")
    f.link("csv", "end")
    return f.build([{"name": "результаты", "default": "D:\\Лаборатория\\результаты.csv"}, {"name": "журнал", "default": "D:\\Лаборатория\\вне_нормы.csv"}], ["рассмотрено"])


@template("industry", "gov_citizen_requests", "Обращения граждан: регистрация и сроки", "Госсектор",
          "Читает обращения из почтового ящика, присваивает номер, определяет тематику по ключевым словам "
          "и срок ответа (30 дней по 59-ФЗ) и ведёт реестр в CSV.", 15, ["обращения", "59-ФЗ", "почта", "реестр"])
def _():
    f = Flow()
    f.node("read", "email.read", "Новые обращения", 1, 0, host="imap.company.local", username="obrashcheniya@company.local",
           password="imap_password", result="письма")
    f.node("reg", "core.python", "Зарегистрировать", 2, 0, code=
           "темы = {'ЖКХ': ['отоплен', 'вод', 'мусор', 'подъезд'], 'Дороги': ['дорог', 'яма', 'асфальт'], 'Транспорт': ['автобус', 'маршрут']}\n"
           "реестр = []\nfor i, п in enumerate(письма, 1):\n    текст = (п['subject'] + ' ' + п['text']).lower()\n"
           "    тема = next((т for т, слова in темы.items() if any(с in текст for с in слова)), 'Прочее')\n"
           "    реестр.append({'Номер': f\"ОГ-{today():%Y%m%d}-{i:03d}\", 'От': п['from'], 'Тема': тема, 'Тема письма': п['subject'],\n"
           "                   'Поступило': today().strftime('%d.%m.%Y'), 'Срок ответа': (today() + datetime.timedelta(days=30)).strftime('%d.%m.%Y')})")
    f.node("csv", "files.write_csv", "Реестр", 3, 0, path="{{ реестр_файл }}", rows="реестр")
    end(f, 4, 0)
    f.chain("start", "read", "reg", "csv", "end")
    return f.build([{"name": "реестр_файл", "default": "D:\\Обращения\\реестр.csv"}], ["реестр"])


@template("industry", "gov_assignments_control", "Контроль исполнения поручений", "Госсектор",
          "Проверяет сроки поручений: просроченные и истекающие в ближайшие дни — письмо исполнителю, "
          "сводка — руководителю.", 30, ["поручения", "сроки", "почта", "Excel"])
def _():
    f = Flow()
    xl_read(f, "as", "Поручения", 1, "{{ поручения }}", "пор", "Поручения", "поручения")
    f.node("sel", "core.python", "Сроки", 3, 0, code=DATE +
           "в_работе = [п for п in поручения if п['Статус'] != 'Исполнено']\n"
           "просрочено = [п for п in в_работе if дата(п['Срок']) < today()]\n"
           "скоро = [п for п in в_работе if today() <= дата(п['Срок']) <= today() + datetime.timedelta(days=int(дней))]\n"
           "напомнить = просрочено + скоро")
    f.node("loop", "core.for_each", "Каждое поручение", 4, 0, collection="напомнить", item="п")
    f.node("mail", "email.send", "Исполнителю", 4, 1, **MAIL, to="{{ п['Email'] }}", subject="Поручение {{ п['Номер'] }}: срок {{ п['Срок'] }}",
           body="Поручение {{ п['Номер'] }} «{{ п['Содержание'] }}» — срок исполнения {{ п['Срок'] }}.")
    f.node("sum", "email.send", "Сводка руководителю", 5, 0, **MAIL, to="{{ руководитель }}",
           subject="Контроль поручений: просрочено {{ len(просрочено) }}, истекает {{ len(скоро) }}",
           body="{{ '\\n'.join(f\"{п['Номер']} — {п['Исполнитель']} — {п['Срок']}\" for п in напомнить) or 'Всё в срок' }}")
    end(f, 6, 0)
    f.chain("start", "as_o")
    f.chain("as", "sel", "loop")
    f.link("loop", "mail", "body")
    f.link("loop", "sum", "done")
    f.link("sum", "end")
    return f.build([{"name": "поручения", "default": "D:\\Поручения\\контроль.xlsx"}, {"name": "дней", "default": 3},
                    {"name": "руководитель", "default": "head@company.local"}], ["просрочено"])


@template("industry", "hr_vacation_reminders", "Кадры: уведомления об отпуске", "Бухгалтерия и HR",
          "По графику отпусков за 14 дней уведомляет сотрудника и руководителя о предстоящем отпуске "
          "(требование ТК РФ) и сохраняет журнал уведомлений.", 20, ["отпуска", "ТК РФ", "почта", "Excel"])
def _():
    f = Flow()
    xl_read(f, "vc", "График отпусков", 1, "{{ график }}", "гр", "График", "график_строки")
    f.node("sel", "core.python", "Через 14 дней", 3, 0, code=DATE +
           "уведомить = [с for с in график_строки if дата(с['Начало']) == today() + datetime.timedelta(days=int(за_дней))]\nжурнал = []")
    f.node("loop", "core.for_each", "Каждый сотрудник", 4, 0, collection="уведомить", item="с")
    f.node("mail", "email.send", "Уведомление", 4, 1, **MAIL, to="{{ с['Email'] }}", cc="{{ с['Руководитель Email'] }}",
           subject="Уведомление о начале отпуска {{ с['Начало'] }}",
           body="{{ с['Сотрудник'] }}, по графику отпусков ваш отпуск начинается {{ с['Начало'] }} ({{ с['Дней'] }} календарных дней).")
    f.node("mark", "core.python", "В журнал", 5, 1, code="журнал.append({'Сотрудник': с['Сотрудник'], 'Начало': с['Начало'], 'Уведомлён': today().strftime('%d.%m.%Y')})")
    f.node("csv", "files.write_csv", "Журнал", 5, 0, path="{{ журнал_файл }}", rows="журнал")
    end(f, 6, 0)
    f.chain("start", "vc_o")
    f.chain("vc", "sel", "loop")
    f.link("loop", "mail", "body")
    f.link("mail", "mark")
    f.link("loop", "csv", "done")
    f.link("csv", "end")
    return f.build([{"name": "график", "default": "D:\\Кадры\\график_отпусков.xlsx"}, {"name": "за_дней", "default": 14},
                    {"name": "журнал_файл", "default": "D:\\Кадры\\уведомления.csv"}], ["журнал"])


@template("industry", "accounting_payment_calendar", "Бухгалтерия: платёжный календарь", "Бухгалтерия и HR",
          "Собирает неоплаченные счета в платёжный календарь по неделям и контрагентам, выделяет просроченные "
          "и сохраняет календарь в Excel для финансового директора.", 40, ["счета", "платежи", "календарь", "Excel"])
def _():
    f = Flow()
    xl_read(f, "iv", "Счета к оплате", 1, "{{ счета }}", "сч", "Счета", "счета_строки")
    f.node("cal", "core.python", "Календарь", 3, 0, code=DATE +
           "к_оплате = [dict(с, Неделя=f\"{дата(с['Срок']).isocalendar()[0]}-W{дата(с['Срок']).isocalendar()[1]:02d}\", "
           "Просрочен='да' if дата(с['Срок']) < today() else '') for с in счета_строки if с['Статус'] != 'Оплачен']\n"
           "просрочено = [с for с in к_оплате if с['Просрочен']]")
    f.node("wk", "table.group_sum", "По неделям", 4, 0, rows="к_оплате", by="Неделя", sum="Сумма", result="по_неделям")
    f.node("ca", "table.group_sum", "По контрагентам", 5, 0, rows="к_оплате", by="Контрагент", sum="Сумма", result="по_контрагентам")
    a, b = xl_write(f, 1, "{{ календарь }}", [("По неделям", "по_неделям"), ("По контрагентам", "по_контрагентам"), ("Просрочено", "просрочено")], row=1)
    end(f, 6, 1)
    f.chain("start", "iv_o")
    f.chain("iv", "cal", "wk", "ca", a)
    f.link(b, "end")
    return f.build([{"name": "счета", "default": "D:\\Финансы\\счета.xlsx"}, {"name": "календарь", "default": "D:\\Финансы\\платёжный_календарь.xlsx"}],
                   ["просрочено"])



def main() -> int:
    bad = 0
    for t in TEMPLATES:
        errors = validate(t["definition"])
        if errors:
            bad += 1
            print("✗", t["slug"], errors)
        out = ROOT / "templates" / t["group"] / f"{t['slug']}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        data = {k: v for k, v in t.items() if k not in ("group", "slug")}
        out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("✓" if not errors else "!", out.relative_to(ROOT))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
