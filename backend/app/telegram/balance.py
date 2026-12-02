"""Балансы ИИ-провайдеров: DeepSeek и OpenRouter, каждый отдельно.

Зачем два: агент теперь работает на двух счетах — DeepSeek (основная модель)
и OpenRouter (запасная на пиковые часы). Общий «один баланс» больше не имеет
смысла: $0.70 на DeepSeek и $9.14 на OpenRouter — это разные деньги у разных
поставщиков, и заканчиваются они независимо.

История замеров ведётся по каждому провайдеру отдельно (таблица
balance_snapshots, поле provider), из неё считается динамика трат.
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


def fetch_deepseek(timeout: int = 15) -> dict:
    """Баланс DeepSeek: GET /user/balance (вне /v1)."""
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
                    "available": bool(data.get("is_available")), "error": "нет данных"}
        info = infos[0]
        return {"amount": float(info.get("total_balance") or 0),
                "currency": info.get("currency") or "USD",
                "available": bool(data.get("is_available")), "error": "",
                "granted": float(info.get("granted_balance") or 0),
                "topped_up": float(info.get("topped_up_balance") or 0)}
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("не удалось получить баланс DeepSeek: %s", exc)
        return {"amount": None, "currency": "USD", "available": False,
                "error": str(exc)[:80]}


def fetch_openrouter(timeout: int = 15) -> dict:
    """Баланс OpenRouter: GET /credits → total_credits − total_usage.

    OpenRouter сам отдаёт расход за сутки (usage_daily из /key) — берём его,
    это точнее наших оценок по замерам.
    """
    s = get_settings()
    if not s.openrouter_api_key:
        return {"amount": None, "currency": "USD", "available": False,
                "error": "ключ OpenRouter не задан"}
    try:
        with httpx.Client(timeout=timeout) as c:
            headers = {"Authorization": f"Bearer {s.openrouter_api_key}"}
            r = c.get("https://openrouter.ai/api/v1/credits", headers=headers)
            if r.status_code != 200:
                return {"amount": None, "currency": "USD", "available": False,
                        "error": f"HTTP {r.status_code}"}
            data = (r.json() or {}).get("data") or {}
            total = float(data.get("total_credits") or 0)
            used = float(data.get("total_usage") or 0)
            # Суточный расход — из /key (второй запрос, он дешёвый).
            spent_today = None
            try:
                k = c.get("https://openrouter.ai/api/v1/key", headers=headers)
                if k.status_code == 200:
                    kd = (k.json() or {}).get("data") or {}
                    spent_today = round(float(kd.get("usage_daily") or 0), 4)
            except (httpx.HTTPError, ValueError):
                pass
        return {"amount": round(total - used, 4), "currency": "USD",
                "available": (total - used) > 0, "error": "",
                "total_credits": total, "total_usage": used,
                "spent_today": spent_today}
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("не удалось получить баланс OpenRouter: %s", exc)
        return {"amount": None, "currency": "USD", "available": False,
                "error": str(exc)[:80]}


def fetch_all(timeout: int = 15) -> dict[str, dict]:
    """Балансы всех настроенных провайдеров: {"deepseek": …, "openrouter": …}."""
    out: dict[str, dict] = {}
    s = get_settings()
    if s.deepseek_api_key:
        out["deepseek"] = fetch_deepseek(timeout)
    if s.openrouter_api_key:
        out["openrouter"] = fetch_openrouter(timeout)
    return out


def days_left(amount: float | None, daily: float = FALLBACK_DAILY_SPEND) -> int | None:
    """Грубая оценка «на сколько дней хватит»."""
    if amount is None or daily <= 0:
        return None
    return max(0, int(amount / daily))


def record_all() -> dict[str, dict]:
    """Получить балансы и записать замеры в общую историю (по провайдерам)."""
    from ..database import repo

    out = fetch_all()
    for provider, b in out.items():
        if b.get("amount") is not None:
            b["snapshot"] = repo.add_balance_snapshot(
                b["amount"], b.get("currency", "USD"), provider=provider)
    return out


def with_dynamics(days: int = 7) -> dict:
    """Балансы по провайдерам + динамика трат каждого.

    Возвращает {"providers": {имя: {...}}, "total": {...}} — total нужен для
    строки «всего на счетах», динамика считается раздельно.
    """
    from ..database import repo

    providers_data = record_all()
    for name, b in providers_data.items():
        history = repo.balance_history(days=days, provider=name)
        b["spent_today"] = repo.balance_spent_since(hours=24, provider=name)
        b["spent_week"] = repo.balance_spent_since(hours=24 * 7, provider=name)
        b["by_day"] = repo.balance_spent_by_day(days=days, provider=name)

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
            per_day = week / (min(span_hours, 24 * 7) / 24)
            b["days_left"] = max(0, int(b["amount"] / per_day)) if per_day > 0 else None
            b["daily_spend"] = round(per_day, 4)
            b["estimate_source"] = "факт"
        else:
            b["days_left"] = days_left(b.get("amount"))
            b["daily_spend"] = FALLBACK_DAILY_SPEND if b.get("amount") else None
            b["estimate_source"] = "среднее"

    amounts = [b["amount"] for b in providers_data.values() if b.get("amount") is not None]
    total = {
        "amount": round(sum(amounts), 4) if amounts else None,
        "currency": "USD",
        "providers_count": len(providers_data),
    }
    return {"providers": providers_data, "total": total}


def _fmt(amount: float | None, currency: str = "USD") -> str:
    if amount is None:
        return "—"
    sign = "$" if currency == "USD" else ""
    return f"{sign}{amount:.2f}"


def provider_text(name: str, b: dict) -> str:
    """Человеческий текст по одному провайдеру."""
    label = {"deepseek": "DeepSeek", "openrouter": "OpenRouter"}.get(name, name)
    if b.get("amount") is None:
        return f"{label}: не удалось узнать ({b.get('error') or 'ошибка'})"

    lines = [f"{label}: {_fmt(b['amount'], b.get('currency', 'USD'))}"]
    if b["amount"] < LOW_BALANCE:
        lines.append("  мало — пополни, иначе агент остановится")
    left = b.get("days_left")
    if left is not None:
        src = b.get("estimate_source")
        tail = " (по среднему, данных мало)" if src == "среднее" else " (по факту)"
        lines.append(f"  хватит примерно на {left} дн.{tail}")

    parts = []
    if b.get("spent_today") is not None:
        parts.append(f"за сутки {_fmt(b['spent_today'])}")
    if b.get("spent_week") is not None:
        parts.append(f"за неделю {_fmt(b['spent_week'])}")
    if parts:
        lines.append("  потрачено: " + ", ".join(parts))

    by_day = b.get("by_day") or []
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
                chunks.append(f"{names[wd]} {_fmt(d['spent'])}")
        if chunks:
            lines.append("  по дням: " + ", ".join(chunks))
    return "\n".join(lines)


def as_text(data: dict) -> str:
    """Текст для Telegram: каждый провайдер отдельно + итог."""
    providers_data = data.get("providers") or {}
    if not providers_data:
        return "Балансы недоступны: ни один провайдер не настроен."

    blocks = [provider_text(name, b) for name, b in providers_data.items()]
    total = data.get("total") or {}
    if total.get("amount") is not None and total.get("providers_count", 0) > 1:
        blocks.append(f"Всего на счетах: {_fmt(total['amount'])}")
    return "\n\n".join(blocks)
