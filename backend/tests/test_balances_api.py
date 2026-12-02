"""Живой остаток на балансах: API /api/balances для счётчика под вводом."""

from __future__ import annotations

import pytest

from app.api import settings as settings_api
from app.telegram import balance as ai_balance


@pytest.fixture
def _reset_cache():
    settings_api._cache["data"] = None
    settings_api._cache["at"] = 0.0
    yield
    settings_api._cache["data"] = None
    settings_api._cache["at"] = 0.0


def test_balances_shape(_reset_cache, monkeypatch):
    monkeypatch.setattr(ai_balance, "with_dynamics", lambda days=7: {
        "providers": {
            "deepseek": {"amount": 0.70, "currency": "USD", "days_left": 0,
                         "estimate_source": "факт", "spent_today": 0.0,
                         "spent_week": 1.16, "by_day": []},
            "openrouter": {"amount": 9.01, "currency": "USD", "days_left": 180,
                           "estimate_source": "среднее", "spent_today": 0.11,
                           "spent_week": 0.11, "by_day": []},
        },
        "total": {"amount": 9.71, "currency": "USD", "providers_count": 2},
    })
    data = settings_api.get_balances(user="admin")
    assert data["ok"] is True
    assert data["providers"]["deepseek"]["amount"] == 0.70
    assert data["providers"]["deepseek"]["low"] is True      # ниже $1
    assert data["providers"]["openrouter"]["low"] is False
    assert data["total"]["amount"] == 9.71


def test_balances_cached(_reset_cache, monkeypatch):
    """Второй вызов в пределах минуты не ходит в API провайдеров."""
    calls = []

    def fake_dynamics(days=7):
        calls.append(1)
        return {"providers": {"deepseek": {"amount": 2.0, "currency": "USD",
                                           "days_left": 20, "estimate_source": "среднее",
                                           "spent_today": None, "spent_week": None,
                                           "by_day": []}},
                "total": {"amount": 2.0, "currency": "USD", "providers_count": 1}}

    monkeypatch.setattr(ai_balance, "with_dynamics", fake_dynamics)
    settings_api.get_balances(user="admin")
    settings_api.get_balances(user="admin")
    assert len(calls) == 1


def test_balances_error_is_soft(_reset_cache, monkeypatch):
    """Ошибка провайдера не ломает счётчик — отдаём пусто и текст ошибки."""
    def boom(days=7):
        raise RuntimeError("сеть недоступна")

    monkeypatch.setattr(ai_balance, "with_dynamics", boom)
    data = settings_api.get_balances(user="admin")
    assert data["ok"] is False
    assert "сеть недоступна" in data["error"]
    assert data["providers"] == {}


def test_low_threshold_matches_balance_module():
    """Порог «мало» в API и в Telegram-балансе — один и тот же."""
    assert ai_balance.LOW_BALANCE == 1.0
