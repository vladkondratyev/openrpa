"""Самовосстановление селекторов.

Если элемент по селектору не найден (страницу или окно переделали), робот:
1) собирает кандидатов — интерактивные элементы страницы или окна с их атрибутами;
2) ищет самого похожего на старый селектор и подпись блока (без внешних сервисов);
3) если уверенности нет и есть подключение «Модели ИИ» — спрашивает модель;
4) выполняет действие по новому селектору, пишет предупреждение в журнал и отправляет
   предложение в оркестратор: разработчик применяет его одной кнопкой.

Включается в настройках процесса: definition["settings"]["self_healing"] = true
(галочка «Самовосстановление селекторов» в дизайнере). Порог ожидания до попытки
восстановления — settings["heal_after_seconds"] (по умолчанию 10 с).
"""
from __future__ import annotations

import difflib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

ACCEPT_SCORE = 0.55
MARGIN = 0.12

CANDIDATES_JS = r"""
() => {
  const esc = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : s.replace(/[^\w-]/g, '\\$&');
  const q = 'a,button,input,select,textarea,label,[role],[onclick],[tabindex],td,th,h1,h2,h3,span,div';
  const out = [];
  const seen = new Set();
  const visible = (el) => { const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'; };
  const unique = (sel) => { try { return document.querySelectorAll(sel).length === 1; } catch (e) { return false; } };
  const path = (el) => { const parts = []; while (el && el.nodeType === 1 && el !== document.body) {
      let i = 1, s = el; while ((s = s.previousElementSibling)) if (s.tagName === el.tagName) i++;
      parts.unshift(el.tagName.toLowerCase() + ':nth-of-type(' + i + ')'); el = el.parentElement; }
    return 'body > ' + parts.join(' > '); };
  for (const el of document.querySelectorAll(q)) {
    if (out.length >= 400 || !visible(el)) continue;
    const tag = el.tagName.toLowerCase();
    const text = (el.innerText || el.value || '').trim().replace(/\s+/g, ' ').slice(0, 80);
    const interactive = /^(a|button|input|select|textarea|label)$/.test(tag) || el.getAttribute('role') || el.onclick;
    if (!interactive && (!text || el.children.length > 0)) continue;
    const a = (n) => el.getAttribute(n) || '';
    let sel = '';
    if (el.id && unique('#' + esc(el.id))) sel = '#' + esc(el.id);
    else if (a('name') && unique(tag + '[name="' + a('name') + '"]')) sel = tag + '[name="' + a('name') + '"]';
    else if (a('data-testid') && unique('[data-testid="' + a('data-testid') + '"]')) sel = '[data-testid="' + a('data-testid') + '"]';
    else if (a('aria-label') && unique(tag + '[aria-label="' + a('aria-label') + '"]')) sel = tag + '[aria-label="' + a('aria-label') + '"]';
    else if (a('placeholder') && unique(tag + '[placeholder="' + a('placeholder') + '"]')) sel = tag + '[placeholder="' + a('placeholder') + '"]';
    else sel = path(el);
    if (seen.has(sel)) continue;
    seen.add(sel);
    const lbl = (el.labels && el.labels[0]) ? el.labels[0].innerText.trim().replace(/\s+/g, ' ').slice(0, 80) : '';
    out.push({tag, sel, id: el.id || '', name: a('name'), type: a('type'), role: a('role'), text, label: lbl,
              placeholder: a('placeholder'), aria: a('aria-label'), title: a('title'), testid: a('data-testid'),
              cls: (typeof el.className === 'string' ? el.className : '').slice(0, 60)});
  }
  return out;
}
"""


def enabled(ctx: Any) -> bool:
    return bool((getattr(ctx, "settings", None) or {}).get("self_healing"))


def heal_after(ctx: Any, timeout: float) -> float:
    return min(timeout, float((ctx.settings or {}).get("heal_after_seconds") or 10))


def tokens(text: str) -> List[str]:
    text = re.sub(r"([a-zа-яё])([A-ZА-ЯЁ])", r"\1 \2", str(text or ""))
    words = re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", text.lower())
    stop = {"css", "xpath", "text", "role", "name", "id", "app", "button", "input", "div", "span", "nth", "of",
            "type", "has", "true", "false", "body", "window"}
    return [w for w in words if w not in stop and len(w) > 1]


def _cand_text(c: Dict[str, Any]) -> str:
    return " ".join(str(c.get(k) or "") for k in ("id", "name", "text", "label", "placeholder", "aria", "title",
                                                  "testid", "value", "description"))


def score(old_selector: str, label: str, cand: Dict[str, Any], action: str = "") -> float:
    want = tokens(old_selector) + tokens(label)
    have = tokens(_cand_text(cand))
    if not want or not have:
        return 0.0
    best = []
    for w in want:  # каждое слово старого селектора ищем среди слов кандидата (с опечатками, падежами)
        r = max(difflib.SequenceMatcher(None, w, h).ratio() for h in have)
        best.append(r if r >= 0.75 else 0.0)  # «сохранить» ≠ «оплатить», хотя окончания совпадают
    s = sum(best) / len(best)
    joined = difflib.SequenceMatcher(None, "".join(tokens(old_selector)), "".join(have)).ratio()
    s = 0.75 * s + 0.25 * joined
    tag = (cand.get("tag") or cand.get("role") or "").lower()
    if action in ("fill", "set") and tag not in ("input", "textarea", "edit", "textfield", "combobox", "select"):
        s *= 0.6
    if action == "click" and tag in ("td", "th", "h1", "h2", "h3"):
        s *= 0.85
    return round(s, 3)


def choose(old_selector: str, label: str, candidates: List[Dict[str, Any]], action: str = "",
           ai_conn: Optional[Dict[str, Any]] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """Лучший кандидат и причина; (None, причина) — если уверенного нет."""
    ranked = sorted(((score(old_selector, label, c, action), i, c) for i, c in enumerate(candidates)),
                    key=lambda x: (-x[0], x[1]))
    if ranked and ranked[0][0] >= ACCEPT_SCORE and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= MARGIN):
        return ranked[0][2], f"похожий элемент, сходство {ranked[0][0]:.0%}"
    if ai_conn:
        picked = _ask_ai(old_selector, label, [c for _, _, c in ranked[:120]], action, ai_conn)
        if picked:
            return picked
    top = f"{ranked[0][0]:.0%}" if ranked else "нет кандидатов"
    return None, f"уверенного совпадения нет (лучшее сходство {top})"


def _ask_ai(old: str, label: str, cands: List[Dict[str, Any]], action: str,
            conn: Dict[str, Any]) -> Optional[Tuple[Dict[str, Any], str]]:
    from . import llm

    listing = "\n".join(f"{i}: " + json.dumps({k: v for k, v in c.items() if v and k != "sel"}, ensure_ascii=False)
                        for i, c in enumerate(cands))
    prompt = (f"Робот не нашёл элемент по селектору «{old}» (действие: {action or 'найти'}, "
              f"подпись шага: «{label or '—'}»). Интерфейс могли переделать. Ниже элементы, которые сейчас есть.\n"
              f"Выбери номер элемента, который выполняет ту же роль. Если подходящего нет — null.\n"
              f"Ответь только JSON: {{\"index\": номер или null, \"reason\": \"кратко\"}}\n\n{listing}")
    try:
        data = llm.extract_json(llm.chat(conn, prompt, max_tokens=800, temperature=0))
    except Exception:
        return None
    idx = data.get("index") if isinstance(data, dict) else None
    if isinstance(idx, int) and 0 <= idx < len(cands):
        return cands[idx], "ИИ: " + str(data.get("reason") or "выбран похожий элемент")[:200]
    return None


def _ai_conn(ctx: Any) -> Optional[Dict[str, Any]]:
    try:
        return ctx.ai_connection("")
    except Exception:
        return None


def heal_web(ctx: Any, page: Any, old: str, action: str) -> Optional[Tuple[str, str]]:
    cands = page.evaluate(CANDIDATES_JS)
    label = getattr(ctx, "current_label", "") or ""
    best, reason = choose(old, label, cands, action, _ai_conn(ctx))
    if best is None:
        ctx.log(f"Самовосстановление: {reason}", "warning")
        return None
    return best["sel"], reason


def heal_desktop(ctx: Any, old: str, action: str, inspect: Any) -> Optional[Tuple[str, str]]:
    from .blocks.desktop import parse_selector

    sel = parse_selector(old)
    items = inspect(sel.get("app", ""), sel.get("window", ""), 8)
    cands = []
    for it in items:
        s = re.sub(r"\s+\[значение:.*$", "", it.get("selector") or "")
        cands.append({"sel": s, "tag": str(it.get("role") or ""), "role": str(it.get("role") or ""),
                      "name": it.get("name") or it.get("title") or "", "id": it.get("id") or "",
                      "description": it.get("description") or "", "value": str(it.get("value") or "")[:60]})
    old_core = "; ".join(f"{k}={v}" for k, v in sel.items() if k not in ("app", "window"))
    best, reason = choose(old_core, getattr(ctx, "current_label", "") or "", cands, action, _ai_conn(ctx))
    if best is None:
        ctx.log(f"Самовосстановление: {reason}", "warning")
        return None
    return best["sel"], reason
