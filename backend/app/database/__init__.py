"""Слой БД: engine, сессии, инициализация."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from ..config import BACKEND_DIR, get_settings
from .models import Base

_engine = None
_SessionLocal: sessionmaker | None = None


def _make_url() -> str:
    url = get_settings().database_url
    # Для sqlite с относительным путём — создаём директорию.
    if url.startswith("sqlite:///"):
        rel = url[len("sqlite:///"):]
        path = Path(rel)
        if not path.is_absolute():
            path = BACKEND_DIR / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{path}"
    return url


def db_path() -> Path | None:
    """Путь к файлу SQLite (для бэкапов и служебных скриптов). None — не SQLite."""
    url = get_settings().database_url
    if not url.startswith("sqlite:///"):
        return None
    path = Path(url[len("sqlite:///"):])
    return path if path.is_absolute() else BACKEND_DIR / path


def init_db() -> None:
    global _engine, _SessionLocal
    connect_args = {"check_same_thread": False} if "sqlite" in _make_url() else {}
    _engine = create_engine(_make_url(), connect_args=connect_args, future=True)
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(_engine)
    _migrate(_engine)


def _migrate(engine) -> None:
    """Лёгкие миграции для уже существующих БД (добавление новых колонок)."""
    insp = inspect(engine)
    if "conversations" in insp.get_table_names():
        cols = {c["name"] for c in insp.get_columns("conversations")}
        if "folder_id" not in cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE conversations ADD COLUMN folder_id VARCHAR(32)"))
    if "tasks" in insp.get_table_names():
        cols = {c["name"] for c in insp.get_columns("tasks")}
        if "note" not in cols:
            # Последний статус задачи — отдельно от текста (см. models.Task).
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE tasks ADD COLUMN note TEXT DEFAULT ''"))


def get_session() -> Session:
    if _SessionLocal is None:
        init_db()
    assert _SessionLocal is not None
    return _SessionLocal()
