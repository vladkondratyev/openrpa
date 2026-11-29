"""Мессенджер MAX (https://dev.max.ru/docs-api): сообщения, файлы, кнопки и ожидание нажатия.

Токен бота — секрет (по умолчанию max_bot), передаётся заголовком Authorization. Адрес API —
https://platform-api2.max.ru (RPA_MAX_API — свой). Нужен доверенный корневой сертификат Минцифры:
путь к нему — RPA_MAX_CA (или установите его в систему).
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional, Tuple

from ..context import Context
from ..registry import Output, Param, block

P = Dict[str, Any]
CAT = "Уведомления"
_TRANSPORT: Any = None  # для тестов: httpx.MockTransport


def api() -> str:
    return os.environ.get("RPA_MAX_API", "https://platform-api2.max.ru").rstrip("/")


def _http(token: str, timeout: float = 60) -> Any:
    import httpx

    verify: Any = os.environ.get("RPA_MAX_CA") or True
    return httpx.Client(base_url=api(), timeout=timeout, transport=_TRANSPORT, verify=verify,
                        headers={"Authorization": token, "User-Agent": "GebRPA/0.4"})


def _check(r: Any, what: str) -> Any:
    data = r.json() if r.content else {}
    if r.status_code >= 400 or (isinstance(data, dict) and data.get("success") is False):
        code = data.get("code") if isinstance(data, dict) else None
        hint = " — проверьте токен бота" if r.status_code == 401 else ""
        raise RuntimeError(f"MAX {what}: {code or r.status_code} {(data or {}).get('message') or r.text[:200]}{hint}")
    return data


def parse_buttons(spec: Any) -> List[List[Dict[str, Any]]]:
    """«Согласовать=ok | Отклонить=no» — ряд через «|», ряды — с новой строки; без «=» payload = тексту."""
    rows = []
    for line in str(spec or "").splitlines():
        row = []
        for part in line.split("|"):
            part = part.strip()
            if not part:
                continue
            text, _, payload = part.partition("=")
            text = text.strip()[:128]
            row.append({"type": "callback", "text": text, "payload": (payload.strip() or text)[:1024]})
        if row:
            rows.append(row[:7])
    return rows[:30]


def upload_file(client: Any, path: str) -> Dict[str, Any]:
    kind = "image" if path.lower().rsplit(".", 1)[-1] in ("png", "jpg", "jpeg", "gif", "webp") else "file"
    info = _check(client.post("/uploads", params={"type": kind}), "загрузка")
    with open(os.path.expanduser(path), "rb") as fh:
        up = client.post(info["url"], files={"data": (os.path.basename(path), fh)})
    if up.status_code >= 400:
        raise RuntimeError(f"MAX: файл не загружен ({up.status_code})")
    token = info.get("token") or (up.json() if up.content else {}).get("token")
    return {"type": kind, "payload": {"token": token}}


def send_message(token: str, text: str, chat_id: Any = None, user_id: Any = None, fmt: str = "",
                 buttons: Any = None, file: str = "", notify: bool = True) -> Dict[str, Any]:
    if not (chat_id or user_id):
        raise RuntimeError("MAX: укажите chat_id (чат, канал) или user_id (личный диалог)")
    params = {"chat_id": int(chat_id)} if chat_id else {"user_id": int(user_id)}
    with _http(token) as c:
        attachments: List[Dict[str, Any]] = []
        if file:
            attachments.append(upload_file(c, file))
        rows = parse_buttons(buttons) if isinstance(buttons, str) else (buttons or [])
        if rows:
            attachments.append({"type": "inline_keyboard", "payload": {"buttons": rows}})
        body: Dict[str, Any] = {"text": str(text)[:4000], "notify": notify}
        if fmt in ("markdown", "html"):
            body["format"] = fmt
        if attachments:
            body["attachments"] = attachments
        for attempt in range(6):  # файл обрабатывается после загрузки — «attachment.not.ready»
            r = c.post("/messages", params=params, json=body)
            data = r.json() if r.content else {}
            if r.status_code >= 400 and isinstance(data, dict) and data.get("code") == "attachment.not.ready" and attempt < 5:
                time.sleep(1.0 * (attempt + 1))
                continue
            return _check(r, "отправка").get("message") or {}
    return {}


@block("max.send", "Сообщение в MAX", CAT,
       params=[Param("token", "Токен бота (секрет)", "secret", required=True, default="max_bot"),
               Param("chat_id", "ID чата или канала", help="Для группы или канала; бот должен быть участником"),
               Param("user_id", "ID пользователя", help="Для личного диалога (пользователь должен написать боту)"),
               Param("text", "Текст", "text", required=True),
               Param("format", "Разметка", "select", default="", options=["", "markdown", "html"]),
               Param("buttons", "Кнопки", "text", help="«Согласовать=ok | Отклонить=no», ряды — с новой строки"),
               Param("file", "Файл", help="Путь к файлу или картинке"),
               Param("notify", "Уведомлять участников", "boolean", default=True),
               Param("result", "ID сообщения в", "variable", default="max_message")],
       description="Сообщение, файл и кнопки в чат, канал или личный диалог MAX. До 4000 символов.")
def send(ctx: Context, p: P) -> None:
    msg = send_message(p["token"], p["text"], p.get("chat_id"), p.get("user_id"), p.get("format") or "",
                       p.get("buttons"), p.get("file") or "", bool(p.get("notify", True)))
    if p.get("result"):
        ctx.vars[p["result"]] = (msg.get("body") or {}).get("mid")


def wait_callback(token: str, mid: Optional[str], timeout_s: float, answer: str = "",
                  marker: Optional[int] = None, poll: int = 30) -> Optional[Tuple[Dict[str, Any], Optional[int]]]:
    """Ждёт нажатия кнопки (update_type=message_callback) под сообщением mid через GET /updates."""
    end = time.time() + timeout_s
    with _http(token, timeout=poll + 15) as c:
        while time.time() < end:
            params: Dict[str, Any] = {"types": "message_callback", "timeout": int(min(poll, max(1, end - time.time())))}
            if marker is not None:
                params["marker"] = marker
            data = _check(c.get("/updates", params=params), "получение событий")
            marker = data.get("marker", marker)
            for u in data.get("updates") or []:
                cb = u.get("callback") or {}
                msg_mid = ((u.get("message") or cb.get("message") or {}).get("body") or {}).get("mid")
                if u.get("update_type") != "message_callback" or (mid and msg_mid and msg_mid != mid):
                    continue
                if answer and cb.get("callback_id"):
                    user = (cb.get("user") or {}).get("name") or (cb.get("user") or {}).get("first_name") or ""
                    text = answer.replace("{payload}", str(cb.get("payload"))).replace("{user}", user)
                    c.post("/answers", params={"callback_id": cb["callback_id"]}, json={"message": {"text": text[:4000]}})
                return cb, marker
    return None


@block("max.wait_button", "MAX: ждать нажатия кнопки", CAT,
       params=[Param("token", "Токен бота (секрет)", "secret", required=True, default="max_bot"),
               Param("message", "ID сообщения с кнопками", default="{{ max_message }}",
                     help="Из блока «Сообщение в MAX»; пусто — любое нажатие"),
               Param("timeout", "Ждать, минут", "number", default=60),
               Param("answer", "Ответ после нажатия", default="✅ Принято: {payload} ({user})",
                     help="Заменит сообщение с кнопками; пусто — не менять"),
               Param("result", "Нажатие в", "variable", default="max_choice")],
       outputs=[Output("pressed", "нажали"), Output("timeout", "время вышло")],
       description="Согласование в мессенджере: кнопки из «Сообщение в MAX» → решение сотрудника. В переменной — "
                   "{payload, user_id, user}. Используется long polling — один бот на одного робота.")
def wait_button(ctx: Context, p: P) -> str:
    deadline = time.time() + float(p.get("timeout") or 60) * 60
    while time.time() < deadline:
        ctx.check_cancel()
        got = wait_callback(p["token"], p.get("message") or None, min(60.0, deadline - time.time()), p.get("answer") or "")
        if got:
            cb, _ = got
            user = cb.get("user") or {}
            ctx.vars[p["result"] or "max_choice"] = {"payload": cb.get("payload"), "user_id": user.get("user_id"),
                                                     "user": user.get("name") or user.get("first_name")}
            ctx.log(f"MAX: нажата кнопка «{cb.get('payload')}» ({user.get('name') or user.get('user_id')})")
            return "pressed"
    return "timeout"
