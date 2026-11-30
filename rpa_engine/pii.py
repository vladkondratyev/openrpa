"""Размытие персональных данных на скриншотах браузера, которые уходят в журнал запуска.

  RPA_PII_SCREENSHOTS=blur   (по умолчанию) перед снимком текст и поля с паспортом, СНИЛС, картой (Луна),
                             телефоном, e-mail и ИНН физлица размываются, после снимка всё возвращается
  RPA_PII_SCREENSHOTS=off    снимать как есть

Скриншот, который процесс сохраняет в файл (параметр «Файл»), не размывается — это данные процесса.
Видеозапись браузера не размывается: включайте её только там, где это допустимо.
"""
from __future__ import annotations

import os
from typing import Any

BLUR_JS = r"""
() => {
  const luhn = (d) => { let s = 0, alt = false; for (let i = d.length - 1; i >= 0; i--) { let n = +d[i];
    if (alt) { n *= 2; if (n > 9) n -= 9; } s += n; alt = !alt; } return s % 10 === 0; };
  const inn12 = (d) => { const w1 = [7,2,4,10,3,5,9,4,6,8], w2 = [3,7,2,4,10,3,5,9,4,6,8];
    const c = (w, n) => w.reduce((a, x, i) => a + x * +d[i], 0) % 11 % 10; return c(w1) === +d[10] && c(w2) === +d[11]; };
  const rx = [
    /[\w.+-]+@[\w-]+\.[\w.-]+/g,
    /(?<!\d)\d{3}-\d{3}-\d{3}[ -]\d{2}(?!\d)/g,
    /(?<!\d)\d{2}\s?\d{2}\s(?:№\s?)?\d{6}(?!\d)/g,
    /(?<![\d\w])(?:\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)/g,
    { re: /(?<!\d)(?<!\d[.,])(?:\d[ -]?){12,18}\d(?!\d|[.,]\d)/g, ok: (m) => luhn(m.replace(/\D/g, "")) },
    { re: /(?<!\d)(?<!\d[.,])\d{12}(?!\d|[.,]\d)/g, ok: (m) => inn12(m) },
    /(?<!\d)(?:408|423)\d{17}(?!\d)/g,
  ];
  const hits = (text) => { const out = [];
    for (const r of rx) { const re = r.re || r; re.lastIndex = 0; let m;
      while ((m = re.exec(text))) { if (!r.ok || r.ok(m[0])) out.push([m.index, m.index + m[0].length]); } }
    return out.sort((a, b) => a[0] - b[0]); };
  let n = 0;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const nodes = []; while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const t of nodes) {
    const h = hits(t.nodeValue || ""); if (!h.length || !t.parentNode) continue;
    const frag = document.createDocumentFragment(); let pos = 0; const s = t.nodeValue;
    for (const [a, b] of h) { if (a < pos) continue;
      frag.appendChild(document.createTextNode(s.slice(pos, a)));
      const sp = document.createElement("span"); sp.setAttribute("data-rpa-pii", "1");
      sp.style.filter = "blur(6px)"; sp.textContent = s.slice(a, b); frag.appendChild(sp); pos = b; n++; }
    frag.appendChild(document.createTextNode(s.slice(pos))); t.parentNode.replaceChild(frag, t);
  }
  for (const el of document.querySelectorAll("input, textarea")) {
    if (el.type === "password" || hits(el.value || "").length) {
      el.setAttribute("data-rpa-pii-input", el.style.filter || ""); el.style.filter = "blur(6px)"; n++; }
  }
  return n;
}
"""

UNBLUR_JS = r"""
() => {
  for (const sp of document.querySelectorAll("span[data-rpa-pii]")) sp.replaceWith(document.createTextNode(sp.textContent));
  for (const el of document.querySelectorAll("[data-rpa-pii-input]")) {
    el.style.filter = el.getAttribute("data-rpa-pii-input"); el.removeAttribute("data-rpa-pii-input"); }
  document.body && document.body.normalize();
}
"""


def enabled() -> bool:
    return (os.environ.get("RPA_PII_SCREENSHOTS", "blur") or "blur").lower() != "off"


def screenshot(page: Any, full_page: bool = True) -> bytes:
    """Снимок страницы для журнала: с размытыми ПДн (если не выключено)."""
    if not enabled():
        return page.screenshot(full_page=full_page)
    try:
        page.evaluate(BLUR_JS)
    except Exception:
        pass
    try:
        return page.screenshot(full_page=full_page)
    finally:
        try:
            page.evaluate(UNBLUR_JS)
        except Exception:
            pass
