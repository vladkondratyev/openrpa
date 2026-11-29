"""Пробный запуск: заглушки вместо внешних систем.

Заглушка блока — словарь, его можно сохранить прямо в узле процесса (node["mock"])
или передать при запуске (mocks={node_id: {...}}):

    {"output": "found",                 # по какому выходу идти дальше
     "vars": {"rates": {...}},          # что записать в переменные
     "error": "Сервис недоступен"}      # или сымитировать сбой (пойдёт ветка «ошибка»)

Режимы песочницы (Context.sandbox):
    {"external": True}   — внешние системы (web, desktop, почта, HTTP, 1С, ИИ, очереди…) не вызываются;
    {"files": True}      — файлы не изменяются (перемещение, удаление, запись, сохранение Excel).
Блоки без заглушки и вне этих групп выполняются по-настоящему: логика, выражения, чтение файлов.
"""
from __future__ import annotations

import copy
from typing import Any, Dict, Optional, Tuple

EXTERNAL_PREFIXES = (
    "web.", "desktop.", "vision.", "http.", "onec.", "email.", "notify.", "yandex.", "yadisk.", "s3.",
    "db.", "ai.", "queue.", "process.", "ocr.", "human.", "crypto.", "kontur.", "spark.", "smev.",
)
EXTERNAL_TYPES = {"bank.cbr_rates", "bank.cbr_key_rate", "bank.egrul"}
FILE_MUTATING = {
    "files.create_folder", "files.copy", "files.move", "files.delete", "files.write_text", "files.write_csv",
    "excel.save", "docs.word_fill", "bank.write_1c",
}

# Правдоподобные значения по умолчанию, чтобы процесс прошёл дальше.
SAMPLE_RESULTS: Dict[str, Any] = {
    "http.request": {"status": 200, "headers": {}, "json": {}, "text": ""},
    "http.soap": {},
    "email.read": [],
    "db.query": [],
    "db.execute": 0,
    "onec.query": [],
    "onec.create": {"Ref_Key": "00000000-0000-0000-0000-000000000000"},
    "web.extract_table": [],
    "web.get_text": "",
    "web.get_value": "",
    "web.evaluate": None,
    "desktop.get_text": "",
    "desktop.inspect": [],
    "vision.ocr": "",
    "ocr.recognize": "",
    "ocr.classify": "invoice",
    "ocr.extract": {"template": None, "fields": {}, "missing": [], "errors": {}, "ok": True},
    "ai.ask": "ответ модели (заглушка)",
    "ai.summarize": "краткое содержание (заглушка)",
    "yandex.gpt": "ответ YandexGPT (заглушка)",
    "yandex.translate": "перевод (заглушка)",
    "yandex.speech_to_text": "распознанная речь (заглушка)",
    "yandex.vision_ocr": {"text": "", "entities": {}},
    "yandex.tracker_issue": "TEST-1",
    "yadisk.list": [],
    "yadisk.publish": "https://disk.yandex.ru/d/test",
    "s3.list": [],
    "s3.link": "https://storage.yandexcloud.net/test",
    "bank.cbr_rates": {"date": "01.01.2027", "rates": {
        c: {"name": c, "nominal": 1, "value": v, "per_unit": v, "code": ""}
        for c, v in (("USD", 90.0), ("EUR", 100.0), ("CNY", 12.5))}},
    "bank.cbr_key_rate": [{"date": "2027-01-01", "rate": 16.0}],
    "bank.egrul": [{"name": "ООО «ТЕСТ»", "short_name": "ООО «ТЕСТ»", "inn": "7707083893", "ogrn": "1027700132195",
                    "kpp": "773601001", "director": "Иванов Иван Иванович", "address": "г. Москва",
                    "registered": "01.01.2000", "terminated": None, "kind": "ЮЛ"}],
    "kontur.focus": {"found": True, "inn": "7707083893", "name": "ООО «ТЕСТ»", "status": "Действующее",
                     "active": True, "raw": {}},
    "spark.company": {"found": True, "inn": "7707083893", "name": "ООО «ТЕСТ»", "raw": {}},
    "crypto.sign": "подпись.sig",
    "crypto.hash": "0" * 64,
    "smev.request": {"status": "ok", "response": ""},
    "process.run": {"status": "success"},
}
# Для блоков с ветками: какой выход выбрать без заглушки.
DEFAULT_OUTPUT = {"queue.next": "empty", "human.task": "done", "ocr.extract": "ok", "ocr.classify": "known",
                  "bank.egrul": "found", "web.exists": "true", "desktop.exists": "true", "vision.find_image": "found",
                  "vision.wait_text": "found", "crypto.verify": "valid", "kontur.focus": "found"}


def is_external(block_type: str) -> bool:
    return block_type.startswith(EXTERNAL_PREFIXES) or block_type in EXTERNAL_TYPES


def mock_for(ctx: Any, node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Заглушка для узла или None — выполнять по-настоящему."""
    explicit = (getattr(ctx, "mocks", None) or {}).get(node["id"])
    sandbox = getattr(ctx, "sandbox", None) or {}
    if explicit is not None:
        return explicit
    if not sandbox:
        return None
    if node.get("mock") is not None:
        return node["mock"]
    t = node.get("type", "")
    if sandbox.get("external") and is_external(t):
        return {}
    if sandbox.get("files") and t in FILE_MUTATING:
        return {}
    return None


def apply_mock(ctx: Any, bdef: Any, params: Dict[str, Any], mock: Dict[str, Any]) -> str:
    if mock.get("error"):
        raise RuntimeError(str(mock["error"]))
    outputs = [o.name for o in bdef.outputs]
    for name, value in (mock.get("vars") or {}).items():
        ctx.vars[name] = copy.deepcopy(value)
    if "result" in params and params.get("result") and params["result"] not in (mock.get("vars") or {}):
        ctx.vars[params["result"]] = _sample(bdef.type, params)
    handle = mock.get("output") or DEFAULT_OUTPUT.get(bdef.type) or (outputs[0] if outputs else "out")
    ctx.log(f"Заглушка: {bdef.title} → {handle}", "info")
    return handle


def _sample(block_type: str, params: Dict[str, Any]) -> Any:
    if block_type == "ai.classify":
        cats = [c.strip() for c in str(params.get("categories") or "").splitlines() if c.strip()]
        return cats[0] if cats else "другое"
    if block_type == "ai.extract":
        return {line.partition(":")[0].strip(): None for line in str(params.get("fields") or "").splitlines()
                if line.strip()}
    if block_type == "human.task":
        values = params.get("values") or {}
        return {"decision": "Подтвердить", "values": values if isinstance(values, dict) else {}, "user": "тест",
                "comment": ""}
    return copy.deepcopy(SAMPLE_RESULTS.get(block_type, ""))


def summarize_trace(trace: list) -> Tuple[int, int]:
    return len({t["node"] for t in trace}), len(trace)
