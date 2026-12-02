"""Балансы ИИ-провайдеров: DeepSeek и OpenRouter отдельно, с динамикой.

Балансов два, и они независимы: DeepSeek — основная модель, OpenRouter —
запасная на пиковые часы. «Общий баланс» без разбивки бессмыслен: $0.70 у
одного и $9 у другого — разные деньги у разных поставщиков.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import zlib
from datetime import datetime, timedelta, timezone

import pytest

from app.database import db_path, init_db, repo
from app.telegram import balance as ai_balance
from app.telegram import widgets


def _clean():
    init_db()
    con = sqlite3.connect(db_path())
    con.execute("delete from balance_snapshots")
    con.commit()
    con.close()


def _snap(amount: float, when: datetime, provider: str = "deepseek") -> None:
    """Вставить замер с нужным временем (напрямую, минуя дедупликацию)."""
    con = sqlite3.connect(db_path())
    con.execute(
        "insert into balance_snapshots (amount, currency, provider, created_at) "
        "values (?, 'USD', ?, ?)",
        (amount, provider, when.strftime("%Y-%m-%d %H:%M:%S")))
    con.commit()
    con.close()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --- Замеры по провайдерам ---------------------------------------------------

def test_snapshots_are_per_provider():
    _clean()
    repo.add_balance_snapshot(2.0, provider="deepseek")
    # Тот же amount у другого провайдера — отдельная строка, не дубликат.
    assert repo.add_balance_snapshot(2.0, provider="openrouter") is not None
    assert len(repo.balance_history(provider="deepseek")) == 1
    assert len(repo.balance_history(provider="openrouter")) == 1


def test_dedup_is_per_provider():
    _clean()
    repo.add_balance_snapshot(2.0, provider="deepseek")
    # Та же сумма у другого провайдера не считается «неизменной».
    assert repo.add_balance_snapshot(2.0, provider="openrouter") is not None
    # А у того же — да.
    assert repo.add_balance_snapshot(2.0, provider="deepseek") is None


def test_spent_is_per_provider():
    _clean()
    now = _now()
    _snap(2.0, now - timedelta(hours=3), "deepseek")
    _snap(1.4, now - timedelta(minutes=1), "deepseek")
    _snap(10.0, now - timedelta(hours=3), "openrouter")
    _snap(9.0, now - timedelta(minutes=1), "openrouter")
    assert repo.balance_spent_since(hours=24, provider="deepseek") == pytest.approx(0.6)
    assert repo.balance_spent_since(hours=24, provider="openrouter") == pytest.approx(1.0)


# --- with_dynamics: структура ------------------------------------------------

def test_with_dynamics_returns_both_providers(monkeypatch):
    _clean()
    monkeypatch.setattr(ai_balance, "fetch_all", lambda timeout=15: {
        "deepseek": {"amount": 0.70, "currency": "USD", "available": True, "error": ""},
        "openrouter": {"amount": 9.01, "currency": "USD", "available": True, "error": ""},
    })
    data = ai_balance.with_dynamics()
    assert set(data["providers"]) == {"deepseek", "openrouter"}
    assert data["total"]["amount"] == pytest.approx(9.71)
    assert data["total"]["providers_count"] == 2


def test_with_dynamics_skips_unconfigured(monkeypatch):
    """Провайдер без ключа не попадает в отчёт."""
    _clean()
    monkeypatch.setattr(ai_balance, "fetch_all", lambda timeout=15: {
        "deepseek": {"amount": 0.70, "currency": "USD", "available": True, "error": ""},
    })
    data = ai_balance.with_dynamics()
    assert set(data["providers"]) == {"deepseek"}
    assert data["total"]["providers_count"] == 1


def test_dynamics_are_independent(monkeypatch):
    _clean()
    now = _now()
    _snap(2.0, now - timedelta(days=6), "deepseek")
    _snap(1.3, now - timedelta(minutes=1), "deepseek")
    # OpenRouter: замеров мало — динамики не будет.
    _snap(9.0, now - timedelta(minutes=1), "openrouter")

    monkeypatch.setattr(ai_balance, "fetch_all", lambda timeout=15: {
        "deepseek": {"amount": 1.3, "currency": "USD", "available": True, "error": ""},
        "openrouter": {"amount": 9.0, "currency": "USD", "available": True, "error": ""},
    })
    data = ai_balance.with_dynamics()
    ds = data["providers"]["deepseek"]
    orr = data["providers"]["openrouter"]
    assert ds["spent_week"] == pytest.approx(0.7)
    assert ds["estimate_source"] == "факт"
    assert orr["spent_week"] is None
    assert orr["estimate_source"] == "среднее"


# --- Текст для Telegram ------------------------------------------------------

def test_text_shows_both_providers(monkeypatch):
    _clean()
    monkeypatch.setattr(ai_balance, "fetch_all", lambda timeout=15: {
        "deepseek": {"amount": 0.70, "currency": "USD", "available": True, "error": "",
                     "days_left": 0, "estimate_source": "факт",
                     "spent_today": 0.0, "spent_week": 1.16, "by_day": []},
        "openrouter": {"amount": 9.01, "currency": "USD", "available": True, "error": "",
                       "days_left": 180, "estimate_source": "среднее",
                       "spent_today": None, "spent_week": None, "by_day": []},
    })
    data = ai_balance.with_dynamics()
    text = ai_balance.as_text(data)
    assert "DeepSeek: $0.70" in text
    assert "OpenRouter: $9.01" in text
    assert "Всего на счетах: $9.71" in text


def test_text_warns_on_low_deepseek():
    text = ai_balance.provider_text("deepseek", {"amount": 0.70, "currency": "USD",
                                                 "days_left": 0, "estimate_source": "факт",
                                                 "spent_today": None, "spent_week": None,
                                                 "by_day": []})
    assert "мало" in text.lower()


def test_text_on_provider_error():
    text = ai_balance.provider_text("openrouter", {"amount": None, "error": "HTTP 401"})
    assert "не удалось узнать" in text
    assert "HTTP 401" in text


# --- Виджет ------------------------------------------------------------------

def _data() -> dict:
    return {
        "providers": {
            "deepseek": {"amount": 0.70, "currency": "USD", "days_left": 0,
                         "estimate_source": "факт", "spent_today": 0.0,
                         "spent_week": 1.16,
                         "by_day": [{"date": "2026-12-01", "spent": 0.19, "amount_end": 1.5},
                                    {"date": "2026-12-02", "spent": 0.97, "amount_end": 0.7}]},
            "openrouter": {"amount": 9.01, "currency": "USD", "days_left": 180,
                           "estimate_source": "среднее", "spent_today": None,
                           "spent_week": None, "by_day": []},
        },
        "total": {"amount": 9.71, "currency": "USD", "providers_count": 2},
    }


def test_widget_shows_both_providers():
    html_text, state = widgets.balance_widget(_data())
    assert "DeepSeek" in html_text and "OpenRouter" in html_text
    assert "$0.70" in html_text and "$9.01" in html_text
    assert "Всего на счетах: <b>$9.71</b>" in html_text


def test_widget_state_has_both():
    _, state = widgets.balance_widget(_data())
    data = json.loads(state)
    assert data["providers"] == {"deepseek": "0.70", "openrouter": "9.01"}
    assert data["total"] == "9.71"


def test_widget_fits_limits():
    html_text, state = widgets.balance_widget(_data())
    assert len(html_text.encode()) <= 32768
    assert len(zlib.compress(html_text.encode(), 9)) <= 4096
    assert len(state.encode()) <= 1024


def test_widget_single_provider_has_no_total():
    data = {"providers": {"deepseek": {"amount": 2.0, "currency": "USD",
                                       "days_left": 20, "estimate_source": "среднее",
                                       "spent_today": None, "spent_week": None,
                                       "by_day": []}},
            "total": {"amount": 2.0, "currency": "USD", "providers_count": 1}}
    html_text, _ = widgets.balance_widget(data)
    assert "Всего на счетах" not in html_text


# --- Команда /balance --------------------------------------------------------

@pytest.fixture
def gw(tmp_path, monkeypatch):
    from app.telegram import gateway

    class FakeTG:
        def __init__(self):
            self.sent = []
            self.widgets = []
            self.answers = []

        async def send(self, chat_id, text, html=False, buttons=None, keyboard=None):
            self.sent.append({"text": text})
            return len(self.sent)

        async def supports_widgets(self):
            return False

        async def send_widget(self, *a, **k):
            self.widgets.append(k)
            return None

        async def answer_widget_query(self, qid, data=""):
            self.answers.append((qid, data))
            return True

        async def edit(self, chat_id, mid, text):
            self.sent.append({"text": text})

        async def typing(self, chat_id):
            pass

    monkeypatch.setattr(gateway.projects_store, "all_projects",
                        lambda: [{"name": "proj", "path": str(tmp_path),
                                  "available": True, "kind": "custom"}])
    g = gateway.Gateway("token", "777")
    g.tg = FakeTG()
    return g


def test_cmd_balance_reports_both(gw, monkeypatch):
    _clean()
    monkeypatch.setattr(ai_balance, "fetch_all", lambda timeout=15: {
        "deepseek": {"amount": 0.70, "currency": "USD", "available": True, "error": ""},
        "openrouter": {"amount": 9.01, "currency": "USD", "available": True, "error": ""},
    })
    asyncio.run(gw.cmd_balance("777"))
    text = gw.tg.sent[-1]["text"]
    assert "DeepSeek: $0.70" in text
    assert "OpenRouter: $9.01" in text
    assert "Всего на счетах: $9.71" in text


def test_widget_query_balance_returns_both(gw, monkeypatch):
    _clean()
    monkeypatch.setattr(ai_balance, "fetch_all", lambda timeout=15: {
        "deepseek": {"amount": 0.70, "currency": "USD", "available": True, "error": ""},
        "openrouter": {"amount": 9.01, "currency": "USD", "available": True, "error": ""},
    })
    run = gw.handle_widget_query({"id": "q1", "data": "balance", "chat": {"id": 777}})
    asyncio.run(run) if asyncio.iscoroutine(run) else None
    payload = gw.tg.answers[-1][1]
    data = json.loads(payload)
    assert data["deepseek"] == "$0.70"
    assert data["openrouter"] == "$9.01"
    assert data["total"] == "$9.71"
