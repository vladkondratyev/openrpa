"""Совместимость: агент поиска процессов теперь — отдельный модуль gebrpa_taskmining.

  python -m gebrpa_taskmining init --server https://rpa.company.ru --token …   # согласие, настройки
  python -m gebrpa_taskmining run

Старая команда «python -m rpa_robot discover … --consent» настраивает и запускает тот же агент.
"""
from __future__ import annotations

from typing import Optional

from gebrpa_taskmining.agent import Collector, Config, run as _run  # noqa: F401
from gebrpa_taskmining.privacy import Policy, mask_title  # noqa: F401


def run(server: str, token: str, user: Optional[str] = None) -> int:
    cfg = Config()
    if not cfg.data:  # согласие подтверждено флагом --consent
        cfg = Config.create(None, server, token, None, Policy())
    if user:
        print("Метка --user больше не отправляется: на сервер уходит псевдоним, вычисленный на этом компьютере.")
    return _run(cfg)
