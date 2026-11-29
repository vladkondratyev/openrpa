"""Рекордер действий в окнах Windows: щелчки и ввод превращаются в процесс из блоков «Рабочий стол».

  python -m rpa_robot record-desktop --out процесс.json          # остановить: Ctrl+Shift+Q
  python -m rpa_robot record-desktop --server https://rpa… --token … --name "Ввод платежей в АБС"

Как записывается:
  • щелчок → «Нажать элемент» с селектором UI Automation (app, role, id — или name, если id нет);
  • набранный текст → «Ввести в поле» с переменной процесса (значение по умолчанию — то, что набрали);
    в полях пароля символы НЕ записываются — ставится ссылка на секрет;
  • Enter, Tab, Esc, F1–F12 и сочетания с Ctrl/Alt → «Ввести с клавиатуры»;
  • переход в другую программу → «Активировать окно».

Ядро (DesktopRecording) не зависит от Windows: события приходят от хуков (WindowsHooks) и проверяются тестами.
"""
from __future__ import annotations

import json
import queue
import re
import sys
import threading
from typing import Any, Dict, List, Optional

ROLE_FROM_UIA = {"Button": "button", "Edit": "edit", "Document": "edit", "Text": "text", "CheckBox": "checkbox",
                 "RadioButton": "radio", "ComboBox": "combobox", "MenuItem": "menuitem", "List": "list",
                 "Table": "list", "DataGrid": "list", "Tree": "list", "ListItem": "listitem", "DataItem": "listitem",
                 "TreeItem": "listitem", "TabItem": "tab", "Window": "window", "Hyperlink": "link"}
SPECIAL = {"enter", "tab", "esc", "escape", "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
           "delete", "up", "down", "left", "right", "pageup", "pagedown", "home", "end"}


def app_name(exe: str) -> str:
    return re.sub(r"\.exe$", "", exe or "", flags=re.I)


def selector(el: Dict[str, Any]) -> str:
    parts = [f"app={app_name(el.get('app', ''))}"] if el.get("app") else []
    role = ROLE_FROM_UIA.get(el.get("control_type", ""), (el.get("control_type") or "").lower())
    if role:
        parts.append(f"role={role}")
    aid = str(el.get("id") or "")
    if aid and not re.fullmatch(r"[\d.,\- ]+", aid):  # числовые id часто меняются от запуска к запуску
        parts.append(f"id={aid}")
    elif el.get("name"):
        parts.append(f"name={el['name']}")
    return "; ".join(parts)


class DesktopRecording:
    def __init__(self) -> None:
        self.steps: List[Dict[str, Any]] = []
        self.buffer = ""
        self.buffer_el: Optional[Dict[str, Any]] = None
        self.current_app: Optional[str] = None
        self.secrets = 0

    # ---------- события ----------
    def _switch(self, el: Dict[str, Any]) -> None:
        app = app_name(el.get("app", ""))
        if app and app != self.current_app:
            self.steps.append({"kind": "activate", "app": app, "window": el.get("window", "")})
            self.current_app = app

    def flush(self) -> None:
        if self.buffer_el is not None and (self.buffer or self.buffer_el.get("is_password")):
            self.steps.append({"kind": "text", "el": self.buffer_el, "text": self.buffer,
                               "secret": bool(self.buffer_el.get("is_password"))})
        self.buffer, self.buffer_el = "", None

    def click(self, el: Dict[str, Any]) -> None:
        if self.buffer_el is not None and _same(el, self.buffer_el):
            return  # щелчок в поле, куда уже печатают
        self.flush()
        self._switch(el)
        if ROLE_FROM_UIA.get(el.get("control_type", "")) == "edit":
            self.buffer_el = el  # щелчок в поле ввода — ждём текст; если не наберут, шаг не нужен
            return
        self.steps.append({"kind": "click", "el": el})

    def char(self, ch: str, focused: Dict[str, Any]) -> None:
        if self.buffer_el is None or not _same(focused, self.buffer_el):
            self.flush()
            self._switch(focused)
            self.buffer_el = focused
        if not focused.get("is_password"):
            self.buffer += ch
        elif ch:
            self.buffer = ""  # пароль не записываем — только факт ввода

    def backspace(self) -> None:
        self.buffer = self.buffer[:-1]

    def key(self, name: str, mods: List[str], focused: Optional[Dict[str, Any]] = None) -> None:
        name = name.lower()
        if not mods and name not in SPECIAL:
            return
        self.flush()
        if focused:
            self._switch(focused)
        combo = "+".join([*sorted(m.lower() for m in mods), name])
        if self.steps and self.steps[-1]["kind"] == "keys" and not mods and self.steps[-1]["keys"][-1] == combo \
                and combo in ("tab", "down", "up"):
            self.steps[-1]["keys"].append(combo)  # «Tab Tab Tab» — один шаг
        else:
            self.steps.append({"kind": "keys", "keys": [combo]})

    # ---------- процесс ----------
    def to_process(self) -> Dict[str, Any]:
        self.flush()
        nodes: List[Dict[str, Any]] = [{"id": "start", "type": "core.start", "params": {}}]
        variables: List[Dict[str, Any]] = []
        for i, st in enumerate(self.steps, 1):
            nid = f"d{i}"
            if st["kind"] == "activate":
                params = {"app": st["app"]}
                if st.get("window"):
                    params["window"] = re.escape(_stable_title(st["window"]))
                nodes.append({"id": nid, "type": "desktop.activate", "label": f"Окно: {st['app']}"[:60], "params": params})
            elif st["kind"] == "click":
                el = st["el"]
                nodes.append({"id": nid, "type": "desktop.click", "label": f"Нажать: {el.get('name') or el.get('id') or 'элемент'}"[:60],
                              "params": {"selector": selector(el)}})
            elif st["kind"] == "text":
                el = st["el"]
                if st["secret"]:
                    self.secrets += 1
                    value = "{{ secret('пароль_" + app_name(el.get("app", "")).lower() + "') }}"
                else:
                    var = _var_name(el, i, {v["name"] for v in variables})
                    variables.append({"name": var, "default": st["text"]})
                    value = "{{ " + var + " }}"
                nodes.append({"id": nid, "type": "desktop.set_text",
                              "label": f"Ввести: {el.get('name') or el.get('id') or 'поле'}"[:60],
                              "params": {"selector": selector(el), "text": value}})
            elif st["kind"] == "keys":
                for k, combo in enumerate(st["keys"]):  # «Tab Tab Tab» — подряд одинаковые блоки
                    nodes.append({"id": nid if k == 0 else f"{nid}_{k}", "type": "desktop.type",
                                  "label": f"Клавиши: {combo}", "params": {"hotkey": combo}})
        nodes.append({"id": "end", "type": "core.end", "params": {}})
        edges = [{"id": f"e{i}", "source": a["id"], "sourceHandle": "out", "target": b["id"]}
                 for i, (a, b) in enumerate(zip(nodes, nodes[1:]))]
        for i, n in enumerate(nodes):
            n["position"] = {"x": 60 + (i % 4) * 290, "y": 60 + (i // 4) * 190}
        return {"variables": variables, "outputs": [], "nodes": nodes, "edges": edges}


def _same(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    return all(a.get(k) == b.get(k) for k in ("app", "control_type", "id", "name", "runtime_id"))


def _stable_title(title: str) -> str:
    """«реестр_29.11.xlsx — Excel» → «Excel»: имя документа меняется, название программы — нет."""
    parts = re.split(r"\s+[-—–]\s+", title or "")
    return parts[-1] if len(parts) > 1 else (title or "")


def _var_name(el: Dict[str, Any], i: int, taken: set) -> str:
    base = re.sub(r"[^\wа-яё]+", "_", str(el.get("name") or el.get("id") or "").lower(), flags=re.I).strip("_")[:30]
    if not base or not re.match(r"[a-zа-яё_]", base, re.I):
        base = f"поле_{i}"
    name, k = base, 2
    while name in taken:
        name, k = f"{base}_{k}", k + 1
    return name


# ================================================================ Windows: хуки и UI Automation
class WindowsHooks:  # pragma: no cover — проверяется на Windows
    STOP = ("ctrl", "shift", "q")

    def __init__(self, rec: DesktopRecording) -> None:
        self.rec = rec
        self.lock = threading.Lock()
        self.stopped = threading.Event()

    def element_at(self, x: int, y: int) -> Dict[str, Any]:
        from pywinauto.uia_defines import IUIA
        from pywinauto.uia_element_info import UIAElementInfo

        uia = IUIA()
        return self._info(UIAElementInfo(uia.iuia.ElementFromPoint(uia.UIA_dll.tagPOINT(x, y))))

    def focused(self) -> Dict[str, Any]:
        from pywinauto.uia_defines import IUIA
        from pywinauto.uia_element_info import UIAElementInfo
        return self._info(UIAElementInfo(IUIA().iuia.GetFocusedElement()))

    @staticmethod
    def _info(ei: Any) -> Dict[str, Any]:
        import psutil
        top = ei
        while top.parent is not None and top.parent.control_type not in (None, "Pane") and top.parent.parent is not None:
            top = top.parent
        try:
            exe = psutil.Process(ei.process_id).name()
        except Exception:
            exe = ""
        try:
            pwd = bool(ei.element.GetCurrentPropertyValue(30019))  # UIA_IsPasswordPropertyId
        except Exception:
            pwd = False
        return {"app": exe, "window": top.name or "", "control_type": ei.control_type or "", "name": ei.name or "",
                "id": ei.automation_id or "", "runtime_id": tuple(ei.runtime_id or ()), "is_password": pwd}

    def run(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        WH_KEYBOARD_LL, WH_MOUSE_LL, WM_LBUTTONDOWN, WM_KEYDOWN, WM_SYSKEYDOWN = 13, 14, 0x0201, 0x0100, 0x0104
        LRESULT = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        class MSLL(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long), ("mouseData", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_void_p)]

        class KBDLL(ctypes.Structure):
            _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("extra", ctypes.c_void_p)]

        names = {0x0D: "enter", 0x09: "tab", 0x1B: "esc", 0x2E: "delete", 0x26: "up", 0x28: "down", 0x25: "left",
                 0x27: "right", 0x21: "pageup", 0x22: "pagedown", 0x24: "home", 0x23: "end",
                 **{0x70 + i: f"f{i + 1}" for i in range(12)}}

        def down(vk: int) -> bool:
            return bool(user32.GetKeyState(vk) & 0x8000)

        def mods() -> List[str]:
            return [m for m, vk in (("ctrl", 0x11), ("alt", 0x12), ("shift", 0x10)) if down(vk)]

        # Хук должен ответить за ~300 мс, иначе Windows его снимет. Поэтому здесь — только запись события
        # в очередь; элементы UI Automation определяет отдельный поток (со своим COM).
        events: "queue.Queue[Any]" = queue.Queue()

        def worker() -> None:
            import comtypes
            comtypes.CoInitialize()
            while True:
                ev = events.get()
                if ev is None:
                    return
                kind, a, b = ev
                if kind == "click":
                    self._safe(lambda: self.rec.click(self.element_at(a, b)))
                elif kind == "char":
                    self._safe(lambda: self.rec.char(a, self.focused()))
                elif kind == "key":
                    self._safe(lambda: self.rec.key(a, b, self.focused()))
                elif kind == "backspace":
                    self._safe(self.rec.backspace)

        threading.Thread(target=worker, daemon=True, name="recorder-uia").start()

        def on_mouse(code: int, wparam: int, lparam: int) -> int:
            if code == 0 and wparam == WM_LBUTTONDOWN:
                info = ctypes.cast(lparam, ctypes.POINTER(MSLL)).contents
                events.put(("click", info.x, info.y))
            return user32.CallNextHookEx(None, code, wparam, lparam)

        def on_key(code: int, wparam: int, lparam: int) -> int:
            if code == 0 and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                vk = ctypes.cast(lparam, ctypes.POINTER(KBDLL)).contents.vk
                m = mods()
                if vk == 0x51 and "ctrl" in m and "shift" in m:  # Ctrl+Shift+Q — стоп
                    self.stopped.set()
                    user32.PostQuitMessage(0)
                elif vk in (0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):
                    pass
                elif vk == 0x08 and not m:
                    events.put(("backspace", None, None))
                elif vk in names or "ctrl" in m or "alt" in m:
                    key = names.get(vk) or chr(vk).lower()  # буквы и цифры: виртуальный код = символ латиницы
                    events.put(("key", key, m))
                else:
                    ch = self._to_unicode(vk)  # быстрый вызов: учитывает раскладку (русская/английская)
                    if ch:
                        events.put(("char", ch, None))
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._mouse_proc, self._key_proc = HOOKPROC(on_mouse), HOOKPROC(on_key)  # держим ссылки — иначе GC
        hm = user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_proc, None, 0)
        hk = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._key_proc, None, 0)
        msg = wintypes.MSG()
        while not self.stopped.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnhookWindowsHookEx(hm)
        user32.UnhookWindowsHookEx(hk)
        events.put(None)
        while not events.empty():  # дождаться обработки последних событий
            threading.Event().wait(0.05)

    def _safe(self, fn: Any) -> None:
        with self.lock:
            try:
                fn()
            except Exception as exc:
                print(f"Рекордер: событие пропущено ({exc})", file=sys.stderr)

    @staticmethod
    def _to_unicode(vk: int) -> str:
        import ctypes
        user32 = ctypes.windll.user32
        state = (ctypes.c_ubyte * 256)()
        user32.GetKeyboardState(state)
        for k in (0x10, 0x11, 0x12, 0x14):  # Shift, Ctrl, Alt, CapsLock — актуальное состояние
            state[k] = user32.GetKeyState(k) & 0xFF
        hwnd = user32.GetForegroundWindow()
        layout = user32.GetKeyboardLayout(user32.GetWindowThreadProcessId(hwnd, None))  # русская/английская раскладка
        buf = ctypes.create_unicode_buffer(8)
        n = user32.ToUnicodeEx(vk, 0, state, buf, 8, 0, layout)
        return buf.value[:n] if n > 0 else ""


def main(args: Any) -> int:  # pragma: no cover
    if not sys.platform.startswith("win"):
        print("Рекордер окон работает на Windows. На macOS используйте «Инспектор элементов» "
              "(python -m rpa_robot inspect) и блоки «Рабочий стол».", file=sys.stderr)
        return 2
    rec = DesktopRecording()
    print("Запись началась: работайте в программах как обычно. Остановить — Ctrl+Shift+Q.\n"
          "Пароли не записываются: в процесс попадёт ссылка на секрет.", flush=True)
    WindowsHooks(rec).run()
    definition = rec.to_process()
    print(f"Записано шагов: {len(definition['nodes']) - 2}")
    if rec.secrets:
        print("Добавьте в «Секреты» пароли, на которые ссылается процесс (secret('пароль_…')).")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(definition, f, ensure_ascii=False, indent=2)
        print("Процесс сохранён:", args.out)
    if args.server:
        import httpx
        headers = {"Authorization": f"Bearer {args.token}"} if args.token else {}
        r = httpx.post(f"{args.server.rstrip('/')}/api/processes/import", headers=headers, timeout=30,
                       json={"name": args.name, "description": "Записано рекордером окон Windows", "definition": definition})
        r.raise_for_status()
        print(f"Процесс «{r.json()['name']}» создан: {args.server.rstrip('/')}/#/designer/{r.json()['id']}")
    if not args.out and not args.server:
        print(json.dumps(definition, ensure_ascii=False, indent=2))
    return 0
