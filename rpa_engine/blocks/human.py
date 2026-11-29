"""Человек в контуре: задача сотруднику в разделе «Задачи» оркестратора.

Поля формы — по строке на поле:  имя: Подпись [тип] *
    тип: text (по умолчанию), textarea, number, date, boolean, select: вариант1, вариант2
    «*» в конце — обязательное поле
Пример:
    сумма: Сумма к оплате [number] *
    инн: ИНН поставщика *
    ндс: Ставка НДС [select: 0%, 10%, 20%]
"""
from __future__ import annotations

import base64
import mimetypes
import os
import re
import time
from typing import Any, Dict, List

from ..context import Context
from ..registry import Output, Param, block

P = Dict[str, Any]
CAT = "Очереди"
_FIELD_RE = re.compile(r"^\s*([\w.]+)\s*:\s*(.*?)\s*(?:\[\s*([\w]+)\s*(?::\s*([^\]]*))?\])?\s*(\*)?\s*$", re.U)
MAX_FILE = 15 * 1024 * 1024


def parse_fields(spec: str) -> List[Dict[str, Any]]:
    fields = []
    for line in str(spec or "").splitlines():
        if not line.strip():
            continue
        m = _FIELD_RE.match(line)
        if not m:
            raise ValueError(f"Не понял строку поля: «{line}». Формат: имя: Подпись [тип] *")
        name, label, kind, options, req = m.groups()
        f: Dict[str, Any] = {"name": name, "label": label or name, "type": (kind or "text").lower(),
                             "required": bool(req)}
        if options:
            f["options"] = [o.strip() for o in options.split(",") if o.strip()]
        fields.append(f)
    return fields


def _files(raw: Any) -> List[Dict[str, Any]]:
    if not raw:
        return []
    out = []
    for path in raw if isinstance(raw, list) else [raw]:
        path = os.path.expanduser(str(path))
        size = os.path.getsize(path)
        if size > MAX_FILE:
            raise ValueError(f"Файл {os.path.basename(path)} больше 15 МБ — приложите уменьшенную копию")
        with open(path, "rb") as f:
            data = f.read()
        out.append({"name": os.path.basename(path),
                    "content_type": mimetypes.guess_type(path)[0] or "application/octet-stream",
                    "data_b64": base64.b64encode(data).decode()})
    return out


@block(
    "human.task", "Задача сотруднику", CAT,
    params=[Param("title", "Заголовок", required=True, help="Проверьте счёт № {{ номер }}"),
            Param("description", "Инструкция", "text"),
            Param("fields", "Поля формы", "text",
                  default="сумма: Сумма [number] *\nкомментарий: Комментарий [textarea]",
                  help="По строке: имя: Подпись [тип] *  — типы text, textarea, number, date, boolean, select: a, b"),
            Param("values", "Предзаполнить", "expression", help="Словарь, например счёт['fields']"),
            Param("files", "Файлы для просмотра", help="Путь или {{ список путей }}: скан, PDF, выгрузка"),
            Param("decisions", "Решения (кнопки)", "text", default="Подтвердить\nОтклонить",
                  help="Первое — «основное» (выход «Подтверждено»), остальные — выход «Отклонено»"),
            Param("role", "Кому", "select", default="operator", options=["operator", "developer", "admin"]),
            Param("assignee", "Конкретному сотруднику (логин)"),
            Param("priority", "Приоритет", "number", default=0),
            Param("wait", "Ждать решения", "boolean", default=True,
                  help="Нет — робот продолжит сразу, а по решению запустится процесс ниже"),
            Param("timeout", "Ждать не дольше, минут", "number", default=480),
            Param("on_complete", "Процесс после решения",
                  help="Имя процесса; получит переменную «задача» с решением и значениями"),
            Param("result", "Итог в", "variable", required=True, default="решение")],
    outputs=[Output("done", "Подтверждено"), Output("rejected", "Отклонено"), Output("timeout", "Время вышло")],
    description="Создаёт задачу в разделе «Задачи»: сотрудник видит файлы и форму, правит значения и выбирает "
                "решение. Итог: {decision, values, user, comment}. Без ожидания итог — {task_id}.",
)
def task(ctx: Context, p: P) -> str:
    orch = ctx.need_orchestrator()
    decisions = [d.strip() for d in str(p["decisions"] or "Подтвердить\nОтклонить").splitlines() if d.strip()]
    values = ctx.eval(p["values"]) if p.get("values") else {}
    if values is not None and not isinstance(values, dict):
        raise ValueError("«Предзаполнить» должно быть словарём")
    payload = {"title": str(p["title"]), "description": str(p["description"] or ""),
               "form": parse_fields(p["fields"]), "data": _plain(values or {}), "decisions": decisions,
               "files": _files(p["files"]), "assignee_role": p["role"] or "operator",
               "assignee_user": p["assignee"] or None, "priority": int(p["priority"] or 0),
               "due_minutes": int(p["timeout"]) if p["timeout"] else None,
               "on_complete_process": p["on_complete"] or None}
    task_id = orch.task_create(payload)
    ctx.log(f"Создана задача #{task_id}: {payload['title']}")
    if not p["wait"]:
        ctx.vars[p["result"]] = {"task_id": task_id}
        return "done"
    deadline = time.time() + float(p["timeout"] or 480) * 60
    poll = float(os.environ.get("RPA_TASK_POLL_SECONDS", "5"))
    while True:
        ctx.check_cancel()
        res = orch.task_get(task_id)
        if res["status"] == "done":
            ctx.vars[p["result"]] = res
            ctx.log(f"Задача #{task_id}: «{res['decision']}» ({res.get('user') or '—'})")
            return "done" if res["decision"] == decisions[0] else "rejected"
        if res["status"] in ("expired", "cancelled") or time.time() > deadline:
            if res["status"] == "pending":
                res = orch.task_cancel(task_id)
            ctx.vars[p["result"]] = res
            ctx.log(f"Задача #{task_id} не выполнена: {res['status']}", "warning")
            return "timeout"
        time.sleep(poll)


def _plain(value: Any) -> Any:
    import json

    return json.loads(json.dumps(value, ensure_ascii=False, default=str))
