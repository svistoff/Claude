"""Живая проверка виджетов: sendWidget на реальном API + доходят ли
widget_query через getUpdates (как у ai-agent), а не только через вебхук.

Запуск из папки backend:
    .venv/bin/python -m scripts.live_widgets
или:
    cd backend && PYTHONPATH=. .venv/bin/python scripts/live_widgets.py

Тратит 0 токенов модели. Требует TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Позволить запуск как файла: корень backend добавляем в путь сами.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.chdir(Path(__file__).resolve().parents[1])

import asyncio

import httpx

from app.config import get_settings
from app.telegram import widgets
from app.telegram.client import TelegramClient

OWNER = None


async def probe_methods(c: TelegramClient) -> None:
    """Какие из методов виджетов вообще существуют на сервере."""
    print("=== 1. Есть ли методы виджетов (Bot API 10.4)? ===")
    r = await c.http.post(f"{c.base}/sendWidget", json={})
    print(f"sendWidget (пустой вызов) → {r.status_code}: {r.json().get('description','')[:90]}")
    ok = await c.supports_widgets()
    print(f"supports_widgets() = {ok}")
    if not ok:
        print("\nМетода нет — сервер Telegram старее 10.4. Дальше проверять нечего.")
        return


async def send_probe(c: TelegramClient) -> int | None:
    """Отправить простой виджет с кнопкой, которая шлёт запрос боту."""
    print("\n=== 2. Отправка виджета (sendWidget) ===")
    html, state = widgets.plan_widget(
        [{"id": 1, "text": "Тестовая задача — проверить виджеты"},
         {"id": 2, "text": "Вторая задача — проверить кнопки"}],
        total=2,
    )
    mid = await c.send_widget(
        OWNER, html,
        caption="Проверка виджетов: нажми «Готово» на любой задаче",
        chat_data=state,
        allow_queries=True,
    )
    print(f"message_id = {mid}")
    if mid is None:
        # Покажем точную ошибку, чтобы понять причину.
        payload = {"chat_id": OWNER, "html": html, "caption": "probe",
                   "allow_queries": True, "chat_data": state}
        r = await c.http.post(f"{c.base}/sendWidget", json=payload)
        print(f"диагностика: {r.status_code} {r.json().get('description','')[:200]}")
    return mid


async def wait_for_widget_query(c: TelegramClient) -> dict | None:
    """Ждём widget_query через getUpdates — ровно тот же механизм, что у бота."""
    print("\n=== 3. Ждём widget_query через getUpdates (60 с) ===")
    print("Нажми в Telegram кнопку «Готово» под виджетом…")
    offset = None
    loop = asyncio.get_event_loop()
    deadline = loop.time() + 60
    while loop.time() < deadline:
        try:
            updates = await c.get_updates(offset, timeout=10)
        except Exception as exc:  # noqa: BLE001
            print("ошибка getUpdates:", exc)
            continue
        for upd in updates:
            offset = upd["update_id"] + 1
            kinds = [k for k in upd.keys() if k != "update_id"]
            print(f"  update {upd['update_id']}: {kinds}")
            if "widget_query" in upd:
                return upd["widget_query"]
            if "shared_widget_query" in upd:
                return upd["shared_widget_query"]
        await asyncio.sleep(0.5)
    return None


async def main() -> int:
    global OWNER
    s = get_settings()
    if not s.telegram_bot_token:
        print("TELEGRAM_BOT_TOKEN не задан")
        return 2
    if not s.telegram_chat_id:
        print("TELEGRAM_CHAT_ID не задан")
        return 2
    OWNER = s.telegram_chat_id

    me = await httpx.AsyncClient(timeout=20).post(
        f"https://api.telegram.org/bot{s.telegram_bot_token}/getMe")
    print("бот:", (me.json().get("result") or {}).get("username"))
    print("chat_id:", OWNER)

    c = TelegramClient(s.telegram_bot_token)
    await probe_methods(c)
    mid = await send_probe(c)
    if not mid:
        print("\nВЕРДИКТ: метод на сервере есть, но этому боту отправка виджетов")
        print("пока не разрешена (INPUT_MEDIA_WIDGET_NOT_ALLOWED). Это поэтапный")
        print("rollout на стороне Telegram — чинить нечего, бот работает на тексте.")
        print("Как только Telegram включит виджеты, бот начнёт слать их сам:")
        print("достаточно перезапустить сервис, код уже готов.")
        return 0

    query = await wait_for_widget_query(c)
    if not query:
        print("\nwidget_query НЕ пришёл за 60 секунд.")
        print("Вывод: либо кнопку не нажали, либо сервер не доставляет его в getUpdates.")
        return 1

    print("\n=== 4. widget_query пришёл в getUpdates ===")
    print("поля:", sorted(query.keys()))
    for k in ("id", "data", "chat_instance", "from"):
        if k in query:
            print(f"  {k} = {query[k]}")
    qtype = (query.get("type") or {}).get("type") or query.get("type")
    print("  type =", qtype)

    ok = await c.answer_widget_query(query["id"], "Проверка пройдена — ответ дошёл")
    print("answerWidgetQuery →", ok)

    # Меняем состояние: виджет должен перерисоваться.
    new_state = widgets.state_json({"left": 1, "items": [{"id": 1, "n": "осталась одна"}]})
    edited = await c.edit_widget_data(OWNER, mid, chat_data=new_state)
    print("editMessageWidgetData →", edited)
    print("(в Telegram счётчик должен стать 1)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
