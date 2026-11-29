"""Интерактивная сессия Windows для фонового робота на виртуальной машине.

Роботу с окнами (1С, АБС, Citrix, Excel с интерфейсом) нужен живой рабочий стол: после перезагрузки ВМ,
блокировки экрана или отключения RDP окна не отрисовываются и UI Automation их не видит.

  python -m rpa_robot session status                  # состояние рабочего стола
  python -m rpa_robot session setup --user robot01 --server https://rpa… --name robot-01 --tags web,desktop
                                                      # показывает план; применить — добавить --apply (от администратора)
  python -m rpa_robot session console                 # вернуть отключённую RDP-сессию робота на консоль (tscon)

setup делает:
  1. автовход пользователя робота при загрузке (Winlogon AutoAdminLogon; пароль — в защищённом хранилище LSA
     «DefaultPassword», не открытым текстом в реестре);
  2. задачу планировщика «GebRPA Robot»: запуск агента при входе этого пользователя;
  3. задачу «GebRPA Console»: при отключении RDP-сессии вернуть её на консоль (tscon … /dest:console) —
     рабочий стол остаётся живым, когда администратор закрыл RDP;
  4. отключает сон и гашение экрана (powercfg), заставку и блокировку экрана для пользователя робота.

Агент сам следит за рабочим столом: метка «desktop» у робота есть, только пока рабочий стол доступен,
иначе — «desktop=locked|disconnected|none»; задачи с меткой desktop на такого робота не попадут.
"""
from __future__ import annotations

import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

IS_WINDOWS = sys.platform.startswith("win")
WTS_STATES = {0: "active", 1: "connected", 2: "connect_query", 3: "shadow", 4: "disconnected", 5: "idle",
              6: "listen", 7: "reset", 8: "down", 9: "init"}


# ---------------------------------------------------------------- состояние рабочего стола
def desktop_state() -> str:
    """interactive | locked | disconnected | none (служба, сессия 0) | n/a (не Windows)."""
    if not IS_WINDOWS:
        return "n/a"
    import ctypes
    from ctypes import wintypes

    kernel32, user32, wtsapi = ctypes.windll.kernel32, ctypes.windll.user32, ctypes.windll.wtsapi32
    sid = wintypes.DWORD()
    if not kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(sid)) or sid.value == 0:
        return "none"
    buf, size = ctypes.c_void_p(), wintypes.DWORD()
    state = "active"
    if wtsapi.WTSQuerySessionInformationW(None, sid.value, 8, ctypes.byref(buf), ctypes.byref(size)):  # WTSConnectState
        state = WTS_STATES.get(ctypes.cast(buf, ctypes.POINTER(ctypes.c_int)).contents.value, "unknown")
        wtsapi.WTSFreeMemory(buf)
    if state == "disconnected":
        return "disconnected"
    desk = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP: NULL — экран заблокирован (Winlogon)
    if not desk:
        return "locked"
    user32.CloseDesktop(desk)
    return "interactive"


def desktop_tags(state: str) -> List[str]:
    if state == "n/a":
        return []
    return ["desktop"] if state == "interactive" else [f"desktop={state}"]


# ---------------------------------------------------------------- сессии
def sessions() -> List[Dict[str, Any]]:
    """Сессии на этой машине: id, имя пользователя, состояние."""
    import ctypes
    from ctypes import wintypes

    class WTS_SESSION_INFO(ctypes.Structure):
        _fields_ = [("SessionId", wintypes.DWORD), ("pWinStationName", wintypes.LPWSTR), ("State", ctypes.c_int)]

    wtsapi = ctypes.windll.wtsapi32
    ptr, count = ctypes.POINTER(WTS_SESSION_INFO)(), wintypes.DWORD()
    out = []
    if wtsapi.WTSEnumerateSessionsW(None, 0, 1, ctypes.byref(ptr), ctypes.byref(count)):
        for i in range(count.value):
            s = ptr[i]
            buf, size = ctypes.c_void_p(), wintypes.DWORD()
            user = ""
            if wtsapi.WTSQuerySessionInformationW(None, s.SessionId, 5, ctypes.byref(buf), ctypes.byref(size)):  # WTSUserName
                user = ctypes.wstring_at(buf)
                wtsapi.WTSFreeMemory(buf)
            out.append({"id": s.SessionId, "user": user, "state": WTS_STATES.get(s.State, str(s.State))})
        wtsapi.WTSFreeMemory(ptr)
    return out


def console_targets(all_sessions: List[Dict[str, Any]], user: Optional[str]) -> List[int]:
    """Отключённые сессии пользователя робота (или любые пользовательские, если user не задан)."""
    return [s["id"] for s in all_sessions
            if s["id"] != 0 and s["state"] == "disconnected" and s["user"]
            and (not user or s["user"].lower() == user.split("\\")[-1].lower())]


def to_console(user: Optional[str] = None) -> List[int]:
    ids = console_targets(sessions(), user)
    for sid in ids:
        subprocess.run(["tscon", str(sid), "/dest:console"], check=False)
    return ids


# ---------------------------------------------------------------- настройка
def plan(user: str, domain: str, robot_cmd: str, python: str) -> List[Tuple[str, Any]]:
    """Шаги настройки: (описание, команда-список или ('lsa', …) / ('reg', …))."""
    wl = r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"
    console_cmd = f'"{python}" -m rpa_robot session console --user {user}'
    disconnect_xpath = "*[System[(EventID=24)]]"  # LocalSessionManager: сессия отключена
    return [
        ("Автовход: пользователь", ["reg", "add", wl, "/v", "DefaultUserName", "/t", "REG_SZ", "/d", user, "/f"]),
        ("Автовход: домен", ["reg", "add", wl, "/v", "DefaultDomainName", "/t", "REG_SZ", "/d", domain or ".", "/f"]),
        ("Автовход: включить", ["reg", "add", wl, "/v", "AutoAdminLogon", "/t", "REG_SZ", "/d", "1", "/f"]),
        ("Убрать пароль открытым текстом, если он был", ["reg", "delete", wl, "/v", "DefaultPassword", "/f"]),
        ("Пароль — в защищённое хранилище LSA (DefaultPassword)", ("lsa", "DefaultPassword")),
        ("Запуск робота при входе пользователя", ["schtasks", "/Create", "/F", "/TN", "GebRPA Robot", "/SC", "ONLOGON",
                                                 "/RU", f"{domain or '.'}\\{user}", "/IT", "/RL", "HIGHEST", "/TR", robot_cmd]),
        ("RDP отключили — вернуть сессию на консоль", ["schtasks", "/Create", "/F", "/TN", "GebRPA Console",
                                                     "/SC", "ONEVENT", "/EC", "Microsoft-Windows-TerminalServices-LocalSessionManager/Operational",
                                                     "/MO", disconnect_xpath, "/RU", "SYSTEM", "/RL", "HIGHEST", "/TR", console_cmd]),
        ("Не засыпать от сети", ["powercfg", "/change", "standby-timeout-ac", "0"]),
        ("Не гасить экран", ["powercfg", "/change", "monitor-timeout-ac", "0"]),
        ("Без блокировки компьютера после простоя", ["reg", "add",
                                                     r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System",
                                                     "/v", "InactivityTimeoutSecs", "/t", "REG_DWORD", "/d", "0", "/f"]),
    ]


def prepare_user_session() -> None:
    """В сессии робота (вызывает агент при старте): без заставки и без пароля после неё."""
    if not IS_WINDOWS:
        return
    key = r"HKCU\Control Panel\Desktop"
    for name, value in (("ScreenSaveActive", "0"), ("ScreenSaverIsSecure", "0")):
        subprocess.run(["reg", "add", key, "/v", name, "/t", "REG_SZ", "/d", value, "/f"], capture_output=True)


def lsa_store(key: str, value: str) -> None:  # pragma: no cover — Windows
    """LsaStorePrivateData: пароль автовхода хранится зашифрованным в LSA (как у Sysinternals Autologon)."""
    import ctypes
    from ctypes import wintypes

    class LSA_UNICODE_STRING(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", wintypes.LPWSTR)]

    class LSA_OBJECT_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE), ("ObjectName", ctypes.c_void_p),
                    ("Attributes", wintypes.ULONG), ("SecurityDescriptor", ctypes.c_void_p),
                    ("SecurityQualityOfService", ctypes.c_void_p)]

    def us(s: str) -> LSA_UNICODE_STRING:
        return LSA_UNICODE_STRING(len(s) * 2, len(s) * 2 + 2, s)

    advapi = ctypes.windll.advapi32
    attrs, handle = LSA_OBJECT_ATTRIBUTES(), wintypes.HANDLE()
    attrs.Length = ctypes.sizeof(attrs)
    status = advapi.LsaOpenPolicy(None, ctypes.byref(attrs), 0x00000020, ctypes.byref(handle))  # POLICY_CREATE_SECRET
    if status:
        raise OSError(f"LsaOpenPolicy: {advapi.LsaNtStatusToWinError(status)} — запустите от администратора")
    try:
        k, v = us(key), us(value)
        status = advapi.LsaStorePrivateData(handle, ctypes.byref(k), ctypes.byref(v))
        if status:
            raise OSError(f"LsaStorePrivateData: {advapi.LsaNtStatusToWinError(status)}")
    finally:
        advapi.LsaClose(handle)


def robot_command(python: str, server: str, name: str, tags: str) -> str:
    cmd = f'"{python}" -m rpa_robot agent --server {server} --name {name}'
    if tags:
        cmd += f" --tags {tags}"
    return cmd  # токен — в переменной RPA_TOKEN пользователя робота (setx), не в задаче планировщика


def main(args: Any) -> int:  # pragma: no cover — Windows
    if args.action == "status":
        state = desktop_state()
        print(f"Рабочий стол: {state}")
        if IS_WINDOWS:
            for s in sessions():
                print(f"  сессия {s['id']}: {s['user'] or '—'} ({s['state']})")
        return 0
    if not IS_WINDOWS:
        print("Команда для Windows: настраивает автовход и живой рабочий стол робота на ВМ.", file=sys.stderr)
        return 2
    if args.action == "console":
        ids = to_console(args.user)
        print("На консоль возвращены сессии: " + (", ".join(map(str, ids)) or "нет отключённых"))
        return 0
    python = sys.executable.replace("python.exe", "pythonw.exe") if args.hidden else sys.executable
    steps = plan(args.user, args.domain, robot_command(python, args.server, args.name, args.tags), sys.executable)
    print("План настройки ВМ для фонового робота:")
    for i, (title, cmd) in enumerate(steps, 1):
        shown = " ".join(cmd) if isinstance(cmd, list) else "LsaStorePrivateData(DefaultPassword, ***)"
        print(f"  {i}. {title}\n     {shown}")
    print("  + токен робота: setx RPA_TOKEN <токен> (от имени пользователя робота)")
    if not args.apply:
        print("\nЭто план. Применить: тот же вызов с --apply (PowerShell от администратора).")
        return 0
    import getpass
    password = getpass.getpass(f"Пароль пользователя {args.user} (сохранится в LSA): ")
    for title, cmd in steps:
        if isinstance(cmd, tuple) and cmd[0] == "lsa":
            lsa_store(cmd[1], password)
            print(f"✓ {title}")
            continue
        r = subprocess.run(cmd, capture_output=True, text=True)
        ok = r.returncode == 0 or (cmd[:2] == ["reg", "delete"])  # пароля в реестре могло и не быть
        print(("✓ " if ok else "✗ ") + title + ("" if ok else f": {r.stderr.strip() or r.stdout.strip()}"))
    print("\nГотово. Перезагрузите ВМ: пользователь войдёт сам, робот запустится и получит метку desktop.")
    return 0
