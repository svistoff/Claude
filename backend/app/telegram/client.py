"""Асинхронный клиент Telegram Bot API (long polling, кнопки, картинки)."""

from __future__ import annotations

import re
from pathlib import Path

import httpx

# Токен бота в URL имеет вид /bot<id>:<secret>. Он попадает в текст исключений
# httpx («Client error '409 Conflict' for url 'https://api.telegram.org/bot123:AA…'»),
# поэтому всё, что уходит в лог или в UI, проходит через redact().
_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+")


def redact(text: object) -> str:
    """Убрать токен бота из произвольного текста (URL, тело ошибки, трейсбек)."""
    return _TOKEN_RE.sub("bot<TOKEN>", str(text))


class TelegramError(RuntimeError):
    """Ошибка Bot API с уже вычищенным токеном в сообщении."""


class TelegramClient:
    def __init__(self, token: str) -> None:
        self.base = f"https://api.telegram.org/bot{token}"
        self.http = httpx.AsyncClient(timeout=60)

    async def _call(self, method: str, **payload) -> dict | None:
        try:
            r = await self.http.post(f"{self.base}/{method}", json=payload)
        except httpx.HTTPError as exc:
            raise TelegramError(redact(exc)) from None
        if r.status_code != 200:
            return None
        return r.json().get("result")

    async def get_updates(self, offset: int | None, timeout: int = 30) -> list[dict]:
        params: dict = {"timeout": timeout, "allowed_updates": '["message","callback_query"]'}
        if offset is not None:
            params["offset"] = offset
        try:
            r = await self.http.get(f"{self.base}/getUpdates", params=params, timeout=timeout + 10)
            r.raise_for_status()
        except httpx.HTTPError as exc:
            # Сообщение httpx содержит полный URL — токен уже вырезан.
            raise TelegramError(redact(exc)) from None
        return r.json().get("result", [])

    async def send(self, chat_id: int | str, text: str, html: bool = False,
                   buttons: list[list[tuple[str, str]]] | None = None,
                   keyboard: list[list[str]] | None = None) -> int | None:
        """Отправить сообщение.

        buttons — inline-кнопки под сообщением (текст, callback_data).
        keyboard — постоянная клавиатура-меню под полем ввода (ряды подписей).
        Нажатие такой кнопки приходит как обычное сообщение с её текстом —
        поэтому в меню лежат команды вида «/tasks».
        """
        payload: dict = {"chat_id": chat_id, "text": text[:4096], "disable_web_page_preview": True}
        if html:
            payload["parse_mode"] = "HTML"
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": [
                [{"text": t, "callback_data": d} for t, d in row] for row in buttons]}
        if keyboard:
            payload["reply_markup"] = {
                "keyboard": [[{"text": item} for item in row] for row in keyboard],
                "resize_keyboard": True,
                "is_persistent": True,
                "input_field_placeholder": "Напиши, что нужно сделать…",
            }
        res = await self._call("sendMessage", **payload)
        if res is None and html:
            # Разметка не прошла валидацию Telegram — шлём как обычный текст.
            payload.pop("parse_mode", None)
            res = await self._call("sendMessage", **payload)
        return res.get("message_id") if res else None

    async def set_my_commands(self, commands: list[tuple[str, str]]) -> bool:
        """Список команд в меню «/» у поля ввода (кнопка слева)."""
        payload = {"commands": [{"command": c, "description": d} for c, d in commands]}
        return await self._call("setMyCommands", **payload) is not None

    async def remove_keyboard(self, chat_id: int | str, text: str = "Меню убрано.") -> None:
        """Спрятать постоянную клавиатуру (команда /hide)."""
        await self._call("sendMessage", chat_id=chat_id, text=text,
                         reply_markup={"remove_keyboard": True})

    # --- Виджеты (Bot API 10.4) -------------------------------------------
    # aiogram 3.7 о виджетах ещё не знает, а свой клиент у нас на httpx —
    # поэтому зовём методы Bot API напрямую, без SDK.
    async def send_widget(
        self,
        chat_id: int | str,
        html: str,
        caption: str = "",
        width: int | None = None,
        height: int | None = None,
        chat_data: str | None = None,
        public_data: str | None = None,
        allow_queries: bool = True,
    ) -> int | None:
        """Отправить сообщение с HTML-виджетом. Возвращает message_id.

        В продакшене Telegram принимает виджеты только в личном чате с ботом.
        """
        payload: dict = {
            "chat_id": chat_id,
            "html": html,
            "caption": (caption or "")[:1024],
            "allow_queries": bool(allow_queries),
        }
        if width:
            payload["width"] = int(width)
        if height:
            payload["height"] = int(height)
        if chat_data is not None:
            payload["chat_data"] = chat_data[:1024]
        if public_data is not None:
            payload["public_data"] = public_data[:1024]
        res = await self._call("sendWidget", **payload)
        return res.get("message_id") if isinstance(res, dict) else None

    async def answer_widget_query(self, query_id: str, data: str = "") -> bool:
        """Ответить на запрос виджета (успеть за 15 секунд)."""
        res = await self._call("answerWidgetQuery", widget_query_id=query_id,
                               data=(data or "")[:1024])
        return bool(res)

    async def edit_widget_data(self, chat_id: int | str, message_id: int,
                               chat_data: str | None = None,
                               public_data: str | None = None) -> bool:
        """Изменить состояние виджета — он перерисуется сам."""
        payload: dict = {"chat_id": chat_id, "message_id": int(message_id)}
        if chat_data is not None:
            payload["chat_data"] = chat_data[:1024]
        if public_data is not None:
            payload["public_data"] = public_data[:1024]
        return bool(await self._call("editMessageWidgetData", **payload))

    async def supports_widgets(self) -> bool:
        """Есть ли у сервера Telegram метод sendWidget (Bot API 10.4+).

        Важно: «метод есть» ≠ «боту можно отправлять». Telegram включает
        виджеты постепенно, и на живой отправке сервер может ответить
        INPUT_MEDIA_WIDGET_NOT_ALLOWED. Поэтому здесь только проверка наличия
        метода, а реальное разрешение выясняется при первой отправке
        (см. Gateway.send_widget → widgets_ok).
        """
        try:
            r = await self.http.post(f"{self.base}/sendWidget", json={})
        except httpx.HTTPError:
            return False
        if r.status_code == 404:
            return False
        try:
            desc = str((r.json() or {}).get("description", "")).lower()
        except ValueError:
            return False
        return "not found" not in desc

    async def edit(self, chat_id: int | str, message_id: int, text: str) -> None:
        await self._call("editMessageText", chat_id=chat_id, message_id=message_id,
                         text=text[:4096], disable_web_page_preview=True)

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        await self._call("answerCallbackQuery", callback_query_id=callback_id, text=text[:200])

    async def typing(self, chat_id: int | str) -> None:
        await self._call("sendChatAction", chat_id=chat_id, action="typing")

    async def react(self, chat_id: int | str, message_id: int, emoji: str) -> None:
        """Поставить реакцию на сообщение — тихий сигнал без лишних сообщений.

        Если клиент/версия Bot API не поддерживает реакцию, просто молчим:
        это удобство, а не часть работы.
        """
        await self._call("setMessageReaction", chat_id=str(chat_id),
                         message_id=message_id,
                         reaction=[{"type": "emoji", "emoji": emoji}])

    async def send_photo(self, chat_id: int | str, path: Path, caption: str = "") -> None:
        with path.open("rb") as f:
            await self.http.post(f"{self.base}/sendPhoto",
                                 data={"chat_id": str(chat_id), "caption": caption[:1024]},
                                 files={"photo": (path.name, f)})

    async def close(self) -> None:
        await self.http.aclose()
