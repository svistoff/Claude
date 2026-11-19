"""Одна задача — одна короткая строка: название и последний статус.

Раньше задача копила историю заметок в названии («— написана статья — 16 ноября
— накидал скелеты — завтра продолжить»), и «Итог дня» превращался в простыню.
Здесь проверяем разбор такой записи и формат вывода.
"""

from __future__ import annotations

from app.database import repo
from app.mentor import tasks_view
from app.tools.tasks import tasks_tool
from app.tools.base import ToolContext
from app.config import AppConfig

LONG = ("Доделать журнал ЕКБ ГИД: найти иллюстрации к 3 готовым статьям — написана ещё "
        "одна статья — 16 ноября — максимальный упор на статьи — накидал скелеты ещё "
        "многих статей — завтра 18 ноября продолжить и доделать; напоминать дальше "
        "[приоритет: urgent]")


def test_split_task_keeps_title_and_last_status():
    title, status, priority = tasks_view.split_task(LONG)
    assert title.startswith("Доделать журнал ЕКБ ГИД")
    assert "скелеты" in status or "завтра 18 ноября" in status
    assert "написана ещё одна статья" not in status      # промежуточный результат не берём
    assert priority == "urgent"
    assert "[" not in status and "приоритет" not in status


def test_reminder_notes_are_not_a_status():
    title, status, _ = tasks_view.split_task(
        "Попробовать связку ChatGPT + HeyGen — напоминать 1–2 раза в неделю "
        "— напомнить через месяц — напоминать 1 раз в 2 недели")
    assert title.startswith("Попробовать")
    assert status == ""                                  # прогресса нет — и не выдумываем


def test_one_line_always_single_line_and_short():
    for text in (LONG, "Короткая задача", "Очень длинная задача " + "слово " * 60):
        line = tasks_view.one_line({"id": 2, "text": text, "note": "", "done": False})
        assert "\n" not in line
        assert len(line) < 180, line


def test_note_overrides_parsed_status():
    task = {"id": 2, "text": "Журнал ЕКБ ГИД: старые заметки — что-то там",
            "note": "скелеты готовы, доделать картинки", "done": False}
    line = tasks_view.one_line(task)
    assert line == "#2 Журнал ЕКБ ГИД — скелеты готовы, доделать картинки"


def test_note_tool_does_not_grow_title():
    """Прогресс пишется в note: название задачи не разрастается."""
    t = repo.add_task("Доделать журнал ЕКБ ГИД")
    try:
        ctx = ToolContext(project_name=None, project_root=None, config=AppConfig())
        tasks_tool(ctx, "note", text="накидал скелеты статей", task_id=t["id"])
        tasks_tool(ctx, "note", text="скелеты готовы, доделать картинки", task_id=t["id"])
        fresh = next(x for x in repo.open_tasks() if x["id"] == t["id"])
        assert fresh["text"] == "Доделать журнал ЕКБ ГИД"        # история не копится
        assert fresh["note"] == "скелеты готовы, доделать картинки"  # только последний статус
        listed = tasks_tool(ctx, "list").content
        assert "скелеты готовы" in listed and "накидал скелеты" not in listed
    finally:
        repo.delete_task(t["id"])


def test_fit_cuts_by_lines():
    text = "\n".join("строка " + str(i) for i in range(2000))
    assert len(tasks_view.fit(text, 500)) <= 520
    assert tasks_view.fit(text, 500).endswith("…")
