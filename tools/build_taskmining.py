"""Сборка агента task mining в один файл: dist/gebrpa-taskmining-<версия>.pyz (+ SHA-256).

  python tools/build_taskmining.py
  py gebrpa-taskmining-1.0.0.pyz init --server https://rpa.company.ru --token …

Внутри — только исходники gebrpa_taskmining (zip можно открыть и прочитать), зависимостей нет.
"""
import hashlib
import shutil
import sys
import tempfile
import zipapp
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from gebrpa_taskmining import __version__  # noqa: E402

out = ROOT / "dist" / f"gebrpa-taskmining-{__version__}.pyz"
out.parent.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory() as tmp:
    shutil.copytree(ROOT / "gebrpa_taskmining", Path(tmp) / "gebrpa_taskmining",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (Path(tmp) / "__main__.py").write_text("import sys\nfrom gebrpa_taskmining.__main__ import main\nsys.exit(main())\n")
    zipapp.create_archive(tmp, out, interpreter="/usr/bin/env python3")
digest = hashlib.sha256(out.read_bytes()).hexdigest()
out.with_suffix(".pyz.sha256").write_text(f"{digest}  {out.name}\n")
print(out, digest)
