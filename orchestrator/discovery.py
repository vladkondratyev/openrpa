"""Поиск процессов (task mining): приём событий от агентов gebrpa_taskmining, анализ повторяющихся цепочек
действий, «пинг-понга» между приложениями и карты переходов, выгрузка журнала событий (XES, CSV) для открытых
инструментов process mining (PM4Py, ProM, Apromore), черновик процесса из найденной цепочки, расчёт экономии.

  RPA_DISCOVERY_DAYS=30   срок хранения событий (дней); старые удаляются автоматически
  RPA_DISCOVERY_TOKEN=…   отдельный токен агентов на АРМ: годится только для отправки событий и forget
                          (токен робота на рабочих местах раздавать не нужно — он может забирать задачи)
  RPA_DISCOVERY_K=3       k-анонимность: заголовок окна, который видели меньше k сотрудников, скрывается

Агент отправляет псевдоним (HMAC от логина на рабочем месте), а не имя. В отчётах нет времени по сотрудникам —
анализируются процессы, а не люди.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import hmac
import io
import os
import re
from xml.sax.saxutils import quoteattr
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from gebrpa_taskmining.privacy import PSEUDONYM_RE, mask_title

from .models import DiscoveryEvent, DiscoveryLink, Job, Process, ProcessVersion, get_session, utcnow
from .security import ADMIN, DEVELOP, VIEW, Principal, audit, current

router = APIRouter()
WORKDAYS_PER_MONTH = 21

SUGGEST = [  # (признак в имени приложения, что предложить)
    (("excel", "et.exe", "calc", "numbers"), "Excel: «Прочитать таблицу», «Добавить строку», «Сверить две таблицы»"),
    (("chrome", "msedge", "firefox", "yandex", "browser", "safari", "opera"), "Web: «Открыть браузер», «Ввести текст», «Извлечь таблицу»; рекордер"),
    (("1cv8", "1c"), "1С: «1С: получить данные» / «создать» (OData) или окна 1С"),
    (("outlook", "thunderbird", "mail"), "Почта: «Прочитать почту», «Отправить письмо»"),
    (("winword", "word", "writer"), "Документы: «Заполнить шаблон Word», «Текст из Word»"),
    (("acro", "pdf", "foxit"), "Документы: «Текст из PDF», OCR"),
    (("wfica", "cdviewer", "citrix", "mstsc", "vmware", "rdp"), "Citrix/RDP: «Клик по тексту», «Найти на экране», OCR"),
    (("diadoc", "sbis", "saby"), "ЭДО: блоки Диадок / СБИС"),
]


def suggest(apps: List[str]) -> List[str]:
    out = []
    for app in apps:
        low = app.lower()
        hit = next((s for keys, s in SUGGEST if any(k in low for k in keys)), "Desktop: селекторы окон («Нажать элемент», «Ввести в поле»)")
        if hit not in out:
            out.append(hit)
    return out


def _k() -> int:
    return max(1, int(os.environ.get("RPA_DISCOVERY_K", "3") or 3))


def _days() -> int:
    return max(1, int(os.environ.get("RPA_DISCOVERY_DAYS", "30") or 30))


def purge(db: Session) -> int:
    limit = utcnow() - dt.timedelta(days=_days())
    n = db.execute(delete(DiscoveryEvent).where(DiscoveryEvent.ts < limit)).rowcount or 0
    db.commit()
    return n


# ---------------------------------------------------------------- приём
def collector(authorization: str = Header(default=""), db: Session = Depends(get_session)) -> Principal:
    """Агент task mining: узкий RPA_DISCOVERY_TOKEN или токен с ролью «Робот»."""
    raw = authorization[7:] if authorization.startswith("Bearer ") else ""
    tok = os.environ.get("RPA_DISCOVERY_TOKEN", "")
    if tok and raw and hmac.compare_digest(raw.encode(), tok.encode()):
        return Principal("taskmining-agent", "robot")
    p = current(authorization, db)
    if not p.can("robot"):
        raise HTTPException(403, "Нужен RPA_DISCOVERY_TOKEN или токен с ролью «Робот»")
    return p


class EventIn(BaseModel):
    user: str = Field(min_length=1, max_length=100)
    ts: float
    duration: float = Field(ge=0, le=86400)
    app: str = ""
    title: str = ""
    kind: str = Field("window", pattern="^(window|action)$")
    role: str = Field("", max_length=20)
    name: str = Field("", max_length=120)


class EventsIn(BaseModel):
    events: List[EventIn] = Field(max_length=20000)


@router.post("/api/discovery/events", dependencies=[Depends(collector)])
def ingest(body: EventsIn, db: Session = Depends(get_session)) -> Dict[str, Any]:
    for e in body.events:
        act = e.kind == "action"
        db.add(DiscoveryEvent(user=e.user.strip(), ts=dt.datetime.utcfromtimestamp(e.ts), duration=int(e.duration),
                              app=e.app[:200], title=mask_title(e.title)[:300],  # маскируем ещё раз — на всякий случай
                              kind=e.kind, role=(e.role or "other")[:20] if act else "",
                              name=mask_title(e.name)[:120] if act else ""))
    db.commit()
    purge(db)
    return {"accepted": len(body.events)}


@router.delete("/api/discovery/events")
def erase(user: Optional[str] = None, db: Session = Depends(get_session), who: Principal = Depends(ADMIN)) -> Dict[str, Any]:
    q = delete(DiscoveryEvent)
    if user:
        q = q.where(DiscoveryEvent.user == user)
    n = db.execute(q).rowcount or 0
    db.commit()
    audit(db, who, "discovery.erase", "discovery", user or "*", {"deleted": n})
    return {"deleted": n}


class ForgetIn(BaseModel):
    user: str


@router.post("/api/discovery/forget")
def forget(body: ForgetIn, db: Session = Depends(get_session), who: Principal = Depends(collector)) -> Dict[str, Any]:
    """Сотрудник удаляет свои данные сам (gebrpa-taskmining forget): по псевдониму, который знает только его агент."""
    if not PSEUDONYM_RE.match(body.user):
        raise HTTPException(422, "Ожидается псевдоним вида u-<16 hex>")
    n = db.execute(delete(DiscoveryEvent).where(DiscoveryEvent.user == body.user)).rowcount or 0
    db.commit()
    audit(db, who, "discovery.forget", "discovery", body.user, {"deleted": n})
    return {"deleted": n}


# ---------------------------------------------------------------- анализ
# Шаг = (программа, заголовок окна, роль элемента, подпись элемента); у окна роль и подпись пустые.
Step = Tuple[str, str, str, str]
HIDDEN = "(окно скрыто)"
ROLE_RU = {"button": "кнопка", "edit": "поле", "menuitem": "пункт меню", "tab": "вкладка", "checkbox": "флажок",
           "radio": "переключатель", "combobox": "список", "link": "ссылка", "listitem": "строка", "cell": "ячейка",
           "text": "текст", "list": "таблица", "other": "элемент"}


def k_anonymize(events: List[DiscoveryEvent], k: int) -> int:
    """Заголовки окон и подписи элементов, которые видели меньше k разных сотрудников, скрываются — в отчётах
    остаются только типовые экраны и кнопки программ, а уникальные (с именем клиента, личным файлом) пропадают.
    Меняет только объекты в памяти; возвращает число скрытых разных значений."""
    seen: Dict[Tuple[str, str, str], set] = defaultdict(set)
    for e in events:
        if e.title:
            seen[("t", e.app or "?", e.title)].add(e.user)
        if e.name:
            seen[("n", e.app or "?", e.name)].add(e.user)
    rare = {key for key, users in seen.items() if len(users) < k}
    for e in events:
        if e.title and ("t", e.app or "?", e.title) in rare:
            e.title = HIDDEN
        if e.name and ("n", e.app or "?", e.name) in rare:
            e.name = ""
    return len(rare)


def _load(db: Session, days: int, since: Optional[dt.datetime] = None) -> Tuple[List[DiscoveryEvent], int]:
    purge(db)
    since = since or utcnow() - dt.timedelta(days=days)
    events = db.execute(select(DiscoveryEvent).where(DiscoveryEvent.ts >= since)).scalars().all()
    for e in events:
        db.expunge(e)  # дальше правим заголовки только в памяти
        e.kind, e.role, e.name = e.kind or "window", e.role or "", e.name or ""
    return events, k_anonymize(events, _k())


def step_of(e: DiscoveryEvent) -> Step:
    if e.kind == "action":
        return (e.app or "?", e.title or "", e.role or "other", e.name or "")
    return (e.app or "?", e.title or "", "", "")


def step_dict(s: Step) -> Dict[str, str]:
    return {"app": s[0], "title": s[1], "role": s[2], "name": s[3]}


def step_key(d: Dict[str, str]) -> Step:
    return (d.get("app") or "?", d.get("title") or "", d.get("role") or "", d.get("name") or "")


def activity(step: Any) -> str:
    """Подпись шага для людей и для журнала событий: «1cv8.exe · кнопка «Провести»» или «EXCEL.EXE · *.xlsx»."""
    app, title = step[0], step[1]
    role, name = (step[2], step[3]) if len(step) > 2 else ("", "")
    if role:
        return f"{app} · {ROLE_RU.get(role, role)}" + (f" «{name}»" if name else "")
    return f"{app} · {title}" if title else app


def transitions(sess: List[List[Tuple[Step, int, str]]], top: int = 40) -> Dict[str, Any]:
    """Карта процесса: прямые переходы «шаг → следующий шаг» (directly-follows graph) с узлами и частотами."""
    cnt: Counter = Counter()
    users: Dict[Tuple[Step, Step], set] = defaultdict(set)
    node_cnt: Counter = Counter()
    starts: Counter = Counter()
    for s in sess:
        if s:
            starts[s[0][0]] += 1
        for st in s:
            node_cnt[st[0]] += 1
        for a, b in zip(s, s[1:]):
            cnt[(a[0], b[0])] += 1
            users[(a[0], b[0])].add(a[2])
    edges = cnt.most_common(top)
    keep = {x for (a, b), _ in edges for x in (a, b)}
    ids = {s: f"n{i}" for i, s in enumerate(sorted(keep, key=lambda s: -node_cnt[s]))}
    # уровни для раскладки: обход в ширину от самых частых шагов
    adj: Dict[Step, List[Step]] = defaultdict(list)
    for (a, b), _ in edges:
        adj[a].append(b)
    level: Dict[Step, int] = {}
    for root in sorted(keep, key=lambda s: (-starts[s], -node_cnt[s])):
        if root in level:
            continue
        level[root] = 0
        queue = [root]
        while queue:
            x = queue.pop(0)
            for y in adj[x]:
                if y not in level:
                    level[y] = level[x] + 1
                    queue.append(y)
    return {"nodes": [{"id": ids[s], "label": activity(s), "app": s[0], "count": node_cnt[s], "level": level.get(s, 0)}
                      for s in ids],
            "edges": [{"from": ids[a], "to": ids[b], "count": n, "users": len(users[(a, b)])} for (a, b), n in edges]}


def sessions(events: List[DiscoveryEvent], gap: int = 600) -> List[List[Tuple[Step, int, str, float]]]:
    """Последовательности шагов по сотрудникам: (шаг, секунд, сотрудник, пауза перед шагом в секундах).
    Перерыв больше gap секунд начинает новую сессию."""
    by_user: Dict[str, List[DiscoveryEvent]] = defaultdict(list)
    for e in events:
        by_user[e.user].append(e)
    out = []
    for user, evs in by_user.items():
        evs.sort(key=lambda e: (e.ts, 0 if e.kind != "action" else 1))
        cur: List[Tuple[Step, int, str, float]] = []
        prev_end = None
        for e in evs:
            step = step_of(e)
            idle = (e.ts - prev_end).total_seconds() if prev_end is not None else float(gap)
            if prev_end is not None and idle > gap and cur:
                out.append(cur)
                cur = []
            if cur and cur[-1][0] == step:
                cur[-1] = (step, cur[-1][1] + e.duration, user, cur[-1][3])
            else:
                cur.append((step, e.duration, user, max(0.0, idle)))
            end = e.ts + dt.timedelta(seconds=e.duration)
            prev_end = end if prev_end is None or end > prev_end else prev_end
        if cur:
            out.append(cur)
    return out


# Насколько легко автоматизировать шаг: есть ли готовые блоки и API (1 — легко, 0.3 — только «по экрану»)
EASE = [(("excel", "et.exe", "calc", "numbers", "libreoffice"), 0.95, "Excel — блоки без установленного Office"),
        (("outlook", "thunderbird", "mail"), 0.9, "почта — IMAP/SMTP"),
        (("chrome", "msedge", "firefox", "yandex", "browser", "safari", "opera"), 0.85, "браузер — Playwright"),
        (("diadoc", "sbis", "saby"), 0.85, "ЭДО — API Диадока и СБИС"),
        (("winword", "word", "writer", "acro", "pdf", "foxit"), 0.8, "документы — шаблоны Word, текст PDF"),
        (("1cv8", "1c"), 0.75, "1С — OData или окна"),
        (("explorer", "finder", "totalcmd"), 0.9, "файлы — блоки «Файлы»"),
        (("wfica", "cdviewer", "citrix", "mstsc", "vmware", "rdp"), 0.35, "Citrix/RDP — только по экрану (OCR)")]


def ease(app: str) -> Tuple[float, str]:
    low = (app or "").lower()
    for keys, score, why in EASE:
        if any(k in low for k in keys):
            return score, why
    return 0.6, "окна программы — селекторы UI Automation"


def automatability(steps: List[Step]) -> Dict[str, Any]:
    """Оценка 0–100: средняя лёгкость шагов; скрытые окна и неизвестные элементы снижают уверенность."""
    apps = sorted({s[0] for s in steps})
    scores = [ease(s[0])[0] for s in steps]
    score = sum(scores) / len(scores)
    hidden = sum(1 for s in steps if s[1] == HIDDEN)
    score *= 1 - 0.1 * hidden / len(steps)
    if any(s[2] for s in steps):          # известны конкретные кнопки и поля — черновик точнее
        score = min(1.0, score + 0.05)
    reasons = [f"{a}: {ease(a)[1]}" for a in apps]
    level = "высокая" if score >= 0.8 else "средняя" if score >= 0.6 else "низкая"
    return {"score": round(score * 100), "level": level, "reasons": reasons}


def find_sequences(sess: List[List[Tuple[Step, int, str]]], min_count: int = 5, n_min: int = 3, n_max: int = 8,
                   observed_days: float = 1.0) -> List[Dict[str, Any]]:
    stats: Dict[Tuple[Step, ...], Dict[str, Any]] = {}
    for s in sess:
        for n in range(n_min, n_max + 1):
            for i in range(0, len(s) - n + 1):
                chunk = s[i:i + n]
                key = tuple(c[0] for c in chunk)
                if len(set(key)) < 2 or len({k[0] for k in key}) < 2 and not any(k[2] for k in key):
                    continue
                st = stats.setdefault(key, {"count": 0, "seconds": 0, "users": set(), "idle": 0.0})
                st["count"] += 1
                st["seconds"] += sum(c[1] for c in chunk)
                st["users"].add(chunk[0][2])
                st["idle"] += min(chunk[0][3], 600.0) if len(chunk[0]) > 3 else 0.0
    frequent = {k: v for k, v in stats.items() if v["count"] >= min_count}
    # короткая цепочка внутри более длинной с почти тем же числом повторов — часть длинной, не показываем
    keep = {}
    for k, v in frequent.items():
        dominated = any(len(o) > len(k) and ov["count"] >= 0.8 * v["count"] and _contains(o, k)
                        for o, ov in frequent.items())
        if not dominated:
            keep[k] = v
    out = []
    for k, v in keep.items():
        avg = v["seconds"] / v["count"]
        per_day = v["count"] / max(observed_days, 1.0)
        hours = round(avg * per_day * WORKDAYS_PER_MONTH / 3600, 1)
        auto = automatability(list(k))
        out.append({"steps": [step_dict(s) for s in k], "count": v["count"], "users": len(v["users"]),
                    "avg_seconds": round(avg), "per_day": round(per_day, 1), "hours_per_month": hours,
                    "automatability": auto, "value": round(hours * auto["score"] / 100, 1),
                    "suggest": suggest(sorted({s[0] for s in k})), "_idle": v["idle"] / v["count"]})
    out.sort(key=lambda x: (-x["value"], -len(x["steps"])))
    # без повторов: циклы «A⇄B» — в разделе «пинг-понг»; цепочка, все шаги которой уже есть
    # в показанной более выгодной, — её вариант (сдвиг цикла, вкрапление постороннего окна)
    # среди «сдвигов» одного цикла начало процесса — шаг, перед которым обычно пауза (сотрудник берётся за задачу)
    picked: List[Dict[str, Any]] = []
    for c in out:
        steps = {step_key(x) for x in c["steps"]}
        if len(steps) <= 2:
            continue
        twin = next((i for i, p in enumerate(picked)
                     if len(steps - {step_key(x) for x in p["steps"]}) <= max(0, len(steps) // 4)), None)
        if twin is None:
            picked.append(c)
        elif c["_idle"] > picked[twin]["_idle"] + 15 and c["value"] >= 0.85 * picked[twin]["value"]:
            picked[twin] = c
    for c in picked + out:
        c.pop("_idle", None)
    return picked


def _contains(longer: Tuple[Step, ...], shorter: Tuple[Step, ...]) -> bool:
    n = len(shorter)
    return any(longer[i:i + n] == shorter for i in range(len(longer) - n + 1))


def find_pingpong(sess: List[List[Tuple[Step, int, str]]], min_switches: int = 4,
                  observed_days: float = 1.0) -> List[Dict[str, Any]]:
    """Чередование двух приложений A→B→A→B… — типичное «скопировать отсюда, вставить туда»."""
    agg: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for s in sess:
        apps: List[Tuple[str, int, str]] = []
        for st in s:  # щелчки внутри программы не разрывают чередование программ
            if apps and apps[-1][0] == st[0][0]:
                apps[-1] = (apps[-1][0], apps[-1][1] + st[1], apps[-1][2])
            else:
                apps.append((st[0][0], st[1], st[2]))
        i = 0
        while i < len(apps) - 1:
            a, b = apps[i][0], apps[i + 1][0]
            j = i + 1
            while j + 1 < len(apps) and apps[j + 1][0] == apps[j - 1][0]:
                j += 1
            switches = j - i
            if switches >= min_switches:
                pair = tuple(sorted((a, b)))
                g = agg.setdefault(pair, {"episodes": 0, "switches": 0, "seconds": 0, "users": set()})
                g["episodes"] += 1
                g["switches"] += switches
                g["seconds"] += sum(x[1] for x in apps[i:j + 1])
                g["users"].add(apps[i][2])
            i = max(j, i + 1)
    out = []
    for (a, b), g in agg.items():
        out.append({"apps": [a, b], "episodes": g["episodes"], "switches": g["switches"], "users": len(g["users"]),
                    "hours_per_month": round(g["seconds"] / max(observed_days, 1.0) * WORKDAYS_PER_MONTH / 3600, 1),
                    "suggest": suggest([a, b])})
    out.sort(key=lambda x: -x["hours_per_month"])
    return out


def _observed(events: List[DiscoveryEvent]) -> float:
    return max(1.0, float(len({(e.user, e.ts.date()) for e in events})) / max(1, len({e.user for e in events})))


@router.get("/api/discovery/analysis")
def analysis(days: int = Query(14, ge=1, le=90), min_count: int = Query(5, ge=2, le=1000),
             db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    events, hidden = _load(db, days)
    observed = _observed(events)
    sess = sessions(events)
    apps = Counter()
    for e in events:
        apps[e.app or "?"] += e.duration
    return {"days": days, "events": len(events), "actions": sum(1 for e in events if e.kind == "action"),
            "observed_days": round(observed, 1),
            "users_count": len({e.user for e in events}), "k": _k(), "hidden_titles": hidden,
            "apps": [{"app": a, "hours": round(sec / 3600, 1)} for a, sec in apps.most_common(15)],
            "sequences": find_sequences(sess, min_count, observed_days=observed)[:30],
            "pingpong": find_pingpong(sess, observed_days=observed)[:15],
            "map": transitions(sess),
            "retention_days": _days()}


# ---------------------------------------------------------------- варианты выполнения цепочки
def instances(sess: List[List[Tuple[Step, int, str]]], first: Step, last: Step, max_len: int) -> List[Tuple[Tuple[Step, ...], int]]:
    """Экземпляры процесса: от шага first до ближайшего last (не длиннее max_len шагов)."""
    out = []
    for s in sess:
        i = 0
        while i < len(s):
            if s[i][0] != first:
                i += 1
                continue
            for j in range(i + 1, min(len(s), i + max_len)):
                if s[j][0] == first:   # начался следующий экземпляр раньше, чем закончился этот
                    break
                if s[j][0] == last:
                    out.append((tuple(x[0] for x in s[i:j + 1]), sum(x[1] for x in s[i:j + 1])))
                    i = j
                    break
            i += 1
    return out


class ChainIn(BaseModel):
    steps: List[Dict[str, str]] = Field(min_length=2, max_length=20)
    days: int = Field(14, ge=1, le=90)


@router.post("/api/discovery/variants")
def variants(body: ChainIn, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    """Как на самом деле выполняют эту цепочку: разные пути от первого шага до последнего, их частота и время,
    лишние шаги относительно основного пути."""
    events, _ = _load(db, body.days)
    chain = [step_key(s) for s in body.steps]
    found = instances(sessions(events), chain[0], chain[-1], max_len=len(chain) * 3)
    groups: Dict[Tuple[Step, ...], List[int]] = defaultdict(list)
    for path, sec in found:
        groups[path].append(sec)
    total = len(found) or 1
    base = set(chain)
    rows = []
    for path, secs in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:12]:
        extra = [activity(s) for s in path if s not in base]
        missing = [activity(s) for s in chain if s not in path]
        rows.append({"steps": [activity(s) for s in path], "count": len(secs), "share": round(100 * len(secs) / total),
                     "avg_seconds": round(sum(secs) / len(secs)), "extra": extra, "missing": missing,
                     "main": tuple(path) == tuple(chain)})
    avg_all = sum(sec for _, sec in found) / total if found else 0
    return {"instances": len(found), "variants": len(groups), "avg_seconds": round(avg_all), "rows": rows}


# ---------------------------------------------------------------- журнал событий для открытых инструментов
def _cases(events: List[DiscoveryEvent]) -> List[Tuple[str, List[DiscoveryEvent]]]:
    """Случай (case) = непрерывная сессия работы сотрудника; id случая не содержит псевдонима."""
    by_user: Dict[str, List[DiscoveryEvent]] = defaultdict(list)
    for e in events:
        by_user[e.user].append(e)
    out, n = [], 0
    for _, evs in sorted(by_user.items(), key=lambda kv: hashlib.sha256(kv[0].encode()).hexdigest()):
        evs.sort(key=lambda e: (e.ts, 0 if e.kind != "action" else 1))
        cur: List[DiscoveryEvent] = []
        last_end = None
        for e in evs:
            if cur and last_end is not None and (e.ts - last_end).total_seconds() > 600:
                n += 1
                out.append((f"case-{n}", cur))
                cur = []
            cur.append(e)
            end = e.ts + dt.timedelta(seconds=e.duration)
            last_end = end if last_end is None or end > last_end else last_end
        if cur:
            n += 1
            out.append((f"case-{n}", cur))
    return out


def _iso(t: dt.datetime) -> str:
    return t.replace(tzinfo=dt.timezone.utc).isoformat(timespec="seconds")


@router.get("/api/discovery/export")
def export(fmt: str = Query("xes", pattern="^(xes|csv)$"), days: int = Query(14, ge=1, le=90),
           db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Response:
    """Журнал событий в открытых форматах: XES (IEEE 1849) и CSV — для PM4Py, ProM, Apromore, Celonis Snap.
    Псевдонимов сотрудников в выгрузке нет; редкие заголовки скрыты так же, как в отчёте."""
    events, _ = _load(db, days)
    cases = _cases(events)
    audit(db, who, "discovery.export", "discovery", fmt, {"days": days, "events": len(events)})
    name = f"gebrpa-taskmining-{dt.date.today().isoformat()}.{fmt}"
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["case_id", "activity", "app", "title", "kind", "role", "name", "start", "end", "duration_s"])
        for cid, evs in cases:
            for e in evs:
                w.writerow([cid, activity(step_of(e)), e.app, e.title, e.kind, e.role, e.name, _iso(e.ts),
                            _iso(e.ts + dt.timedelta(seconds=e.duration)), e.duration])
        return Response(buf.getvalue(), media_type="text/csv; charset=utf-8", headers=headers)
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<log xes.version="1.0" xes.features="nested-attributes" xmlns="http://www.xes-standard.org/">',
             '<extension name="Concept" prefix="concept" uri="http://www.xes-standard.org/concept.xesext"/>',
             '<extension name="Time" prefix="time" uri="http://www.xes-standard.org/time.xesext"/>',
             '<extension name="Lifecycle" prefix="lifecycle" uri="http://www.xes-standard.org/lifecycle.xesext"/>',
             '<string key="concept:name" value="GebRPA Task Mining"/>']
    for cid, evs in cases:
        parts.append(f'<trace><string key="concept:name" value="{cid}"/>')
        for e in evs:
            act = quoteattr(activity(step_of(e)))
            lifes = (("complete", e.ts),) if e.kind == "action" else (
                ("start", e.ts), ("complete", e.ts + dt.timedelta(seconds=e.duration)))
            for life, t in lifes:
                parts.append(f'<event><string key="concept:name" value={act}/><string key="app" value={quoteattr(e.app or "?")}/>'
                             f'<string key="kind" value="{e.kind}"/>'
                             f'<string key="lifecycle:transition" value="{life}"/><date key="time:timestamp" value="{_iso(t)}"/></event>')
        parts.append("</trace>")
    parts.append("</log>")
    return Response("\n".join(parts), media_type="application/xml", headers=headers)


# ---------------------------------------------------------------- из аналитики — в процесс
class DraftIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    steps: List[Dict[str, str]] = Field(min_length=1, max_length=20)
    hours_per_month: float = 0
    count_per_day: float = 0
    avg_seconds: float = 0
    ai: bool = False                    # собрать схему моделью ИИ («Процесс по описанию»)
    connection: Optional[str] = None


BROWSERS = ("chrome", "msedge", "firefox", "yandex", "browser", "safari", "opera")
DOMAIN_RE = re.compile(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,})\b", re.I)


def _kind(app: str) -> str:
    low = app.lower()
    if any(k in low for k in BROWSERS):
        return "web"
    if any(k in low for k in ("excel", "et.exe", "numbers", "libreoffice")):
        return "excel"
    if any(k in low for k in ("outlook", "thunderbird", "mail")):
        return "mail"
    if any(k in low for k in ("acro", "pdf", "foxit")):
        return "pdf"
    if any(k in low for k in ("wfica", "cdviewer", "citrix", "mstsc", "vmware", "rdp")):
        return "screen"
    return "desktop"


def _app(app: str) -> str:
    return re.sub(r"\.exe$", "", app or "", flags=re.I)


def _win_re(title: str) -> str:
    """Заголовок с масками → регулярное выражение для селектора окна."""
    t = re.escape(title).replace("\\#", ".*").replace("\\*", ".*").replace("<ФИО>", ".*")
    return re.sub(r"(\.\*)+", ".*", t)[:120]


def _q(text: str) -> str:
    return text.replace('"', "'")


def draft_definition(steps: List[Dict[str, str]]) -> Dict[str, Any]:
    """Черновик процесса из настоящих блоков по каждому шагу цепочки: браузер — Playwright (открыть, щёлкнуть,
    заполнить), Excel — открыть и прочитать, почта — прочитать письма, PDF — текст, окна программ — активировать,
    нажать, ввести (селекторы UI Automation), Citrix/RDP — щелчок по тексту на экране. Пути, адреса и ящики —
    переменные процесса; пароли — секреты. Неизвестное (скрытое окно, щелчок без подписи) — заметка в журнал."""
    nodes: List[Dict[str, Any]] = [{"id": "start", "type": "core.start", "label": "Старт", "params": {}}]
    variables: Dict[str, Any] = {}
    opened = set()
    n = 0

    def add(type_: str, label: str, params: Dict[str, Any]) -> None:
        nonlocal n
        n += 1
        nodes.append({"id": f"s{n}", "type": type_, "label": label[:60], "params": params})

    def var(name: str, default: Any = "") -> str:
        variables.setdefault(name, default)
        return "{{ " + name + " }}"

    def field_var(label: str) -> str:
        slug = re.sub(r"[^0-9a-zа-яё]+", "_", label.lower()).strip("_")[:30] or "поле"
        if not re.match(r"[a-zа-яё_]", slug):
            slug = "поле_" + slug
        name, k = slug, 2
        while name in variables:
            name, k = f"{slug}_{k}", k + 1
        return var(name)

    for i, st in enumerate(steps):
        app, title, role, name = st.get("app", "?"), st.get("title", ""), st.get("role", ""), st.get("name", "")
        kind = _kind(app)
        hidden = title == HIDDEN
        if kind == "web":
            if "web" not in opened:
                dom = DOMAIN_RE.search(title or "")
                url = f"https://{dom.group(1)}" if dom else var("адрес_сайта")
                add("web.open", f"Открыть {dom.group(1) if dom else 'сайт'}", {"url": url, "headless": True})
                opened.add("web")
            if role in ("button", "link", "menuitem", "tab", "checkbox", "radio") and name:
                sel = f'role={"button" if role in ("button", "menuitem") else role}[name="{_q(name)}"]'
                add("web.click", f"Нажать «{name}»", {"selector": sel})
            elif role in ("edit", "combobox") and name:
                add("web.fill", f"Поле «{name}»", {"selector": f'role=textbox[name="{_q(name)}"]',
                                                   "value": field_var(name)})
            elif role:
                add("core.log", f"Шаг {i + 1}: {activity((app, title, role, name))}"[:60],
                    {"message": f"TODO: щелчок без подписи в браузере ({ROLE_RU.get(role, role)}) — укажите селектор "
                                f"или запишите шаг рекордером"})
        elif kind == "excel":
            if "excel" not in opened:
                add("excel.open", "Открыть книгу", {"path": var("файл_excel"), "book": "book"})
                add("excel.read_table", "Прочитать таблицу", {"book": "book", "result": "rows"})
                opened.add("excel")
        elif kind == "mail":
            if "mail" not in opened:
                add("email.read", "Прочитать почту", {"host": var("почтовый_сервер"), "username": var("почтовый_ящик"),
                                                      "password": "{{ secret('mail_password') }}", "result": "emails"})
                opened.add("mail")
        elif kind == "pdf":
            add("docs.pdf_text", "Текст из PDF", {"path": var("файл_pdf"), "result": "text"})
        elif kind == "screen":
            if role and name:
                add("vision.click_text", f"Щёлкнуть «{name}» на экране", {"text": name})
            else:
                add("core.log", f"Шаг {i + 1}: {app}"[:60], {"message": f"TODO: {activity((app, title, role, name))} — "
                                                                       f"Citrix/RDP: «Клик по тексту», «Найти на экране», OCR"})
        else:  # окна программ: 1С, АБС, любые desktop-приложения
            base = f"app={_app(app)}"
            if not role:
                params: Dict[str, Any] = {"app": _app(app)}
                if title and not hidden:
                    params["window"] = _win_re(title)
                add("desktop.activate", f"Окно {_app(app)}", params)
            elif role in ("button", "menuitem", "tab", "checkbox", "radio", "link") and name:
                add("desktop.click", f"Нажать «{name}»", {"selector": f"{base}; role={role}; name={name}"})
            elif role in ("edit", "combobox") and name:
                add("desktop.set_text", f"Поле «{name}»", {"selector": f"{base}; role=edit; name={name}",
                                                          "text": field_var(name)})
            else:
                add("core.log", f"Шаг {i + 1}: {activity((app, title, role, name))}"[:60],
                    {"message": f"TODO: {ROLE_RU.get(role, role)} без подписи в {_app(app)} — выберите элемент "
                                f"«Инспектором элементов» или запишите рекордером"})
    if n == 0:
        add("core.log", "Что автоматизировать", {"message": "TODO: " + " → ".join(activity(step_key(s)) for s in steps)})
    nodes.append({"id": "end", "type": "core.end", "label": "Готово", "params": {}})
    edges = [{"id": f"e{i}", "source": a["id"], "sourceHandle": "out", "target": b["id"]}
             for i, (a, b) in enumerate(zip(nodes, nodes[1:]))]
    definition = {"variables": [{"name": k, "default": v} for k, v in variables.items()], "nodes": nodes, "edges": edges}
    from .api_extra import auto_layout

    auto_layout(definition)
    return definition


def ai_prompt(steps: List[Dict[str, str]], per_day: float) -> str:
    lines = "\n".join(f"{i}. {activity(step_key(s))}" for i, s in enumerate(steps, 1))
    return ("Сотрудник вручную повторяет цепочку действий" + (f" примерно {per_day} раз в день" if per_day else "") +
            f" (данные Task Mining: программа · окно или элемент, по которому щёлкнули):\n{lines}\n"
            "Построй процесс, который делает эту работу за сотрудника: пути к файлам, адреса и почтовые ящики вынеси "
            "в переменные, пароли — в секреты; для окон программ используй блоки «Рабочий стол», для браузера — Web.")


@router.post("/api/discovery/draft", status_code=201)
def draft(body: DraftIn, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    from .api_extra import _conn, _free_name, generate_process

    chain = " → ".join(activity(step_key(s)) for s in body.steps)
    desc = (f"Черновик из «Поиска процессов»: {chain}. Повторяется ~{body.count_per_day} раз в день, "
            f"~{body.hours_per_month} ч ручной работы в месяц.")
    minutes = max(1, round(body.avg_seconds / 60)) if body.avg_seconds else 0
    if body.ai:
        from rpa_engine import llm

        try:
            res = generate_process(_conn(db, body.connection), ai_prompt(body.steps, body.count_per_day))
        except (llm.LLMError, HTTPException) as exc:
            raise HTTPException(502, f"Модель ИИ: {getattr(exc, 'detail', exc)}") from None
        definition, name = res["definition"], res.get("name") or body.name
    else:
        definition, name = draft_definition(body.steps), body.name
    p = Process(name=_free_name(db, name), description=desc[:2000], definition=definition, minutes_saved=minutes)
    db.add(p)
    db.commit()
    db.add(ProcessVersion(process_id=p.id, version=1, definition=p.definition, author=who.username))
    db.add(DiscoveryLink(process_id=p.id, steps=body.steps, baseline_hours=body.hours_per_month,
                         baseline_per_day=body.count_per_day, avg_seconds=body.avg_seconds))
    db.commit()
    audit(db, who, "process.from_discovery", "process", p.id, {"steps": len(body.steps), "ai": body.ai})
    return {"id": p.id, "name": p.name}


# ---------------------------------------------------------------- эффект: до и после робота
def chain_hours(sess: List[List[Tuple[Step, int, str]]], chain: List[Step], observed_days: float) -> Tuple[int, float]:
    n, sec = 0, 0
    k = len(chain)
    for s in sess:
        keys = [x[0] for x in s]
        for i in range(len(keys) - k + 1):
            if keys[i:i + k] == chain:
                n += 1
                sec += sum(x[1] for x in s[i:i + k])
    per_day = n / max(observed_days, 1.0)
    avg = sec / n if n else 0
    return n, round(avg * per_day * WORKDAYS_PER_MONTH / 3600, 1)


DRIFT_SHARE = float(os.environ.get("RPA_DISCOVERY_DRIFT", "0.5") or 0.5)


@router.get("/api/discovery/impact")
def impact(db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> List[Dict[str, Any]]:
    """Процессы из «Поиска процессов»: сколько ручной работы было, сколько осталось, сколько сделал робот."""
    out = []
    links = db.execute(select(DiscoveryLink).order_by(DiscoveryLink.created_at.desc())).scalars().all()
    for ln in links:
        proc = db.get(Process, ln.process_id)
        if proc is None:
            continue
        runs = db.execute(select(Job).where(Job.process_id == proc.id, Job.status == "success",
                                            Job.created_at >= ln.created_at)).scalars().all()
        first_run = min((j.created_at for j in runs), default=None)
        after: Optional[float] = None
        seen = 0
        if first_run is not None:
            events, _ = _load(db, 90, since=first_run)
            seen = len(events)
            if events:
                _, after = chain_hours(sessions(events), [step_key(s) for s in ln.steps], _observed(events))
        robot_hours = round(len(runs) * (proc.minutes_saved or 0) / 60, 1)
        out.append({"process_id": proc.id, "process": proc.name, "created_at": _iso(ln.created_at),
                    "first_run": _iso(first_run) if first_run else None, "runs": len(runs),
                    "before_hours": ln.baseline_hours, "after_hours": after, "events_after": seen,
                    "robot_hours": robot_hours,
                    "change": round(100 * (after - ln.baseline_hours) / ln.baseline_hours) if after is not None and ln.baseline_hours else None,
                    # контроль после внедрения: робот работает, а люди по-прежнему делают цепочку руками
                    "drift": bool(after is not None and runs and ln.baseline_hours and after >= DRIFT_SHARE * ln.baseline_hours)})
    return out


# ---------------------------------------------------------------- экономия
class RoiIn(BaseModel):
    hours_per_month: float = Field(ge=0)
    hour_cost: float = Field(ge=0)             # стоимость часа сотрудника с налогами, ₽
    automation_share: float = Field(0.8, ge=0, le=1)  # какую долю работы заберёт робот
    dev_days: float = Field(ge=0)              # разработка и внедрение, дней
    day_cost: float = Field(ge=0)              # стоимость дня разработчика, ₽
    support_hours_per_month: float = Field(2, ge=0)  # сопровождение
    infra_per_month: float = Field(0, ge=0)    # машина робота, ₽/мес (лицензий у GebRPA нет)


def roi(r: RoiIn) -> Dict[str, Any]:
    saved_hours = r.hours_per_month * r.automation_share
    monthly_gross = saved_hours * r.hour_cost
    monthly_cost = r.support_hours_per_month * r.hour_cost + r.infra_per_month
    monthly_net = monthly_gross - monthly_cost
    one_time = r.dev_days * r.day_cost
    payback = (one_time / monthly_net) if monthly_net > 0 else None
    return {"saved_hours_per_month": round(saved_hours, 1), "fte": round(saved_hours / 165, 2),
            "monthly_savings": round(monthly_net), "one_time_cost": round(one_time),
            "first_year": round(monthly_net * 12 - one_time), "payback_months": round(payback, 1) if payback else None}


@router.post("/api/discovery/roi", dependencies=[Depends(VIEW)])
def roi_endpoint(body: RoiIn) -> Dict[str, Any]:
    return roi(body)
