"""LLM-провайдеры. Абстракция: agent loop не знает про конкретный API."""

from __future__ import annotations

from ..config import get_app_config, get_settings
from .base import LLMProvider
from .deepseek import DeepSeekProvider


def _deepseek_default() -> dict:
    """Подключение DeepSeek по умолчанию (из .env)."""
    settings = get_settings()
    cfg = get_app_config()
    return {"api_key": settings.deepseek_api_key,
            "base_url": settings.deepseek_base_url,
            "model": cfg.llm.model, "headers": {}}


def get_provider() -> LLMProvider:
    """Фабрика провайдера по активной модели (мультимодельность).

    Все провайдеры OpenAI-совместимые (DeepSeek/OpenAI/OpenRouter) — один класс
    с разными base_url/ключом/заголовками.

    Резерв: в пиковые часы DeepSeek цена удваивается, поэтому active_model()
    может вернуть запасную модель (например GLM через OpenRouter). Если на её
    счёте не окажется денег, запрос сам вернётся на DeepSeek — агент не
    останавливается. И наоборот: если основная модель недоступна по деньгам,
    пробуем запасную.
    """
    from .. import providers
    from ..agent.pricing import active_model
    from ..settings_store import current_model

    cfg = get_app_config()
    selected = current_model()
    used = active_model()             # учитывает пиковые часы
    conn = providers.resolve(used)
    if conn is None:
        conn = _deepseek_default()
        used = conn["model"]

    # Кандидаты в резерв: сначала запасная модель из конфига, затем основная
    # (если мы сейчас на запасной — вернуться на выбранную пользователем).
    backups: list[dict] = []
    seen = {conn["model"]}
    for candidate in (cfg.llm.peak_fallback, selected):
        cid = (candidate or "").strip()
        if not cid or cid in seen:
            continue
        alt = providers.resolve(cid)
        if alt is None:
            continue
        backups.append(alt)
        seen.add(cid)

    return DeepSeekProvider(
        api_key=conn["api_key"],
        base_url=conn["base_url"],
        model=conn["model"],
        temperature=cfg.llm.temperature,
        max_tokens=cfg.llm.max_tokens,
        request_timeout=cfg.llm.request_timeout,
        connect_timeout=cfg.llm.connect_timeout,
        retries=cfg.llm.retries,
        extra_headers=conn.get("headers"),
        backups=backups,
    )


__all__ = ["LLMProvider", "DeepSeekProvider", "get_provider"]
