"""ORM-модели (раздел 34 ТЗ).

Минимальный набор для MVP: conversations, messages, tool_calls.
Пользователь — один админ (из окружения), проекты — из config.yaml, поэтому
отдельные таблицы users/projects в MVP не нужны; conversation = сессия задачи.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return uuid.uuid4().hex


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Folder(Base):
    """Папка для группировки чатов."""

    __tablename__ = "folders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    # Проект, к которому привязан чат. Пустая строка — «без проекта»: чат можно
    # начать с чистого листа и выбрать проект позже. (NULL не используем: колонка
    # уже создана как NOT NULL в существующих базах.)
    project: Mapped[str] = mapped_column(String(128), default="")
    title: Mapped[str] = mapped_column(String(256), default="Новый чат")
    folder_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", order_by="Message.created_at"
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    role: Mapped[str] = mapped_column(String(16))  # user | assistant | tool | system
    content: Mapped[str] = mapped_column(Text, default="")
    # tool_calls в формате OpenAI (JSON-строка), если ассистент вызвал инструменты.
    tool_calls_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_call_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Project(Base):
    """Проекты, созданные через UI (кнопка «+ Новый проект»).

    Конфиговые проекты (config.yaml) здесь не хранятся — они статичны.
    """

    __tablename__ = "projects"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    path: Mapped[str] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class AppSetting(Base):
    """Рантайм-настройки приложения (key-value), напр. выбранная модель."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(512), default="")


class Reminder(Base):
    """Напоминание наставника: ежедневный совет по проекту в Telegram."""

    __tablename__ = "reminders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    # Проект (имя) — к чему относится совет. None = без привязки (общий).
    project: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Цель/контекст: путь до первого рубля, что уже сделано, что мешает.
    goal: Mapped[str] = mapped_column(Text, default="")
    # Время отправки в локальном поясе пользователя, строка "HH:MM".
    time_local: Mapped[str] = mapped_column(String(5), default="09:00")
    # Только по будням (пн–пт).
    weekdays_only: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Дата последней отправки "YYYY-MM-DD" (защита от повторной отправки за день).
    last_sent_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class ReminderLog(Base):
    """История отправленных советов (для UI и чтобы не терять контекст)."""

    __tablename__ = "reminder_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    reminder_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    project: Mapped[str | None] = mapped_column(String(128), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class Task(Base):
    """Личная задача пользователя (входящие): из Telegram, чата или от агента."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # text — что надо сделать (название, без истории правок).
    text: Mapped[str] = mapped_column(Text)
    # note — последний статус: «скелеты готовы, доделать картинки». Хранится
    # отдельно, а не дописывается в text: иначе к вечеру в задаче набегает
    # история за неделю и отчёт превращается в простыню.
    note: Mapped[str] = mapped_column(Text, default="")
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class WorkLog(Base):
    """Журнал выполненной работы — основа отчёта для шефа.

    Пишется, когда владелец говорит «записал: сделал …», когда закрывается
    задача (Task done) и когда агент сам фиксирует результат. Не задача:
    задача — «надо сделать», запись — «сделано, тогда-то».
    """

    __tablename__ = "work_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    text: Mapped[str] = mapped_column(Text)
    # Проект, к которому относится работа (None — общая/личная).
    project: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Откуда запись: owner (сказал владелец), task (закрыта задача), agent.
    source: Mapped[str] = mapped_column(String(16), default="owner")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class BalanceSnapshot(Base):
    """Замер остатка на балансе ИИ.

    Общая история для всего аккаунта (не по чатам): по ней считается динамика
    трат — «потрачено за сегодня / за неделю» и график. Замер пишется, когда
    владелец смотрит баланс, и не чаще, чем раз в BALANCE_MIN_GAP секунд,
    чтобы таблица не пухла.
    """

    __tablename__ = "balance_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Остаток в единицах валюты (обычно USD), например 1.99.
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    # Провайдер, к которому относится баланс (deepseek/openai).
    provider: Mapped[str] = mapped_column(String(24), default="deepseek")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class ToolCallLog(Base):
    __tablename__ = "tool_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    name: Mapped[str] = mapped_column(String(64))
    args_json: Mapped[str] = mapped_column(Text, default="{}")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    summary: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
