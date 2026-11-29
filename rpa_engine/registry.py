"""Реестр блоков (активностей), из которых собираются процессы.

Каждый блок описывается декоратором @block: тип, название, категория,
параметры (для формы свойств в дизайнере) и выходы (ветки графа).
Функция блока получает контекст выполнения и вычисленные параметры
и возвращает имя выхода, по которому идёт дальше (None = "out").
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional

# Виды параметров, которые умеет показывать дизайнер.
PARAM_KINDS = {
    "string",    # однострочный текст, поддерживает {{ выражения }}
    "text",      # многострочный текст
    "code",      # Python-код (не подставляется шаблоном)
    "expression",  # Python-выражение (вычисляется целиком)
    "number",
    "boolean",
    "select",    # выбор из options
    "variable",  # имя переменной, куда записать результат
    "secret",    # имя секрета из хранилища (значение подставляется на роботе)
}


@dataclass
class Param:
    name: str
    label: str
    kind: str = "string"
    required: bool = False
    default: Any = None
    options: Optional[List[str]] = None
    help: str = ""

    def __post_init__(self) -> None:
        if self.kind not in PARAM_KINDS:
            raise ValueError(f"Неизвестный вид параметра: {self.kind}")


@dataclass
class Output:
    name: str
    label: str = ""


@dataclass
class BlockDef:
    type: str
    title: str
    category: str
    func: Callable[..., Optional[str]]
    description: str = ""
    params: List[Param] = field(default_factory=list)
    outputs: List[Output] = field(default_factory=lambda: [Output("out")])
    # Можно ли подключить ветку "ошибка" (try/catch на уровне блока).
    error_output: bool = True

    def catalog_entry(self) -> Dict[str, Any]:
        return {
            "type": self.type,
            "title": self.title,
            "category": self.category,
            "description": self.description,
            "params": [asdict(p) for p in self.params],
            "outputs": [asdict(o) for o in self.outputs],
            "error_output": self.error_output,
        }


_REGISTRY: Dict[str, BlockDef] = {}


def block(
    type: str,
    title: str,
    category: str,
    params: Optional[List[Param]] = None,
    outputs: Optional[List[Output]] = None,
    description: str = "",
    error_output: bool = True,
) -> Callable[[Callable[..., Optional[str]]], Callable[..., Optional[str]]]:
    def decorator(func: Callable[..., Optional[str]]) -> Callable[..., Optional[str]]:
        if type in _REGISTRY:
            raise ValueError(f"Блок {type} уже зарегистрирован")
        _REGISTRY[type] = BlockDef(
            type=type,
            title=title,
            category=category,
            func=func,
            description=description or (func.__doc__ or "").strip(),
            params=params or [],
            outputs=outputs or [Output("out")],
            error_output=error_output,
        )
        return func

    return decorator


def get_block(type: str) -> BlockDef:
    _ensure_loaded()
    try:
        return _REGISTRY[type]
    except KeyError:
        raise KeyError(f"Неизвестный блок: {type}") from None


def catalog() -> List[Dict[str, Any]]:
    _ensure_loaded()
    return [b.catalog_entry() for b in _REGISTRY.values()]


_loaded = False


def _ensure_loaded() -> None:
    """Импортирует встроенные модули блоков (регистрация через декоратор)."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    from .blocks import (  # noqa: F401
        ai, bank, bank_ru, core, data, desktop, docs, edo, email_, excel, files, http, human, max_, notify, ocr_docs,
        orchestration, storage, vision, web, yandex,
    )


# ---------------------------------------------------------------- пакеты блоков (маркетплейс)
import hashlib as _hashlib
import re as _re
import sys as _sys
import types as _types

PACKAGE_NAME_RE = _re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_PACKAGES: Dict[str, Dict[str, Any]] = {}  # имя → {version, sha256, types}


def package_sha256(code: str) -> str:
    return _hashlib.sha256(code.encode("utf-8")).hexdigest()


def load_package(name: str, code: str, version: str = "") -> List[str]:
    """Загружает пакет блоков (Python-модуль с @block). Типы его блоков обязаны начинаться с «имя.»,
    чтобы пакет не мог подменить встроенный блок или блок другого пакета. Повторная загрузка заменяет
    прежнюю версию. Возвращает типы зарегистрированных блоков."""
    if not PACKAGE_NAME_RE.match(name):
        raise ValueError("Имя пакета: латиница в нижнем регистре, цифры и _, 2–41 символ, начинается с буквы")
    _ensure_loaded()
    unload_package(name)
    before = set(_REGISTRY)
    module = _types.ModuleType(f"gebrpa_packages.{name}")
    module.__file__ = f"<пакет {name}>"
    try:
        exec(compile(code, f"<пакет {name}>", "exec"), module.__dict__)
    except Exception:
        for t in set(_REGISTRY) - before:
            _REGISTRY.pop(t, None)
        raise
    added = sorted(set(_REGISTRY) - before)
    wrong = [t for t in added if not t.startswith(name + ".")]
    if wrong or not added:
        for t in added:
            _REGISTRY.pop(t, None)
        if wrong:
            raise ValueError(f"Типы блоков пакета должны начинаться с «{name}.»: {', '.join(wrong)}")
        raise ValueError("В пакете нет ни одного блока (@block)")
    _sys.modules[module.__name__] = module
    _PACKAGES[name] = {"version": version, "sha256": package_sha256(code), "types": added}
    return added


def unload_package(name: str) -> None:
    info = _PACKAGES.pop(name, None)
    if info:
        for t in info["types"]:
            _REGISTRY.pop(t, None)
        _sys.modules.pop(f"gebrpa_packages.{name}", None)


def loaded_packages() -> Dict[str, Dict[str, Any]]:
    return {k: dict(v) for k, v in _PACKAGES.items()}
