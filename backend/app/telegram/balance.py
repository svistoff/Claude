"""Остаток на балансе ИИ (DeepSeek) — для тикера в Telegram.

DeepSeek отдаёт баланс методом GET /user/balance (не /v1/...). Возвращаем
простой словарь, чтобы им мог пользоваться и виджет, и обычный текст.
"""

from __future__ import annotations

import logging

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

# Ниже этой суммы предупреждаем: агент скоро остановится.
LOW_BALANCE = 1.0
# Расход, при котором «хватит на N дней», считаем грубо по последним дням.
FALLBACK_DAILY_SPEND = 0.05


def _root(base_url: str) -> str:
    """https://api.deepseek.com/v1 → https://api.deepseek.com"""
    base = (base_url or "https://api.deepseek.com").rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return base


def fetch_balance(timeout: int = 15) -> dict:
    """Вернуть {"amount", "currency", "available", "error"}.

    Ошибку не бросаем: тикер должен показать хоть что-то.
    """
    s = get_settings()
    if not s.deepseek_api_key:
        return {"amount": None, "currency": "USD", "available": False,
                "error": "ключ DeepSeek не задан"}
    url = f"{_root(s.deepseek_base_url)}/user/balance"
    try:
        with httpx.Client(timeout=timeout) as c:
            r = c.get(url, headers={"Authorization": f"Bearer {s.deepseek_api_key}"})
        if r.status_code != 200:
            return {"amount": None, "currency": "USD", "available": False,
                    "error": f"HTTP {r.status_code}"}
        data = r.json() or {}
        infos = data.get("balance_infos") or []
        if not infos:
            return {"amount": None, "currency": "USD",
                    "available": bool(data.get("is_available")), "error": "нет данных о балансе"}
        # Берём первую валюту (обычно USD).
        info = infos[0]
        amount = float(info.get("total_balance") or 0)
        currency = info.get("currency") or "USD"
        return {"amount": amount, "currency": currency,
                "available": bool(data.get("is_available")), "error": "",
                "granted": float(info.get("granted_balance") or 0),
                "topped_up": float(info.get("topped_up_balance") or 0)}
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("не удалось получить баланс ИИ: %s", exc)
        return {"amount": None, "currency": "USD", "available": False,
                "error": str(exc)[:80]}


def days_left(amount: float | None, daily: float = FALLBACK_DAILY_SPEND) -> int | None:
    """Грубая оценка «на сколько дней хватит»."""
    if amount is None or daily <= 0:
        return None
    return max(0, int(amount / daily))


def as_text(balance: dict) -> str:
    """Человеческий текст, если виджеты недоступны."""
    if balance.get("amount") is None:
        return ("Не смог узнать баланс ИИ: " + (balance.get("error") or "неизвестная ошибка")
                + "\nПополнить: https://platform.deepseek.com/top_up")
    amount = balance["amount"]
    cur = balance.get("currency", "USD")
    sign = "$" if cur == "USD" else ""
    left = days_left(amount)
    lines = [f"Баланс ИИ: {sign}{amount:.2f} {cur}"]
    if amount < LOW_BALANCE:
        lines.append("Это мало — пополни, иначе агент остановится.")
        lines.append("https://platform.deepseek.com/top_up")
    elif left:
        lines.append(f"Примерно на {left} дн. при текущем расходе.")
    return "\n".join(lines)
