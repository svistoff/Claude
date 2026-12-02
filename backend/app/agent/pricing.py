"""Оценка стоимости по реальным тарифам DeepSeek (раздел 27 ТЗ).

Тарифы пер-модельно (config.yaml → pricing.models), с учётом пиковых часов (×2).
Ничего не захардкожено — всё из конфигурации.
"""

from __future__ import annotations

from datetime import datetime, timezone

from ..config import get_app_config
from .runtime import Usage

# Приблизительные тарифы (USD за 1M токенов) для каталога моделей — fallback,
# если в config.yaml не заданы точные. Для не-DeepSeek пиковых часов нет.
# Цены OpenRouter — из их публичного /api/v1/models (проверено 21.11.2026).
DEFAULT_RATES: dict[str, dict] = {
    # Та же модель через OpenRouter: в 7 раз дешевле по входу, кэш-скидки
    # считает сам OpenRouter.
    "deepseek/deepseek-v4.1-flash-1017": {"input": 0.02, "input_cache_hit": 0.0,
                                          "output": 0.20},
    "deepseek-flash":  {"input": 0.15, "input_cache_hit": 0.003, "output": 0.60},
    "deepseek-v4-pro": {"input": 0.66, "input_cache_hit": 0.022, "output": 1.98},
    "gpt-5":           {"input": 1.25, "input_cache_hit": 0.0, "output": 10.0},
    "gpt-5-mini":      {"input": 0.25, "input_cache_hit": 0.0, "output": 2.0},
    "anthropic/claude-opus-5.5":   {"input": 4.0, "input_cache_hit": 0.0, "output": 20.0},
    "anthropic/claude-sonnet-5.5": {"input": 2.0, "input_cache_hit": 0.0, "output": 10.0},
    "anthropic/claude-haiku-5.5":  {"input": 0.10, "input_cache_hit": 0.0, "output": 0.50},
    "google/gemini-3.1-pro-preview": {"input": 2.0, "input_cache_hit": 0.0, "output": 12.0},
    "google/gemini-2.5-pro":       {"input": 1.25, "input_cache_hit": 0.0, "output": 10.0},
    "z-ai/glm-5.3-flash":          {"input": 0.15, "input_cache_hit": 0.0, "output": 0.50},
}


def _is_peak(now: datetime, windows: list[list[int]]) -> bool:
    # Пик только пн–пт (0=пн … 4=пт).
    if now.weekday() >= 5:
        return False
    h = now.hour
    return any(a <= h < b for a, b in windows)


def is_peak_now() -> bool:
    """Сейчас пиковые часы DeepSeek (цена ×2)?"""
    return _is_peak(datetime.now(timezone.utc), get_app_config().pricing.peak_windows_utc)


def active_model() -> str:
    """Модель, которая реально пойдёт в API: выбранная или запасная в пик.

    Зачем: у DeepSeek в пиковые часы цена удваивается ($0.15 → $0.30 за 1M
    входа, $0.60 → $1.20 за выход). Запасная модель через OpenRouter в это
    время дешевле, поэтому на пике автоматически берём её. Выбор
    пользователя (переключатель в UI) при этом не меняется — как только пик
    кончился, работаем на основной модели.
    """
    from ..settings_store import current_model

    model = current_model()
    cfg = get_app_config().llm
    fallback = (cfg.peak_fallback or "").strip()
    if not (cfg.peak_fallback_enabled and fallback and fallback != model):
        return model
    # Запасная включается только для моделей напрямую у DeepSeek: у OpenRouter
    # и OpenAI пиковых надбавок нет, подменять их незачем.
    if not model.startswith("deepseek-"):
        return model
    if not is_peak_now():
        return model
    from .. import providers

    return fallback if providers.resolve(fallback) else model


def estimate_cost(usage: Usage) -> dict:
    """Стоимость по тарифам фактически использованной модели."""
    from ..settings_store import current_model

    pricing = get_app_config().pricing
    model = current_model()
    used = active_model()          # может быть запасной моделью на пике
    rates = (pricing.models.get(used) or DEFAULT_RATES.get(used)
             or pricing.default)

    # Пиковые часы — только у DeepSeek и только когда работаем на нём.
    now = datetime.now(timezone.utc)
    # Пиковая надбавка — только у моделей напрямую у DeepSeek (id без «/»).
    peak = ("/" not in used) and used.startswith("deepseek") and _is_peak(
        now, pricing.peak_windows_utc)
    mult = pricing.peak_multiplier if peak else 1.0

    per_m = 1_000_000
    cache_hit = usage.cache_hit_tokens
    fresh_input = max(usage.input_tokens - cache_hit, 0)

    cost = (
        fresh_input / per_m * rates.get("input", 0.0)
        + cache_hit / per_m * rates.get("input_cache_hit", rates.get("input", 0.0))
        + usage.output_tokens / per_m * rates.get("output", 0.0)
    ) * mult

    return {
        "currency": pricing.currency,
        "model": used,
        "selected_model": model,
        "fallback": used != model,
        "why": "пиковые часы DeepSeek" if used != model else "",
        "peak": peak,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_hit_tokens": cache_hit,
        "estimated_cost": round(cost, 6),
    }
