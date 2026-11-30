"""Тесты быстрых ответов бота: он не должен «огупевать» на живой речи.

Реальный баг: человек написал
    «сегодня делаю новую задачу срочную — страницу розыгрыша для ДАЧИ.
     А также поправил бота с розыгрышами. запиши это в итоги дня»
и получил в ответ список из 23 задач вместо записи в журнал работы.
Причина — перехват по одному слову «задач» в любом сообщении.

Проверяем: список задач отдаётся только на явную просьбу, рассказ о сделанном
уходит агенту, закрытие задачи — только по «#номер», и что быстрые ответы
попадают в историю разговора (раньше пропадали).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.database import repo


@pytest.fixture
def gw(tmp_path, monkeypatch):
    from app.telegram import gateway

    class FakeTG:
        def __init__(self):
            self.sent: list[str] = []

        async def send(self, chat_id, text, html=False, buttons=None):
            self.sent.append(text)
            return len(self.sent)

        async def edit(self, chat_id, mid, text):
            self.sent.append(text)

        async def typing(self, chat_id):
            pass

        async def send_photo(self, chat_id, path, caption=""):
            pass

    monkeypatch.setattr(gateway.projects_store, "all_projects",
                        lambda: [{"name": "proj", "path": str(tmp_path),
                                  "available": True, "kind": "custom"}])
    monkeypatch.setattr(gateway.projects_store, "project_root", lambda name: tmp_path)
    repo.set_setting(gateway.KEY_PROJECT, "")
    repo.set_setting(gateway.KEY_CONVERSATION, "")
    g = gateway.Gateway("token", "777")
    g.tg = FakeTG()
    return g


def _clean_tasks():
    for t in repo.open_tasks():
        repo.delete_task(t["id"])


# --- Именно тот случай из жизни -----------------------------------------------

LIVE_TEXT = ("сегодня делаю новую задачу срочную - страницу розыгрыша для ДАЧИ. "
             "А также поправил бота с розыгрышами. запиши это в итоги дня")


def test_work_report_is_not_hijacked_by_task_list(gw):
    """Рассказ о сделанном НЕ должен получать список задач."""
    assert gw.quick_reply(LIVE_TEXT) is None


@pytest.mark.parametrize("text", [
    "сегодня поправил бота с розыгрышами",
    "сделал страницу для дачи",
    "доделал статьи и залил на сайт",
    "запиши это в итоги дня",
    "зафиксируй работу: починил звонки",
    "написал письмо приставам",
    "отправил КП клиентам",
    "обновил бота, всё работает",
])
def test_statements_about_work_go_to_agent(gw, text):
    assert gw.quick_reply(text) is None, f"перехвачено зря: {text}"


# --- Явные просьбы списка задач работают --------------------------------------

@pytest.mark.parametrize("text", [
    "задачи",
    "что в задачах?",
    "какие задачи",
    "покажи задачи",
    "список задач",
    "мои задачи",
    "Задачи на сегодня",
    "что у меня в задачах",
])
def test_explicit_task_list_is_answered(gw, text):
    _clean_tasks()
    repo.add_task("позвонить бухгалтеру")
    out = gw.quick_reply(text)
    assert out is not None, f"не распознано: {text}"
    assert "позвонить бухгалтеру" in out


def test_task_list_when_empty(gw):
    _clean_tasks()
    out = gw.quick_reply("задачи")
    assert out and "Открытых задач нет" in out


def test_word_zadacha_inside_long_sentence_not_hijacked(gw):
    """«делаю новую задачу…» — это не просьба показать список."""
    assert gw.quick_reply("делаю новую задачу: страница розыгрыша для дачи") is None


# --- Закрытие задачи ----------------------------------------------------------

def test_close_task_by_hash_number(gw):
    _clean_tasks()
    t = repo.add_task("позвонить бухгалтеру")
    out = gw.quick_reply(f"сделал #{t['id']}")
    assert out and "Закрыл" in out


def test_plain_number_does_not_close_task(gw):
    """«сделал 3 страницы» не должно закрывать задачу #3."""
    _clean_tasks()
    t = repo.add_task("проверить анкеты")
    assert t["id"] >= 1
    out = gw.quick_reply("сделал 3 страницы для сайта")
    assert out is None or "Закрыл" not in out
    assert repo.open_tasks(), "задача не должна была закрыться"


# --- История разговора --------------------------------------------------------

def test_quick_reply_is_saved_to_history(gw):
    """Раньше сообщения, отвеченные «быстро», исчезали из истории — бот их не помнил."""
    _clean_tasks()
    repo.add_task("проверить анкеты")
    run = asyncio.run(gw.handle_message({"chat": {"id": 777}, "text": "задачи"}))
    assert run is None
    assert gw.tg.sent, "должен быть ответ"
    from app.telegram.gateway import KEY_CONVERSATION
    conv_id = repo.get_setting(KEY_CONVERSATION)
    assert conv_id, "разговор должен быть создан"
    conv = repo.get_conversation(conv_id)
    texts = [m["content"] for m in conv["messages"]]
    assert any("задачи" == t.strip().lower() for t in texts), texts
    assert any("проверить анкеты" in t for t in texts)


def test_live_text_is_not_answered_without_agent(gw):
    """Живое сообщение не перехватывается: уходит агенту (в тесте — заглушке)."""
    called = {}

    async def fake_start(chat_id, text, message_id=None):
        called["text"] = text

    gw.start_agent = fake_start
    asyncio.run(gw.handle_message({"chat": {"id": 777}, "text": LIVE_TEXT}))
    assert called.get("text") == LIVE_TEXT
