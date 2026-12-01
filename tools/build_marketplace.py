"""Собирает каталог маркетплейса блоков: marketplace/index.json из marketplace/packages/*.py.

  python tools/build_marketplace.py            # → marketplace/index.json (публикуется на rpa.qso-log.ru/marketplace/)

Метаданные пакета — словарь PACKAGE в модуле (name, version, title, requirements) и его docstring (описание).
Блоки и SHA-256 вычисляются: модуль загружается в реестр движка.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rpa_engine.registry import get_block, load_package, package_sha256  # noqa: E402

CATEGORY = {"translit_icao": "Документы", "payment_qr": "Банк"}


def main() -> int:
    items = []
    for path in sorted((ROOT / "marketplace" / "packages").glob("*.py")):
        code = path.read_text(encoding="utf-8")
        tree = ast.parse(code)
        meta = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                    and any(getattr(t, "id", "") == "PACKAGE" for t in n.targets))
        name = meta["name"]
        assert path.stem == name, f"{path.name}: имя файла должно совпадать с PACKAGE['name']"
        types = load_package(name, code, meta["version"])
        items.append({"name": name, "version": meta["version"], "title": meta["title"],
                      "description": (ast.get_docstring(tree) or "").strip(), "author": "GebRPA",
                      "license": "MIT", "category": CATEGORY.get(name, "Прочее"),
                      "url": f"packages/{path.name}", "sha256": package_sha256(code),
                      "requirements": meta.get("requirements", []),
                      "blocks": [{"type": t, "title": get_block(t).title} for t in types]})
    out = {"name": "GebRPA Marketplace", "updated": __import__("datetime").date.today().isoformat(), "packages": items}
    (ROOT / "marketplace" / "index.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(items)} пакетов → marketplace/index.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
