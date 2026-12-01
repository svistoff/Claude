"""Остаток на балансе ИИ (DeepSeek) — для тикера в Telegram.

DeepSeek отдаёт баланс методом GET /user/balance (не /v1/...). Возвращаем
простой словарь, чтобы им мог пользоваться и виджет, и обычный текст.
"""

from __future__ import annotations

import logging
from datetime import datetime

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

# Ниже этой суммы предупреждаем: агент скоро остановится.
LOW_BALANCE = 1.0
# Расход, при котором «хватит на N дней», считаем грубо по последним дням.
FALLBACK_DAILY_SPEND = 0.05
# Минимальный период наблюдения (часы), чтобы верить фактическому расходу.
# Меньше суток — слишком мало данных: одна трата за час даёт «хватит на год».
MIN_SPAN_HOURS = 24.0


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


def record() -> dict:
    """Получить баланс и записать замер в общую историю.

    Замер один на весь аккаунт (не по чатам): по нему считается динамика
    трат. Пишется не чаще раза в 5 минут, если сумма не изменилась.
    """
    from ..database import repo

    b = fetch_balance()
    if b.get("amount") is not None:
        b["snapshot"] = repo.add_balance_snapshot(b["amount"], b.get("currency", "USD"))
    return b


def with_dynamics(days: int = 7) -> dict:
    """Баланс + динамика трат: за сутки, за неделю и по дням для графика."""
    from ..database import repo

    b = record()
    history = repo.balance_history(days=days)
    b["spent_today"] = repo.balance_spent_since(hours=24)
    b["spent_week"] = repo.balance_spent_since(hours=24 * 7)
    b["by_day"] = repo.balance_spent_by_day(days=days)

    # «На сколько хватит» считаем по фактическому расходу, но только если
    # замеров хватает на разумный период. Иначе одна трата за час, растянутая
    # на неделю, даёт фантастические «427 дней».
    span_hours = 0.0
    if len(history) >= 2:
        try:
            first = datetime.fromisoformat(history[0]["created_at"])
            last = datetime.fromisoformat(history[-1]["created_at"])
            span_hours = max(0.0, (last - first).total_seconds() / 3600)
        except (ValueError, KeyError):
            span_hours = 0.0
    b["observed_hours"] = round(span_hours, 2)

    week = b.get("spent_week")
    reliable = span_hours >= MIN_SPAN_HOURS and week and week > 0
    if b.get("amount") is not None and reliable:
        # Приводим расход к суткам по реальному периоду наблюдения.
        per_day = week / (min(span_hours, 24 * 7) / 24)
        b["days_left"] = max(0, int(b["amount"] / per_day)) if per_day > 0 else None
        b["daily_spend"] = round(per_day, 4)
        b["estimate_source"] = "факт"
    else:
        b["days_left"] = days_left(b.get("amount"))
        b["daily_spend"] = FALLBACK_DAILY_SPEND if b.get("amount") else None
        # Оценка по среднему, а не по факту — честно помечаем.
        b["estimate_source"] = "среднее"
    return b


def dynamics_text(b: dict) -> str:
    """Строка про траты — для текстовой версии отчёта/баланса."""
    parts: list[str] = []
    if b.get("spent_today") is not None:
        parts.append(f"за сутки ${b['spent_today']:.2f}")
    if b.get("spent_week") is not None:
        parts.append(f"за неделю ${b['spent_week']:.2f}")
    if not parts:
        return "Динамики пока нет — нужно два замера (загляни в /balance позже)."
    return "Потрачено: " + ", ".join(parts) + "."


def as_text(balance: dict) -> str:
    """Человеческий текст, если виджеты недоступны."""
    if balance.get("amount") is None:
        return ("Не смог узнать баланс ИИ: " + (balance.get("error") or "неизвестная ошибка")
                + "\nПополнить: https://platform.deepseek.com/top_up")
    amount = balance["amount"]
    cur = balance.get("currency", "USD")
    sign = "$" if cur == "USD" else ""
    left = balance.get("days_left")
    lines = [f"Баланс ИИ: {sign}{amount:.2f} {cur}"]
    if amount < LOW_BALANCE:
        lines.append("Это мало — пополни, иначе агент остановится.")
        lines.append("https://platform.deepseek.com/top_up")
    elif left is not None:
        src = balance.get("estimate_source")
        tail = " (по среднему, данных мало)" if src == "среднее" else " (по факту)"
        lines.append(f"Хватит примерно на {left} дн.{tail}")
    # Динамика трат (общая по аккаунту, не по чатам).
    dyn = dynamics_text(balance)
    if dyn:
        lines.append(dyn)
    by_day = balance.get("by_day") or []
    if any(d.get("spent") for d in by_day):
        names = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
        import datetime as _dt
        chunks = []
        for d in by_day:
            try:
                wd = _dt.date.fromisoformat(d["date"]).weekday()
            except (ValueError, KeyError):
                continue
            if d.get("spent"):
                chunks.append(f"{names[wd]} {d['spent']:.2f}")
        if chunks:
            lines.append("По дням: " + ", ".join(chunks) + " (USD)")
    return "\n".join(lines)
