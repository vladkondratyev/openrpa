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
from xml.sax.saxutils import quoteattr
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from gebrpa_taskmining.privacy import PSEUDONYM_RE, mask_title

from .models import DiscoveryEvent, Process, ProcessVersion, get_session, utcnow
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


class EventsIn(BaseModel):
    events: List[EventIn] = Field(max_length=20000)


@router.post("/api/discovery/events", dependencies=[Depends(collector)])
def ingest(body: EventsIn, db: Session = Depends(get_session)) -> Dict[str, Any]:
    for e in body.events:
        db.add(DiscoveryEvent(user=e.user.strip(), ts=dt.datetime.utcfromtimestamp(e.ts), duration=int(e.duration),
                              app=e.app[:200], title=mask_title(e.title)[:300]))  # маскируем ещё раз — на всякий случай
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
Step = Tuple[str, str]
HIDDEN = "(окно скрыто)"


def k_anonymize(events: List[DiscoveryEvent], k: int) -> int:
    """Заголовки окон, которые видели меньше k разных сотрудников, заменяются на «(окно скрыто)» — в отчётах
    остаются только типовые экраны программ, а уникальные (с именем клиента, личным файлом) пропадают.
    Меняет только объекты в памяти; возвращает число скрытых разных заголовков."""
    seen: Dict[Tuple[str, str], set] = defaultdict(set)
    for e in events:
        if e.title:
            seen[(e.app or "?", e.title)].add(e.user)
    rare = {key for key, users in seen.items() if len(users) < k}
    for e in events:
        if e.title and (e.app or "?", e.title) in rare:
            e.title = HIDDEN
    return len(rare)


def _load(db: Session, days: int) -> Tuple[List[DiscoveryEvent], int]:
    purge(db)
    since = utcnow() - dt.timedelta(days=days)
    events = db.execute(select(DiscoveryEvent).where(DiscoveryEvent.ts >= since)).scalars().all()
    for e in events:
        db.expunge(e)  # дальше правим заголовки только в памяти
    return events, k_anonymize(events, _k())


def activity(step: Step) -> str:
    return f"{step[0]} · {step[1]}" if step[1] else step[0]


def transitions(sess: List[List[Tuple[Step, int, str]]], top: int = 25) -> List[Dict[str, Any]]:
    """Карта процесса: прямые переходы «шаг → следующий шаг» (directly-follows graph)."""
    cnt: Counter = Counter()
    users: Dict[Tuple[Step, Step], set] = defaultdict(set)
    for s in sess:
        for a, b in zip(s, s[1:]):
            cnt[(a[0], b[0])] += 1
            users[(a[0], b[0])].add(a[2])
    return [{"from": activity(a), "to": activity(b), "count": n, "users": len(users[(a, b)])}
            for (a, b), n in cnt.most_common(top)]


def sessions(events: List[DiscoveryEvent], gap: int = 600) -> List[List[Tuple[Step, int, str]]]:
    """Последовательности шагов по сотрудникам; перерыв больше gap секунд начинает новую сессию."""
    by_user: Dict[str, List[DiscoveryEvent]] = defaultdict(list)
    for e in events:
        by_user[e.user].append(e)
    out = []
    for user, evs in by_user.items():
        evs.sort(key=lambda e: e.ts)
        cur: List[Tuple[Step, int, str]] = []
        prev_end = None
        for e in evs:
            step = (e.app or "?", e.title or "")
            if prev_end is not None and (e.ts - prev_end).total_seconds() > gap and cur:
                out.append(cur)
                cur = []
            if cur and cur[-1][0] == step:
                cur[-1] = (step, cur[-1][1] + e.duration, user)
            else:
                cur.append((step, e.duration, user))
            prev_end = e.ts + dt.timedelta(seconds=e.duration)
        if cur:
            out.append(cur)
    return out


def find_sequences(sess: List[List[Tuple[Step, int, str]]], min_count: int = 5, n_min: int = 3, n_max: int = 6,
                   observed_days: float = 1.0) -> List[Dict[str, Any]]:
    stats: Dict[Tuple[Step, ...], Dict[str, Any]] = {}
    for s in sess:
        for n in range(n_min, n_max + 1):
            for i in range(0, len(s) - n + 1):
                chunk = s[i:i + n]
                key = tuple(c[0] for c in chunk)
                if len(set(key)) < 2:
                    continue
                st = stats.setdefault(key, {"count": 0, "seconds": 0, "users": set()})
                st["count"] += 1
                st["seconds"] += sum(c[1] for c in chunk)
                st["users"].add(chunk[0][2])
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
        out.append({"steps": [{"app": a, "title": t} for a, t in k], "count": v["count"], "users": len(v["users"]),
                    "avg_seconds": round(avg), "per_day": round(per_day, 1),
                    "hours_per_month": round(avg * per_day * WORKDAYS_PER_MONTH / 3600, 1),
                    "suggest": suggest(sorted({a for a, _ in k}))})
    out.sort(key=lambda x: (-x["hours_per_month"], -len(x["steps"])))
    # без повторов: циклы «A⇄B» — в разделе «пинг-понг»; цепочка, все шаги которой уже есть
    # в показанной более выгодной, — её вариант (сдвиг цикла, вкрапление постороннего окна)
    picked: List[Dict[str, Any]] = []
    for c in out:
        steps = {(x["app"], x["title"]) for x in c["steps"]}
        if len(steps) <= 2:
            continue
        if any(len(steps - {(x["app"], x["title"]) for x in p["steps"]}) <= max(0, len(steps) // 4) for p in picked):
            continue
        picked.append(c)
    return picked


def _contains(longer: Tuple[Step, ...], shorter: Tuple[Step, ...]) -> bool:
    n = len(shorter)
    return any(longer[i:i + n] == shorter for i in range(len(longer) - n + 1))


def find_pingpong(sess: List[List[Tuple[Step, int, str]]], min_switches: int = 4,
                  observed_days: float = 1.0) -> List[Dict[str, Any]]:
    """Чередование двух приложений A→B→A→B… — типичное «скопировать отсюда, вставить туда»."""
    agg: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for s in sess:
        apps = [(st[0][0], st[1], st[2]) for st in s]
        i = 0
        while i < len(apps) - 1:
            a, b = apps[i][0], apps[i + 1][0]
            if a == b:
                i += 1
                continue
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


@router.get("/api/discovery/analysis")
def analysis(days: int = Query(14, ge=1, le=90), min_count: int = Query(5, ge=2, le=1000),
             db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    events, hidden = _load(db, days)
    observed = max(1.0, float(len({(e.user, e.ts.date()) for e in events})) / max(1, len({e.user for e in events})))
    sess = sessions(events)
    apps = Counter()
    for e in events:
        apps[e.app or "?"] += e.duration
    return {"days": days, "events": len(events), "observed_days": round(observed, 1),
            "users_count": len({e.user for e in events}), "k": _k(), "hidden_titles": hidden,
            "apps": [{"app": a, "hours": round(sec / 3600, 1)} for a, sec in apps.most_common(15)],
            "sequences": find_sequences(sess, min_count, observed_days=observed)[:30],
            "pingpong": find_pingpong(sess, observed_days=observed)[:15],
            "transitions": transitions(sess),
            "retention_days": _days()}


# ---------------------------------------------------------------- журнал событий для открытых инструментов
def _cases(events: List[DiscoveryEvent]) -> List[Tuple[str, List[DiscoveryEvent]]]:
    """Случай (case) = непрерывная сессия работы сотрудника; id случая не содержит псевдонима."""
    by_user: Dict[str, List[DiscoveryEvent]] = defaultdict(list)
    for e in events:
        by_user[e.user].append(e)
    out, n = [], 0
    for _, evs in sorted(by_user.items(), key=lambda kv: hashlib.sha256(kv[0].encode()).hexdigest()):
        evs.sort(key=lambda e: e.ts)
        cur: List[DiscoveryEvent] = []
        for e in evs:
            if cur and (e.ts - (cur[-1].ts + dt.timedelta(seconds=cur[-1].duration))).total_seconds() > 600:
                n += 1
                out.append((f"case-{n}", cur))
                cur = []
            cur.append(e)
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
        w.writerow(["case_id", "activity", "app", "title", "start", "end", "duration_s"])
        for cid, evs in cases:
            for e in evs:
                w.writerow([cid, activity((e.app or "?", e.title or "")), e.app, e.title, _iso(e.ts),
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
            act = quoteattr(activity((e.app or "?", e.title or "")))
            for life, t in (("start", e.ts), ("complete", e.ts + dt.timedelta(seconds=e.duration))):
                parts.append(f'<event><string key="concept:name" value={act}/><string key="app" value={quoteattr(e.app or "?")}/>'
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


def draft_definition(steps: List[Dict[str, str]]) -> Dict[str, Any]:
    """Черновик процесса: по шагу на каждое окно цепочки с подсказкой, каким блоком его заменить.
    Разработчик заменяет «Записать в лог» на настоящие блоки (или записывает действия рекордером)."""
    nodes: List[Dict[str, Any]] = [{"id": "start", "type": "core.start", "params": {}, "position": {"x": 40, "y": 40}}]
    edges: List[Dict[str, Any]] = []
    prev = "start"
    for i, st in enumerate(steps, 1):
        app, title = st.get("app", "?"), st.get("title", "")
        hint = suggest([app])[0]
        nid = f"step{i}"
        nodes.append({"id": nid, "type": "core.log", "label": f"Шаг {i}: {app}"[:60],
                      "params": {"message": f"TODO: {activity((app, title))} → {hint}", "level": "info"},
                      "position": {"x": 40 + 330 * (i % 4), "y": 40 + 170 * (i // 4)}})
        edges.append({"id": f"e{i}", "source": prev, "sourceHandle": "out", "target": nid})
        prev = nid
    n = len(steps) + 1
    nodes.append({"id": "end", "type": "core.end", "label": "Готово", "params": {},
                  "position": {"x": 40 + 330 * (n % 4), "y": 40 + 170 * (n // 4)}})
    edges.append({"id": f"e{n}", "source": prev, "sourceHandle": "out", "target": "end"})
    return {"variables": [], "nodes": nodes, "edges": edges}


@router.post("/api/discovery/draft", status_code=201)
def draft(body: DraftIn, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    from .api_extra import _free_name

    chain = " → ".join(activity((s.get("app", "?"), s.get("title", ""))) for s in body.steps)
    desc = (f"Черновик из «Поиска процессов»: {chain}. Повторяется ~{body.count_per_day} раз в день, "
            f"~{body.hours_per_month} ч ручной работы в месяц.")
    p = Process(name=_free_name(db, body.name), description=desc[:2000], definition=draft_definition(body.steps),
                minutes_saved=max(1, round(body.avg_seconds / 60)) if body.avg_seconds else 0)
    db.add(p)
    db.commit()
    db.add(ProcessVersion(process_id=p.id, version=1, definition=p.definition, author=who.username))
    audit(db, who, "process.from_discovery", "process", p.id, {"steps": len(body.steps)})
    return {"id": p.id, "name": p.name}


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
