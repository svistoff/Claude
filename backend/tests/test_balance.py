"""Тесты истории баланса ИИ: общая динамика трат (не по чатам).

Баланс — один на аккаунт. Чтобы видеть динамику, замеры пишутся в
balance_snapshots, а траты считаются как «первый замер минус последний».
"""

from __future__ import annotations

import asyncio
import sqlite3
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


def _snap(amount: float, when: datetime) -> None:
    """Вставить замер с нужным временем (напрямую, минуя дедупликацию)."""
    con = sqlite3.connect(db_path())
    con.execute(
        "insert into balance_snapshots (amount, currency, provider, created_at) "
        "values (?, 'USD', 'deepseek', ?)",
        (amount, when.strftime("%Y-%m-%d %H:%M:%S")))
    con.commit()
    con.close()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --- Запись замеров ---------------------------------------------------------

def test_snapshot_written_once():
    _clean()
    first = repo.add_balance_snapshot(2.0)
    assert first is not None
    # Та же сумма сразу же — второй строки не нужно.
    assert repo.add_balance_snapshot(2.0) is None
    assert len(repo.balance_history()) == 1


def test_snapshot_written_when_amount_changed():
    _clean()
    repo.add_balance_snapshot(2.0)
    assert repo.add_balance_snapshot(1.5) is not None
    assert len(repo.balance_history()) == 2


def test_snapshot_respects_min_gap():
    _clean()
    _snap(2.0, _now() - timedelta(minutes=10))
    # Прошло больше 5 минут — даже при той же сумме замер пишем (для графика).
    assert repo.add_balance_snapshot(2.0, min_gap_seconds=300) is not None


# --- Траты ------------------------------------------------------------------

def test_spent_none_with_single_snapshot():
    _clean()
    repo.add_balance_snapshot(2.0)
    assert repo.balance_spent_since(hours=24) is None


def test_spent_computed_from_two_snapshots():
    _clean()
    now = _now()
    _snap(2.0, now - timedelta(hours=3))
    _snap(1.4, now - timedelta(minutes=1))
    assert repo.balance_spent_since(hours=24) == pytest.approx(0.6)


def test_spent_ignores_old_snapshots():
    _clean()
    now = _now()
    _snap(10.0, now - timedelta(days=5))
    _snap(2.0, now - timedelta(hours=2))
    _snap(1.9, now - timedelta(minutes=1))
    # За сутки видно только свежую пару: 2.0 → 1.9.
    assert repo.balance_spent_since(hours=24) == pytest.approx(0.1)


def test_topup_does_not_produce_negative_spend():
    _clean()
    now = _now()
    _snap(1.0, now - timedelta(hours=2))
    _snap(5.0, now - timedelta(minutes=1))     # пополнил
    spent = repo.balance_spent_since(hours=24)
    assert spent is not None and spent < 0     # факт: баланс вырос
    # А по дням трата не должна становиться отрицательной.
    days = repo.balance_spent_by_day(days=1)
    assert all(d["spent"] >= 0 for d in days)


# --- График по дням ---------------------------------------------------------

def test_by_day_empty_without_snapshots():
    _clean()
    # Нет замеров — нет и графика: пустой список честнее нулей.
    assert repo.balance_spent_by_day(days=7) == []


def test_by_day_has_seven_points_with_data():
    _clean()
    _snap(2.0, _now() - timedelta(minutes=2))
    days = repo.balance_spent_by_day(days=7)
    assert len(days) == 7
    assert all("date" in d and "spent" in d for d in days)


def test_by_day_counts_spend():
    _clean()
    now = _now()
    _snap(3.0, now.replace(hour=9, minute=0, second=0, microsecond=0))
    _snap(2.7, now.replace(hour=18, minute=0, second=0, microsecond=0))
    days = repo.balance_spent_by_day(days=7)
    today = [d for d in days if d["date"] == now.strftime("%Y-%m-%d")][0]
    assert today["spent"] == pytest.approx(0.3)


# --- with_dynamics и текст --------------------------------------------------

def test_with_dynamics_enriches(monkeypatch):
    _clean()
    now = _now()
    _snap(2.0, now - timedelta(days=6))
    _snap(1.3, now - timedelta(minutes=1))
    monkeypatch.setattr(ai_balance, "fetch_balance",
                        lambda timeout=15: {"amount": 1.3, "currency": "USD",
                                            "available": True, "error": ""})
    b = ai_balance.with_dynamics()
    assert b["spent_week"] == pytest.approx(0.7)
    assert b["days_left"] is not None
    # Наблюдали почти неделю — оценка по факту, а не по среднему.
    assert b["estimate_source"] == "факт"


def test_short_observation_uses_average(monkeypatch):
    """Час данных не должен превращаться в «хватит на 427 дней»."""
    _clean()
    now = _now()
    _snap(2.0, now - timedelta(hours=1))
    _snap(1.97, now - timedelta(minutes=1))
    monkeypatch.setattr(ai_balance, "fetch_balance",
                        lambda timeout=15: {"amount": 1.97, "currency": "USD",
                                            "available": True, "error": ""})
    b = ai_balance.with_dynamics()
    assert b["estimate_source"] == "среднее"
    # Оценка по константе (0.05/день), а не «на годы».
    assert b["days_left"] <= 60
    assert b["observed_hours"] < 24


def test_text_shows_dynamics():
    text = ai_balance.as_text({"amount": 2.0, "currency": "USD", "days_left": 20,
                               "spent_today": 0.15, "spent_week": 0.9,
                               "by_day": []})
    assert "2.00" in text
    assert "за сутки $0.15" in text
    assert "за неделю $0.90" in text


def test_text_without_dynamics_says_so():
    text = ai_balance.as_text({"amount": 2.0, "currency": "USD", "days_left": 20,
                               "spent_today": None, "spent_week": None, "by_day": []})
    assert "Динамики пока нет" in text


# --- Виджет -----------------------------------------------------------------

def test_balance_widget_draws_spend_bars():
    by_day = [{"date": f"2026-11-{24 + i}", "spent": s, "amount_end": 2.0}
              for i, s in enumerate([0.0, 0.1, 0.25, 0.0, 0.05, 0.0, 0.3])]
    html_text, state = widgets.balance_widget({
        "amount": 1.7, "currency": "USD", "days_left": 20,
        "spent_today": 0.3, "spent_week": 0.7, "by_day": by_day})
    assert "Траты по дням" in html_text
    assert "за неделю $0.70" in html_text
    assert html_text.count('class="col"') == 7


def test_balance_widget_without_dynamics_has_no_bars():
    html_text, _ = widgets.balance_widget({"amount": 2.0, "currency": "USD",
                                          "days_left": 20, "by_day": []})
    assert "Траты по дням" not in html_text


def test_balance_widget_fits_limits():
    import zlib
    by_day = [{"date": f"2026-11-{24 + i}", "spent": 0.1 * i, "amount_end": 2.0}
              for i in range(7)]
    html_text, state = widgets.balance_widget({
        "amount": 1.7, "currency": "USD", "days_left": 20,
        "spent_today": 0.3, "spent_week": 0.7, "by_day": by_day})
    assert len(html_text.encode()) <= 32768
    assert len(zlib.compress(html_text.encode(), 9)) <= 4096
    assert len(state.encode()) <= 1024


# --- Команда /balance -------------------------------------------------------

@pytest.fixture
def gw(tmp_path, monkeypatch):
    from app.telegram import gateway

    class FakeTG:
        def __init__(self):
            self.sent = []
            self.widgets = []

        async def send(self, chat_id, text, html=False, buttons=None, keyboard=None):
            self.sent.append({"text": text})
            return len(self.sent)

        async def supports_widgets(self):
            return False          # проверяем текстовый путь

        async def send_widget(self, *a, **k):
            self.widgets.append(k)
            return None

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


def test_cmd_balance_reports_dynamics(gw, monkeypatch):
    _clean()
    now = _now()
    _snap(2.0, now - timedelta(hours=5))
    _snap(1.7, now - timedelta(minutes=1))
    monkeypatch.setattr(ai_balance, "fetch_balance",
                        lambda timeout=15: {"amount": 1.7, "currency": "USD",
                                            "available": True, "error": ""})
    asyncio.run(gw.cmd_balance("777"))
    text = gw.tg.sent[-1]["text"]
    assert "1.70" in text
    assert "за сутки" in text
