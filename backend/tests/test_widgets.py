"""Тесты HTML-виджетов Telegram и их обработки в шлюзе.

Проверяем то, что легко сломать незаметно:
- виджеты укладываются в лимиты Telegram (32 КБ HTML, 4 КБ после сжатия,
  1024 байта состояния);
- состояние (chat_data) валидный JSON с нужными для JS полями;
- в HTML нет запрещённого NUL и внешних ресурсов (сети в виджете нет);
- кнопки шлют те команды, которые бот умеет обрабатывать;
- шлюз откатывается на текст, если виджеты недоступны;
- widget_query обрабатывается и меняет состояние.
"""

from __future__ import annotations

import asyncio
import json
import zlib

import pytest

from app.telegram import balance as ai_balance
from app.telegram import widgets

TASKS = [
    {"id": 2, "text": "Доделать журнал ЕКБ ГИД — накидал скелеты"},
    {"id": 42, "text": "Разобраться с корпоративной почтой — Zoho требует денег"},
    {"id": 58, "text": "Задать вопрос поддержке Мегафона [приоритет: urgent]"},
]
WEEK = [{"label": lbl, "date": f"2026-11-{24 + i}", "count": c}
        for i, (lbl, c) in enumerate([("пн", 2), ("вт", 0), ("ср", 5), ("чт", 1),
                                      ("пт", 3), ("сб", 0), ("вс", 1)])]


def _built() -> list[tuple[str, str, str]]:
    return [
        ("plan", *widgets.plan_widget(TASKS, total=len(TASKS))),
        ("bars", *widgets.week_bars_widget(WEEK)),
        ("roulette", *widgets.roulette_widget(TASKS)),
        ("balance", *widgets.balance_widget({"amount": 1.99, "currency": "USD",
                                             "days_left": 39})),
    ]


# --- Лимиты Telegram ---------------------------------------------------------

@pytest.mark.parametrize("name", ["plan", "bars", "roulette", "balance"])
def test_html_fits_limits(name):
    built = {n: (h, s) for n, h, s in _built()}
    html_text, state = built[name]
    raw = len(html_text.encode("utf-8"))
    assert raw <= 32768, f"{name}: {raw} байт > 32768"
    packed = len(zlib.compress(html_text.encode("utf-8"), 9))
    assert packed <= 4096, f"{name}: {packed} байт после сжатия > 4096"
    assert len(state.encode("utf-8")) <= 1024, f"{name}: состояние > 1024"


def test_no_nul_and_no_external_resources():
    """Внутри виджета сети нет — внешние ссылки всё равно запрещены."""
    for name, html_text, _ in _built():
        assert "\x00" not in html_text, name
        for bad in ("http://", "https://", "<img", "<link", "<iframe"):
            # openLink в виджетах допустим, поэтому разрешаем его явно.
            if bad in html_text and not (bad == "https://" and "openLink" in html_text):
                pytest.fail(f"{name}: внешний ресурс {bad}")


def test_state_is_valid_json():
    for name, _, state in _built():
        data = json.loads(state)     # не должно бросить
        assert isinstance(data, dict), name


# --- План: счётчик и кнопки --------------------------------------------------

def test_plan_state_has_counter_and_items():
    html_text, state = widgets.plan_widget(TASKS, total=23)
    data = json.loads(state)
    assert data["left"] == 23
    assert [i["id"] for i in data["items"]] == [2, 42, 58]
    assert "23" in html_text           # счётчик нарисован сразу
    assert 'id="left"' in html_text


def test_plan_buttons_send_known_commands():
    html_text, _ = widgets.plan_widget(TASKS, total=3)
    for task in TASKS:
        assert f"done:{task['id']}" in html_text
        assert f"tomorrow:{task['id']}" in html_text


def test_plan_limits_rows():
    many = [{"id": i, "text": f"Задача {i}"} for i in range(1, 20)]
    html_text, state = widgets.plan_widget(many)
    assert len(json.loads(state)["items"]) == widgets.PLAN_ROWS
    assert "#15" not in html_text      # лишние в виджет не попадают


def test_plan_shortens_long_titles():
    long_task = [{"id": 1, "text": "Очень длинное название задачи, " * 5}]
    _, state = widgets.plan_widget(long_task)
    item = json.loads(state)["items"][0]
    assert len(item["n"]) <= 35


# --- График по неделе -------------------------------------------------------

def test_week_bars_state_and_total():
    html_text, state = widgets.week_bars_widget(WEEK)
    data = json.loads(state)
    assert data["total"] == sum(d["count"] for d in WEEK)
    assert [d["l"] for d in data["days"]] == ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
    # Нулевой день не рисует столбик высотой 0 (минимум 4px для видимости).
    assert "height:4px" in html_text


def test_week_bars_handles_all_zero():
    zero = [{"label": lbl, "date": "", "count": 0}
            for lbl in ("пн", "вт", "ср", "чт", "пт", "сб", "вс")]
    html_text, state = widgets.week_bars_widget(zero)
    assert json.loads(state)["total"] == 0
    assert html_text                       # не падает на пустых данных


# --- Рулетка ----------------------------------------------------------------

def test_roulette_state_has_pool():
    html_text, state = widgets.roulette_widget(TASKS)
    pool = json.loads(state)["pool"]
    assert [p["id"] for p in pool] == [2, 42, 58]
    assert "focus:" in html_text           # выбранная задача уходит боту
    assert "Крутить" in html_text


def test_roulette_limits_pool_size():
    many = [{"id": i, "text": f"Задача {i}"} for i in range(1, 60)]
    _, state = widgets.roulette_widget(many)
    assert len(json.loads(state)["pool"]) == 24


# --- Баланс -----------------------------------------------------------------

def test_balance_levels():
    low, _ = widgets.balance_widget({"amount": 0.05, "currency": "USD", "days_left": 1})
    assert "low" in low and "Пополни" in low

    ok, _ = widgets.balance_widget({"amount": 50, "currency": "USD", "days_left": 300})
    assert "запасом" in ok


def test_balance_state_amount():
    _, state = widgets.balance_widget({"amount": 1.99, "currency": "USD", "days_left": 39})
    data = json.loads(state)
    assert data["amount"] == "$1.99"
    assert data["days_left"] == 39


def test_balance_text_fallback():
    text = ai_balance.as_text({"amount": 0.05, "currency": "USD", "available": True})
    assert "0.05" in text
    assert "пополни" in text.lower()


def test_balance_text_on_error():
    text = ai_balance.as_text({"amount": None, "error": "HTTP 402"})
    assert "HTTP 402" in text


def test_days_left():
    assert ai_balance.days_left(1.0, daily=0.1) == 10
    assert ai_balance.days_left(None) is None
    assert ai_balance.days_left(1.0, daily=0) is None


# --- Шлюз: откат на текст и обработка widget_query --------------------------

@pytest.fixture
def gw(tmp_path, monkeypatch):
    from app.database import repo
    from app.telegram import gateway

    class FakeTG:
        def __init__(self):
            self.sent: list[dict] = []
            self.widgets: list[dict] = []
            self.edits: list[dict] = []
            self.answers: list[tuple[str, str]] = []
            self.widget_allowed = True

        async def send(self, chat_id, text, html=False, buttons=None, keyboard=None):
            self.sent.append({"text": text, "buttons": buttons, "keyboard": keyboard})
            return len(self.sent)

        async def edit(self, chat_id, mid, text):
            self.sent.append({"text": text})

        async def typing(self, chat_id):
            pass

        async def send_photo(self, chat_id, path, caption=""):
            pass

        async def remove_keyboard(self, chat_id, text=""):
            self.sent.append({"text": text, "removed_keyboard": True})

        async def supports_widgets(self):
            return self.widget_allowed

        async def send_widget(self, chat_id, html, caption="", **kw):
            if not self.widget_allowed:
                return None
            self.widgets.append({"html": html, "caption": caption, **kw})
            return 500 + len(self.widgets)

        async def answer_widget_query(self, qid, data=""):
            self.answers.append((qid, data))
            return True

        async def edit_widget_data(self, chat_id, mid, chat_data=None, public_data=None):
            self.edits.append({"mid": mid, "chat_data": chat_data})
            return True

        def texts(self):
            return [m["text"] for m in self.sent]

    monkeypatch.setattr(gateway, "one_line",
                        lambda t, with_id=True: (f"#{t['id']} " if with_id else "")
                        + t["text"].split(" — ")[0])
    g = gateway.Gateway("token", "777")
    g.tg = FakeTG()
    for t in repo.open_tasks():
        repo.delete_task(t["id"])
    return g


def run(coro):
    return asyncio.run(coro)


def test_gateway_sends_plan_widget(gw):
    from app.database import repo
    repo.add_task("Купить хлеб")
    run(gw.cmd_plan("777"))
    # Виджет ушёл (модель плана могла упасть — это не мешает виджету).
    assert gw.tg.widgets, "виджет не отправлен"
    assert "осталось" in gw.tg.widgets[0]["html"]
    assert gw.tg.widgets[0]["allow_queries"] is True


def test_gateway_falls_back_to_text_when_widgets_forbidden(gw):
    from app.database import repo
    repo.add_task("Купить хлеб")
    gw.tg.widget_allowed = False
    run(gw.cmd_plan("777"))
    assert not gw.tg.widgets
    assert any("Купить хлеб" in t for t in gw.tg.texts()), gw.tg.texts()


def test_gateway_remembers_widgets_unavailable(gw):
    """После отказа не дёргаем сервер на каждый вызов."""
    from app.database import repo
    repo.add_task("Задача")
    gw.tg.widget_allowed = False
    run(gw.cmd_plan("777"))
    assert gw.widgets_ok is False
    run(gw.cmd_roulette("777"))
    assert gw.widgets_ok is False      # запомнили и больше не пробуем


def test_widget_query_done_closes_task_and_updates_state(gw):
    from app.database import repo
    t = repo.add_task("Купить хлеб")
    repo.add_task("Вторая задача")
    run(gw.cmd_plan("777"))
    mid = gw.tg.widgets[-1]
    assert mid

    run(gw.handle_widget_query({"id": "q1", "data": f"done:{t['id']}",
                                "chat": {"id": 777}}))
    # Задача закрыта
    assert t["id"] not in {x["id"] for x in repo.open_tasks()}
    # Ответ вернулся в виджет
    assert gw.tg.answers and gw.tg.answers[-1][0] == "q1"
    assert "Готово" in gw.tg.answers[-1][1]
    # Состояние виджета обновлено — счётчик перерисуется
    assert gw.tg.edits, "chat_data не обновлён"
    assert json.loads(gw.tg.edits[-1]["chat_data"])["left"] == 1


def test_widget_query_tomorrow_defers_task(gw):
    from app.database import repo
    t = repo.add_task("Отложить меня")
    run(gw.cmd_plan("777"))
    run(gw.handle_widget_query({"id": "q2", "data": f"tomorrow:{t['id']}",
                                "chat": {"id": 777}}))
    assert "Отложил" in gw.tg.answers[-1][1]
    assert json.loads(gw.tg.edits[-1]["chat_data"])["left"] == 0


def test_widget_query_focus_shows_task(gw):
    from app.database import repo
    t = repo.add_task("Срочная задача — сделать сейчас")
    run(gw.cmd_roulette("777"))
    run(gw.handle_widget_query({"id": "q3", "data": f"focus:{t['id']}",
                                "chat": {"id": 777}}))
    assert any("Берусь за" in x for x in gw.tg.texts())


def test_widget_query_balance_returns_json(gw, monkeypatch):
    monkeypatch.setattr(ai_balance, "fetch_balance",
                        lambda timeout=15: {"amount": 2.5, "currency": "USD",
                                            "available": True, "error": ""})
    run(gw.handle_widget_query({"id": "q4", "data": "balance", "chat": {"id": 777}}))
    payload = gw.tg.answers[-1][1]
    data = json.loads(payload)
    assert data["amount"] == "$2.50"


def test_widget_query_from_stranger_refused(gw):
    run(gw.handle_widget_query({"id": "q5", "data": "balance", "chat": {"id": 999}}))
    assert gw.tg.answers[-1][1] == "Нет доступа"


def test_widget_query_unknown_command(gw):
    run(gw.handle_widget_query({"id": "q6", "data": "непонятно", "chat": {"id": 777}}))
    assert "Не понял" in gw.tg.answers[-1][1]


def test_shared_widget_query_handled():
    """Запрос из пересланного общего виджета не должен ронять шлюз."""
    from app.telegram import gateway

    g = gateway.Gateway("token", "777")
    g.tg = type("T", (), {"answer_widget_query": staticmethod(
        lambda qid, data="": _true())})()

    async def _true():
        return True

    run(g.handle_update({"update_id": 1,
                         "shared_widget_query": {"id": "s1", "data": "balance"}}))
    # Главное — не упало и не попало в обработку сообщений.
