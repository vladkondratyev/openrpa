"""Обезличивание на рабочем месте — до того, как что-либо покинет компьютер.

Здесь собраны ВСЕ правила, по которым агент решает, что можно отправить. Файл намеренно короткий:
его можно прочитать целиком и проверить (служба ИБ, юрист, сам сотрудник).
"""
from __future__ import annotations

import fnmatch
import hashlib
import hmac
import re
from typing import Any, Dict, Iterable, List, Optional

# ---------------------------------------------------------------- маскирование заголовков окон
_URL = re.compile(r"\b(?:https?://|www\.)([\w.-]+)[^\s]*", re.I)
_PATH_USER = re.compile(r"([A-Za-z]:\\Users\\|/Users/|/home/)[^\\/\s]+", re.I)
_FIO = re.compile(  # Иванов Иван Иванович, Иванова А.Б., Петров И. И.
    r"\b[А-ЯЁ][а-яё]+(?:ов|ев|ёв|ин|ын|ский|цкий|ой|ова|ева|ёва|ина|ына|ская|цкая|ая)\b"
    r"(?:\s+[А-ЯЁ](?:[а-яё]+|\.)(?:\s*[А-ЯЁ](?:[а-яё]+|\.))?)")
_FIO2 = re.compile(  # Анна Смирнова, Иван Петров
    r"\b[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+(?:ов|ова|ев|ева|ёв|ёва|ин|ина|ын|ына|ский|ская|цкий|цкая)\b")
_ORG = re.compile(  # ООО «Вектор», АО "Гранит", ПАО «Банк» — названия контрагентов
    r"\b(ООО|ОАО|ЗАО|ПАО|АО|НКО|АНО|ГУП|МУП|ФГУП|ФГБУ|LLC|Ltd|GmbH)\s*[«\"„“][^»\"“”]{1,80}[»\"“”]")
_IP = re.compile(r"\bИП\s+[А-ЯЁ][а-яё]+(?:\s+[А-ЯЁ][а-яё]+|\s*[А-ЯЁ]\.){0,2}")  # индивидуальный предприниматель = ФИО
_FILE = re.compile(r"[^\s\\/:*?\"<>|—–-][^\\/:*?\"<>|—–]*?\.(xlsx|xlsm|xls|csv|docx|doc|pdf|txt|xml|json|odt|ods|rtf|zip)\b", re.I)

_MASKS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "*@*"),                       # почта
    (re.compile(r"\+?\d[\d\s()\-]{8,}\d"), "#"),                             # телефоны, счета, ИНН, СНИЛС
    (re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{20,}\b"), "*"),             # GUID
    (re.compile(r"(?<!\w)\d+(?:[.,:/-]\d+)*(?!\w)"), "#"),                    # числа, даты, суммы (не «1С»)
    (re.compile(r"\b[A-Za-zА-Яа-яЁё]{2,}\d[\w-]*\b"), "*"),                  # коды вида INV10231
]

TITLE_MODES = ("strict", "masked", "app_only")


def mask_title(title: str, mode: str = "masked") -> str:
    """masked — цифры, почта, телефоны, коды, ФИО, названия организаций, адреса сайтов (остаётся домен), папки;
    strict — плюс имена файлов (остаётся расширение: «*.xlsx»); app_only — заголовок не отправляется."""
    if mode == "app_only":
        return ""
    t = str(title or "")
    t = _URL.sub(lambda m: m.group(1).lower(), t)
    t = _PATH_USER.sub(lambda m: m.group(1) + "*", t)
    if mode == "strict":
        t = _FILE.sub(lambda m: "*." + m.group(1).lower(), t)
    t = _ORG.sub(lambda m: m.group(1) + " «*»", t)
    t = _IP.sub("ИП <ФИО>", t)
    t = _FIO.sub("<ФИО>", t)
    t = _FIO2.sub("<ФИО>", t)
    for rx, repl in _MASKS:
        t = rx.sub(repl, t)
    t = re.sub(r"(#\s*){2,}", "# ", t)
    return re.sub(r"\s{2,}", " ", t).strip()[:200]


# ---------------------------------------------------------------- псевдоним
def pseudonym(login: str, salt: str) -> str:
    """Постоянный псевдоним сотрудника: HMAC-SHA256(соль, логин). Логин на сервер не уходит.
    Соль хранит служба ИБ (или агент генерирует случайную — тогда псевдоним не связать с человеком никому)."""
    digest = hmac.new(salt.encode(), login.strip().lower().encode(), hashlib.sha256).hexdigest()
    return "u-" + digest[:16]


PSEUDONYM_RE = re.compile(r"^u-[0-9a-f]{16}$")

# ---------------------------------------------------------------- что не собирается вообще
DEFAULT_EXCLUDE_APPS = [  # личное общение, пароли, приватные окна — не записываются совсем
    "*telegram*", "*whatsapp*", "*viber*", "*signal*", "*skype*", "*discord*", "*vk*messenger*",
    "*keepass*", "*1password*", "*bitwarden*", "*lastpass*", "*kaspersky password*",
    "loginwindow", "screensaverengine*", "lockapp*", "logonui*",
]
DEFAULT_EXCLUDE_TITLES = ["*инкогнито*", "*incognito*", "*inprivate*", "*private browsing*", "*приватн*",
                          "*личн*кабинет*сотрудник*", "*больничн*", "*медицин*", "*зарплат*расч*листок*"]


def _match(value: str, patterns: Iterable[str]) -> bool:
    v = (value or "").lower()
    return any(fnmatch.fnmatch(v, p.lower()) for p in patterns)


class Policy:
    """Правила сбора: что пропускать, как маскировать, когда собирать. Хранится в config.json агента."""

    def __init__(self, title_mode: str = "strict", include_apps: Optional[List[str]] = None,
                 exclude_apps: Optional[List[str]] = None, exclude_titles: Optional[List[str]] = None,
                 work_hours: str = "08:00-20:00", workdays: Optional[List[int]] = None) -> None:
        if title_mode not in TITLE_MODES:
            raise ValueError(f"title_mode: одно из {TITLE_MODES}")
        self.title_mode = title_mode
        self.include_apps = list(include_apps or [])          # пусто — все, кроме исключённых
        self.exclude_apps = list(DEFAULT_EXCLUDE_APPS if exclude_apps is None else exclude_apps)
        self.exclude_titles = list(DEFAULT_EXCLUDE_TITLES if exclude_titles is None else exclude_titles)
        self.work_hours = work_hours
        self.workdays = list(workdays or [1, 2, 3, 4, 5])      # ISO: 1 — понедельник

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Policy":
        keys = ("title_mode", "include_apps", "exclude_apps", "exclude_titles", "work_hours", "workdays")
        return cls(**{k: d[k] for k in keys if k in d})

    def to_dict(self) -> Dict[str, Any]:
        return {"title_mode": self.title_mode, "include_apps": self.include_apps, "exclude_apps": self.exclude_apps,
                "exclude_titles": self.exclude_titles, "work_hours": self.work_hours, "workdays": self.workdays}

    def in_work_time(self, local_time) -> bool:
        if local_time.isoweekday() not in self.workdays:
            return False
        if not self.work_hours:
            return True
        a, b = self.work_hours.split("-")
        hm = local_time.strftime("%H:%M")
        return a <= hm < b

    def allowed_app(self, app: str) -> bool:
        if self.include_apps and not _match(app, self.include_apps):
            return False
        return not _match(app, self.exclude_apps)

    def step(self, app: str, title: str) -> Optional[Dict[str, str]]:
        """Окно → шаг для журнала, или None, если окно не записывается."""
        if not self.allowed_app(app) or _match(title, self.exclude_titles):
            return None
        return {"app": (app or "?")[:100], "title": mask_title(title, self.title_mode)}


# ---------------------------------------------------------------- контракт данных
CONTRACT = {
    "description": "Единственный формат, который агент отправляет на сервер GebRPA (POST /api/discovery/events).",
    "fields": {
        "user": "псевдоним u-<16 hex> = HMAC-SHA256(соль, логин); логин не отправляется",
        "ts": "начало работы в окне, Unix-время, секунды",
        "duration": "сколько секунд окно было активным",
        "app": "имя программы (EXCEL.EXE, 1cv8.exe, chrome.exe)",
        "title": "заголовок окна после маскирования (или пусто в режиме app_only)",
        "kind": "window — работа в окне; action — щелчок по элементу (только в режиме действий)",
        "role": "для action: тип элемента — button, edit, menuitem, tab, checkbox, radio, combobox, link, listitem, cell, text, list, other",
        "name": "для action: подпись элемента управления после маскирования («Провести», «Сумма»); у строк, ячеек и текста — пусто",
    },
    "never_collected": ["нажатия клавиш и вводимый текст", "значения полей, содержимое ячеек и строк таблиц",
                        "поля паролей (даже подпись)", "щелчки и движения мыши", "снимки и запись экрана",
                        "буфер обмена", "содержимое файлов, писем и страниц", "логин, имя, ФИО, e-mail сотрудника",
                        "окна исключённых программ (мессенджеры, менеджеры паролей, приватные вкладки)",
                        "время вне рабочих часов и простой больше 5 минут"],
}


ACTION_ROLES = {"button", "edit", "menuitem", "tab", "checkbox", "radio", "combobox", "link", "listitem", "cell",
                "text", "list", "other"}


def to_contract(event: Dict[str, Any]) -> Dict[str, Any]:
    """Пересобирает событие строго по контракту; лишние поля отбрасываются, неверные — ошибка."""
    out = {"user": str(event["user"]), "ts": round(float(event["ts"]), 1), "duration": round(float(event["duration"]), 1),
           "app": str(event.get("app") or "?")[:100], "title": str(event.get("title") or "")[:200]}
    if event.get("kind") == "action":
        role = str(event.get("role") or "other")
        if role not in ACTION_ROLES:
            raise ValueError("неизвестная роль элемента")
        out.update(kind="action", role=role, name=str(event.get("name") or "")[:80])
    if not PSEUDONYM_RE.match(out["user"]):
        raise ValueError("user должен быть псевдонимом u-<16 hex>")
    if not 0 <= out["duration"] <= 86400:
        raise ValueError("duration вне диапазона")
    return out
