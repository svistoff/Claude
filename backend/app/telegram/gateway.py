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
from . import balance as ai_balance
from . import widgets as tg_widgets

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
  df, free, ps, tail): просто смотри и отвечай.

МЕНЮ И КОМАНДЫ:
- У человека под полем ввода есть кнопки: они присылают команды (/tasks, /report,
  /plan, /wlog, /projects, /new, /model, /menu). Эти сообщения обрабатываются
  без тебя.
- Если он пишет словами («что у меня по задачам», «покажи задачи») — покажи
  список инструментом tasks (action=list), не запускай терминал и не ищи
  задачи по файлам."""

HELP = """\
Я твой помощник — тот же агент, что на ai.svistoff.ru.
Пиши обычными словами, что нужно: «что я сделал за неделю», «запиши: позвонил
бухгалтеру», «почему не работает бот». Я понимаю смысл, а не отдельные слова.

Меню внизу — быстрый доступ к частому:
Задачи · План · Отчёт · Рулетка · Журнал · Баланс · Проекты · Новый чат

Команды:
/tasks — открытые задачи · /done N · /drop N
/plan — план дня: счётчик и кнопки «Готово / Завтра»
/report [дней] — отчёт о работе + график по дням
/roulette — за что взяться сейчас (выбирает случай)
/balance — остаток на балансе ИИ
/wlog [дней] — журнал выполненной работы
/projects · /project имя — выбор проекта
/new — начать новый разговор · /stop — остановить работу
/model — сменить модель ИИ
/menu — показать кнопки · /hide — убрать кнопки
/id — показать chat_id"""

# Постоянная клавиатура под полем ввода. Кнопка присылает свой текст —
# поэтому здесь лежат готовые команды, а не слова: они обрабатываются сразу,
# без обращения к модели.
MENU_KEYBOARD: list[list[str]] = [
    ["/tasks", "/plan"],
    ["/report", "/roulette"],
    ["/wlog", "/balance"],
    ["/projects", "/new"],
    ["/model", "/menu"],
]

# Список команд для кнопки «/» слева от поля ввода (setMyCommands).
# Telegram: команда — только латиница/цифры/подчёркивание, описание ≤ 256.
BOT_COMMANDS: list[tuple[str, str]] = [
    ("tasks", "Открытые задачи"),
    ("plan", "План дня с кнопками «Готово / Завтра»"),
    ("report", "Отчёт о работе: /report 7 или /report 30"),
    ("roulette", "Рулетка: за что взяться сейчас"),
    ("balance", "Баланс ИИ"),
    ("wlog", "Журнал выполненной работы"),
    ("projects", "Выбрать проект"),
    ("new", "Начать новый разговор"),
    ("stop", "Остановить работу"),
    ("model", "Сменить модель ИИ"),
    ("menu", "Показать кнопки меню"),
    ("hide", "Убрать кнопки меню"),
    ("help", "Что я умею"),
]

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
    """Запрос подтверждения по-человечески, без жаргона и без кода.

    Пользователь не программист: команда ему ничего не говорит, поэтому
    показываем описание последствий обычными словами. Сам код доступен по
    кнопке «Показать команду» — если захочется посмотреть.
    """
    human = str(ev.get("human") or "").strip()
    if human:
        return f"Нужно твоё разрешение.\n\n{html.escape(human)}\n\nРазрешишь?"

    # Запасной вариант: старое поведение (повод + команда блоком).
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


def _command_text(ev: dict) -> str:
    """Текст по кнопке «Показать команду»: что именно будет выполнено."""
    preview = str(ev.get("preview") or "").strip()
    if not preview:
        return "Тут нет отдельной команды — действие выполняется инструментом агента."
    lines = preview.split("\n")
    cut = len(lines) > _CMD_MAX_LINES or len(preview) > _CMD_MAX_CHARS
    body = "\n".join(lines[:_CMD_MAX_LINES])[:_CMD_MAX_CHARS]
    if cut:
        body += "\n…"
    return f"Вот что выполнится:\n\n<pre><code>{html.escape(body)}</code></pre>"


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
        # Тексты «Показать команду» для запросов подтверждения (по тому же short).
        self.commands: dict[str, str] = {}
        # Доступны ли HTML-виджеты (Bot API 10.4). None — ещё не проверяли.
        # Telegram включает виджеты постепенно: если сервер ответил
        # INPUT_MEDIA_WIDGET_NOT_ALLOWED, работаем обычными сообщениями.
        self.widgets_ok: bool | None = None
        # message_id отправленных виджетов: по ним обновляем состояние.
        self.widget_msgs: dict[str, dict] = {}
        self.busy: dict[str, asyncio.Task] = {}
        # Сообщения, пришедшие пока агент занят: обрабатываем по очереди, чтобы
        # ничего не потерять и не писать служебных «ещё работаю».
        self.queue: dict[str, list[str]] = {}

    # --- Цикл опроса -------------------------------------------------------
    async def run(self) -> None:
        # Список команд в меню «/» (кнопка слева от поля ввода). Делается один
        # раз на старте: если не удалось — бот продолжает работать без него.
        try:
            if await self.tg.set_my_commands(BOT_COMMANDS):
                log.info("меню команд Telegram обновлено (%d команд)", len(BOT_COMMANDS))
        except Exception:  # noqa: BLE001 — меню не критично для работы
            log.warning("не удалось обновить меню команд Telegram", exc_info=True)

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
        elif "widget_query" in upd:
            # Запрос из HTML-виджета (Bot API 10.4). Приходит тем же long
            # polling, что и сообщения, — вебхук не нужен.
            await self.handle_widget_query(upd["widget_query"])
        elif "shared_widget_query" in upd:
            # Запрос из пересланного общего виджета: чата нет, отвечаем так же.
            await self.handle_widget_query(upd["shared_widget_query"])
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
        # Всё, что не команда, понимает агент: он видит историю разговора и
        # сам решает, что делать (записать в журнал, показать задачи, залезть
        # на сервер). Никакого перехвата по ключевым словам: раньше из-за него
        # фраза «делаю новую задачу… запиши в итоги» получала список задач.
        # Кнопки меню присылают сюда готовые команды («/tasks»), поэтому они
        # обрабатываются выше и токены модели не тратят.
        await self.start_agent(chat_id, text, msg.get("message_id"))

    async def command(self, chat_id: str, cmd: str, rest: str) -> None:
        if cmd in ("/start", "/help"):
            await self.tg.send(chat_id, HELP, keyboard=MENU_KEYBOARD)
        elif cmd == "/menu":
            await self.tg.send(chat_id, "Кнопки включены. Пиши словами — я пойму.", keyboard=MENU_KEYBOARD)
        elif cmd == "/hide":
            await self.tg.remove_keyboard(chat_id, "Кнопки убраны. Вернуть — /menu.")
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
        elif cmd == "/roulette":
            await self.cmd_roulette(chat_id)
        elif cmd == "/balance":
            await self.cmd_balance(chat_id)
        elif cmd == "/wlog":
            days = rest.strip() or "7"
            n = int(days) if days.isdigit() else 7
            await self.cmd_wlog(chat_id, n)
        elif cmd in ("/done", "/drop"):
            await self.cmd_close_task(chat_id, rest, cmd == "/done")
        elif cmd == "/plan":
            await self.cmd_plan(chat_id)
        else:
            await self.tg.send(chat_id, "Не знаю такой команды. /help — список.")

    # --- План дня: виджет со счётчиком и кнопками ---------------------------
    async def cmd_plan(self, chat_id: str) -> None:
        """План дня: текст от наставника + виджет с кнопками на задачах."""
        await self.tg.typing(chat_id)
        tasks = repo.open_tasks()
        plan_text = ""
        if tasks:
            from ..mentor import advisor
            try:
                plan_text = await advisor.plan_day()
            except Exception as exc:  # noqa: BLE001
                plan_text = f"Не смог составить план: {exc}"

        if not tasks:
            await self.tg.send(chat_id, "Открытых задач нет — на сегодня план пуст. "
                                        "Скажи «запиши задачу …» — добавлю.")
            return

        # Текстовая версия — запасной вариант и одновременно подробности.
        lines = [f"План на сегодня — {len(tasks)} задач:"]
        for t in tasks[:tg_widgets.PLAN_ROWS]:
            lines.append(f"• #{t['id']} {one_line(t, with_id=False)}")
        if len(tasks) > tg_widgets.PLAN_ROWS:
            lines.append(f"…и ещё {len(tasks) - tg_widgets.PLAN_ROWS} — /tasks")
        lines.append("Закрыть: «сделал #N» или кнопкой под сообщением.")
        fallback = (plan_text + "\n\n" if plan_text else "") + "\n".join(lines)

        sent = await self.send_widget(
            chat_id, tg_widgets.plan_widget(tasks, total=len(tasks)),
            caption=f"План на сегодня — {len(tasks)} задач",
            fallback_text=fallback, key="plan",
        )
        # Подробный план от наставника всё равно полезен — пришли отдельно.
        if sent and plan_text:
            await self.send_markdown(chat_id, plan_text)

    # --- Рулетка: за что взяться -------------------------------------------
    async def cmd_roulette(self, chat_id: str) -> None:
        tasks = repo.open_tasks()
        if not tasks:
            await self.tg.send(chat_id, "Открытых задач нет — крутить нечего. "
                                        "Скажи «запиши задачу …».")
            return
        fallback = ("Выбирать не надо — вот случайная задача:\n\n"
                    f"#{tasks[0]['id']} {one_line(tasks[0], with_id=False)}\n\n"
                    "Не нравится — /roulette ещё раз.")
        await self.send_widget(
            chat_id, tg_widgets.roulette_widget(tasks),
            caption="Рулетка: за что взяться сейчас",
            fallback_text=fallback, key="roulette",
        )

    # --- Тикер баланса ИИ ---------------------------------------------------
    async def cmd_balance(self, chat_id: str) -> None:
        """Балансы по провайдерам (DeepSeek и OpenRouter отдельно) + траты."""
        data = await asyncio.to_thread(ai_balance.with_dynamics)
        await self.send_widget(
            chat_id, tg_widgets.balance_widget(data),
            caption="Балансы ИИ: DeepSeek и OpenRouter",
            fallback_text=ai_balance.as_text(data), key="balance",
        )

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

        # График по неделе — отдельным виджетом (или текстом, если виджеты
        # ещё не включены для бота).
        bars = self._week_bars(days)
        if bars:
            counts = ", ".join(f"{d['label']} {d['count']}" for d in bars)
            await self.send_widget(
                chat_id, tg_widgets.week_bars_widget(bars),
                caption=f"Сделано за {days} дн.",
                fallback_text="По дням: " + counts, key="week")
        return

    @staticmethod
    def _week_bars(days: int) -> list[dict]:
        """Сколько дел закрыто по дням — для графика в отчёте.

        Считаем реальные закрытия задач (аналог work_log с source='task')
        плюс ручные записи журнала, по 7 последним дням.
        """
        from datetime import datetime, timedelta, timezone

        from ..database import get_session
        from ..database.models import WorkLog
        from sqlalchemy import select

        names = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
        with get_session() as db:
            rows = db.execute(select(WorkLog.created_at)
                              .where(WorkLog.created_at >= start)).scalars().all()
        by_day: dict[str, int] = {}
        for dt in rows:
            key = dt.strftime("%Y-%m-%d")
            by_day[key] = by_day.get(key, 0) + 1
        out: list[dict] = []
        for i in range(7):
            day = start + timedelta(days=i)
            key = day.strftime("%Y-%m-%d")
            out.append({"label": names[day.weekday()], "date": key,
                        "count": by_day.get(key, 0)})
        return out if any(d["count"] for d in out) else []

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
            self.commands.pop(short, None)
            ok = bool(target) and registry.confirm(target[0], target[1], verdict == "1")
            note = ("✅ Разрешено" if verdict == "1" else "✖ Отменено") if ok else "Уже неактуально"
            await self.tg.answer_callback(cq["id"], note)
            mid = cq.get("message", {}).get("message_id")
            if mid:
                await self.tg.edit(chat_id, mid, (cq["message"].get("text") or "") + f"\n\n{note}")
        elif kind == "v":  # «Показать команду» — технические детали по запросу
            await self.tg.answer_callback(cq["id"])
            await self.tg.send(chat_id, self.commands.get(arg, "Команда уже неактуальна."),
                               html=True)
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
                    # Запоминаем код: покажем его только по кнопке «Показать команду».
                    self.commands[short] = _command_text(ev)
                    await self.tg.send(
                        chat_id, _confirm_text(ev), html=True,
                        buttons=[[("Разрешить", f"c:{short}:1"), ("Отменить", f"c:{short}:0")],
                                 [("Показать команду", f"v:{short}")]])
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

    # --- Виджеты -----------------------------------------------------------
    async def ensure_widgets(self) -> bool:
        """Можно ли слать виджеты этому боту.

        Сначала спрашиваем, есть ли метод на сервере (Bot API 10.4+). Наличия
        мало: Telegram включает виджеты постепенно, и первая же отправка может
        вернуть INPUT_MEDIA_WIDGET_NOT_ALLOWED — тогда переключаемся на текст
        до перезапуска (проверка не тратит запросы).
        """
        if self.widgets_ok is None:
            try:
                self.widgets_ok = await self.tg.supports_widgets()
            except Exception:  # noqa: BLE001 — сеть: попробуем в следующий раз
                self.widgets_ok = None
                return False
            log.info("метод sendWidget на сервере: %s", self.widgets_ok)
        return bool(self.widgets_ok)

    async def send_widget(
        self,
        chat_id: str,
        built: tuple[str, str],
        caption: str,
        fallback_text: str,
        key: str = "",
    ) -> bool:
        """Отправить виджет; если Telegram не даёт — обычный текст.

        built — (html, chat_data) из app/telegram/widgets.py.
        Возвращает True, если ушёл виджет.
        """
        html_text, state = built
        if await self.ensure_widgets():
            mid = await self.tg.send_widget(chat_id, html_text, caption=caption,
                                            chat_data=state, allow_queries=True)
            if mid:
                if key:
                    self.widget_msgs[key] = {"chat_id": chat_id, "message_id": mid}
                return True
            # Сервер отказал именно в виджете — больше не пробуем в этом запуске.
            self.widgets_ok = False
            log.info("виджет не принят Telegram — перехожу на текст")
        await self.send_markdown(chat_id, fallback_text)
        return False

    def widget_message(self, key: str) -> dict | None:
        return self.widget_msgs.get(key)

    async def handle_widget_query(self, query: dict) -> None:
        """Запрос из виджета: кнопки плана, рулетка, обновление баланса.

        Ответить надо за 15 секунд, иначе виджет получит TIMEOUT.
        """
        qid = str(query.get("id", ""))
        data = str(query.get("data", ""))
        chat = query.get("chat") or {}
        chat_id = str(chat.get("id") or self.owner or "")
        if not chat_id:
            return
        # В продакшене виджеты живут только в личке с ботом; на всякий случай
        # проверяем владельца.
        if self.owner and str(chat.get("id", "")) not in ("", self.owner):
            await self.tg.answer_widget_query(qid, "Нет доступа")
            return

        try:
            reply = await self._widget_action(chat_id, data, query)
        except Exception as exc:  # noqa: BLE001 — виджет не должен висеть
            log.exception("ошибка обработки widget_query")
            reply = f"Не получилось: {redact(exc)[:80]}"
        await self.tg.answer_widget_query(qid, reply)

    async def _widget_action(self, chat_id: str, data: str, query: dict) -> str:
        """Выполнить действие из виджета и обновить его состояние."""
        kind, _, arg = data.partition(":")
        msg_ctx = self.widget_msgs.get("plan")

        if kind == "done" and arg.isdigit():
            t = repo.complete_task(int(arg))
            if t is None:
                return "Задача уже закрыта"
            left = repo.open_tasks()
            if msg_ctx:
                html_text, state = tg_widgets.plan_widget(left, total=len(left))
                await self.tg.edit_widget_data(msg_ctx["chat_id"], msg_ctx["message_id"],
                                               chat_data=state)
            return f"Готово: {t['text'][:40]}"

        if kind == "tomorrow" and arg.isdigit():
            # «Завтра» = отложить: убираем из плана на сегодня, но не закрываем.
            tid = int(arg)
            repo.set_setting(f"defer_{tid}", "1")
            left = [t for t in repo.open_tasks() if t["id"] != tid]
            if msg_ctx:
                _, state = tg_widgets.plan_widget(left, total=len(left))
                await self.tg.edit_widget_data(msg_ctx["chat_id"], msg_ctx["message_id"],
                                               chat_data=state)
            return "Отложил на завтра"

        if kind == "focus" and arg.isdigit():
            # Рулетка выбрала задачу — показать её полный текст в чате.
            tasks = {t["id"]: t for t in repo.open_tasks()}
            t = tasks.get(int(arg))
            if t is None:
                return "Задача уже закрыта"
            await self.tg.send(chat_id, f"Берусь за #{t['id']}: {t['text'][:400]}")
            return "Показал в чате"

        if kind == "balance":
            data = await asyncio.to_thread(ai_balance.with_dynamics)
            providers_data = data.get("providers") or {}
            total = (data.get("total") or {}).get("amount")
            lines = []
            for name, b in providers_data.items():
                if b.get("amount") is None:
                    continue
                sign = "$" if b.get("currency", "USD") == "USD" else ""
                lines.append(f"{name}:{sign}{b['amount']:.2f}")
            if total is not None and len(lines) > 1:
                lines.append(f"total:${total:.2f}")
            return "{" + ",".join(f'"{l.split(":")[0]}":"{l.split(":")[1]}"' for l in lines) + "}"

        return "Не понял команду"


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
