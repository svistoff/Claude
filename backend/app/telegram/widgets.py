"""HTML-виджеты Telegram (Bot API 10.4, ноябрь 2026).

Виджет — маленький HTML-документ внутри сообщения: Telegram рисует его нативно,
в цветах чата. Сеть внутри виджета запрещена; единственный выход —
``TelegramWidget.request()`` (до 64 байт), который приходит боту update'ом
``widget_query``. Состояние (``chat_data``) пишет только бот.

Ограничения, которые держим в голове (иначе Telegram откажет):
- HTML ≤ 32768 байт и ≤ 4096 байт после сжатия;
- chat_data ≤ 1024 байт; запрос виджета ≤ 64 байт; ответ бота ≤ 1024 байт;
- ответ на запрос — за 15 секунд;
- в продакшене виджеты работают только в личном чате с ботом.

Цвета берём из CSS-переменных (--tg-theme-*): виджет выглядит частью чата и
работает в светлой и тёмной теме.
"""

from __future__ import annotations

import html
import json

# Сколько задач показывать в плане (остальное — в тексте сообщения).
PLAN_ROWS = 6


def escape(text: str) -> str:
    return html.escape(str(text or ""), quote=True)


def state_json(data: dict) -> str:
    """Компактный JSON для chat_data (лимит 1024 байта)."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def short_title(task: dict, limit: int) -> str:
    """Короткое название задачи без истории заметок."""
    from ..mentor.tasks_view import split_task

    title, status, _ = split_task(task.get("text", ""))
    text = title or str(task.get("text", ""))
    if status:
        text = f"{text} — {status}"
    return text if len(text) <= limit else text[: limit - 1] + "…"


COMMON_CSS = """
body{margin:0;padding:10px 12px;font:15px/1.35 system-ui,sans-serif}
.hint{color:var(--tg-theme-hint-color);font-size:13px}
.big{font:600 26px/1.1 system-ui,sans-serif}
.row{display:flex;align-items:center;gap:6px;padding:5px 0;
     border-bottom:1px solid var(--tg-theme-section-separator-color)}
.row:last-of-type{border-bottom:none}
.t{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.n{color:var(--tg-theme-hint-color);font-size:13px}
button{padding:5px 10px;font-size:14px;border-radius:8px}
button.mini{padding:4px 8px;font-size:13px}
button.ghost{background:none;border:1px solid var(--tg-theme-section-separator-color);
             color:var(--tg-theme-text-color)}
"""


# --- План дня: счётчик + «Готово / Завтра» ----------------------------------

def plan_widget(tasks: list[dict], total: int | None = None) -> str:
    """План дня: счётчик оставшихся и кнопки на каждую задачу.

    Кнопки шлют боту ``done:<id>`` и ``tomorrow:<id>``; бот меняет chat_data,
    виджет перерисовывается по событию chatDataChanged.
    """
    rows = tasks[:PLAN_ROWS]
    total = total if total is not None else len(tasks)
    state = state_json({
        "left": total,
        "items": [{"id": t["id"], "n": short_title(t, 34)} for t in rows],
    })
    rows_html = "".join(
        f'<div class="row"><span class="n">#{t["id"]}</span>'
        f'<span class="t">{escape(short_title(t, 34))}</span>'
        f'<button class="mini" onclick="act(\'done:{t["id"]}\')">Готово</button>'
        f'<button class="mini ghost" onclick="act(\'tomorrow:{t["id"]}\')">Завтра</button>'
        f"</div>"
        for t in rows
    )
    return (
        f'<style>{COMMON_CSS}'
        ".head{display:flex;align-items:baseline;gap:8px;margin-bottom:6px}"
        "</style>"
        f'<div class="head"><span class="big" id="left">{total}</span>'
        '<span class="hint">осталось</span></div>'
        '<div class="hint" id="msg"></div>'
        f"{rows_html}"
        '<div class="hint" style="margin-top:8px">'
        "«Готово» закроет задачу и запишет её в итоги дня.</div>"
        "<script>"
        "const TW=window.TelegramWidget,$=(i)=>document.getElementById(i);"
        "let S=null;"
        "function draw(){if(TW&&TW.chatData){try{S=JSON.parse(TW.chatData)}catch(e){}}"
        "if(S&&typeof S.left==='number')$('left').textContent=S.left;}"
        "function act(cmd){$('msg').textContent='Сохраняю…';"
        "TW.request(cmd).then((a)=>{$('msg').textContent=(a&&a.result)?a.result:'';},"
        "(e)=>{$('msg').textContent=(e.code==='NOT_ALLOWED')"
        "?'Открой чат с ботом':'Не отправлено: '+e.code;});}"
        "if(TW)TW.onEvent('chatDataChanged',draw);draw();"
        "</script>"
    ), state


# --- Отчёт: полоски по дням недели ------------------------------------------

def week_bars_widget(days: list[dict]) -> tuple[str, str]:
    """Столбики «сколько сделано за день».

    days — [{"label": "пн", "date": "2026-11-24", "count": 3}, …]
    Возвращает (html, chat_data).
    """
    peak = max([d["count"] for d in days] + [1])
    bars = "".join(
        f'<div class="col"><div class="val">{d["count"] or ""}</div>'
        f'<div class="bar" style="height:{max(4, round(d["count"] / peak * 62))}px"></div>'
        f'<div class="lbl">{escape(d["label"])}</div></div>'
        for d in days
    )
    total = sum(d["count"] for d in days)
    state = state_json({"total": total,
                        "days": [{"l": d["label"], "c": d["count"]} for d in days]})
    html_text = (
        f"<style>{COMMON_CSS}"
        ".bars{display:flex;align-items:flex-end;gap:6px;margin:8px 0 2px}"
        ".col{flex:1;display:flex;flex-direction:column;align-items:center;gap:3px}"
        ".bar{width:100%;border-radius:6px 6px 2px 2px;background:var(--tg-theme-button-color)}"
        ".val{font-size:12px;color:var(--tg-theme-hint-color);height:14px}"
        ".lbl{font-size:12px;color:var(--tg-theme-hint-color)}"
        "</style>"
        f'<div><span class="big">{total}</span>'
        '<span class="hint"> дел за неделю</span></div>'
        f'<div class="bars">{bars}</div>'
        '<div class="hint">Каждый столбик — закрытые дела за день.</div>'
    )
    return html_text, state


# --- Рулетка: за что взяться ------------------------------------------------

def roulette_widget(tasks: list[dict]) -> str:
    """Рулетка: выбирает задачу за человека, чтобы не выбирать самому."""
    pool = [{"id": t["id"], "n": short_title(t, 40)} for t in tasks[:24]]
    state = state_json({"pool": pool})
    return (
        f"<style>{COMMON_CSS}"
        ".pick{margin:10px 0;min-height:56px;display:flex;align-items:center;"
        "justify-content:center;text-align:center;font:600 17px/1.3 system-ui,sans-serif;"
        "border-radius:14px;padding:10px 12px;background:var(--tg-theme-secondary-bg-color)}"
        ".spin{width:100%;padding:11px;font:600 16px system-ui,sans-serif;"
        "background:var(--tg-theme-button-color);color:var(--tg-theme-button-text-color);"
        "border:none}"
        "</style>"
        '<div class="hint">Не можешь выбрать? Пусть решит случай.</div>'
        '<div class="pick" id="pick">Нажми «Крутить»</div>'
        '<button class="spin" id="spin" onclick="spin()">Крутить</button>'
        '<div class="hint" id="msg" style="margin-top:8px"></div>'
        "<script>"
        "const TW=window.TelegramWidget,$=(i)=>document.getElementById(i);"
        "let pool=[],busy=false;"
        "if(TW&&TW.chatData){try{pool=JSON.parse(TW.chatData).pool||[]}catch(e){}}"
        "function spin(){"
        "if(busy)return;"
        "if(!pool.length){$('msg').textContent='Нет открытых задач — заведи: «запиши задачу …»';return;}"
        "busy=true;$('msg').textContent='';let n=0;"
        "const timer=setInterval(()=>{"
        "const t=pool[Math.floor(Math.random()*pool.length)];"
        "$('pick').textContent='#'+t.id+' '+t.n;"
        "if(++n>9){clearInterval(timer);"
        "const c=pool[Math.floor(Math.random()*pool.length)];"
        "$('pick').textContent='#'+c.id+' — '+c.n;"
        "if(TW&&TW.HapticFeedback){try{TW.HapticFeedback.impactOccurred('light')}catch(e){}}"
        "if(TW)TW.request('focus:'+c.id).then("
        "(a)=>{$('msg').textContent=(a&&a.result)?a.result:'';busy=false;},"
        "()=>{busy=false;});else busy=false;}},70);}"
        "</script>"
    ), state


# --- Тикер баланса ИИ --------------------------------------------------------

def balance_widget(balance: dict) -> str:
    """Тикер остатка на балансе ИИ: сумма, полоска запаса, кнопка «Обновить».

    balance — {"amount": 0.05, "currency": "USD", "days_left": 12|None,
               "spent_today": 0.02|None, "spent_week": 0.1|None,
               "by_day": [{"date","spent","amount_end"}]}
    """
    amount = float(balance.get("amount") or 0)
    currency = balance.get("currency", "USD")
    sign = "$" if currency == "USD" else ""
    days = balance.get("days_left")
    width = 100 if days is None else max(3, min(100, round(days / 30 * 100)))
    level = "low" if amount < 1 else ("mid" if amount < 5 else "ok")
    tip = ("Пополни, иначе агент остановится." if level == "low"
           else "Хватает с запасом." if level == "ok" else "Запас небольшой.")
    if days:
        tip += f" Хватит примерно на {days} дн."

    # Динамика: сколько потрачено за сутки/неделю и столбики по дням.
    spent_today = balance.get("spent_today")
    spent_week = balance.get("spent_week")
    dyn_parts: list[str] = []
    if spent_today is not None:
        dyn_parts.append(f"за сутки {sign}{spent_today:.2f}")
    if spent_week is not None:
        dyn_parts.append(f"за неделю {sign}{spent_week:.2f}")
    dyn_line = ("Потрачено: " + ", ".join(dyn_parts)) if dyn_parts else ""

    by_day = balance.get("by_day") or []
    bars = ""
    if any(d.get("spent") for d in by_day):
        names = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
        import datetime as _dt
        peak = max([d.get("spent") or 0 for d in by_day] + [0.0001])
        parts = []
        for d in by_day:
            try:
                wd = _dt.date.fromisoformat(d["date"]).weekday()
            except (ValueError, KeyError):
                wd = 0
            spent = d.get("spent") or 0
            height = max(3, round(spent / peak * 34))
            parts.append(
                f'<div class="col"><div class="b" style="height:{height}px"></div>'
                f'<div class="lbl">{names[wd]}</div></div>')
        bars = ('<div class="bars">' + "".join(parts) + "</div>"
                '<div class="hint">Траты по дням</div>')

    state = state_json({"amount": f"{sign}{amount:.2f}",
                        "days_left": days if days is not None else -1,
                        "spent_week": spent_week if spent_week is not None else -1})
    return (
        f"<style>{COMMON_CSS}"
        ".tick{display:flex;align-items:baseline;gap:8px}"
        ".low .big{color:var(--tg-theme-destructive-text-color)}"
        ".track{height:6px;border-radius:3px;background:var(--tg-theme-secondary-bg-color);"
        "margin:8px 0 6px;overflow:hidden}"
        ".fill{height:100%;border-radius:3px;background:var(--tg-theme-button-color)}"
        ".bars{display:flex;align-items:flex-end;gap:5px;margin:10px 0 2px}"
        ".col{flex:1;display:flex;flex-direction:column;align-items:center;gap:2px}"
        ".b{width:100%;border-radius:4px 4px 1px 1px;background:var(--tg-theme-button-color)}"
        ".lbl{font-size:11px;color:var(--tg-theme-hint-color)}"
        "</style>"
        f'<div class="{level}">'
        '<div class="tick">'
        f'<span class="big" id="amt">{sign}{amount:.2f}</span>'
        f'<span class="hint">{escape(currency)}</span></div>'
        f'<div class="track"><div class="fill" style="width:{width}%"></div></div>'
        f'<div class="hint" id="tip">{tip}</div></div>'
        + (f'<div class="hint" id="dyn" style="margin-top:6px">{dyn_line}</div>'
           if dyn_line else '<div class="hint" id="dyn" style="margin-top:6px"></div>')
        + bars +
        '<button class="mini ghost" style="margin-top:8px" onclick="upd()">Обновить</button>'
        '<div class="hint" id="msg" style="margin-top:6px"></div>'
        "<script>"
        "const TW=window.TelegramWidget,$=(i)=>document.getElementById(i);"
        "function upd(){$('msg').textContent='Спрашиваю…';"
        "TW.request('balance').then((a)=>{"
        "try{const d=JSON.parse(a.result);$('amt').textContent=d.amount;"
        "if(d.dyn)$('dyn').textContent=d.dyn;"
        "$('msg').textContent='Обновлено только что.';}"
        "catch(e){$('msg').textContent='Не понял ответ';}},"
        "(e)=>{$('msg').textContent='Не вышло: '+e.code;});}"
        "</script>"
    ), state


# --- Служебное ---------------------------------------------------------------

MAX_HTML = 32768


def check_size(html_text: str) -> tuple[bool, str]:
    """Проверить размер HTML так, как это сделает Telegram (грубо)."""
    size = len(html_text.encode("utf-8"))
    if size > MAX_HTML:
        return False, f"HTML {size} байт — больше лимита {MAX_HTML}"
    return True, f"{size} байт"


def state_size(state: str) -> tuple[bool, str]:
    size = len(state.encode("utf-8"))
    if size > 1024:
        return False, f"состояние {size} байт — больше 1024"
    return True, f"{size} байт"
