"""gebrpa-taskmining: init | run | status | show | pause | resume | whoami | forget | policy | check-title"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

from . import __version__
from .agent import Config, Journal, default_dir, forget, is_paused, pause, resume, run, upload
from .privacy import CONTRACT, TITLE_MODES, Policy, mask_title

NOTICE = """\
GebRPA Task Mining — что будет происходить на этом компьютере

Раз в 2 секунды агент смотрит, какая программа активна и как называется её окно. Заголовок окна
обезличивается здесь же, до отправки: цифры, даты, суммы, почта, телефоны, коды документов, ФИО,
названия организаций, адреса страниц (остаётся только сайт){strict} заменяются звёздочками и решётками.

НЕ собираются: нажатия клавиш и вводимый текст{clicks}, снимки экрана, буфер обмена, содержимое
документов и писем, ваш логин и имя. На сервер уходит постоянный псевдоним {user}.
Не записываются мессенджеры, менеджеры паролей, приватные вкладки, время вне {hours} и выходные.

Всё, что уходит на сервер, сначала попадает в журнал {folder}
— посмотреть: gebrpa-taskmining show; пауза: gebrpa-taskmining pause 60;
удалить свои данные на сервере и здесь: gebrpa-taskmining forget.

Цель — найти повторяющуюся ручную работу и передать её роботам, а не оценивать сотрудников:
в отчётах нет времени по людям, а окна, которые видел только один человек, скрываются.
"""


ACTIONS_NOTICE = """\
Включён режим действий: при щелчке мышью записывается только тип элемента (кнопка, поле, пункт меню)
и его подпись («Провести», «Сумма»). Значения полей, введённый текст, содержимое ячеек и строк таблиц
не читаются; поля паролей пропускаются. Это не перехват ввода — агент лишь опрашивает состояние кнопки мыши.
"""

ROLE_RU = {"button": "кнопка", "edit": "поле", "menuitem": "пункт меню", "tab": "вкладка", "checkbox": "флажок",
           "radio": "переключатель", "combobox": "список", "link": "ссылка", "listitem": "строка", "cell": "ячейка",
           "text": "текст", "list": "таблица", "other": "элемент"}


def describe(e) -> str:
    if e.get("kind") == "action":
        what = ROLE_RU.get(e.get("role"), "элемент") + (f" «{e['name']}»" if e.get("name") else "")
        return f"{'щелчок':>7}  {e['app']:<20} {what}"
    return f"{int(e['duration']):>5} с  {e['app']:<20} {e['title']}"


def _cfg(args) -> Config:
    c = Config(Path(args.dir) if args.dir else None)
    if not c.data:
        print(f"Агент не настроен: сначала gebrpa-taskmining init (папка {c.dir})", file=sys.stderr)
        raise SystemExit(2)
    return c


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gebrpa-taskmining", description="GebRPA Task Mining — поиск процессов на рабочем месте")
    ap.add_argument("--dir", help=f"папка агента (по умолчанию {default_dir()})")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="настроить агента; показывает, что собирается, и спрашивает согласие")
    i.add_argument("--server", required=True, help="адрес GebRPA, например https://rpa.company.ru")
    i.add_argument("--token", default=os.environ.get("RPA_DISCOVERY_TOKEN", ""), help="RPA_DISCOVERY_TOKEN с сервера (или токен с ролью «Робот»)")
    i.add_argument("--salt", default=os.environ.get("GEBRPA_TM_SALT"),
                   help="соль псевдонимов от службы ИБ; без неё — случайная (псевдоним не связать с человеком)")
    i.add_argument("--title-mode", choices=TITLE_MODES, default="strict",
                   help="strict — без имён файлов (по умолчанию); masked — с именами файлов; app_only — без заголовков")
    i.add_argument("--include-apps", default="", help="собирать только эти программы, через запятую (маски: excel*,1cv8*)")
    i.add_argument("--exclude-apps", default="", help="дополнительно исключить программы, через запятую")
    i.add_argument("--work-hours", default="08:00-20:00")
    i.add_argument("--actions", action="store_true",
                   help="режим действий: роль и подпись элемента, по которому щёлкнули (без значений полей)")
    i.add_argument("--yes", action="store_true",
                   help="согласие получено письменно (массовая установка администратором); без вопроса")
    r = sub.add_parser("run", help="собирать и отправлять (для автозапуска)")
    r.add_argument("--once", action="store_true")
    r.add_argument("--window", action="store_true", help="с окном агента: статус, последние записи, пауза")
    sub.add_parser("ui", help="окно агента: статус, что отправлено, пауза, удаление данных")
    au = sub.add_parser("autostart", help="автозапуск при входе в систему (Windows, macOS, Linux)")
    au.add_argument("action", choices=["install", "remove", "show"])
    au.add_argument("--window", action="store_true", help="запускать с окном агента")
    sub.add_parser("status", help="настройки, псевдоним, пауза, сколько ждёт отправки")
    sh = sub.add_parser("show", help="последние записи — ровно то, что ушло или уйдёт на сервер")
    sh.add_argument("-n", type=int, default=30)
    pa = sub.add_parser("pause", help="приостановить сбор")
    pa.add_argument("minutes", type=float, nargs="?", default=60)
    sub.add_parser("resume", help="продолжить сбор")
    sub.add_parser("whoami", help="мой псевдоним (для запроса на удаление данных)")
    sub.add_parser("forget", help="удалить мои данные на сервере и в локальном журнале")
    sub.add_parser("send", help="отправить накопленное сейчас")
    sub.add_parser("policy", help="контракт данных: какие поля уходят на сервер (JSON)")
    ct = sub.add_parser("check-title", help="проверить маскирование заголовка")
    ct.add_argument("title")
    ct.add_argument("--mode", choices=TITLE_MODES, default="strict")
    args = ap.parse_args(argv)

    if args.cmd == "policy":
        print(json.dumps({**CONTRACT, "default_policy": Policy().to_dict()}, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "check-title":
        print(mask_title(args.title, args.mode))
        return 0
    if args.cmd == "init":
        split = lambda s: [x.strip() for x in s.split(",") if x.strip()]
        pol = Policy(title_mode=args.title_mode, include_apps=split(args.include_apps), work_hours=args.work_hours)
        pol.exclude_apps += split(args.exclude_apps)
        folder = Path(args.dir) if args.dir else default_dir()
        probe = Config.create(folder, args.server, args.token, args.salt, pol, actions=args.actions) if args.yes else None
        if probe is None:
            from .agent import login
            from .privacy import pseudonym
            preview_user = pseudonym(login(), args.salt) if args.salt else "u-… (случайный)"
            print(NOTICE.format(user=preview_user, hours=pol.work_hours, folder=folder,
                                clicks="" if args.actions else ", щелчки мыши",
                                strict=", имена файлов" if pol.title_mode == "strict" else ""))
            if args.actions:
                print(ACTIONS_NOTICE)
            if input("Согласны на сбор этих данных? Введите «да»: ").strip().lower() not in ("да", "yes", "y", "д"):
                print("Отменено — агент не настроен.")
                return 1
            probe = Config.create(folder, args.server, args.token, args.salt, pol, actions=args.actions)
        print(f"Готово. Папка агента: {probe.dir}\nПсевдоним: {probe.user}\nЗапуск: gebrpa-taskmining run")
        return 0

    cfg = _cfg(args)
    j = Journal(cfg.dir, int(cfg.data.get("keep_local_days", 7)))
    if args.cmd == "run":
        if args.window:
            from .ui import run_with_window
            return run_with_window(cfg)
        return run(cfg, once=args.once)
    if args.cmd == "ui":
        from .ui import show_window
        return show_window(cfg)
    if args.cmd == "autostart":
        from .autostart import autostart
        print(autostart(args.action, cfg.dir, window=args.window))
        return 0
    if args.cmd == "status":
        pol = cfg.policy
        print(f"Сервер: {cfg.data['server']}\nПсевдоним: {cfg.user} (соль: {cfg.data.get('salt_source')})\n"
              f"Заголовки: {pol.title_mode}; действия: {'да' if cfg.data.get('actions') else 'нет'}; "
              f"рабочие часы {pol.work_hours}, дни {pol.workdays}\n"
              f"Только программы: {', '.join(pol.include_apps) or 'все, кроме исключённых'}\n"
              f"Исключены: {', '.join(pol.exclude_apps)}\n"
              f"Пауза: {'да' if is_paused(cfg.dir) else 'нет'}; ждёт отправки: {len(j.pending())}\n"
              f"Согласие: {cfg.data.get('consent', {}).get('at', '—')}; папка: {cfg.dir}")
        return 0
    if args.cmd == "show":
        for state, e in j.recent(args.n):
            t = dt.datetime.fromtimestamp(e["ts"]).strftime("%d.%m %H:%M:%S")
            print(f"{t}  {describe(e)}   [{state}]")
        return 0
    if args.cmd == "pause":
        until = pause(cfg.dir, args.minutes)
        print("Сбор приостановлен до", dt.datetime.fromtimestamp(until).strftime("%H:%M"))
        return 0
    if args.cmd == "resume":
        resume(cfg.dir)
        print("Сбор продолжен")
        return 0
    if args.cmd == "whoami":
        print(cfg.user)
        return 0
    if args.cmd == "send":
        print("Отправлено событий:", upload(cfg, j))
        return 0
    if args.cmd == "forget":
        print("Удалено на сервере:", forget(cfg), "· локальный журнал очищен")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
