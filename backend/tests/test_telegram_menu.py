"""Тесты меню Telegram: постоянные кнопки и список команд.

Меню — это замена перехвату по ключевым словам: частые действия нажимаются
кнопкой (присылают готовую команду «/tasks»), а всё остальное понимает агент.
Здесь проверяем формирование payload'ов Bot API (без реальной сети).
"""

from __future__ import annotations

import asyncio

import pytest

from app.telegram.client import TelegramClient


class _Resp:
    def __init__(self, result=None, status: int = 200):
        self.status_code = status
        self._result = result if result is not None else {"message_id": 1}

    def json(self):
        return {"ok": self.status_code == 200, "result": self._result}


class _HTTP:
    """Мок httpx.AsyncClient: запоминает method и payload каждого вызова."""

    calls: list[tuple[str, dict]] = []
    fail: bool = False

    def __init__(self, *a, **k):
        pass

    async def post(self, url, json=None, **k):
        method = url.rsplit("/", 1)[-1]
        _HTTP.calls.append((method, json or {}))
        if _HTTP.fail:
            return _Resp(None, status=500)      # _call вернёт None
        return _Resp({"message_id": 7})


@pytest.fixture(autouse=True)
def _fake_http(monkeypatch):
    _HTTP.calls = []
    _HTTP.fail = False
    monkeypatch.setattr("app.telegram.client.httpx.AsyncClient", _HTTP)


def run(coro):
    return asyncio.run(coro)


# --- Постоянная клавиатура ----------------------------------------------------

def test_keyboard_payload():
    c = TelegramClient("123:abc")
    run(c.send(777, "меню", keyboard=[["/tasks", "/report"], ["/plan"]]))

    method, payload = _HTTP.calls[-1]
    assert method == "sendMessage"
    rm = payload["reply_markup"]
    assert rm["resize_keyboard"] is True
    assert rm["is_persistent"] is True          # не сворачивается после нажатия
    assert rm["input_field_placeholder"]
    assert rm["keyboard"] == [
        [{"text": "/tasks"}, {"text": "/report"}],
        [{"text": "/plan"}],
    ]


def test_inline_buttons_still_work():
    c = TelegramClient("123:abc")
    run(c.send(777, "подтверди", buttons=[[("✅ Да", "c:1:1"), ("✖ Нет", "c:1:0")]]))
    rm = _HTTP.calls[-1][1]["reply_markup"]
    assert rm["inline_keyboard"][0][0]["callback_data"] == "c:1:1"


def test_keyboard_kept_when_html_fallback():
    """Если разметка не прошла, повтор без HTML, но меню должно остаться."""
    c = TelegramClient("123:abc")
    _HTTP.fail = True

    async def scenario():
        # Первый вызов вернёт None (ошибка), второй — тоже; проверяем payload повтора.
        await c.send(777, "<b>привет</b>", html=True, keyboard=[["/tasks"]])

    run(scenario())
    first, second = _HTTP.calls[0][1], _HTTP.calls[1][1]
    assert "parse_mode" in first
    assert "parse_mode" not in second
    assert second["reply_markup"]["keyboard"] == [[{"text": "/tasks"}]]


def test_remove_keyboard():
    c = TelegramClient("123:abc")
    run(c.remove_keyboard(777))
    method, payload = _HTTP.calls[-1]
    assert method == "sendMessage"
    assert payload["reply_markup"] == {"remove_keyboard": True}


# --- Список команд (кнопка «/») ----------------------------------------------

def test_set_my_commands_payload():
    c = TelegramClient("123:abc")
    ok = run(c.set_my_commands([("tasks", "Открытые задачи"), ("report", "Отчёт")]))

    assert ok is True
    method, payload = _HTTP.calls[-1]
    assert method == "setMyCommands"
    assert payload["commands"] == [
        {"command": "tasks", "description": "Открытые задачи"},
        {"command": "report", "description": "Отчёт"},
    ]


def test_set_my_commands_failure_is_not_fatal():
    """Провал регистрации меню не должен ломать шлюз."""
    _HTTP.fail = True
    c = TelegramClient("123:abc")
    assert run(c.set_my_commands([("tasks", "Задачи")])) is False


# --- Регистрация при старте шлюза --------------------------------------------

def test_gateway_registers_commands_on_run(monkeypatch):
    from app.telegram import gateway

    class FakeTG:
        def __init__(self):
            self.commands = None

        async def set_my_commands(self, commands):
            self.commands = list(commands)
            return True

        async def get_updates(self, offset):
            raise asyncio.CancelledError     # выходим из бесконечного цикла

    g = gateway.Gateway("token", "777")
    g.tg = FakeTG()

    async def scenario():
        with pytest.raises(asyncio.CancelledError):
            await g.run()

    run(scenario())
    assert g.tg.commands
    cmds = dict(g.tg.commands)
    # Ключевые команды меню на месте.
    assert {"tasks", "report", "wlog", "plan", "menu"} <= set(cmds)
