"""Запасная модель на пиковые часы DeepSeek.

В пик цена DeepSeek удваивается ($0.15 → $0.30 вход, $0.60 → $1.20 выход).
Запасная модель через OpenRouter дешевле, поэтому на пике берём её — но с
двумя предосторожностями:

1. Выбор пользователя не меняется: кончился пик — снова основная модель.
2. Если на счету запасной нет денег (402), агент возвращается на основную,
   а не падает. Это проверено на живом OpenRouter с нулевым балансом.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from app.agent import pricing
from app.config import AppConfig, LLMConfig, PricingConfig
from app.llm import deepseek as ds


# --- Выбор модели по времени -------------------------------------------------

@pytest.fixture
def cfg(monkeypatch):
    """Конфиг с запасной моделью; пик — 1..4 и 6..10 UTC, пн–пт."""
    app_cfg = AppConfig(
        llm=LLMConfig(model="deepseek-flash", peak_fallback="z-ai/glm-5.3-flash",
                      peak_fallback_enabled=True),
        pricing=PricingConfig(peak_windows_utc=[[1, 4], [6, 10]], peak_multiplier=2.0),
    )
    monkeypatch.setattr(pricing, "get_app_config", lambda: app_cfg)
    monkeypatch.setattr("app.settings_store.current_model", lambda: "deepseek-flash")
    # В тестах ключи провайдеров пустые (см. conftest), поэтому resolve()
    # вернул бы None и запасная модель считалась бы недоступной. Подменяем.
    monkeypatch.setattr("app.providers.resolve", _fake_resolve)
    return app_cfg


def _fake_resolve(model_id: str) -> dict | None:
    """Заглушка resolve(): считаем, что ключи есть у обеих моделей."""
    if model_id == "z-ai/glm-5.3-flash":
        return {"provider": "openrouter", "model": model_id, "api_key": "sk-or",
                "base_url": "https://openrouter.ai/api/v1", "headers": {}}
    if model_id == "deepseek-flash":
        return {"provider": "deepseek", "model": model_id, "api_key": "sk-ds",
                "base_url": "https://api.deepseek.com/v1", "headers": {}}
    if model_id == "anthropic/claude-sonnet-5.5":
        return {"provider": "openrouter", "model": model_id, "api_key": "sk-or",
                "base_url": "https://openrouter.ai/api/v1", "headers": {}}
    return None


def _at(monkeypatch, when: datetime) -> None:
    class _Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return when

    monkeypatch.setattr(pricing, "datetime", _Fixed)


# Понедельник 15:00 UTC — не пик.
MON_OFF = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
# Понедельник 07:00 UTC — пик (окно 6..10).
MON_PEAK = datetime(2026, 12, 7, 7, 0, tzinfo=timezone.utc)
# Суббота 07:00 UTC — не пик, пик только по будням.
SAT_PEAK_HOUR = datetime(2026, 12, 5, 7, 0, tzinfo=timezone.utc)


def test_off_peak_uses_selected_model(cfg, monkeypatch):
    _at(monkeypatch, MON_OFF)
    assert pricing.active_model() == "deepseek-flash"


def test_peak_switches_to_fallback(cfg, monkeypatch):
    _at(monkeypatch, MON_PEAK)
    assert pricing.active_model() == "z-ai/glm-5.3-flash"


def test_weekend_never_switches(cfg, monkeypatch):
    """Пик только пн–пт: в субботу цена обычная, подменять незачем."""
    _at(monkeypatch, SAT_PEAK_HOUR)
    assert pricing.active_model() == "deepseek-flash"


def test_fallback_does_not_apply_to_non_deepseek(cfg, monkeypatch):
    """У OpenRouter нет пиковых надбавок — подменять его не нужно."""
    _at(monkeypatch, MON_PEAK)
    monkeypatch.setattr("app.settings_store.current_model",
                        lambda: "anthropic/claude-sonnet-5.5")
    assert pricing.active_model() == "anthropic/claude-sonnet-5.5"


def test_disabled_switches_off(cfg, monkeypatch):
    _at(monkeypatch, MON_PEAK)
    cfg.llm.peak_fallback_enabled = False
    assert pricing.active_model() == "deepseek-flash"


def test_empty_fallback_means_no_switch(cfg, monkeypatch):
    _at(monkeypatch, MON_PEAK)
    cfg.llm.peak_fallback = ""
    assert pricing.active_model() == "deepseek-flash"


def test_unknown_fallback_is_ignored(cfg, monkeypatch):
    """Модель без ключа провайдера не должна подменять основную."""
    _at(monkeypatch, MON_PEAK)
    cfg.llm.peak_fallback = "z-ai/не-существует"
    assert pricing.active_model() == "deepseek-flash"


# --- Стоимость считается по фактической модели ------------------------------

def test_cost_uses_fallback_rates_on_peak(cfg, monkeypatch):
    _at(monkeypatch, MON_PEAK)
    usage = pricing.Usage(input_tokens=1_000_000, output_tokens=1_000_000)
    result = pricing.estimate_cost(usage)
    assert result["model"] == "z-ai/glm-5.3-flash"
    assert result["selected_model"] == "deepseek-flash"
    assert result["fallback"] is True
    assert result["peak"] is False          # у запасной нет пиковой надбавки
    # $0.15 вход + $0.50 выход за 1M.
    assert result["estimated_cost"] == pytest.approx(0.65, abs=0.01)


def test_cost_marks_peak_on_deepseek(cfg, monkeypatch):
    _at(monkeypatch, MON_PEAK)
    cfg.llm.peak_fallback = ""              # без подмены
    usage = pricing.Usage(input_tokens=1_000_000, output_tokens=1_000_000)
    result = pricing.estimate_cost(usage)
    assert result["model"] == "deepseek-flash"
    assert result["peak"] is True
    # ($0.15 + $0.60) × 2
    assert result["estimated_cost"] == pytest.approx(1.50, abs=0.01)


def test_fallback_is_cheaper_than_peak_deepseek(cfg, monkeypatch):
    """Смысл затеи: на пике запасная модель дешевле."""
    _at(monkeypatch, MON_PEAK)
    usage = pricing.Usage(input_tokens=100_000, output_tokens=20_000)

    with_fallback = pricing.estimate_cost(usage)["estimated_cost"]
    cfg.llm.peak_fallback = ""
    peak_only = pricing.estimate_cost(usage)["estimated_cost"]

    assert with_fallback < peak_only


# --- Переход на резерв при нехватке денег -----------------------------------

class _Resp:
    def __init__(self, status, body=b"", lines=None):
        self.status_code = status
        self._body = body
        self._lines = lines or []

    async def aread(self):
        return self._body

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _StreamCtx:
    def __init__(self, resp):
        self._resp = resp

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, *a):
        return False


class _Client:
    """Мок httpx: первый ответ — ошибка, второй — успех."""

    script: list = []
    calls: list = []

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def stream(self, method, url, headers=None, json=None):
        _Client.calls.append({"url": url, "headers": headers or {},
                              "model": (json or {}).get("model")})
        return _StreamCtx(_Client.script.pop(0))


def _provider(**kw):
    return ds.DeepSeekProvider(
        api_key="sk-or-test", base_url="https://openrouter.ai/api/v1",
        model="z-ai/glm-5.3-flash", retries=0, **kw)


def _collect(agen):
    async def run():
        return [ev async for ev in agen]
    return asyncio.run(run())


@pytest.fixture(autouse=True)
def _fake(monkeypatch):
    _Client.calls = []
    monkeypatch.setattr(ds.httpx, "AsyncClient", _Client)


def test_payment_error_switches_to_backup():
    _Client.script = [
        _Resp(402, b'{"error":{"message":"Insufficient credits"}}'),
        _Resp(200, lines=['data: {"choices":[{"delta":{"content":"ок"}}]}', "data: [DONE]"]),
    ]
    backups = [{"api_key": "sk-ds", "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-flash", "headers": {}}]
    events = _collect(_provider(backups=backups).stream([{"role": "user", "content": "x"}]))

    types = [e["type"] for e in events]
    assert "fallback" in types
    assert "error" not in types
    assert any(e["type"] == "text" for e in events)
    # Второй запрос ушёл уже к DeepSeek.
    assert _Client.calls[-1]["url"].startswith("https://api.deepseek.com")
    assert _Client.calls[-1]["model"] == "deepseek-flash"


def test_fallback_event_has_reason():
    _Client.script = [
        _Resp(402, b'{"error":{"message":"Insufficient credits"}}'),
        _Resp(200, lines=["data: [DONE]"]),
    ]
    backups = [{"api_key": "k", "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-flash", "headers": {}}]
    events = _collect(_provider(backups=backups).stream([{"role": "user", "content": "x"}]))
    fb = [e for e in events if e["type"] == "fallback"][0]
    assert fb["from"] == "z-ai/glm-5.3-flash"
    assert fb["to"] == "deepseek-flash"
    assert "402" in fb["reason"]


def test_no_backup_reports_error():
    _Client.script = [_Resp(402, b'{"error":{"message":"Insufficient credits"}}')]
    events = _collect(_provider().stream([{"role": "user", "content": "x"}]))
    errors = [e for e in events if e["type"] == "error"]
    assert errors and "402" in errors[0]["message"]


def test_auth_error_also_switches():
    _Client.script = [
        _Resp(401, b'{"error":{"message":"Invalid key"}}'),
        _Resp(200, lines=["data: [DONE]"]),
    ]
    backups = [{"api_key": "k", "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-flash", "headers": {}}]
    events = _collect(_provider(backups=backups).stream([{"role": "user", "content": "x"}]))
    assert any(e["type"] == "fallback" for e in events)


def test_rate_limit_is_not_treated_as_payment():
    """429 — это лимит, а не деньги: переключаться не нужно, лечится паузой."""
    _Client.script = [_Resp(429, b'{"error":{"message":"rate limited"}}')]
    backups = [{"api_key": "k", "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-flash", "headers": {}}]
    events = _collect(_provider(backups=backups).stream([{"role": "user", "content": "x"}]))
    assert not any(e["type"] == "fallback" for e in events)
    assert any(e["type"] == "error" for e in events)
