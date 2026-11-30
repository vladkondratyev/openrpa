"""Окно агента (tkinter из стандартной библиотеки): что собирается, что ушло на сервер, пауза, удаление данных."""
from __future__ import annotations

import datetime as dt
import threading
from typing import Any

from . import __version__
from .agent import Config, Journal, forget, is_paused, pause, resume, run, upload


def _build(cfg: Config, on_quit: Any = None) -> Any:
    import tkinter as tk
    from tkinter import messagebox, ttk

    from .__main__ import describe

    root = tk.Tk()
    root.title("GebRPA Task Mining")
    root.geometry("760x520")
    j = Journal(cfg.dir, int(cfg.data.get("keep_local_days", 7)))
    head = ttk.Label(root, font=("TkDefaultFont", 12, "bold"))
    head.pack(anchor="w", padx=14, pady=(12, 2))
    info = ttk.Label(root, justify="left", wraplength=720)
    info.pack(anchor="w", padx=14)
    ttk.Label(root, text="Последние записи — ровно то, что ушло или уйдёт на сервер:").pack(anchor="w", padx=14, pady=(10, 2))
    lst = tk.Listbox(root, font=("TkFixedFont", 10))
    lst.pack(fill="both", expand=True, padx=14)
    bar = ttk.Frame(root)
    bar.pack(fill="x", padx=14, pady=10)

    def refresh() -> None:
        paused = is_paused(cfg.dir)
        head.config(text=("⏸ Сбор на паузе" if paused else "● Идёт сбор") + f" · агент {__version__}")
        pol = cfg.policy
        info.config(text=f"Псевдоним: {cfg.user} · сервер: {cfg.data['server']}\n"
                         f"Собирается: программа и заголовок окна (маскирование «{pol.title_mode}»)"
                         + ("; щелчки — только тип и подпись элемента" if cfg.data.get("actions") else "")
                         + f". Рабочие часы {pol.work_hours}. Клавиши, экран, буфер обмена и значения полей — нет.\n"
                         f"Ждёт отправки: {len(j.pending())}")
        lst.delete(0, "end")
        for state, e in reversed(j.recent(200)):
            t = dt.datetime.fromtimestamp(e["ts"]).strftime("%d.%m %H:%M:%S")
            lst.insert("end", f"{t}  {describe(e)}   [{state}]")

    def do_forget() -> None:
        if messagebox.askyesno("Удалить мои данные", "Удалить все ваши данные на сервере и в локальном журнале?"):
            try:
                messagebox.showinfo("Готово", f"Удалено на сервере: {forget(cfg)}")
            except Exception as exc:
                messagebox.showerror("Ошибка", str(exc))
            refresh()

    def do_send() -> None:
        try:
            messagebox.showinfo("Отправлено", f"Событий: {upload(cfg, j)}")
        except Exception as exc:
            messagebox.showerror("Сервер недоступен", str(exc))
        refresh()

    for text, fn in (("Пауза на час", lambda: (pause(cfg.dir, 60), refresh())), ("Продолжить", lambda: (resume(cfg.dir), refresh())),
                     ("Отправить сейчас", do_send), ("Удалить мои данные", do_forget)):
        ttk.Button(bar, text=text, command=fn).pack(side="left", padx=(0, 8))
    if on_quit:
        ttk.Button(bar, text="Остановить агента", command=on_quit).pack(side="right")
        root.protocol("WM_DELETE_WINDOW", root.iconify)  # закрытие окна сворачивает, сбор продолжается

    def tick() -> None:
        refresh()
        root.after(5000, tick)

    tick()
    return root


def show_window(cfg: Config) -> int:
    _build(cfg).mainloop()
    return 0


def run_with_window(cfg: Config) -> int:
    stop = threading.Event()
    th = threading.Thread(target=run, args=(cfg,), kwargs={"stop": stop}, daemon=True)
    th.start()
    root = None

    def quit_() -> None:
        stop.set()
        th.join(timeout=15)
        root.destroy()

    root = _build(cfg, on_quit=quit_)
    root.mainloop()
    stop.set()
    return 0
