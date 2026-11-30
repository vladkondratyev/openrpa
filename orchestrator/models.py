"""Модель данных оркестратора. По умолчанию SQLite, в продакшене PostgreSQL
(переменная окружения RPA_DATABASE_URL, например postgresql+psycopg://user:pass@host/rpa)."""
from __future__ import annotations

import datetime as dt
import os
from typing import Iterator

from sqlalchemy import (
    JSON, Boolean, Column, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text, create_engine,
)
from sqlalchemy.orm import Session, declarative_base, sessionmaker

DATABASE_URL = os.environ.get("RPA_DATABASE_URL", "sqlite:///./rpa.db")

_engine_kwargs = {"future": True}
if DATABASE_URL.startswith("sqlite"):
    _engine_kwargs["connect_args"] = {"check_same_thread": False}
engine = create_engine(DATABASE_URL, **_engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)
Base = declarative_base()


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


EMPTY_PROCESS = {
    "variables": [],
    "outputs": [],
    "nodes": [{"id": "start", "type": "core.start", "params": {}, "position": {"x": 80, "y": 160}},
              {"id": "end", "type": "core.end", "params": {}, "position": {"x": 420, "y": 160}}],
    "edges": [{"id": "e-start-end", "source": "start", "sourceHandle": "out", "target": "end"}],
}


class Process(Base):
    __tablename__ = "processes"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False, unique=True)
    description = Column(Text, default="")
    definition = Column(JSON, nullable=False)
    version = Column(Integer, nullable=False, default=1)
    minutes_saved = Column(Integer, default=0)  # ручной труд за один успешный запуск, минут
    test_version = Column(Integer, nullable=True)  # версия, выложенная в тест
    prod_version = Column(Integer, nullable=True)  # версия, выложенная в прод (её берут расписания, очереди, триггеры)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow)


class ProcessVersion(Base):
    __tablename__ = "process_versions"
    id = Column(Integer, primary_key=True)
    process_id = Column(Integer, index=True, nullable=False)
    version = Column(Integer, nullable=False)
    definition = Column(JSON, nullable=False)
    author = Column(String(200), default="")
    created_at = Column(DateTime, default=utcnow)


class Robot(Base):
    __tablename__ = "robots"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False, unique=True)
    hostname = Column(String(200), default="")
    os = Column(String(50), default="")
    tags = Column(JSON, default=list)
    agent_version = Column(String(50), default="")
    current_job_id = Column(Integer, nullable=True)
    last_seen = Column(DateTime, default=utcnow)
    registered_at = Column(DateTime, default=utcnow)


class Job(Base):
    __tablename__ = "jobs"
    id = Column(Integer, primary_key=True)
    process_id = Column(Integer, nullable=True, index=True)  # процесс могут удалить — запуск остаётся
    process_name = Column(String(200), nullable=False)
    process_version = Column(Integer, nullable=False)
    definition = Column(JSON, nullable=False)  # снимок процесса на момент запуска
    inputs = Column(JSON, default=dict)
    outputs = Column(JSON, default=dict)
    required_tags = Column(JSON, default=list)
    robot_name = Column(String(200), nullable=True)  # если задан — только этот робот
    status = Column(String(20), nullable=False, default="queued", index=True)
    error = Column(Text, nullable=True)
    failed_node = Column(String(100), nullable=True)
    cancel_requested = Column(Boolean, default=False)
    source = Column(String(50), default="manual")  # manual | schedule | api
    schedule_id = Column(Integer, nullable=True)
    queue_id = Column(Integer, nullable=True, index=True)  # запуск по триггеру очереди
    started_by = Column(String(200), nullable=True)
    created_at = Column(DateTime, default=utcnow, index=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    executed_by = Column(String(200), nullable=True)
    environment = Column(String(10), default="dev")  # dev | test | prod


class JobLog(Base):
    __tablename__ = "job_logs"
    id = Column(Integer, primary_key=True)
    job_id = Column(Integer, ForeignKey("jobs.id", ondelete="CASCADE"), index=True, nullable=False)
    ts = Column(DateTime, default=utcnow)
    level = Column(String(20), default="info")
    node_id = Column(String(100), nullable=True)
    message = Column(Text, nullable=False)


class Artifact(Base):
    __tablename__ = "artifacts"
    id = Column(Integer, primary_key=True)
    job_id = Column(Integer, ForeignKey("jobs.id", ondelete="CASCADE"), index=True, nullable=False)
    name = Column(String(200), nullable=False)
    content_type = Column(String(100), default="application/octet-stream")
    node_id = Column(String(100), nullable=True)
    data = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime, default=utcnow)


class Schedule(Base):
    __tablename__ = "schedules"
    id = Column(Integer, primary_key=True)
    process_id = Column(Integer, ForeignKey("processes.id", ondelete="CASCADE"), nullable=False)
    cron = Column(String(100), nullable=False)
    enabled = Column(Boolean, default=True)
    inputs = Column(JSON, default=dict)
    required_tags = Column(JSON, default=list)
    robot_name = Column(String(200), nullable=True)
    next_run_at = Column(DateTime, nullable=True)
    last_run_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String(200), nullable=False, unique=True)
    full_name = Column(String(200), default="")
    password_hash = Column(String(300), default="")
    role = Column(String(20), nullable=False, default="viewer")  # admin|developer|operator|viewer|robot
    source = Column(String(20), default="local")  # local | ldap
    active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=utcnow)
    last_login = Column(DateTime, nullable=True)


class ApiToken(Base):
    __tablename__ = "api_tokens"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    token_hash = Column(String(100), nullable=False, unique=True)
    name = Column(String(200), default="")
    kind = Column(String(20), default="session")  # session | api
    created_at = Column(DateTime, default=utcnow)
    expires_at = Column(DateTime, nullable=True)
    last_used = Column(DateTime, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id = Column(Integer, primary_key=True)
    ts = Column(DateTime, default=utcnow, index=True)
    username = Column(String(200), default="")
    action = Column(String(100), nullable=False)
    entity = Column(String(50), default="")
    entity_id = Column(String(100), default="")
    details = Column(JSON, default=dict)


class Secret(Base):
    __tablename__ = "secrets"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False, unique=True)
    value_enc = Column(Text, nullable=False)
    description = Column(Text, default="")
    updated_by = Column(String(200), default="")
    updated_at = Column(DateTime, default=utcnow)


class WorkQueue(Base):
    __tablename__ = "work_queues"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False, unique=True)
    description = Column(Text, default="")
    max_retries = Column(Integer, default=2)
    sla_minutes = Column(Integer, default=0)  # 0 — без SLA
    process_id = Column(Integer, nullable=True)  # триггер: запускать процесс при новых элементах
    max_parallel = Column(Integer, default=1)
    robot_tags = Column(JSON, default=list)
    created_at = Column(DateTime, default=utcnow)


class QueueItem(Base):
    __tablename__ = "queue_items"
    id = Column(Integer, primary_key=True)
    queue_id = Column(Integer, ForeignKey("work_queues.id", ondelete="CASCADE"), index=True, nullable=False)
    reference = Column(String(300), nullable=True, index=True)
    data = Column(JSON, default=dict)
    priority = Column(Integer, default=0)
    status = Column(String(20), default="new", index=True)  # new | in_progress | done | failed
    retries = Column(Integer, default=0)
    result = Column(JSON, nullable=True)
    error = Column(Text, nullable=True)
    business_error = Column(Boolean, default=False)
    locked_by = Column(String(200), nullable=True)
    job_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=utcnow, index=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    deadline = Column(DateTime, nullable=True)


class AIConnection(Base):
    __tablename__ = "ai_connections"
    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False, unique=True)
    provider = Column(String(30), nullable=False)
    model = Column(String(200), default="")
    base_url = Column(String(500), default="")
    folder_id = Column(String(200), default="")  # Yandex Cloud: каталог; GigaChat: scope
    secret_name = Column(String(200), default="")  # ключ API — в хранилище секретов
    verify = Column(Boolean, default=True)
    is_default = Column(Boolean, default=False)
    description = Column(Text, default="")


class OcrTemplate(Base):
    __tablename__ = "ocr_templates"
    id = Column(Integer, primary_key=True)
    slug = Column(String(100), nullable=False, unique=True)
    definition = Column(JSON, nullable=False)
    updated_by = Column(String(200), default="")
    updated_at = Column(DateTime, default=utcnow)


class HumanTask(Base):
    """Задача сотруднику: проверить распознанное, согласовать платёж, ввести недостающее."""
    __tablename__ = "human_tasks"
    id = Column(Integer, primary_key=True)
    title = Column(String(300), nullable=False)
    description = Column(Text, default="")
    form = Column(JSON, default=list)        # [{name, label, type, options, required}]
    data = Column(JSON, default=dict)        # предзаполненные значения
    decisions = Column(JSON, default=list)   # ["Подтвердить", "Отклонить"]
    status = Column(String(20), default="pending", index=True)  # pending | done | cancelled | expired
    decision = Column(String(100), nullable=True)
    result = Column(JSON, nullable=True)     # значения формы после проверки
    comment = Column(Text, default="")
    assignee_role = Column(String(20), default="operator")
    assignee_user = Column(String(200), nullable=True)
    priority = Column(Integer, default=0)
    job_id = Column(Integer, nullable=True, index=True)
    process_name = Column(String(200), default="")
    on_complete_process = Column(String(200), nullable=True)  # запустить процесс, когда задачу закроют
    completed_job_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=utcnow, index=True)
    due_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    completed_by = Column(String(200), nullable=True)


class TaskFile(Base):
    __tablename__ = "human_task_files"
    id = Column(Integer, primary_key=True)
    task_id = Column(Integer, ForeignKey("human_tasks.id", ondelete="CASCADE"), index=True, nullable=False)
    name = Column(String(300), nullable=False)
    content_type = Column(String(100), default="application/octet-stream")
    data = Column(LargeBinary, nullable=False)


class Trigger(Base):
    """Запуск процесса по событию: вебхук, новый файл в папке, новое письмо."""
    __tablename__ = "triggers"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    kind = Column(String(20), nullable=False)  # webhook | file | email
    process_id = Column(Integer, ForeignKey("processes.id", ondelete="CASCADE"), nullable=False)
    enabled = Column(Boolean, default=True)
    config = Column(JSON, default=dict)
    inputs = Column(JSON, default=dict)        # постоянные входные данные
    required_tags = Column(JSON, default=list)
    token = Column(String(100), nullable=True, unique=True)  # для вебхука
    state = Column(JSON, default=dict)         # служебное: увиденные файлы, время проверки
    last_fired_at = Column(DateTime, nullable=True)
    last_checked_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)
    fired = Column(Integer, default=0)
    created_at = Column(DateTime, default=utcnow)


class SelectorFix(Base):
    """Селектор, который робот восстановил сам: предложение заменить его в процессе."""
    __tablename__ = "selector_fixes"
    id = Column(Integer, primary_key=True)
    process_id = Column(Integer, nullable=True, index=True)
    job_id = Column(Integer, nullable=True)
    node_id = Column(String(100), nullable=False)
    old = Column(Text, nullable=False)
    new = Column(Text, nullable=False)
    reason = Column(Text, default="")
    status = Column(String(20), default="new", index=True)  # new | applied | dismissed
    hits = Column(Integer, default=1)
    created_at = Column(DateTime, default=utcnow)


# Колонки, добавленные после 0.1.0: create_all не меняет существующие таблицы.
class BlockPackage(Base):
    """Пакет блоков из маркетплейса или загруженный администратором (Python-модуль с @block)."""
    __tablename__ = "block_packages"
    id = Column(Integer, primary_key=True)
    name = Column(String(50), nullable=False, unique=True)
    version = Column(String(50), default="")
    title = Column(String(200), default="")
    description = Column(Text, default="")
    source = Column(String(20), default="marketplace")  # marketplace | upload
    source_url = Column(String(500), default="")
    sha256 = Column(String(64), nullable=False)
    code = Column(Text, nullable=False)
    manifest = Column(JSON, default=dict)
    block_types = Column(JSON, default=list)
    enabled = Column(Boolean, default=True)
    error = Column(Text, nullable=True)
    installed_by = Column(String(200), default="")
    installed_at = Column(DateTime, default=utcnow)


class DiscoveryEvent(Base):
    """Поиск процессов: интервал работы в одном окне (приложение + замаскированный заголовок)."""
    __tablename__ = "discovery_events"
    id = Column(Integer, primary_key=True)
    user = Column(String(100), index=True, nullable=False)
    ts = Column(DateTime, index=True, nullable=False)
    duration = Column(Integer, default=0)  # секунд
    app = Column(String(200), default="")
    title = Column(String(300), default="")
    kind = Column(String(10), default="window")  # window | action (щелчок по элементу)
    role = Column(String(20), default="")        # для action: button, edit, menuitem…
    name = Column(String(120), default="")       # для action: подпись элемента после маскирования


class Release(Base):
    """Заявка на выкладку версии процесса в окружение test/prod (и её решение — правило «четырёх глаз»)."""
    __tablename__ = "process_releases"
    id = Column(Integer, primary_key=True)
    process_id = Column(Integer, index=True, nullable=False)
    env = Column(String(10), nullable=False)
    version = Column(Integer, nullable=False)
    previous = Column(Integer, nullable=True)            # что было в окружении до выкладки
    status = Column(String(20), default="pending", index=True)  # pending | approved | rejected | cancelled
    comment = Column(Text, default="")
    requested_by = Column(String(200), default="")
    decided_by = Column(String(200), nullable=True)
    decision_comment = Column(Text, default="")
    created_at = Column(DateTime, default=utcnow)
    decided_at = Column(DateTime, nullable=True)


class DiscoveryLink(Base):
    """Процесс, созданный из найденной цепочки: база для отчёта «до/после»."""
    __tablename__ = "discovery_links"
    id = Column(Integer, primary_key=True)
    process_id = Column(Integer, index=True, nullable=False)
    steps = Column(JSON, default=list)
    baseline_hours = Column(Float, default=0.0)     # часов ручной работы в месяц на момент создания
    baseline_per_day = Column(Float, default=0.0)
    avg_seconds = Column(Float, default=0.0)
    created_at = Column(DateTime, default=utcnow)


_MIGRATIONS = {
    "processes": {"minutes_saved": "INTEGER DEFAULT 0", "test_version": "INTEGER", "prod_version": "INTEGER"},
    "discovery_events": {"kind": "VARCHAR(10) DEFAULT 'window'", "role": "VARCHAR(20) DEFAULT ''", "name": "VARCHAR(120) DEFAULT ''"},
    "jobs": {"queue_id": "INTEGER", "started_by": "VARCHAR(200)", "environment": "VARCHAR(10) DEFAULT 'dev'"},
}


def init_db() -> None:
    from sqlalchemy import inspect, text

    Base.metadata.create_all(engine)
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, cols in _MIGRATIONS.items():
            existing = {c["name"] for c in insp.get_columns(table)}
            for col, ddl in cols.items():
                if col not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


def get_session() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
