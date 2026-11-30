"""Режим «действия»: по какому элементу интерфейса щёлкнул сотрудник — роль и подпись, без содержимого.

Включается отдельно (init --actions), по умолчанию выключен. Как это работает:
  • агент 12 раз в секунду спрашивает у ОС, нажата ли левая кнопка мыши (не хук: ввод не перехватывается);
  • при нажатии берёт элемент под курсором и читает ТОЛЬКО его роль (кнопка, поле, пункт меню…) и подпись
    («Провести», «Сумма», «Сохранить»). Значение поля, введённый текст, содержимое ячеек и строк — никогда;
  • у строк таблиц, ячеек, текста и прочих «данных» подпись не записывается вовсе — только роль;
  • поля паролей пропускаются целиком; подпись маскируется так же, как заголовок окна.

macOS — Accessibility API через ctypes (без пакетов; нужен доступ «Универсальный доступ»).
Windows — UI Automation через pywinauto (pip install pywinauto), если пакета нет — режим не включается.
Linux — пока не поддерживается: собираются только окна.
"""
from __future__ import annotations

import sys
import time
from typing import Any, Callable, Dict, Optional, Tuple

from .privacy import Policy, mask_title

# роль → можно ли записать подпись. Подписи элементов управления — это интерфейс программы, не данные.
NAMED_ROLES = {"button", "edit", "menuitem", "tab", "checkbox", "radio", "combobox", "link"}
ROLES = NAMED_ROLES | {"listitem", "cell", "text", "list", "other"}

MAC_ROLES = {"AXButton": "button", "AXMenuButton": "button", "AXTextField": "edit", "AXTextArea": "edit",
             "AXComboBox": "combobox", "AXPopUpButton": "combobox", "AXMenuItem": "menuitem",
             "AXMenuBarItem": "menuitem", "AXLink": "link", "AXCheckBox": "checkbox", "AXRadioButton": "radio",
             "AXTab": "tab", "AXRow": "listitem", "AXCell": "cell", "AXStaticText": "text", "AXTable": "list",
             "AXOutline": "list", "AXList": "list"}
UIA_ROLES = {"Button": "button", "SplitButton": "button", "Edit": "edit", "Document": "edit", "ComboBox": "combobox",
             "MenuItem": "menuitem", "Hyperlink": "link", "CheckBox": "checkbox", "RadioButton": "radio",
             "TabItem": "tab", "ListItem": "listitem", "DataItem": "listitem", "TreeItem": "listitem",
             "Text": "text", "List": "list", "Table": "list", "DataGrid": "list", "Tree": "list", "Custom": "other"}
SECRET = "secret"  # поле пароля: событие не записывается


def clean(role: str, name: str, mode: str) -> Optional[Dict[str, str]]:
    """Элемент → {role, name} для журнала, или None (пароль). Подпись — только у элементов управления."""
    if role == SECRET:
        return None
    role = role if role in ROLES else "other"
    keep = role in NAMED_ROLES and mode != "app_only"
    nm = mask_title(name, mode)[:80] if keep else ""
    return {"role": role, "name": nm}


# ---------------------------------------------------------------- macOS
class MacProbe:
    def __init__(self) -> None:
        import ctypes
        import ctypes.util

        c = ctypes
        self.c = c
        self.AS = AS = c.cdll.LoadLibrary(c.util.find_library("ApplicationServices"))
        self.CF = CF = c.cdll.LoadLibrary(c.util.find_library("CoreFoundation"))

        class CGPoint(c.Structure):
            _fields_ = [("x", c.c_double), ("y", c.c_double)]

        AS.AXIsProcessTrusted.restype = c.c_bool
        AS.CGEventCreate.restype, AS.CGEventCreate.argtypes = c.c_void_p, [c.c_void_p]
        AS.CGEventGetLocation.restype, AS.CGEventGetLocation.argtypes = CGPoint, [c.c_void_p]
        AS.CGEventSourceButtonState.restype, AS.CGEventSourceButtonState.argtypes = c.c_bool, [c.c_int32, c.c_uint32]
        AS.AXUIElementCreateSystemWide.restype = c.c_void_p
        AS.AXUIElementCopyElementAtPosition.argtypes = [c.c_void_p, c.c_float, c.c_float, c.POINTER(c.c_void_p)]
        AS.AXUIElementCopyAttributeValue.argtypes = [c.c_void_p, c.c_void_p, c.POINTER(c.c_void_p)]
        CF.CFRelease.argtypes = [c.c_void_p]
        CF.CFStringCreateWithCString.restype = c.c_void_p
        CF.CFStringCreateWithCString.argtypes = [c.c_void_p, c.c_char_p, c.c_uint32]
        CF.CFStringGetCString.argtypes = [c.c_void_p, c.c_char_p, c.c_long, c.c_uint32]
        CF.CFGetTypeID.restype, CF.CFGetTypeID.argtypes = c.c_ulong, [c.c_void_p]
        CF.CFStringGetTypeID.restype = c.c_ulong
        if not AS.AXIsProcessTrusted():
            raise RuntimeError("нет доступа «Универсальный доступ» (Системные настройки → Конфиденциальность)")
        self.system = AS.AXUIElementCreateSystemWide()
        self._keys = {k: CF.CFStringCreateWithCString(None, k.encode(), 0x08000100)
                      for k in ("AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXPlaceholderValue")}

    def pressed(self) -> bool:
        return bool(self.AS.CGEventSourceButtonState(1, 0))

    def cursor(self) -> Tuple[float, float]:
        ev = self.AS.CGEventCreate(None)
        pt = self.AS.CGEventGetLocation(ev)
        self.CF.CFRelease(ev)
        return pt.x, pt.y

    def _str(self, el: int, key: str) -> str:
        c = self.c
        v = c.c_void_p()
        if self.AS.AXUIElementCopyAttributeValue(el, self._keys[key], c.byref(v)) or not v.value:
            return ""
        try:
            if self.CF.CFGetTypeID(v.value) != self.CF.CFStringGetTypeID():
                return ""
            buf = c.create_string_buffer(512)
            self.CF.CFStringGetCString(v.value, buf, 512, 0x08000100)
            return buf.value.decode("utf-8", "replace")
        finally:
            self.CF.CFRelease(v.value)

    def element_at(self, x: float, y: float) -> Tuple[str, str]:
        el = self.c.c_void_p()
        if self.AS.AXUIElementCopyElementAtPosition(self.system, x, y, self.c.byref(el)) or not el.value:
            return "other", ""
        try:
            role, sub = self._str(el.value, "AXRole"), self._str(el.value, "AXSubrole")
            if sub == "AXSecureTextField" or role == "AXSecureTextField":
                return SECRET, ""
            name = self._str(el.value, "AXTitle") or self._str(el.value, "AXDescription")
            if not name and role in ("AXTextField", "AXTextArea", "AXComboBox"):
                name = self._str(el.value, "AXPlaceholderValue")   # не AXValue — значение поля не читаем
            return MAC_ROLES.get(role, "other"), name
        finally:
            self.CF.CFRelease(el.value)


# ---------------------------------------------------------------- Windows
class WinProbe:
    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        from pywinauto.uia_defines import IUIA  # noqa: F401 — проверка, что пакет есть
        self.user32 = ctypes.windll.user32
        self.wt, self.c = wintypes, ctypes

    def pressed(self) -> bool:
        return bool(self.user32.GetAsyncKeyState(0x01) & 0x8000)  # VK_LBUTTON, опрос состояния, не хук

    def cursor(self) -> Tuple[float, float]:
        pt = self.wt.POINT()
        self.user32.GetCursorPos(self.c.byref(pt))
        return pt.x, pt.y

    def element_at(self, x: float, y: float) -> Tuple[str, str]:
        from pywinauto.uia_defines import IUIA
        from pywinauto.uia_element_info import UIAElementInfo

        el = IUIA().iuia.ElementFromPoint(self.wt.POINT(int(x), int(y)))
        try:
            if el.CurrentIsPassword:
                return SECRET, ""
        except Exception:
            pass
        ei = UIAElementInfo(el)
        return UIA_ROLES.get(ei.control_type or "", "other"), ei.name or ""   # Name у полей UIA — подпись, не значение


def make_probe() -> Any:
    if sys.platform == "darwin":
        return MacProbe()
    if sys.platform.startswith("win"):
        return WinProbe()
    raise RuntimeError("режим действий пока есть для Windows и macOS")


# ---------------------------------------------------------------- наблюдатель
class ActionWatcher:
    """Опрашивает кнопку мыши; на каждое нажатие — событие {kind: action, role, name} в текущей программе."""

    def __init__(self, probe: Any, policy: Policy, current: Callable[[], Optional[Tuple[str, str]]],
                 emit: Callable[[Dict[str, Any]], None], clock: Callable[[], float] = time.time) -> None:
        self.probe, self.policy, self.current, self.emit, self.clock = probe, policy, current, emit, clock
        self.down = False
        self.last: Optional[Tuple[str, str, str]] = None
        self.last_ts = 0.0

    def poll(self) -> None:
        try:
            now_down = self.probe.pressed()
        except Exception:
            return
        edge, self.down = now_down and not self.down, now_down
        if not edge:
            return
        cur = self.current()  # окно уже прошло фильтры политики; нет окна — значит, пауза или исключение
        if cur is None:
            return
        try:
            role, name = self.probe.element_at(*self.probe.cursor())
        except Exception:
            return
        item = clean(role, name, self.policy.title_mode)
        if item is None:
            return
        now = self.clock()
        key = (cur[0], item["role"], item["name"])
        if key == self.last and now - self.last_ts < 1.0:  # двойной щелчок — одно действие
            return
        self.last, self.last_ts = key, now
        self.emit({"kind": "action", "ts": round(now, 1), "duration": 0, "app": cur[0], "title": cur[1], **item})
