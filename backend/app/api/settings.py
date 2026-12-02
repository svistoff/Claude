"""Настройки: выбор LLM-модели и живой остаток на балансах провайдеров."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import auth, settings_store
from ..telegram import balance as ai_balance

router = APIRouter(prefix="/api", tags=["settings"])

# Кэш ответов провайдеров: у DeepSeek и OpenRouter свои лимиты на запросы
# баланса, а счётчик под окном ввода обновляется после каждого шага агента —
# без кэша мы бы долбили их API десятки раз в минуту.
_CACHE_TTL = 60.0
_cache: dict = {"data": None, "at": 0.0}


class ModelBody(BaseModel):
    model: str


@router.get("/settings")
def get_settings_route(user: str = Depends(auth.require_user)) -> dict:
    return {
        "model": settings_store.current_model(),
        "available_models": settings_store.available_models(),
        "models": settings_store.available_models_detailed(),
    }


@router.post("/settings/model")
def set_model_route(body: ModelBody, user: str = Depends(auth.require_csrf)) -> dict:
    try:
        model = settings_store.set_model(body.model)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "model": model}


@router.get("/balances")
def get_balances(user: str = Depends(auth.require_user)) -> dict:
    """Остатки на балансах провайдеров (DeepSeek, OpenRouter) — для UI.

    Кэш на 60 секунд: данные нужны «живые», но не чаще раза в минуту.
    """
    now = time.monotonic()
    if _cache["data"] is None or now - _cache["at"] > _CACHE_TTL:
        try:
            _cache["data"] = ai_balance.with_dynamics()
        except Exception as exc:  # noqa: BLE001 — счётчик не должен ломать чат
            return {"ok": False, "error": str(exc)[:120], "providers": {}}
        _cache["at"] = now
    data = _cache["data"]
    providers = {
        name: {
            "amount": b.get("amount"),
            "currency": b.get("currency", "USD"),
            "days_left": b.get("days_left"),
            "low": (b.get("amount") is not None and b["amount"] < ai_balance.LOW_BALANCE),
        }
        for name, b in (data.get("providers") or {}).items()
    }
    total = data.get("total") or {}
    return {"ok": True, "providers": providers,
            "total": {"amount": total.get("amount"), "currency": total.get("currency", "USD")}}
