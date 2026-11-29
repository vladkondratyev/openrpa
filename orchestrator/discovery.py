"""Поиск процессов для автоматизации: приём событий от агентов, анализ повторяющихся цепочек действий
и «пинг-понга» между приложениями, расчёт экономии.

  RPA_DISCOVERY_DAYS=30   срок хранения событий (дней); старые удаляются автоматически
Сотрудники в отчётах — под псевдонимами («Сотрудник 1…»); настоящие метки видит только администратор.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from rpa_robot.discovery import mask_title

from .models import DiscoveryEvent, get_session, utcnow
from .security import ADMIN, DEVELOP, ROBOT, VIEW, Principal, audit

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


def _days() -> int:
    return max(1, int(os.environ.get("RPA_DISCOVERY_DAYS", "30") or 30))


def purge(db: Session) -> int:
    limit = utcnow() - dt.timedelta(days=_days())
    n = db.execute(delete(DiscoveryEvent).where(DiscoveryEvent.ts < limit)).rowcount or 0
    db.commit()
    return n


# ---------------------------------------------------------------- приём
class EventIn(BaseModel):
    user: str = Field(min_length=1, max_length=100)
    ts: float
    duration: float = Field(ge=0, le=86400)
    app: str = ""
    title: str = ""


class EventsIn(BaseModel):
    events: List[EventIn] = Field(max_length=20000)


@router.post("/api/discovery/events", dependencies=[Depends(ROBOT)])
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


# ---------------------------------------------------------------- анализ
Step = Tuple[str, str]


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


def pseudonyms(users: List[str]) -> Dict[str, str]:
    order = sorted(users, key=lambda u: hashlib.sha256(u.encode()).hexdigest())
    return {u: f"Сотрудник {i}" for i, u in enumerate(order, 1)}


@router.get("/api/discovery/analysis")
def analysis(days: int = Query(14, ge=1, le=90), min_count: int = Query(5, ge=2, le=1000),
             reveal: bool = False, db: Session = Depends(get_session), who: Principal = Depends(DEVELOP)) -> Dict[str, Any]:
    if reveal and not who.can("admin"):
        raise HTTPException(403, "Настоящие метки сотрудников видит только администратор")
    purge(db)
    since = utcnow() - dt.timedelta(days=days)
    events = db.execute(select(DiscoveryEvent).where(DiscoveryEvent.ts >= since)).scalars().all()
    observed = max(1.0, float(len({(e.user, e.ts.date()) for e in events})) / max(1, len({e.user for e in events})))
    sess = sessions(events)
    names = pseudonyms(sorted({e.user for e in events}))
    apps = Counter()
    for e in events:
        apps[e.app or "?"] += e.duration
    per_user = Counter()
    for e in events:
        per_user[e.user] += e.duration
    return {"days": days, "events": len(events), "observed_days": round(observed, 1),
            "users": [{"name": u if reveal else names[u], "hours": round(sec / 3600, 1)} for u, sec in per_user.most_common()],
            "apps": [{"app": a, "hours": round(sec / 3600, 1)} for a, sec in apps.most_common(15)],
            "sequences": find_sequences(sess, min_count, observed_days=observed)[:30],
            "pingpong": find_pingpong(sess, observed_days=observed)[:15],
            "retention_days": _days()}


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
