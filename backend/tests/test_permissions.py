"""Политика подтверждений: просмотр без вопросов, изменение — с разрешения."""

from __future__ import annotations

import pytest

from app.agent import permissions as p
from app.config import get_app_config


def _classify(name: str, args: dict):
    return p.classify(name, args, get_app_config())


def _term(command: str):
    return _classify("terminal", {"command": command})


# --- Просмотр не требует разрешения (меньше лишних вопросов) ----------------

@pytest.mark.parametrize("command", [
    "ls /etc/nginx/sites-enabled/",
    'grep -rn "server_name" /etc/nginx/sites-enabled/*',
    "cat /etc/nginx/nginx.conf",
    "ls; echo ---; grep -rn nginx /etc/nginx/ | head -30",
    "df -h && free -m",
    "ps aux | grep uvicorn",
    "tail -100 /var/log/ai-agent/agent.log",
    "pwd",
])
def test_read_only_commands_allowed(command):
    d = _term(command)
    assert d.action == p.ALLOW, command


# --- Изменение по-прежнему требует подтверждения ---------------------------

@pytest.mark.parametrize("command", [
    "rm -rf /tmp/x",
    "systemctl restart ai-agent",
    "nginx -s reload",                       # правка/перезапуск nginx
    "certbot renew",
    "sed -i 's/a/b/' /etc/nginx/nginx.conf", # -i меняет файл
    "echo hi > /etc/nginx/nginx.conf",       # запись в файл
    "ls && rm -rf build",                    # в цепочке есть удаление
    "cat x | tee /etc/passwd",               # tee пишет
    "find . -name '*.log' -delete",
    "find . -name '*.py' -exec rm {} \\;",
])
def test_mutating_commands_require_confirmation(command):
    d = _term(command)
    assert d.action == p.CONFIRM, command


# --- Запрещённое остаётся запрещённым даже при просмотре -------------------

@pytest.mark.parametrize("command", [
    "mkfs.ext4 /dev/sdb",
    "dd if=/dev/zero of=/dev/sda",
    ":(){:|:&};:",
])
def test_blocked_has_priority(command):
    assert _term(command).action == p.BLOCK, command


# --- Экранирование и подстановки не считаем «просмотром» -------------------

@pytest.mark.parametrize("command", [
    "ls $(rm -rf /tmp/x)",
    "cat `echo /etc/passwd`",
    "grep -rn x /etc/nginx/ ; rm -rf /tmp/y",
    "echo ${HOME}",
])
def test_substitutions_not_treated_as_read_only(command):
    assert p._is_read_only(command) is False, command


def test_plain_copy_is_not_annoying():
    """cp/mv не спрашиваем: они не реже нужны, чем write_file (тот без вопроса)."""
    assert _term("cp -r src dst").action == p.ALLOW


def test_read_only_with_redirect_is_allowed():
    """`grep … 2>/dev/null` — чтение, а не запись: спрашивать нельзя.

    Именно на этом бот просил разрешение за безобидный поиск по конфигам.
    """
    cmd = ('grep -rl "content-radar" /etc/nginx/sites-enabled/ 2>/dev/null; '
           'echo ---; grep -rn "server_name" /etc/nginx/sites-enabled/* 2>/dev/null '
           '| grep -i radar | head')
    assert _term(cmd).action == p.ALLOW


@pytest.mark.parametrize("command", [
    "ls /etc/nginx/sites-enabled/ 2>/dev/null",
    "cat /etc/nginx/nginx.conf 2>&1 | head -20",
    "grep -i nginx /etc/nginx/nginx.conf",
    "ps aux | grep -i uvicorn",
    "df -h 2>/dev/null",
])
def test_reading_with_redirects_and_flags_needs_no_confirm(command):
    assert _term(command).action == p.ALLOW, command


@pytest.mark.parametrize("command", [
    "grep -rn x /etc/nginx/ > /tmp/out.txt",      # запись в файл
    "sed -i 's/a/b/' /etc/nginx/nginx.conf",      # -i меняет файл
    "find . -name '*.log' -delete",
])
def test_real_changes_still_confirm(command):
    assert _term(command).action == p.CONFIRM, command


def test_git_and_github_policy_unchanged():
    assert _classify("git", {"args": ["push", "origin", "main"]}).action == p.CONFIRM
    assert _classify("git", {"args": ["push", "origin", "main"]}).reason.startswith("git push")
    assert _classify("git", {"args": ["status"]}).action == p.ALLOW
    assert _classify("github", {"action": "create_pr", "title": "x"}).action == p.CONFIRM


def test_browser_dangerous_click_confirms():
    d = _classify("browser", {"action": "click", "text": "Удалить"})
    assert d.action == p.CONFIRM


# --- Текст запроса подтверждения в Telegram — по-человечески ---------------

def test_confirm_text_is_human():
    from app.telegram.gateway import _confirm_text

    ev = {"reason": "Потенциально опасная команда (nginx).",
          "preview": "nginx -s reload"}
    text = _confirm_text(ev)
    assert "Потенциально опасная" not in text      # без жаргона
    assert "Разрешишь?" in text
    assert "<pre><code>" in text                   # код с кнопкой «Скопировать»
    assert "nginx -s reload" in text


def test_confirm_text_shortens_long_command():
    from app.telegram.gateway import _confirm_text

    long_cmd = "\n".join(f"команда {i}" for i in range(40))
    text = _confirm_text({"reason": "Потенциально опасная команда (rm -rf).",
                          "preview": long_cmd})
    assert "команда 39" not in text                # не занимает весь экран
    assert "команда 0" in text
    assert "…" in text
