"""Командная строка робота.

  Подключиться к оркестратору:
    python -m rpa_robot agent --server http://orch:8000 --name robot-01 --tags web,excel
  Запустить процесс локально из файла (отладка):
    python -m rpa_robot run process.json --var folder=/tmp/in --var limit=10
  Прогнать тесты процесса с заглушками (для CI, код возврата 1 при падении):
    python -m rpa_robot test process.json
  Записать действия в браузере и получить процесс:
    python -m rpa_robot record https://portal.example.com --out process.json
  Посмотреть элементы окна приложения и готовые селекторы:
    python -m rpa_robot inspect --app Calculator
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import sys

from .agent import Agent


def _parse_var(raw: str):
    name, _, value = raw.partition("=")
    try:
        return name, json.loads(value)
    except ValueError:
        return name, value


def main() -> int:
    parser = argparse.ArgumentParser(prog="rpa_robot")
    sub = parser.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("agent", help="подключиться к оркестратору и выполнять задачи")
    a.add_argument("--server", default=os.environ.get("RPA_SERVER", "http://localhost:8000"))
    a.add_argument("--name", default=os.environ.get("RPA_ROBOT_NAME", platform.node()))
    a.add_argument("--tags", default=os.environ.get("RPA_ROBOT_TAGS", ""), help="через запятую")
    a.add_argument("--token", default=os.environ.get("RPA_TOKEN", ""))

    r = sub.add_parser("run", help="выполнить процесс из JSON-файла локально")
    r.add_argument("file")
    r.add_argument("--var", action="append", default=[], help="имя=значение (значение — JSON или текст)")

    t = sub.add_parser("test", help="прогнать тесты процесса (definition.tests) с заглушками")
    t.add_argument("file")
    t.add_argument("--json", action="store_true", help="вывести полный отчёт в JSON")

    rec = sub.add_parser("record", help="записать действия в браузере и превратить их в процесс")
    rec.add_argument("url")
    rec.add_argument("--out", help="сохранить процесс в JSON-файл")
    rec.add_argument("--server", default=os.environ.get("RPA_SERVER"), help="сразу создать процесс в оркестраторе")
    rec.add_argument("--token", default=os.environ.get("RPA_TOKEN", ""))
    rec.add_argument("--name", default="Записанный процесс")
    rec.add_argument("--browser", default="chromium", choices=["chromium", "firefox", "webkit"])

    ins = sub.add_parser("inspect", help="дерево элементов окна с селекторами (Windows / macOS)")
    ins.add_argument("--app", default="")
    ins.add_argument("--window", default="")
    ins.add_argument("--depth", type=int, default=6)

    rd = sub.add_parser("record-desktop", help="записать действия в окнах Windows и превратить их в процесс")
    rd.add_argument("--out", help="сохранить процесс в JSON-файл")
    rd.add_argument("--server", default=os.environ.get("RPA_SERVER"), help="сразу создать процесс в оркестраторе")
    rd.add_argument("--token", default=os.environ.get("RPA_TOKEN", ""))
    rd.add_argument("--name", default="Записанный процесс (окна)")

    se = sub.add_parser("session", help="Windows: автовход и живой рабочий стол для фонового робота на ВМ")
    se.add_argument("action", choices=["status", "setup", "console"])
    se.add_argument("--user", help="пользователь робота (setup, console)")
    se.add_argument("--domain", default="", help="домен пользователя; пусто — локальный")
    se.add_argument("--server", default=os.environ.get("RPA_SERVER", "http://localhost:8000"))
    se.add_argument("--name", default=os.environ.get("RPA_ROBOT_NAME", platform.node()))
    se.add_argument("--tags", default="desktop")
    se.add_argument("--hidden", action="store_true", help="запускать агента без окна консоли (pythonw)")
    se.add_argument("--apply", action="store_true", help="применить план (иначе только показать)")

    dis = sub.add_parser("discover", help="поиск процессов для автоматизации: сбор активных окон (только с согласия)")
    dis.add_argument("--server", default=os.environ.get("RPA_SERVER", "http://localhost:8000"))
    dis.add_argument("--token", default=os.environ.get("RPA_TOKEN", ""))
    dis.add_argument("--user", help="не используется: на сервер уходит псевдоним (см. python -m gebrpa_taskmining)")
    dis.add_argument("--consent", action="store_true",
                     help="подтверждаю, что у сотрудника есть письменное согласие на сбор (обязательно)")

    args = parser.parse_args()
    if args.cmd == "session":
        if args.action in ("setup",) and not args.user:
            print("Укажите --user — пользователя, под которым работает робот", file=sys.stderr)
            return 2
        from .winsession import main as session_main

        return session_main(args)
    if args.cmd == "record-desktop":
        from .desktop_recorder import main as record_desktop_main

        return record_desktop_main(args)
    if args.cmd == "discover":
        if not args.consent:
            print("Сбор данных о работе сотрудника возможен только с его согласия (152-ФЗ, ТК РФ).\n"
                  "Получите письменное согласие и запустите с флагом --consent.", file=sys.stderr)
            return 2
        from .discovery import run as discover_run

        return discover_run(args.server, args.token, args.user)
    if args.cmd == "record":
        from .recorder import main as record_main

        return record_main(args)
    if args.cmd == "test":
        from rpa_engine.testing import run_tests

        with open(args.file, encoding="utf-8") as f:
            data = json.load(f)
        report = run_tests(data.get("definition", data))
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        else:
            for r in report["results"]:
                print(("✓ " if r["passed"] else "✗ ") + r["name"])
                for fail in r["failures"]:
                    print("    " + fail)
            print(f"Покрытие блоков: {report['coverage']:.0%}")
        return 0 if report["passed"] else 1
    if args.cmd == "inspect":
        from rpa_engine.blocks.desktop import inspect_tree

        for it in inspect_tree(args.app, args.window, args.depth):
            print("  " * it["depth"] + it["selector"])
        return 0
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.cmd == "agent":
        tags = [t.strip() for t in args.tags.split(",") if t.strip()]
        try:
            Agent(args.server, args.name, tags, args.token).run_forever()
        except KeyboardInterrupt:
            pass
        return 0

    from rpa_engine import run_file

    result = run_file(args.file, dict(_parse_var(v) for v in args.var))
    print(json.dumps({"status": result.status, "error": result.error, "outputs": result.outputs},
                     ensure_ascii=False, indent=2, default=str))
    return 0 if result.status == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
