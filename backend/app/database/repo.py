"""Функции доступа к данным (CRUD поверх моделей)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from . import get_session
from .models import (AppSetting, BalanceSnapshot, Conversation, Folder, Message, Project,
                     Reminder, ReminderLog, Task, ToolCallLog, WorkLog)


def latest_conversation_for_project(project: str) -> dict[str, Any] | None:
    """Самый свежий чат проекта — чтобы вернуть пользователя в знакомое место."""
    with get_session() as db:
        conv = db.execute(
            select(Conversation).where(Conversation.project == project)
            .order_by(Conversation.updated_at.desc()).limit(1)
        ).scalars().first()
        if conv is None:
            return None
        return {"id": conv.id, "project": conv.project, "title": conv.title,
                "folder_id": conv.folder_id,
                "updated_at": conv.updated_at.isoformat()}


# --- Папки чатов ------------------------------------------------------------

def create_folder(name: str) -> str:
    with get_session() as db:
        f = Folder(name=name[:128])
        db.add(f)
        db.commit()
        return f.id


def list_folders() -> list[dict]:
    with get_session() as db:
        rows = db.execute(select(Folder).order_by(Folder.created_at)).scalars().all()
        return [{"id": f.id, "name": f.name} for f in rows]


def rename_folder(folder_id: str, name: str) -> bool:
    with get_session() as db:
        f = db.get(Folder, folder_id)
        if f is None:
            return False
        f.name = name[:128] or f.name
        db.commit()
        return True


def delete_folder(folder_id: str) -> bool:
    """Удалить папку; её чаты переносятся в «без папки» (не удаляются)."""
    with get_session() as db:
        f = db.get(Folder, folder_id)
        if f is None:
            return False
        for c in db.execute(select(Conversation).where(Conversation.folder_id == folder_id)).scalars():
            c.folder_id = None
        db.delete(f)
        db.commit()
        return True


def move_conversation(conv_id: str, folder_id: str | None) -> bool:
    with get_session() as db:
        c = db.get(Conversation, conv_id)
        if c is None:
            return False
        if folder_id and db.get(Folder, folder_id) is None:
            return False
        c.folder_id = folder_id
        db.commit()
        return True


def get_setting(key: str) -> str | None:
    with get_session() as db:
        s = db.get(AppSetting, key)
        return s.value if s else None


def set_setting(key: str, value: str) -> None:
    with get_session() as db:
        db.merge(AppSetting(key=key, value=value))
        db.commit()


def create_conversation(project: str | None, title: str = "Новый чат") -> str:
    """Создать чат. `project=None` — чат без привязки к проекту."""
    with get_session() as db:
        conv = Conversation(project=(project or ""), title=title)
        db.add(conv)
        db.commit()
        return conv.id


def set_conversation_project(conv_id: str, project: str | None) -> bool:
    """Привязать чат к проекту (выбрали проект уже после начала разговора)."""
    with get_session() as db:
        conv = db.get(Conversation, conv_id)
        if conv is None:
            return False
        conv.project = project or ""
        db.commit()
        return True


def get_conversation(conv_id: str) -> dict[str, Any] | None:
    with get_session() as db:
        conv = db.get(Conversation, conv_id)
        if conv is None:
            return None
        return {
            "id": conv.id,
            "project": conv.project,
            "title": conv.title,
            "created_at": conv.created_at.isoformat(),
            "updated_at": conv.updated_at.isoformat(),
            "messages": [_msg_dict(m) for m in conv.messages],
        }


def get_conversation_meta(conv_id: str) -> dict[str, Any] | None:
    """Чат без сообщений — когда нужны только id/проект (без чтения истории)."""
    with get_session() as db:
        conv = db.get(Conversation, conv_id)
        if conv is None:
            return None
        return {"id": conv.id, "project": conv.project, "title": conv.title,
                "folder_id": conv.folder_id,
                "updated_at": conv.updated_at.isoformat()}


def list_conversations(limit: int = 50) -> list[dict[str, Any]]:
    with get_session() as db:
        rows = db.execute(
            select(Conversation).order_by(Conversation.updated_at.desc()).limit(limit)
        ).scalars().all()
        return [
            {"id": c.id, "project": c.project, "title": c.title,
             "folder_id": c.folder_id, "updated_at": c.updated_at.isoformat()}
            for c in rows
        ]


def add_message(
    conv_id: str, role: str, content: str,
    tool_calls: list[dict] | None = None, tool_call_id: str | None = None,
) -> int:
    with get_session() as db:
        msg = Message(
            conversation_id=conv_id, role=role, content=content,
            tool_calls_json=json.dumps(tool_calls, ensure_ascii=False) if tool_calls else None,
            tool_call_id=tool_call_id,
        )
        db.add(msg)
        conv = db.get(Conversation, conv_id)
        if conv is not None and role == "user" and conv.title == "Новый чат":
            conv.title = content[:60] or conv.title
        db.commit()
        return msg.id


def delete_conversation(conv_id: str) -> bool:
    with get_session() as db:
        conv = db.get(Conversation, conv_id)
        if conv is None:
            return False
        # Удаляем логи инструментов (нет ORM-каскада), затем сам чат (сообщения — каскадом).
        db.query(ToolCallLog).filter(ToolCallLog.conversation_id == conv_id).delete()
        db.delete(conv)
        db.commit()
        return True


def rename_conversation(conv_id: str, title: str) -> bool:
    with get_session() as db:
        conv = db.get(Conversation, conv_id)
        if conv is None:
            return False
        conv.title = title[:120] or conv.title
        db.commit()
        return True


def log_tool_call(conv_id: str, name: str, args: dict, ok: bool, summary: str) -> None:
    with get_session() as db:
        db.add(ToolCallLog(
            conversation_id=conv_id, name=name,
            args_json=json.dumps(args, ensure_ascii=False), ok=ok, summary=summary,
        ))
        db.commit()


def get_history_for_llm(conv_id: str) -> list[dict[str, Any]]:
    """Собрать историю в формате messages для LLM (без system-промпта)."""
    with get_session() as db:
        conv = db.get(Conversation, conv_id)
        if conv is None:
            return []
        out: list[dict[str, Any]] = []
        for m in conv.messages:
            if m.role == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.content or ""}
                if m.tool_calls_json:
                    calls = json.loads(m.tool_calls_json)
                    msg["tool_calls"] = calls
                out.append(msg)
            elif m.role == "tool":
                out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
            else:
                out.append({"role": m.role, "content": m.content})
        return ensure_tool_results(out)


def ensure_tool_results(msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Гарантировать, что каждый assistant с tool_calls сопровождается tool-ответом
    на КАЖДЫЙ tool_call_id. Иначе DeepSeek API возвращает 400 (например, если агента
    остановили посреди выполнения инструментов).
    """
    out: list[dict[str, Any]] = []
    n = len(msgs)
    for idx, m in enumerate(msgs):
        out.append(m)
        if m.get("role") == "assistant" and m.get("tool_calls"):
            ids = [tc.get("id") for tc in m["tool_calls"] if tc.get("id")]
            provided: set = set()
            j = idx + 1
            while j < n and msgs[j].get("role") == "tool":
                provided.add(msgs[j].get("tool_call_id"))
                j += 1
            for cid in ids:
                if cid not in provided:
                    out.append({"role": "tool", "tool_call_id": cid,
                                "content": "[инструмент прерван: результат отсутствует]"})
    return out


# --- Проекты, созданные через UI -------------------------------------------

def add_project(name: str, path: str) -> None:
    with get_session() as db:
        db.merge(Project(name=name, path=path))
        db.commit()


def list_custom_projects() -> list[dict[str, str]]:
    with get_session() as db:
        rows = db.execute(select(Project).order_by(Project.created_at)).scalars().all()
        return [{"name": p.name, "path": p.path} for p in rows]


def get_custom_project_path(name: str) -> str | None:
    with get_session() as db:
        p = db.get(Project, name)
        return p.path if p else None


def remove_project(name: str) -> bool:
    """Удалить пользовательский проект из БД (папка на диске не трогается)."""
    with get_session() as db:
        p = db.get(Project, name)
        if p is None:
            return False
        db.delete(p)
        db.commit()
        return True


# --- Напоминания наставника -------------------------------------------------

def _reminder_dict(r: Reminder) -> dict[str, Any]:
    return {"id": r.id, "project": r.project, "goal": r.goal,
            "time_local": r.time_local, "weekdays_only": r.weekdays_only,
            "enabled": r.enabled, "last_sent_date": r.last_sent_date}


def create_reminder(project: str | None, goal: str, time_local: str,
                    weekdays_only: bool = False) -> dict:
    with get_session() as db:
        r = Reminder(project=project, goal=goal, time_local=time_local,
                     weekdays_only=weekdays_only, enabled=True)
        db.add(r)
        db.commit()
        return _reminder_dict(r)


def list_reminders() -> list[dict]:
    with get_session() as db:
        rows = db.execute(select(Reminder).order_by(Reminder.created_at)).scalars().all()
        return [_reminder_dict(r) for r in rows]


def get_reminder(reminder_id: str) -> dict | None:
    with get_session() as db:
        r = db.get(Reminder, reminder_id)
        return _reminder_dict(r) if r else None


def update_reminder(reminder_id: str, **fields: Any) -> dict | None:
    allowed = {"project", "goal", "time_local", "weekdays_only", "enabled", "last_sent_date"}
    with get_session() as db:
        r = db.get(Reminder, reminder_id)
        if r is None:
            return None
        for k, v in fields.items():
            if k in allowed and v is not None:
                setattr(r, k, v)
        db.commit()
        return _reminder_dict(r)


def delete_reminder(reminder_id: str) -> bool:
    with get_session() as db:
        r = db.get(Reminder, reminder_id)
        if r is None:
            return False
        db.delete(r)
        db.commit()
        return True


def mark_reminder_sent(reminder_id: str, date_str: str) -> None:
    with get_session() as db:
        r = db.get(Reminder, reminder_id)
        if r is not None:
            r.last_sent_date = date_str
            db.commit()


def add_reminder_log(reminder_id: str | None, project: str | None,
                     text: str, ok: bool) -> None:
    with get_session() as db:
        db.add(ReminderLog(reminder_id=reminder_id, project=project,
                           text=text[:8000], ok=ok))
        db.commit()


def recent_reminder_logs(limit: int = 20) -> list[dict]:
    with get_session() as db:
        rows = db.execute(
            select(ReminderLog).order_by(ReminderLog.created_at.desc()).limit(limit)
        ).scalars().all()
        return [{"project": l.project, "text": l.text, "ok": l.ok,
                 "created_at": l.created_at.isoformat()} for l in rows]


def _msg_dict(m: Message) -> dict[str, Any]:
    return {
        "role": m.role,
        "content": m.content,
        "tool_calls": json.loads(m.tool_calls_json) if m.tool_calls_json else None,
        "tool_call_id": m.tool_call_id,
        "created_at": m.created_at.isoformat(),
    }


# --- Личные задачи (входящие) ----------------------------------------------

def _task_dict(t: Task) -> dict[str, Any]:
    return {"id": t.id, "text": t.text, "note": t.note or "", "done": t.done,
            "created_at": t.created_at.isoformat(),
            "done_at": t.done_at.isoformat() if t.done_at else None}


def add_task(text: str, note: str = "") -> dict:
    with get_session() as db:
        t = Task(text=text.strip()[:2000], note=(note or "").strip()[:1000])
        db.add(t)
        db.commit()
        return _task_dict(t)


def set_task_note(task_id: int, note: str) -> dict | None:
    """Записать последний статус задачи (перезаписывает предыдущий).

    Статус живёт отдельно от text: в отчёте нужен только он, а не история
    всех промежуточных результатов.
    """
    with get_session() as db:
        t = db.get(Task, task_id)
        if t is None:
            return None
        t.note = (note or "").strip()[:1000]
        db.commit()
        return _task_dict(t)


def open_tasks() -> list[dict]:
    with get_session() as db:
        rows = db.execute(select(Task).where(Task.done.is_(False)).order_by(Task.id)).scalars().all()
        return [_task_dict(t) for t in rows]


def done_tasks_since(since) -> list[dict]:
    with get_session() as db:
        rows = db.execute(select(Task).where(Task.done.is_(True), Task.done_at >= since)
                          .order_by(Task.done_at)).scalars().all()
        return [_task_dict(t) for t in rows]


def complete_task(task_id: int, log_work: bool = True) -> dict | None:
    with get_session() as db:
        t = db.get(Task, task_id)
        if t is None or t.done:
            return None
        t.done = True
        t.done_at = datetime.now(timezone.utc).replace(tzinfo=None)
        if log_work:
            # Закрытая задача = выполненная работа: сразу в журнал для отчёта.
            db.add(WorkLog(text=t.text, project=None, source="task"))
        db.commit()
        return _task_dict(t)


# --- Журнал выполненной работы (отчёт для шефа) ------------------------------

def _work_dict(w: WorkLog) -> dict[str, Any]:
    return {"id": w.id, "text": w.text, "project": w.project,
            "source": w.source, "created_at": w.created_at.isoformat()}


def add_work(text: str, project: str | None = None, source: str = "owner") -> dict:
    with get_session() as db:
        w = WorkLog(text=text.strip()[:4000], project=project or None, source=source)
        db.add(w)
        db.commit()
        return _work_dict(w)


def work_since(since: datetime) -> list[dict]:
    """Записи журнала начиная с момента `since` (по возрастанию времени)."""
    with get_session() as db:
        rows = db.execute(select(WorkLog).where(WorkLog.created_at >= since)
                          .order_by(WorkLog.created_at)).scalars().all()
        return [_work_dict(w) for w in rows]


def recent_work(limit: int = 20) -> list[dict]:
    with get_session() as db:
        rows = db.execute(select(WorkLog).order_by(WorkLog.created_at.desc())
                          .limit(limit)).scalars().all()
        return [_work_dict(w) for w in rows]


# --- Баланс ИИ: история замеров (общая для всего аккаунта) -------------------

def add_balance_snapshot(amount: float, currency: str = "USD",
                         provider: str = "deepseek", min_gap_seconds: int = 300) -> dict | None:
    """Записать замер баланса провайдера.

    min_gap_seconds — не писать чаще, чем раз в столько секунд, если сумма
    не изменилась: иначе каждый просмотр баланса добавлял бы строку.
    Возвращает записанный замер или None, если запись не нужна.
    """
    from datetime import datetime, timedelta, timezone
    with get_session() as db:
        last = db.execute(select(BalanceSnapshot)
                          .where(BalanceSnapshot.provider == provider)
                          .order_by(BalanceSnapshot.created_at.desc()).limit(1)).scalars().first()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if last is not None and abs(float(last.amount) - float(amount)) < 1e-9:
            if (now - last.created_at) < timedelta(seconds=min_gap_seconds):
                return None
        snap = BalanceSnapshot(amount=float(amount), currency=currency, provider=provider)
        db.add(snap)
        db.commit()
        return {"id": snap.id, "amount": snap.amount, "currency": snap.currency,
                "provider": snap.provider, "created_at": snap.created_at.isoformat()}


def balance_history(days: int = 30, provider: str = "deepseek") -> list[dict]:
    """Замеры баланса провайдера за период (по возрастанию времени)."""
    from datetime import datetime, timedelta, timezone
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    with get_session() as db:
        rows = db.execute(select(BalanceSnapshot)
                          .where(BalanceSnapshot.created_at >= since,
                                 BalanceSnapshot.provider == provider)
                          .order_by(BalanceSnapshot.created_at)).scalars().all()
        return [{"amount": r.amount, "currency": r.currency,
                 "provider": r.provider, "created_at": r.created_at.isoformat()}
                for r in rows]


def balance_spent_since(hours: int = 24, provider: str = "deepseek") -> float | None:
    """Сколько потрачено у провайдера: первый минус последний замер.

    None — если замеров меньше двух (считать нечего).
    """
    from datetime import datetime, timedelta, timezone
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
    with get_session() as db:
        rows = db.execute(select(BalanceSnapshot.amount)
                          .where(BalanceSnapshot.created_at >= since,
                                 BalanceSnapshot.provider == provider)
                          .order_by(BalanceSnapshot.created_at)).scalars().all()
    if len(rows) < 2:
        return None
    return round(float(rows[0]) - float(rows[-1]), 4)


def balance_spent_by_day(days: int = 7, provider: str = "deepseek") -> list[dict]:
    """Траты провайдера по дням — для графика. [{date, spent, amount_end}]."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    start = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    with get_session() as db:
        rows = db.execute(select(BalanceSnapshot)
                          .where(BalanceSnapshot.created_at >= start,
                                 BalanceSnapshot.provider == provider)
                          .order_by(BalanceSnapshot.created_at)).scalars().all()
    if not rows:
        return []
    by_day: dict[str, list[float]] = {}
    for r in rows:
        by_day.setdefault(r.created_at.strftime("%Y-%m-%d"), []).append(float(r.amount))
    out: list[dict] = []
    prev_end: float | None = None
    for i in range(days):
        day = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        amounts = by_day.get(day, [])
        if amounts:
            end = amounts[-1]
            # Трата за день: от конца прошлого дня (или начала дня) до конца этого.
            base = prev_end if prev_end is not None else amounts[0]
            spent = round(max(0.0, base - end), 4)
            prev_end = end
        else:
            end = prev_end if prev_end is not None else None
            spent = 0.0
        out.append({"date": day, "spent": spent, "amount_end": end})
    return out


def delete_task(task_id: int) -> dict | None:
    with get_session() as db:
        t = db.get(Task, task_id)
        if t is None:
            return None
        d = _task_dict(t)
        db.delete(t)
        db.commit()
        return d
