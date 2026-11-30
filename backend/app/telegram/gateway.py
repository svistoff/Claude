"""Telegram-шлюз: сообщения владельца идут тому же агенту, что и веб-чат.

- Обычный текст → агент (в текущем проекте, в текущем разговоре).
- Опасные действия → кнопки «Разрешить / Отменить» прямо в Telegram.
- Команды: проекты, новый разговор, стоп, модель, личные задачи и план дня.
Разговоры из Telegram хранятся в той же БД и видны в веб-интерфейсе.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
import uuid
from pathlib import Path

from .. import projects_store, settings_store
from ..agent.loop import run_agent
from ..agent.prompts import SYSTEM_PROMPT
from ..agent.runtime import registry
from ..agent.session import persist_delta
from ..config import get_app_config, get_settings
from ..database import repo
from ..llm import get_provider
from ..mentor.tasks_view import one_line
from ..tools.base import ToolContext
from .client import TelegramClient, redact
from .format import md_to_html, split_markdown

log = logging.getLogger("telegram")

KEY_PROJECT = "tg_project"
KEY_CONVERSATION = "tg_conversation"

TELEGRAM_NOTE = """

Сейчас пользователь пишет тебе через Telegram с телефона. Он не программист.

КАК ОТВЕЧАТЬ:
- как живой человек, простым языком. Не «выполнил инструмент read_file», а
  «посмотрел файл». Никакого технического жаргона: не «endpoint», «регрессия»,
  «коммит», «метод», «инстанс» — говори по-человечески.
- сначала ответ по делу, 1–3 коротких абзаца. Не рапорт о процессе, а результат:
  что выяснил, что сделал, что предлагаешь. Что именно ты делал внутри — не
  пересказывай, если не спросили.
- без таблиц, без длинных списков, без заголовков. Пиши как в мессенджере другу.
- не извиняйся по три раза и не расписывай, как ты старался. Один раз признал —
  и дальше по делу.
- не придумывай номера задач и не выдумывай данные: если чего-то нет в базе,
  так и скажи прямо.

НЕ ЛЕЗЬ НА СЕРВЕР БЕЗ НУЖДЫ (это важно):
- если вопрос можно решить ответом или знанием — просто ответь, не вызывая
  инструментов. «Напомни задачи», «что по работе», «как дела» — это разговор,
  а не задача для терминала.
- не вызывай терминал, чтобы «посмотреть», если об этом не просили. Лишние
  команды пугают: они выглядят как запрос разрешения на что-то опасное.
- если нужен доступ к файлам или серверу — сначала одной фразой скажи, что
  собираешься сделать и зачем, и только потом делай.

ЛИЧНЫЕ ЗАДАЧИ И ОТЧЁТЫ (инструменты tasks и worklog):
- «запиши задачу …» → tasks add. «что в задачах» → tasks list. «сделал #3» → tasks done.
- Человек просто РАССКАЗЫВАЕТ, что сделал («сегодня поправил бота, доделал страницу»,
  «запиши это в итоги дня», «зафиксируй работу», «запиши, что я сделал») → это
  worklog add, по одной записи на каждое дело. Никогда не отвечай на такое списком
  задач: задачи — это планы, а человек говорит о результате.
- «что я сделал за неделю/месяц» / «отчёт шефу» / «итоги» → worklog report
  (days=7 или 30), затем сформулируй отчёт человеческим языком: что сделано,
  какой результат, что мешает. Без технических деталей.
- tasks — это «надо сделать». worklog — «уже сделано» (из него отчёт).
  Закрытие задачи само попадает в журнал, дублировать запись не нужно.

СЕРВЕР И ПРОЕКТЫ:
- Спрашивают про сервер, сайты, боты, «почему не работает» — не гадай: посмотри
  сам через terminal (systemctl, docker ps, df -h, free -h, логи) и ответь
  по-человечески: что случилось, что делать. Это твоя обычная работа.
- Не нужно спрашивать разрешения на чтение (cat, ls, grep, systemctl status,
  df, free, ps, tail): просто смотри и отвечай."""

HELP = """\
Я твой помощник — тот же агент, что на ai.svistoff.ru.
Просто пиши, что нужно: «что я сделал за неделю», «запиши: позвонил бухгалтеру»,
«почему не работает бот».

Работа:
/projects — выбрать проект · /project имя
/new — начать новый разговор
/stop — остановить работу
/model — сменить модель ИИ

Задачи и отчёты:
/tasks — открытые задачи · /done N · /drop N
/plan — план дня
/report — что сделано за неделю
/wlog — журнал выполненной работы

/id — показать chat_id"""

_TOOL_LABELS = {
    "read_file": "📄 читаю {path}",
    "list_files": "📁 смотрю папку {path}",
    "search_files": "🔎 ищу «{query}»",
    "write_file": "✏️ пишу {path}",
    "edit_file": "✏️ правлю {path}",
    "terminal": "💻 {command}",
    "git": "⑂ git",
    "github": "🐙 GitHub",
    "browser": "🌐 браузер: {action}",
    "generate_image": "🎨 рисую",
    "tasks": "📋 задачи",
}


def _tool_label(name: str, args: dict) -> str:
    tpl = _TOOL_LABELS.get(name, f"🔧 {name}")
    try:
        return tpl.format(**{k: str(v)[:60] for k, v in (args or {}).items()})
    except (KeyError, IndexError):
        return tpl.split(" {")[0]


_CMD_MAX_LINES = 6
_CMD_MAX_CHARS = 400

# Что именно человек разрешает — простыми словами вместо технического текста.
# Ключ — начало reason из permissions.classify.
_PLAIN_REASONS = (
    ("git push в защищённую ветку", "Хочет отправить изменения в главную ветку проекта"),
    ("git push", "Хочет отправить изменения в общий репозиторий"),
    ("git reset --hard", "Хочет отменить изменения в файлах проекта"),
    ("Принудительная git-операция", "Хочет принудительно переключить ветку проекта"),
    ("Потенциально опасное действие в браузере", "Хочет нажать на сайте что-то важное"),
    ("Создание Pull Request", "Хочет отправить изменение на проверку в GitHub"),
    ("Потенциально опасная команда", "Хочет выполнить на сервере команду, которая что-то меняет"),
)


def _plain_reason(reason: str) -> str:
    for prefix, plain in _PLAIN_REASONS:
        if reason.startswith(prefix):
            return plain
    return "Хочет сделать то, что может что-то изменить"


def _confirm_text(ev: dict) -> str:
    """Запрос подтверждения по-человечески, без жаргона.

    Команда — компактным блоком кода: у такого блока в Telegram есть кнопка
    «Скопировать». Очень длинная команда обрезается, чтобы сообщение не
    занимало весь экран телефона.
    """
    plain = _plain_reason(str(ev.get("reason") or ""))
    preview = str(ev.get("preview") or "").strip()
    text = f"{plain}. Разрешишь?"
    if preview:
        lines = preview.split("\n")
        cut = len(lines) > _CMD_MAX_LINES or len(preview) > _CMD_MAX_CHARS
        body = "\n".join(lines[:_CMD_MAX_LINES])[:_CMD_MAX_CHARS]
        if cut:
            body += "\n…"
        text += f"\n\n<pre><code>{html.escape(body)}</code></pre>"
    return text


def _media_path(url: str) -> Path | None:
    """Путь к файлу картинки по её URL в API (скриншот браузера или генерация)."""
    try:
        if url.startswith("/api/files/media/"):
            from ..tools.image import media_dir
            sid = url.rsplit("/", 1)[-1]
            return next(iter(media_dir().glob(sid + ".*")), None)
        if url.startswith("/api/browser/screenshot/"):
            from ..browser import screenshots_dir
            p = screenshots_dir() / f"{url.rsplit('/', 1)[-1]}.png"
            return p if p.is_file() else None
    except Exception:  # noqa: BLE001
        return None
    return None


class Gateway:
    def __init__(self, token: str, owner_chat_id: str) -> None:
        self.tg = TelegramClient(token)
        self.owner = str(owner_chat_id or "")
        # Короткий id для кнопок (callback_data ≤ 64 байт) → (conversation_id, call_id).
        self.pending: dict[str, tuple[str, str]] = {}
        self.busy: dict[str, asyncio.Task] = {}
        # Сообщения, пришедшие пока агент занят: обрабатываем по очереди, чтобы
        # ничего не потерять и не писать служебных «ещё работаю».
        self.queue: dict[str, list[str]] = {}

    # --- Цикл опроса -------------------------------------------------------
    async def run(self) -> None:
        offset = None
        while True:
            try:
                updates = await self.tg.get_updates(offset)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — сеть: просто повторяем
                # redact() — защита в глубину: в тексте ошибки не должно быть токена.
                log.warning("getUpdates: %s", redact(exc))
                await asyncio.sleep(5)
                continue
            for upd in updates:
                offset = upd["update_id"] + 1
                try:
                    await self.handle_update(upd)
                except Exception:  # noqa: BLE001 — одна ошибка не роняет шлюз
                    log.exception("ошибка обработки update")

    async def handle_update(self, upd: dict) -> None:
        if "callback_query" in upd:
            await self.handle_callback(upd["callback_query"])
        elif "message" in upd:
            await self.handle_message(upd["message"])

    # --- Сообщения ---------------------------------------------------------
    async def handle_message(self, msg: dict) -> None:
        chat_id = str(msg.get("chat", {}).get("id", ""))
        if not chat_id:
            return
        if not self.owner:
            await self.tg.send(chat_id, f"Твой chat_id: {chat_id}\nВпиши в /opt/ai-agent/.env строку "
                               f"TELEGRAM_CHAT_ID={chat_id} и перезапусти ai-agent.")
            return
        if chat_id != self.owner:
            await self.tg.send(chat_id, "Это личный помощник, он отвечает только владельцу.")
            return
        text = (msg.get("text") or msg.get("caption") or "").strip()
        if not text:
            await self.tg.send(chat_id, "Пока понимаю только текст.")
            return
        if text.startswith("/"):
            cmd, _, rest = text.partition(" ")
            await self.command(chat_id, cmd.split("@")[0].lower(), rest.strip())
            return
        # Простые просьбы («что в задачах», «напомни задачи на завтра») отвечаем
        # сразу из базы — незачем поднимать агента и лезть в терминал.
        quick = self.quick_reply(text)
        if quick is not None:
            # Важно: даже короткий ответ сохраняем в историю разговора, иначе
            # бот «не помнит», что человек писал (раньше такие сообщения
            # пропадали из истории совсем).
            self._remember(text, quick)
            await self.send_markdown(chat_id, quick)
            return
        await self.start_agent(chat_id, text, msg.get("message_id"))

    def _remember(self, user_text: str, bot_text: str) -> None:
        """Записать пару «вопрос — ответ» в текущий разговор (как у агента)."""
        try:
            project = self.current_project() or ""
            conv_id = self._conversation(project or "telegram", user_text)
            repo.add_message(conv_id, "user", user_text)
            repo.add_message(conv_id, "assistant", bot_text)
        except Exception:  # noqa: BLE001 — память не должна ломать ответ
            log.exception("не удалось сохранить быстрый ответ в историю")

    # --- Быстрые ответы без агента -----------------------------------------
    # Явные просьбы показать список задач. Только они перехватываются: раньше
    # хватало слова «задач» в любом сообщении, и фраза «сегодня делаю новую
    # задачу… запиши это в итоги дня» получала в ответ список из 23 задач
    # вместо записи в журнал.
    _ASK_START = re.compile(
        r"^\s*(?:ну|слушай|давай|мне|дай|выведи|напомни(?:ть)?|покажи|показать|"
        r"список|что|чё|че|какие|сколько|мои|все|всё)\b", re.I)
    _TASK_WORD = re.compile(r"(задач\w*|таск\w*|tasks|todo|to-do|план\w*)", re.I)
    # Признаки того, что человек рассказывает о СДЕЛАННОМ, а не спрашивает.
    _REPORT_HINT = re.compile(
        r"(сделал|сделала|поправил|починил|доделал|написал|отправил|закончил|залил|"
        r"обновил|добавил|создал|настроил|перенёс|перенес|записал|выгрузил|закрыл|"
        r"итог|отчёт|отчет|журнал работы)", re.I)

    def quick_reply(self, text: str) -> str | None:
        """Ответ на простой вопрос своими словами, без запуска модели.

        Задачи — самый частый вопрос, и раньше на него отвечала модель, которая
        вместо ответа могла пойти смотреть сервер. Теперь — сразу из базы.
        Возвращает None, если это не простой вопрос (тогда работает агент).
        """
        low = (text or "").lower().strip()
        if not low:
            return None

        # Закрытие задачи — только по явному номеру «#12». Проверяем раньше
        # остальных правил: «сделал #3» — это команда, а не рассказ.
        # Без «#» («сделал 3 страницы») номером не считаем — иначе закрылась
        # бы чужая задача.
        closed = re.search(r"(?:сделал|сделала|закрыл|закрыта|выполнил|готово)\D{0,10}#(\d{1,6})", low)
        if closed:
            t = repo.complete_task(int(closed.group(1)))
            if t is None:
                return (f"Открытой задачи #{closed.group(1)} нет. "
                        f"Скажи «задачи» — покажу список.")
            return (f"Закрыл: {one_line(t, with_id=False)}\n"
                    f"Осталось открытых: {len(repo.open_tasks())}")

        # Рассказ о работе / просьба записать итог — это не «быстрый ответ»:
        # отдаём агенту, он запишет в журнал (worklog) и ответит по-человечески.
        if self._REPORT_HINT.search(low):
            return None

        # Добавление задачи — пусть решает агент: нужно вычленить текст.
        if any(w in low for w in ("запиши задачу", "добавь задачу", "поставь задачу",
                                  "новая задача", "напомни сделать", "не забудь")):
            return None

        # «Отчёт», «журнал» — формулирует модель, это не быстрый ответ.
        if any(w in low for w in ("что я сделал", "отчёт за", "отчет за", "журнал работы")):
            return None

        # Просит показать список задач, только если это явная просьба:
        # либо начинается с вопросительного/побудительного слова, либо вся
        # фраза короткая («задачи», «tasks», «план на завтра»).
        # Фраза «делаю новую задачу: страница розыгрыша» — не просьба, её
        # отдаём агенту, иначе бот отвечает списком вместо дела.
        asks_tasks = bool(self._TASK_WORD.search(low)) and (
            bool(self._ASK_START.match(low)) or len(low) <= 25)
        if asks_tasks:
            tasks = repo.open_tasks()
            when = ("на завтра" if "завтра" in low
                    else "на сегодня" if "сегодня" in low else "")
            if not tasks:
                return "Открытых задач нет. Скажи «запиши задачу …» — добавлю."
            head = f"Открытые задачи{(' ' + when) if when else ''} — {len(tasks)}:"
            lines = [head, ""]
            # Одна задача — одна строка: название и последний статус.
            for t in tasks:
                lines.append("• " + one_line(t))
            lines += ["", "Сделал что-то — скажи «сделал #номер». Прогресс — «по #2 скелеты готовы»."]
            return "\n".join(lines)
        return None

    async def command(self, chat_id: str, cmd: str, rest: str) -> None:
        if cmd in ("/start", "/help"):
            await self.tg.send(chat_id, HELP)
        elif cmd == "/id":
            await self.tg.send(chat_id, f"chat_id: {chat_id}")
        elif cmd == "/projects":
            await self.cmd_projects(chat_id)
        elif cmd == "/project":
            await self.set_project(chat_id, rest)
        elif cmd == "/new":
            repo.set_setting(KEY_CONVERSATION, "")
            await self.tg.send(chat_id, f"🆕 Новый разговор. Проект: {self.current_project() or '—'}")
        elif cmd == "/stop":
            conv = repo.get_setting(KEY_CONVERSATION) or ""
            ok = registry.stop(conv) if conv else False
            await self.tg.send(chat_id, "⏹ Останавливаю." if ok else "Сейчас ничего не выполняется.")
        elif cmd == "/model":
            await self.cmd_model(chat_id)
        elif cmd == "/tasks":
            tasks = repo.open_tasks()
            await self.tg.send(chat_id, ("Открытые задачи:\n" + "\n".join(
                "• " + one_line(t) for t in tasks) + "\n\nСделал — /done N · план — /plan")
                if tasks else "Открытых задач нет. Просто напиши: «запиши задачу …»")
        elif cmd == "/report":
            await self.cmd_report(chat_id, rest)
        elif cmd == "/wlog":
            days = rest.strip() or "7"
            n = int(days) if days.isdigit() else 7
            await self.cmd_wlog(chat_id, n)
        elif cmd in ("/done", "/drop"):
            await self.cmd_close_task(chat_id, rest, cmd == "/done")
        elif cmd == "/plan":
            await self.tg.typing(chat_id)
            from ..mentor import advisor
            try:
                plan = await advisor.plan_day()
            except Exception as exc:  # noqa: BLE001
                plan = f"⚠ Не смог составить план: {exc}"
            await self.send_markdown(chat_id, plan)
        else:
            await self.tg.send(chat_id, "Не знаю такой команды. /help — список.")

    async def cmd_close_task(self, chat_id: str, rest: str, done: bool) -> None:
        num = rest.lstrip("#").strip()
        if not num.isdigit():
            await self.tg.send(chat_id, f"Формат: {'/done' if done else '/drop'} номер (номера — в /tasks)")
            return
        t = repo.complete_task(int(num)) if done else repo.delete_task(int(num))
        if t is None:
            await self.tg.send(chat_id, f"Открытой задачи #{num} нет. /tasks — список.")
            return
        mark = "Сделал" if done else "Убрал"
        await self.tg.send(chat_id, f"{mark}: {one_line(t, with_id=False)}\n"
                                    f"Осталось открытых: {len(repo.open_tasks())}")

    # --- Отчёты о работе ---------------------------------------------------
    async def cmd_wlog(self, chat_id: str, days: int) -> None:
        """Список записей журнала за период — «что уже сделано»."""
        from datetime import datetime, timedelta, timezone
        since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
        entries = repo.work_since(since)
        if not entries:
            await self.tg.send(chat_id, f"За последние {days} дн. записей о работе нет. "
                                        f"Скажи «запиши: сделал …» — запишу.")
            return
        by_day: dict[str, list[str]] = {}
        for e in entries:
            by_day.setdefault(e["created_at"][:10], []).append(e["text"])
        lines = [f"Записал за {days} дн. ({len(entries)} шт.):"]
        for day in sorted(by_day):
            lines.append(f"\n{day}")
            lines.extend(f"— {t}" for t in by_day[day])
        await self.send_markdown(chat_id, "\n".join(lines))

    async def cmd_report(self, chat_id: str, rest: str) -> None:
        """Отчёт о проделанной работе: /report [дней] — по умолчанию 7."""
        arg = rest.strip()
        days = int(arg) if arg.isdigit() else 7
        from datetime import datetime, timedelta, timezone
        since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
        entries = repo.work_since(since)
        if not entries:
            await self.tg.send(chat_id, f"За последние {days} дн. в журнале пусто — "
                                        f"отчёт собрать не из чего. Скажи «запиши: сделал …», "
                                        f"я добавлю.")
            return

        await self.tg.typing(chat_id)
        material = "\n".join(f"- {e['created_at'][:10]}: {e['text']}" for e in entries)
        open_tasks = repo.open_tasks()
        pending = "\n".join("- " + one_line(t) for t in open_tasks[:12])
        prompt = (
            f"Составь отчёт о работе за {days} дней для шефа.\n"
            f"Пиши простым человеческим языком, как будто рассказываешь коллеге. "
            f"Никакого технического жаргона, без таблиц и заголовков.\n"
            f"Структура: сначала 2–4 главных результата обычными фразами; затем "
            f"остальное короткими пунктами по дням; в конце — что в работе сейчас "
            f"и что мешает. Не выдумывай того, чего нет в списке.\n\n"
            f"Что сделано:\n{material}\n"
            + (f"\nЧто ещё в работе:\n{pending}\n" if pending else "")
        )
        try:
            provider = get_provider()
            chunks: list[str] = []
            async for ev in provider.stream([
                {"role": "system", "content": "Ты помощник, который пишет короткие отчёты о работе простым языком."},
                {"role": "user", "content": prompt},
            ], tools=None):
                if ev.get("type") == "text":
                    chunks.append(ev.get("delta", ""))
                elif ev.get("type") == "error":
                    raise RuntimeError(ev.get("message", "LLM error"))
            text = "".join(chunks).strip()
        except Exception as exc:  # noqa: BLE001
            log.exception("не смог собрать отчёт")
            text = ""
            await self.tg.send(chat_id, f"Не смог сформулировать отчёт: {redact(exc)}")
        if text:
            await self.send_markdown(chat_id, text)

    # --- Проекты и модель --------------------------------------------------
    def current_project(self) -> str | None:
        available = [p["name"] for p in projects_store.all_projects() if p["available"]]
        saved = repo.get_setting(KEY_PROJECT)
        if saved in available:
            return saved
        return available[0] if available else None

    async def cmd_projects(self, chat_id: str) -> None:
        projects = [p for p in projects_store.all_projects() if p["available"]]
        if not projects:
            await self.tg.send(chat_id, "Нет доступных проектов. Добавь их на ai.svistoff.ru (📁).")
            return
        cur = self.current_project()
        buttons = [[(("✓ " if p["name"] == cur else "") + p["name"], f"p:{i}")]
                   for i, p in enumerate(projects)]
        await self.tg.send(chat_id, f"Текущий проект: {cur}\nВыбери другой:", buttons=buttons)

    async def set_project(self, chat_id: str, name: str) -> None:
        names = [p["name"] for p in projects_store.all_projects() if p["available"]]
        if name not in names:
            await self.tg.send(chat_id, "Такого проекта нет. /projects — список.")
            return
        repo.set_setting(KEY_PROJECT, name)
        repo.set_setting(KEY_CONVERSATION, "")  # новый проект — новый разговор
        await self.tg.send(chat_id, f"📂 Проект: {name}. Начинаю новый разговор.")

    async def cmd_model(self, chat_id: str) -> None:
        models = settings_store.available_models_detailed()
        cur = settings_store.current_model()
        buttons = [[(("✓ " if m["id"] == cur else "") + m.get("label", m["id"]), f"m:{i}")]
                   for i, m in enumerate(models)]
        await self.tg.send(chat_id, f"Модель сейчас: {cur}\nДругие появятся, если добавить ключ "
                           "OpenRouter/OpenAI в .env.", buttons=buttons)

    # --- Кнопки ------------------------------------------------------------
    async def handle_callback(self, cq: dict) -> None:
        chat_id = str(cq.get("message", {}).get("chat", {}).get("id", ""))
        data = cq.get("data", "")
        if chat_id != self.owner:
            await self.tg.answer_callback(cq["id"], "Нет доступа")
            return
        kind, _, arg = data.partition(":")
        if kind == "c":  # подтверждение действия агента
            short, _, verdict = arg.partition(":")
            target = self.pending.pop(short, None)
            ok = bool(target) and registry.confirm(target[0], target[1], verdict == "1")
            note = ("✅ Разрешено" if verdict == "1" else "✖ Отменено") if ok else "Уже неактуально"
            await self.tg.answer_callback(cq["id"], note)
            mid = cq.get("message", {}).get("message_id")
            if mid:
                await self.tg.edit(chat_id, mid, (cq["message"].get("text") or "") + f"\n\n{note}")
        elif kind == "p":
            projects = [p for p in projects_store.all_projects() if p["available"]]
            await self.tg.answer_callback(cq["id"])
            if arg.isdigit() and int(arg) < len(projects):
                await self.set_project(chat_id, projects[int(arg)]["name"])
        elif kind == "m":
            models = settings_store.available_models_detailed()
            await self.tg.answer_callback(cq["id"])
            if arg.isdigit() and int(arg) < len(models):
                try:
                    settings_store.set_model(models[int(arg)]["id"])
                    await self.tg.send(chat_id, f"🧠 Модель: {models[int(arg)].get('label')}")
                except ValueError as exc:
                    await self.tg.send(chat_id, str(exc))
        else:
            await self.tg.answer_callback(cq["id"])

    # --- Запуск агента -----------------------------------------------------
    async def start_agent(self, chat_id: str, text: str, message_id: int | None = None) -> None:
        running = self.busy.get(chat_id)
        if running and not running.done():
            # Никаких служебных сообщений. Ставим «песочные часы» на сообщение
            # пользователя и держим его в очереди — ответит, когда освободится.
            if message_id:
                await self.tg.react(chat_id, message_id, "\u23f3")
            self.queue.setdefault(chat_id, []).append(text)
            return
        # Отдельной задачей: цикл опроса должен принимать нажатия кнопок, пока агент ждёт.
        self.busy[chat_id] = asyncio.create_task(self.run_agent_turn(chat_id, text))

    def _conversation(self, project: str, text: str) -> str:
        conv_id = repo.get_setting(KEY_CONVERSATION) or ""
        conv = repo.get_conversation(conv_id) if conv_id else None
        if conv is None or conv["project"] != project:
            conv_id = repo.create_conversation(project, "📱 " + text[:57])
            repo.set_setting(KEY_CONVERSATION, conv_id)
        return conv_id

    async def run_agent_turn(self, chat_id: str, text: str) -> None:
        project = self.current_project()
        if project is None:
            await self.tg.send(chat_id, "Нет доступных проектов. Добавь их на ai.svistoff.ru (📁).")
            return
        root = projects_store.project_root(project)
        config = get_app_config()
        conv_id = self._conversation(project, text)
        repo.add_message(conv_id, "user", text)
        messages = [{"role": "system", "content": SYSTEM_PROMPT + TELEGRAM_NOTE},
                    *repo.get_history_for_llm(conv_id)]
        preloaded = len(messages)
        run = registry.create(conv_id)
        ctx = ToolContext(project_name=project, project_root=root, config=config, run=run)

        # Никаких сообщений «Думаю… / Шаг N» — пользователь просил просто ответ.
        # Пока агент работает, Telegram показывает нативный индикатор «печатает…».
        last_typing = 0.0
        final = ""
        tool_meta: dict[str, dict] = {}
        status_id = None
        try:
            await self.tg.typing(chat_id)
            last_typing = time.monotonic()
            async for ev in run_agent(run=run, provider=get_provider(), ctx=ctx,
                                      history=messages, config=config):
                t = ev.get("type")
                # Индикатор «печатает…» живёт в Telegram ~5 с — обновляем его,
                # пока идёт работа. Это не сообщение в чате, а статус у имени бота.
                if time.monotonic() - last_typing > 4:
                    last_typing = time.monotonic()
                    await self.tg.typing(chat_id)
                elif t == "tool_result":
                    tool_meta[ev["id"]] = {"ok": ev["ok"], "summary": ev["summary"], "name": ev["name"]}
                    url = (ev.get("extra") or {}).get("screenshot_url")
                    path = _media_path(url) if url else None
                    if path:
                        await self.tg.send_photo(chat_id, path)
                elif t == "confirm_required":
                    short = uuid.uuid4().hex[:10]
                    self.pending[short] = (conv_id, ev["id"])
                    await self.tg.send(
                        chat_id, _confirm_text(ev), html=True,
                        buttons=[[("Разрешить", f"c:{short}:1"), ("Отменить", f"c:{short}:0")]])
                elif t == "final":
                    final = ev.get("content", "")
                elif t == "error":
                    await self.tg.send(chat_id, "Не получилось: " + ev.get("message", "ошибка"))
                elif t == "limit":
                    await self.tg.send(chat_id, "Пока остановился — напиши «продолжай», и я продолжу.")
                elif t == "stopped":
                    await self.tg.send(chat_id, "Остановил.")
        except Exception as exc:  # noqa: BLE001
            log.exception("ошибка запуска агента")
            await self.tg.send(chat_id, f"Сломалось: {redact(exc)}")
        finally:
            persist_delta(conv_id, messages, preloaded, tool_meta)
            registry.finish(conv_id, run)
        if final.strip():
            await self.send_markdown(chat_id, final)
        # Если, пока агент работал, пришли ещё сообщения — отвечаем на них.
        pending = self.queue.get(chat_id) or []
        if pending:
            nxt = pending.pop(0)
            if not pending:
                self.queue.pop(chat_id, None)
            self.busy[chat_id] = asyncio.create_task(self.run_agent_turn(chat_id, nxt))

    async def send_markdown(self, chat_id: str, text: str) -> None:
        for chunk in split_markdown(text):
            if chunk.strip():
                await self.tg.send(chat_id, md_to_html(chunk), html=True)


# --- Жизненный цикл (вызывается из lifespan приложения) ------------------------

_task: asyncio.Task | None = None
_gateway: Gateway | None = None


def start() -> None:
    global _task, _gateway
    s = get_settings()
    if not s.telegram_bot_token or (_task and not _task.done()):
        return
    _gateway = Gateway(s.telegram_bot_token, s.telegram_chat_id)
    _task = asyncio.create_task(_gateway.run())


async def stop() -> None:
    global _task, _gateway
    if _task:
        _task.cancel()
        _task = None
    if _gateway:
        await _gateway.tg.close()
        _gateway = None
