"""Тесты человеческих описаний в запросе подтверждения.

Пользователь не программист: вместо «git push -u origin main» он должен
прочитать «Отправить изменения в основную ветку проекта на GitHub». Код
остаётся доступным отдельно (preview), но основным текстом не является.
"""

from __future__ import annotations

import pytest

from app.agent import humanize
from app.agent.permissions import classify
from app.config import AppConfig, TerminalPolicy

CFG = AppConfig(terminal_policy=TerminalPolicy(
    blocked=["mkfs", "dd if="],
    confirm=["rm -rf", "rm -r", "git push", "systemctl restart", "systemctl stop",
             "apt install", "chmod -R", "docker system prune", "nginx", "certbot"],
))


def _confirm(name: str, args: dict):
    d = classify(name, args, CFG)
    assert d.action == "confirm", f"{name} {args} → {d.action}"
    return d


# --- Терминал: опасные операции понятными словами -----------------------------

def test_rm_rf_explains_deletion():
    d = _confirm("terminal", {"command": "rm -rf /var/www/old-site"})
    assert "Удалить папку" in d.human
    assert "/var/www/old-site" in d.human
    assert "нельзя" in d.human.lower()          # предупреждение о необратимости
    # Кода в человеческом тексте нет.
    assert "rm -rf" not in d.human
    assert d.preview == "rm -rf /var/www/old-site"   # но он сохранён


def test_rm_file_vs_folder():
    folder = _confirm("terminal", {"command": "rm -rf /var/www/x"}).human
    file = _confirm("terminal", {"command": "rm -r /var/www/x"}).human
    assert "папку" in folder.lower()
    assert "папку" in file.lower()


def test_git_push_main_warns_about_main_branch():
    d = _confirm("git", {"args": ["push", "origin", "main"]})
    assert "ОСНОВНУЮ ветку" in d.human
    assert "main" not in d.human.split("ОСНОВНУЮ")[0]


def test_git_push_feature_branch_is_calm():
    d = _confirm("git", {"args": ["push", "-u", "origin", "feature/mcp"]})
    assert "ОСНОВНУЮ" not in d.human
    assert "feature/mcp" in d.human


def test_systemctl_restart_explains_downtime():
    d = _confirm("terminal", {"command": "systemctl restart ai-agent"})
    assert "Перезапустить службу" in d.human
    assert "ai-agent" in d.human
    assert "недоступна" in d.human


def test_apt_install_names_package():
    d = _confirm("terminal", {"command": "apt install nginx"})
    assert "Установить программу" in d.human
    assert "nginx" in d.human


def test_chmod_recursive_explained():
    d = _confirm("terminal", {"command": "chmod -R 777 /var/www"})
    assert "права доступа" in d.human
    assert "рекурсивно" in d.human


def test_docker_prune_explained():
    d = _confirm("terminal", {"command": "docker system prune -af"})
    assert "Docker" in d.human and "место на диске" in d.human


def test_nginx_and_certbot_explained():
    nginx = _confirm("terminal", {"command": "nginx -t && systemctl reload nginx"}).human
    assert "nginx" in nginx.lower()
    assert "настройк" in nginx.lower() or "сайты" in nginx.lower()
    cert = _confirm("terminal", {"command": "certbot renew"}).human
    assert "сертификат" in cert.lower()


# --- Составные команды: предупреждаем о главном -------------------------------

def test_chain_warns_about_push_not_add():
    d = _confirm("terminal", {"command": "cd /opt/ai-agent && git add -A && git push"})
    assert "GitHub" in d.human
    assert "действий" in d.human          # честно: в команде несколько действий


def test_chain_warns_about_rm_when_mixed():
    d = _confirm("terminal", {"command": "cd /tmp && ls && rm -rf /var/www/data"})
    assert "Удалить папку" in d.human


# --- Никогда не пустой и без кода -------------------------------------------

NOT_LEAKY = ("rm -rf", "systemctl", "apt-get", "--force", "git push", "-R 777")


@pytest.mark.parametrize("command", [
    "rm -rf /var/www/a",
    "systemctl restart nginx",
    "apt install nginx",
    "chmod -R 777 /var/www",
    "docker system prune -af",
    "certbot renew",
])
def test_human_text_has_no_technical_code(command):
    d = classify("terminal", {"command": command}, CFG)
    for token in NOT_LEAKY:
        assert token not in d.human, f"код «{token}» попал в текст: {d.human}"


def test_human_always_present_for_confirm():
    """Любой запрос подтверждения обязан иметь человеческий текст."""
    cases = [
        ("terminal", {"command": "rm -rf /x"}),
        ("git", {"args": ["push", "origin", "main"]}),
        ("browser", {"action": "click", "text": "Удалить"}),
        ("github", {"action": "create_pr", "title": "fix"}),
    ]
    for name, args in cases:
        d = classify(name, args, CFG)
        assert d.action == "confirm"
        assert d.human and len(d.human) > 10, (name, args, d.human)


def test_human_is_short_enough():
    d = classify("terminal", {"command": "rm -rf " + "/very/long/path" * 40}, CFG)
    assert len(d.human) <= humanize.MAX_LEN + 20


# --- Браузер и GitHub ---------------------------------------------------------

def test_browser_click_explained():
    d = classify("browser", {"action": "click", "text": "Удалить аккаунт",
                             "url": "https://site.ru/settings"}, CFG)
    assert "Нажать" in d.human
    assert "Удалить аккаунт" in d.human
    assert "site.ru" in d.human


def test_github_pr_explained():
    d = classify("github", {"action": "create_pr", "title": "fix: меню"}, CFG)
    assert "запрос на слияние" in d.human
    assert "fix: меню" in d.human


# --- Неизвестная программа не роняет описание --------------------------------

def test_unknown_program_still_described():
    text = humanize.describe_terminal("someweirdtool --kill-all /var/www")
    assert "someweirdtool" in text


def test_empty_command_does_not_crash():
    assert humanize.describe_terminal("") == "Выполнить команду на сервере."


# --- События цикла содержат human -------------------------------------------

def test_loop_emits_human_in_confirm_event():
    """Агент обязан передать human в событии confirm_required."""
    import asyncio

    from app.agent.loop import run_agent
    from app.agent.runtime import RunState
    from app.llm.base import LLMProvider, ToolCall
    from app.tools.base import ToolContext

    class FakeProvider(LLMProvider):
        def __init__(self):
            self.model = "fake"
            self.calls = 0

        async def stream(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                yield {"type": "tool_calls",
                       "calls": [ToolCall("c1", "terminal", {"command": "rm -rf /tmp/x"})]}
            else:
                yield {"type": "text", "delta": "ок"}

    run = RunState(session_id="h")
    cfg = AppConfig(terminal_policy=TerminalPolicy(confirm=["rm -rf"]))
    ctx = ToolContext(project_name="t", project_root=__import__("pathlib").Path("/tmp"), config=cfg)

    async def scenario():
        events = []
        gen = run_agent(run=run, provider=FakeProvider(), ctx=ctx,
                        history=[{"role": "user", "content": "удали"}], config=cfg)
        async for ev in gen:
            events.append(ev)
            if ev.get("type") == "confirm_required":
                run.resolve_confirmation(ev["id"], False)   # сразу отменяем
                break
        return events

    events = asyncio.run(scenario())
    confirm = [e for e in events if e.get("type") == "confirm_required"]
    assert confirm, events
    assert "human" in confirm[0]
    assert "Удалить папку" in confirm[0]["human"]
