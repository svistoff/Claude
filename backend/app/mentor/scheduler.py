"""Фоновый планировщик напоминаний (лёгкий asyncio-цикл, без доп. зависимостей).

Раз в ~30 секунд проверяет напоминания: если локальное время совпало с заданным
и сегодня ещё не отправляли — генерирует совет и шлёт в Telegram. Рассчитан на
один рабочий процесс uvicorn (в systemd так и есть).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from ..config import get_app_config
from ..database import repo
from . import advisor, telegram
from . import tasks_view

_task: asyncio.Task | None = None


def _local_now() -> datetime:
    offset = get_app_config().mentor.tz_offset_hours
    return datetime.now(timezone.utc) + timedelta(hours=offset)


async def _fire(reminder: dict, today: str) -> None:
    """Сгенерировать совет и отправить. Помечает отправку до send, чтобы при
    ошибке не спамить повторными попытками в тот же день."""
    repo.mark_reminder_sent(reminder["id"], today)
    try:
        advice = await advisor.generate_advice(reminder.get("project"), reminder.get("goal", ""))
    except Exception as exc:  # noqa: BLE001
        advice = f"(не удалось сгенерировать совет: {exc})"
    ok, err = await asyncio.to_thread(telegram.send_message, advice, True)
    repo.add_reminder_log(reminder["id"], reminder.get("project"),
                          advice if ok else f"{advice}\n\n[не отправлено: {err}]", ok)


async def tick() -> None:
    cfg = get_app_config().mentor
    if not cfg.enabled or not telegram.configured():
        return
    now = _local_now()
    hhmm = now.strftime("%H:%M")
    today = now.strftime("%Y-%m-%d")
    is_weekend = now.weekday() >= 5
    for r in repo.list_reminders():
        if not r["enabled"] or r["time_local"] != hhmm or r["last_sent_date"] == today:
            continue
        if r["weekdays_only"] and is_weekend:
            continue
        await _fire(r, today)

    # Утро: план дня по личным задачам (если они есть).
    if hhmm == cfg.plan_time and repo.get_setting("mentor_plan_date") != today:
        repo.set_setting("mentor_plan_date", today)
        if repo.open_tasks():
            try:
                plan = await advisor.plan_day()
            except Exception as exc:  # noqa: BLE001
                plan = f"⚠ Не смог составить план: {exc}"
            await asyncio.to_thread(telegram.send_message, plan, True)

    # Вечер: итог дня — что сделано, что осталось.
    if hhmm == cfg.evening_time and repo.get_setting("mentor_evening_date") != today:
        repo.set_setting("mentor_evening_date", today)
        summary = evening_summary(now)
        if summary:
            await asyncio.to_thread(telegram.send_message, summary)


def evening_summary(now_local: datetime) -> str:
    """Итог дня: одна задача — одна строка, у каждой только последний статус.

    Раньше задачи склеивались через «; » вместе со всей историей заметок, и
    сообщение превращалось в сплошную простыню («— написана статья — 16 ноября
    — накидал скелеты — завтра продолжить»). Теперь берём название и ПОСЛЕДНЮЮ
    заметку: «#2 Журнал ЕКБ ГИД — накидал скелеты, доделать иллюстрации».
    """
    offset = get_app_config().mentor.tz_offset_hours
    day_start_utc = (now_local.replace(hour=0, minute=0, second=0, microsecond=0)
                     - timedelta(hours=offset)).replace(tzinfo=None)
    done = repo.done_tasks_since(day_start_utc)
    left = repo.open_tasks()
    if not done and not left:
        return ""

    lines = [f"🌙 Итог дня · {tasks_view.date_label(now_local)}"]
    if done:
        lines += ["", f"✅ Сделано — {len(done)}"]
        lines += [f"• {tasks_view.one_line(t, with_id=False)}" for t in done]
    if left:
        lines += ["", f"📋 В работе — {len(left)}"]
        lines += [f"• {tasks_view.one_line(t)}" for t in left]
        lines += ["", "Закрыл — /done N. Утром разложу по приоритетам."]
    return tasks_view.fit("\n".join(lines))


async def _loop() -> None:
    while True:
        try:
            await tick()
        except Exception:  # noqa: BLE001 — планировщик не должен падать
            pass
        await asyncio.sleep(30)


def start() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_loop())


def stop() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        _task = None
