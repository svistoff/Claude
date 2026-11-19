"""Одна задача — одна короткая строка: название + последний статус.

Задача хранится как «название — заметка — заметка …»: агент и импорт из старого
бота дописывали прогресс в тот же текст. К вечеру в задаче набегает история за
неделю, и в «Итоге дня» она превращается в сплошную простыню:

    #2 Доделать журнал ЕКБ ГИД: найти иллюстрации — написана ещё одна статья —
    16 ноября — максимальный упор на статьи — накидал скелеты — завтра 18 ноября
    продолжить [приоритет: urgent]

Человеку нужен только последний статус, и каждая задача — отдельной строкой:

    #2 Журнал ЕКБ ГИД — накидал скелеты, доделать иллюстрации

Этот модуль разбирает такую запись: отделяет название от статуса, вытаскивает
метки вида «[приоритет: urgent]» и режет длинное по границе слова.
"""

from __future__ import annotations

import re
from typing import Any

# Разделители, которыми дописывали заметки: « — », « – », « -- », «; ».
_SEPARATORS = re.compile(r"\s+[—–]\s+|\s+--\s+|\s*;\s+")
# Служебные метки в квадратных скобках: «[приоритет: urgent, отложено до …]».
_TAG = re.compile(r"\[([^\[\]]{1,120})\]")
_PRIORITY = re.compile(r"приоритет\s*:\s*([\wА-Яа-яЁё]+)")
# Заметки-напоминания и условия — это не статус работы, в отчёте они не нужны.
_REMINDER_NOTE = re.compile(r"^(напомн|напомина|отложен|перенест|приоритет|дедлайн|"
                            r"примерно|если\b|иначе\b|после\b|через\b)", re.I)
# Признаки «что уже сделано» — такие заметки информативнее всего в итоге.
_PROGRESS_NOTE = re.compile(
    r"(сдела|написа|накида|готов|отправ|залит|почин|исправ|провёл|провел|работал|"
    r"додела|созда|настро|перен|в процессе|закрыт|получен|куплен|активирова|"
    r"опубликова|загруж|сгенерирова|сдал|выложил|дописал)", re.I)

URGENT = {"urgent", "срочно", "высокий", "high", "p1"}
LATER = {"later", "низкий", "low", "потом", "p3"}

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря"]


def split_task(text: str) -> tuple[str, str, str]:
    """«название — заметка — заметка [приоритет: urgent]» → (название, статус, приоритет).

    Статус — последняя содержательная заметка (заметки-напоминания пропускаем):
    именно она описывает, где задача сейчас. Если заметок нет, статус пустой.
    """
    raw = " ".join((text or "").split())

    priority = ""
    for tag in _TAG.findall(raw):
        found = _PRIORITY.search(tag)
        if found:
            priority = found.group(1).lower()
            raw = raw.replace(f"[{tag}]", " ")
    raw = re.sub(r"\s{2,}", " ", raw).strip(" ;,.")

    parts = [p.strip(" ;,") for p in _SEPARATORS.split(raw)]
    parts = [p for p in parts if p]
    if not parts:
        return "", "", priority

    title, notes = parts[0], parts[1:]
    status = ""
    fallback = ""
    for note in reversed(notes):
        if _REMINDER_NOTE.match(note):
            continue
        if not fallback:
            fallback = note
        if _PROGRESS_NOTE.search(note):
            status = note          # ближайшая к сегодняшнему дню заметка о работе
            break
    return title, (status or fallback), priority


def _headline(title: str) -> str:
    """Короткий заголовок: «Доделать журнал ЕКБ ГИД: найти иллюстрации…» → до двоеточия."""
    head = title.split(":", 1)[0].strip()
    if 6 <= len(head) < len(title):
        return head
    return title


def _short(text: str, limit: int) -> str:
    """Обрезать по границе слова, чтобы строка не рвалась посреди слова."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—-")
    return (cut or text[:limit].rstrip()) + "…"


def task_parts(task: dict[str, Any]) -> tuple[str, str, str]:
    """Название, актуальный статус и приоритет задачи.

    Отдельное поле note важнее разбора текста: если прогресс записан через
    tasks note, показываем именно его, а не хвост старой записи.
    """
    title, status, priority = split_task(task.get("text", ""))
    note = " ".join((task.get("note") or "").split())
    if note:
        status = note
    if not title:                      # текст был из одних заметок
        title, status = status, ""
    return title, status, priority


def priority_mark(priority: str) -> str:
    if priority in URGENT:
        return " 🔥"
    if priority in LATER:
        return " ⏳"
    return ""


def one_line(task: dict[str, Any], *, title_limit: int = 64, status_limit: int = 80,
             with_id: bool = True) -> str:
    """Задача в одну строку: «#2 Название — последний статус».

    Длинное название и статус режутся, история заметок не разворачивается.
    """
    title, status, priority = task_parts(task)
    head = (f"#{task['id']} " if with_id and task.get("id") is not None else "")
    line = head + _short(_headline(title), title_limit)
    if status:
        line += " — " + _short(status, status_limit)
    return line + priority_mark(priority)


def as_lines(tasks: list[dict[str, Any]], *, with_id: bool = True, **kw) -> list[str]:
    return [one_line(t, with_id=with_id, **kw) for t in tasks]


def date_label(now_local) -> str:
    """«18 ноября» — по локальной дате, без года (он и так известен)."""
    return f"{now_local.day} {MONTHS[now_local.month - 1]}"


def fit(message: str, limit: int = 3900) -> str:
    """Уложить сообщение в лимит Telegram (4096), не разрывая строку посередине."""
    if len(message) <= limit:
        return message
    out: list[str] = []
    total = 0
    for line in message.split("\n"):
        if total + len(line) + 1 > limit:
            out.append("…")
            break
        out.append(line)
        total += len(line) + 1
    return "\n".join(out)
