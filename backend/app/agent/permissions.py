"""Классификация действий агента: allow / confirm / block.

Опасные команды терминала и git push требуют подтверждения пользователя (раздел 10 ТЗ).
Некоторые (mkfs, dd if=, fork bomb) блокируются полностью.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Any

from ..config import AppConfig
from . import humanize

ALLOW = "allow"
CONFIRM = "confirm"
BLOCK = "block"


@dataclass
class Decision:
    action: str          # allow | confirm | block
    reason: str = ""      # почему спрашиваем (коротко)
    preview: str = ""     # техническая команда — по кнопке «Показать команду»
    human: str = ""       # что произойдёт, обычными словами (основной текст)


def _command_preview(name: str, args: dict[str, Any]) -> str:
    if name == "terminal":
        return str(args.get("command", "")).strip()
    if name == "git":
        a = args.get("args", [])
        if isinstance(a, list):
            return "git " + " ".join(str(x) for x in a)
        return f"git {a}"
    return name


def classify(name: str, args: dict[str, Any], config: AppConfig) -> Decision:
    """Классифицировать действие и сразу добавить человеческое описание.

    Описание заполняется здесь, в одном месте: любой новый путь внутри
    _classify() автоматически получает понятный текст для пользователя.
    """
    decision = _classify(name, args, config)
    if not decision.human:
        decision.human = humanize.describe(name, args, reason=decision.reason)
    return decision


def _classify(name: str, args: dict[str, Any], config: AppConfig) -> Decision:
    policy = config.terminal_policy

    # Терминал: проверяем blocked/confirm по подстрокам.
    if name == "terminal":
        command = str(args.get("command", ""))
        low = command.lower()
        for pat in policy.blocked:
            if pat.lower() in low or _regexish(pat, command):
                return Decision(BLOCK, f"Команда содержит запрещённый паттерн: {pat}",
                                _command_preview(name, args))
        # find -delete / -exec удаляет файлы и запускает чужие программы.
        if "-delete" in low or "-exec" in low:
            return Decision(CONFIRM, "Команда удаляет файлы или запускает другие программы.",
                            _command_preview(name, args))
        # Просмотр (ls, cat, grep…) ничего не меняет — не спрашиваем.
        if _is_read_only(command):
            return Decision(ALLOW, preview=_command_preview(name, args))
        for pat in policy.confirm:
            if pat.lower() in low:
                return Decision(CONFIRM, f"Потенциально опасная команда ({pat}).",
                                _command_preview(name, args))
        return Decision(ALLOW, preview=_command_preview(name, args))

    # Git: push и деструктивные подкоманды требуют подтверждения.
    if name == "git":
        a = args.get("args", [])
        parts = a if isinstance(a, list) else str(a).split()
        parts_l = [str(p).lower() for p in parts]
        if not parts_l:
            return Decision(ALLOW)
        sub = parts_l[0]
        if sub == "push":
            # Прямой push в main/master — особенно подтверждать (раздел 12 ТЗ).
            to_protected = any(b in parts_l for b in ("main", "master"))
            reason = ("git push в защищённую ветку (main/master)!"
                      if to_protected else "git push отправит изменения в remote.")
            return Decision(CONFIRM, reason, _command_preview(name, args))
        if sub == "reset" and "--hard" in parts_l:
            return Decision(CONFIRM, "git reset --hard уничтожит незакоммиченные изменения.",
                            _command_preview(name, args))
        if sub in ("checkout", "clean") and ("-f" in parts_l or "--force" in parts_l or "-fd" in parts_l):
            return Decision(CONFIRM, "Принудительная git-операция может удалить изменения.",
                            _command_preview(name, args))
        return Decision(ALLOW, preview=_command_preview(name, args))

    # Браузер: клик/ввод по «опасным» элементам (удаление/оплата/публикация/отправка).
    if name == "browser":
        action = str(args.get("action", "")).lower()
        if action in ("click", "type", "select"):
            target = f"{args.get('text', '')} {args.get('selector', '')} {args.get('value', '')}".lower()
            for kw in config.browser.dangerous_keywords:
                if kw.lower() in target:
                    return Decision(CONFIRM, f"Потенциально опасное действие в браузере ({kw}).",
                                    f"browser {action}: {target.strip()[:80]}")
        return Decision(ALLOW)

    # GitHub: создание PR — внешнее действие, требует подтверждения.
    if name == "github":
        if str(args.get("action", "")).lower() == "create_pr":
            return Decision(CONFIRM, "Создание Pull Request на GitHub.",
                            f"PR: {args.get('title', '(без заголовка)')}")
        return Decision(ALLOW)

    # Файловые/поисковые инструменты — разрешены (границы проверяются в самих tools).
    return Decision(ALLOW)


def _regexish(pattern: str, text: str) -> bool:
    """Поддержка спец-паттернов вроде fork bomb, где подстрока ненадёжна."""
    try:
        return re.search(re.escape(pattern), text) is not None
    except re.error:
        return False


# --- Только чтение: такие команды не спрашивая выполняем ---------------------
# Агент часто осматривает сервер (ls, cat, grep по конфигам). Спрашивать
# разрешение на каждый просмотр — шум: пользователь получает десяток запросов
# «разрешить?» и перестаёт их читать, а это хуже, чем не спрашивать вовсе.
# Список намеренно узкий: программа обязана ничего не менять, а вся команда
# (включая все части после ; && |) должна состоять только из таких программ.
_READ_ONLY_CMDS = {
    "ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "wc", "pwd",
    "stat", "file", "tree", "df", "du", "free", "ps", "uname", "whoami", "id",
    "date", "uptime", "hostname", "which", "echo", "printf", "sort", "uniq",
    "cut", "tr", "diff", "md5sum", "sha256sum", "basename", "dirname",
    "realpath", "readlink", "ss", "netstat", "nproc", "lscpu",
}
# Флаги, которые превращают «чтение» в изменение.
_UNSAFE_FLAGS = ("-delete", "--delete", "-exec", "--exec")


def _read_only_program(prog: str, flags: list[str]) -> bool:
    """Программа из белого списка и её флаги не меняют файлы."""
    if any(f in _UNSAFE_FLAGS or f.startswith(("-exec", "--exec", "--delete")) for f in flags):
        return False
    # `sed -i` правит файл на месте; `grep -i` — просто регистр, это чтение.
    if prog == "sed" and any(f == "-i" or f.startswith("--in-place") or f.startswith("-i")
                             for f in flags):
        return False
    return True


def _is_read_only(command: str) -> bool:
    """Команда ничего не меняет: ни записи в файлы, ни изменения состояния.

    Консервативно: при любом сомнении возвращаем False — тогда сработает
    обычная политика подтверждений.
    """
    cmd = (command or "").strip()
    if not cmd:
        return False
    # `2>/dev/null`, `1>&2` и подобное — это отбрасывание вывода, а не запись
    # в файл. Убираем такие редиректы, иначе `grep … 2>/dev/null` выглядел бы
    # как изменение файла и требовал подтверждения (а он безобиден).
    cmd = re.sub(r"\d?>>?\s*/dev/null", " ", cmd)
    cmd = re.sub(r"\d?>&\d", " ", cmd)
    # Осталась настоящая запись в файл, подстановки, бэктики — сразу нет.
    if ">" in cmd or "`" in cmd or "$(" in cmd or "${" in cmd:
        return False
    for raw in re.split(r"\|\||&&|;|\|", cmd):
        seg = raw.strip()
        if not seg:
            continue
        try:
            parts = shlex.split(seg)
        except ValueError:
            return False
        if not parts:
            continue
        prog = parts[0].lower().rsplit("/", 1)[-1]
        if prog not in _READ_ONLY_CMDS:
            return False
        if not _read_only_program(prog, parts[1:]):
            return False
    return True
