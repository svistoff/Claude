"""Классификация действий агента: allow / confirm / block.

Главный принцип — **безопасность по умолчанию**: команда, которую мы не
узнали, требует подтверждения, а не выполняется молча.

Раньше было наоборот: искались только известные опасные подстроки
(«rm -rf», «git push»), а всё остальное считалось безобидным. Из-за этого
без единого вопроса проходили, например:

    python3 -c "import shutil; shutil.rmtree('/var/www')"
    find /var/www -name '*.log' | xargs rm -f
    cat /dev/null | tee /etc/nginx/nginx.conf
    printf '' > /etc/nginx/sites-enabled/ai.svistoff.ru
    kill -9 $(pgrep -f postgres)

Теперь проверка идёт по трём слоям:

1. BLOCK — катастрофа, которой не должно быть никогда (формат диска, fork bomb).
2. CONFIRM — удаление, запись в системные пути, обёртки вроде `xargs`/`sh -c`,
   инлайн-код (`python -c`), смена служб и пакетов, неизвестная программа.
3. ALLOW — только чтение и явно безопасная рутина (сборка, тесты, локальный
   git), причём при отсутствии опасного содержимого.

Политика из config.yaml (`terminal_policy.confirm/blocked`) работает поверх:
она добавляет правила, а не отменяет эти.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Any

from ..config import AppConfig
from . import humanize
from . import perm_rules as R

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
    """Классифицировать действие и добавить человеческое описание.

    Описание заполняется в одном месте: любой новый путь внутри _classify()
    автоматически получает понятный текст для пользователя.
    """
    decision = _classify(name, args, config)
    if not decision.human:
        decision.human = humanize.describe(name, args, reason=decision.reason)
    return decision


def _classify(name: str, args: dict[str, Any], config: AppConfig) -> Decision:
    policy = config.terminal_policy

    if name == "terminal":
        command = str(args.get("command", ""))
        preview = _command_preview(name, args)
        low = command.lower()

        # --- Слой 1: запрещено навсегда ------------------------------------
        for pat in policy.blocked:
            if _config_hit(pat, command):
                return Decision(BLOCK, f"Команда содержит запрещённый паттерн: {pat}", preview)
        for pattern, why in R.CATASTROPHIC:
            if re.search(pattern, command, re.I):
                return Decision(BLOCK, f"Запрещено: {why}.", preview)

        # --- Слой 2: подтверждение -----------------------------------------
        for pat in policy.confirm:                       # правила из конфига
            if _config_hit(pat, command):
                return Decision(CONFIRM, f"Потенциально опасная команда ({pat}).", preview)

        hit = _confirm_trigger(command)
        if hit is not None:
            return Decision(CONFIRM, hit, preview)

        # --- Слой 3: разрешено ---------------------------------------------
        if _is_read_only(command):
            return Decision(ALLOW, preview=preview)
        if _is_safe_workflow(command):
            return Decision(ALLOW, preview=preview)

        # Неизвестное — спрашиваем. Это и есть закрытие дыры.
        return Decision(CONFIRM,
                        "Команда не распознана как безопасная — нужно твоё разрешение.",
                        preview)

    # Git: push и деструктивные подкоманды требуют подтверждения.
    if name == "git":
        a = args.get("args", [])
        parts = a if isinstance(a, list) else str(a).split()
        parts_l = [str(p).lower() for p in parts]
        if not parts_l:
            return Decision(ALLOW)
        sub = parts_l[0]
        if sub == "push":
            to_protected = any(b in parts_l for b in ("main", "master"))
            reason = ("git push в защищённую ветку (main/master)!"
                      if to_protected else "git push отправит изменения в remote.")
            return Decision(CONFIRM, reason, _command_preview(name, args))
        if sub == "reset" and "--hard" in parts_l:
            return Decision(CONFIRM, "git reset --hard уничтожит незакоммиченные изменения.",
                            _command_preview(name, args))
        if sub in ("checkout", "clean") and ("-f" in parts_l or "--force" in parts_l
                                             or "-fd" in parts_l):
            return Decision(CONFIRM, "Принудительная git-операция может удалить изменения.",
                            _command_preview(name, args))
        return Decision(ALLOW, preview=_command_preview(name, args))

    # Браузер: клик/ввод по «опасным» элементам (удаление/оплата/публикация).
    if name == "browser":
        action = str(args.get("action", "")).lower()
        if action in ("click", "type", "select"):
            target = (f"{args.get('text', '')} {args.get('selector', '')} "
                      f"{args.get('value', '')}").lower()
            for kw in config.browser.dangerous_keywords:
                if kw.lower() in target:
                    return Decision(CONFIRM,
                                    f"Потенциально опасное действие в браузере ({kw}).",
                                    f"browser {action}: {target.strip()[:80]}")
        return Decision(ALLOW)

    # GitHub: создание PR — внешнее действие, требует подтверждения.
    if name == "github":
        if str(args.get("action", "")).lower() == "create_pr":
            return Decision(CONFIRM, "Создание Pull Request на GitHub.",
                            f"PR: {args.get('title', '(без заголовка)')}")
        return Decision(ALLOW)

    # Файловые/поисковые инструменты — разрешены (границы проверяются в tools).
    return Decision(ALLOW)


def _regexish(pattern: str, text: str) -> bool:
    """Поддержка спец-паттернов вроде fork bomb, где подстрока ненадёжна."""
    try:
        return re.search(re.escape(pattern), text) is not None
    except re.error:
        return False


def _config_hit(pattern: str, command: str) -> bool:
    """Сработало ли правило из config.yaml именно как команда.

    Раньше проверялось вхождение подстроки во весь текст, и правило «nginx»
    требовало подтверждения на `cat /etc/nginx/nginx.conf` — то есть на чтение
    собственного конфига. Теперь однословное правило совпадает, только если
    это имя программы или начало команды; многословное («rm -rf», «apt install»)
    достаточно специфично, чтобы искать его подстрокой.
    """
    p = (pattern or "").strip().lower()
    if not p:
        return False
    for seg in _segments(command):
        if seg.prog == p or seg.raw.lower().startswith(p):
            return True
    if " " in p and p in command.lower():
        return True
    return False


# ============================================================================
#  Разбор команды на простые части
# ============================================================================
# Команды агента почти всегда начинаются с «cd /проект && …». Без пропуска
# `cd` любая команда считалась бы «неизвестной программой cd» и спрашивала бы
# разрешение каждый раз — это было бы невыносимо.

_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SHELL_KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "for",
                   "while", "until", "case", "esac", "{", "}", "(", ")", "!"}

# Heredoc: `cat > file <<'EOF' … EOF`. Тело — данные или код, а не команды
# оболочки, поэтому разбирать его как shell нельзя: внутри обычного Python
# встречаются `>`, «git push» в строке, слово «shutdown» в комментарии —
# и всё это давало ложные подтверждения.
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n\s*\2\s*(?=\n|$)",
                      re.S)
# Устройства, запись в которые ничего не меняет.
_NULL_DEVICES = ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/zero")


def _split_heredocs(command: str) -> tuple[str, list[str]]:
    """Разделить команду на shell-часть и тела heredoc.

    Тело заменяется на пустоту: разбирать Python-код как команды оболочки
    нельзя — слова `import`, `from`, `print` превращались в «неизвестные
    программы», и каждая такая команда требовала подтверждения.
    """
    bodies: list[str] = []

    def repl(m: re.Match) -> str:
        bodies.append(m.group(3))
        # Оставляем только первую строку (сам редирект), без тела.
        return m.group(0).split("\n", 1)[0]

    shell = _HEREDOC.sub(repl, command or "")
    return shell, bodies


def _strip_quoted(text: str) -> str:
    """Убрать содержимое кавычек: в строках `>` и `|` — это просто символы."""
    out = re.sub(r"'[^']*'", "''", text)
    out = re.sub(r'"(?:[^"\\]|\\.)*"', '""', out)
    return out


@dataclass
class _Segment:
    """Одна простая команда из цепочки: программа и её аргументы."""

    prog: str
    args: list[str]
    raw: str


def _split_shell(command: str) -> list[str]:
    """Разбить команду на части по `; && || |`, не трогая содержимое кавычек.

    Наивный `re.split` резал внутри кавычек: `python3 -c "import x; print(y)"`
    превращался в два «команды», и вторая (`print(y)`) считалась неизвестной
    программой — бот просил разрешение на чтение базы.
    """
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    i = 0
    n = len(command or "")
    while i < n:
        ch = command[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(command[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        # Границы команд: ; && || | и перевод строки.
        if ch in ";|\n":
            if ch == "|" and i + 1 < n and command[i + 1] == "|":
                parts.append("".join(buf))
                buf = []
                i += 2
                continue
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        if ch == "&" and i + 1 < n and command[i + 1] == "&":
            parts.append("".join(buf))
            buf = []
            i += 2
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _segments(command: str) -> list[_Segment]:
    """Разобрать команду на простые части, пропустив `cd` и обёртки."""
    out: list[_Segment] = []
    for raw in _split_shell(command):
        seg = raw.strip()
        if not seg:
            continue
        try:
            parts = shlex.split(seg)
        except ValueError:
            parts = seg.split()
        while parts and _ENV_ASSIGN.match(parts[0]):
            parts = parts[1:]
        parts = _strip_wrappers(parts)
        if not parts:
            continue
        prog = parts[0].lower().rsplit("/", 1)[-1]
        if prog in _SHELL_KEYWORDS or prog == "cd":
            continue
        out.append(_Segment(prog=prog, args=parts[1:], raw=seg))
    return out


def _strip_wrappers(parts: list[str]) -> list[str]:
    """Убрать `timeout 40`, `nice -n 5` и подобные безобидные обёртки."""
    while parts:
        prog = parts[0].lower().rsplit("/", 1)[-1]
        if prog == "timeout":
            rest = [p for p in parts[1:] if not p.startswith("-")]
            parts = rest[1:] if rest else []
        elif prog in R.NEUTRAL_WRAPPERS:
            parts = parts[1:]
            while parts and parts[0].startswith("-"):
                parts = parts[1:]
        else:
            break
    return parts


def _confirm_trigger(command: str) -> str | None:
    """Вернуть причину «нужно подтверждение» или None, если её нет.

    Команда разбирается на shell-часть и тела heredoc: внутри heredoc лежит
    код или данные, и читать их как команды оболочки нельзя — иначе обычные
    `>` и слово «shutdown» в комментарии давали ложные подтверждения.
    """
    shell, bodies = _split_heredocs(command)

    # Разрушающее содержимое ищем везде, включая код в heredoc: удаление
    # файлов опасно независимо от того, написано оно командой или в скрипте.
    for pattern, why in R.DESTRUCTIVE:
        if re.search(pattern, command, re.I):
            return f"В команде есть {why}."

    if re.search(r"\bsudo\b", shell, re.I):
        return "Команда запрашивает права администратора."

    # Инлайн-код: разрешаем, только если внутри нет выхода в оболочку и
    # разрушающих вызовов (их ловит DESTRUCTIVE выше). Иначе `python -c
    # "subprocess.run('rm -rf /')"` прошёл бы молча.
    if R.INLINE_CODE.search(shell) and R.SHELL_ESCAPE.search(command):
        return ("Команда выполняет код, который может запускать другие программы "
                "или менять систему.")

    plain = _strip_quoted(shell)
    for pattern, why in R.DANGEROUS_SUBCOMMANDS:
        if re.search(pattern, plain, re.I):
            return f"В команде есть {why}."

    # Запись в файл — всегда подтверждение. Для правки файлов проекта у агента
    # есть write_file/edit_file, которые работают без вопроса.
    if R.WRITE_ANYWHERE.search(plain) and not _only_devnull_redirects(plain):
        target = _write_target(plain)
        if target and _is_system_path(target):
            return f"Команда записывает в системный путь {target}."
        if target and not any(target.startswith(d) for d in _NULL_DEVICES):
            return f"Команда записывает данные в файл {target}."
        if not target:
            return "Команда пишет в файл — проверь, куда именно."

    for seg in _segments(shell):
        if seg.prog in R.DANGEROUS_WRAPPERS:
            return f"Команда запускает другую программу через «{seg.prog}»."
        if seg.prog in R.SHELLS and any(a in ("-c", "--command") for a in seg.args):
            return f"Команда передаёт произвольный скрипт в «{seg.prog} -c»."
        if seg.prog in R.DANGEROUS_PROGRAMS:
            return f"В команде есть {R.DANGEROUS_PROGRAMS[seg.prog]}."

    return None


def _only_devnull_redirects(command: str) -> bool:
    """В команде есть только отбрасывание вывода (2>/dev/null, 1>&2)."""
    cleaned = re.sub(r"\d?>>?\s*/dev/null", " ", command)
    cleaned = re.sub(r"\d?>&\d", " ", cleaned)
    return ">" not in cleaned


def _write_target(command: str) -> str:
    """Первый путь, в который команда пишет (для проверки на системный)."""
    m = re.search(r">>?\s*([^\s;&|]+)", command)
    if m:
        return m.group(1).strip("'\"")
    m = re.search(r"\btee\s+(?:-a\s+)?([^\s;&|]+)", command)
    if m:
        return m.group(1).strip("'\"")
    for seg in _segments(command):
        if seg.prog in ("cp", "mv", "install") and len(seg.args) >= 2:
            return seg.args[-1].strip("'\"")
    return ""


def _is_system_path(path: str) -> bool:
    p = (path or "").strip().strip("'\"")
    if not p:
        return False
    expanded = p.replace("$HOME", "~")
    return any(expanded.startswith(prefix) for prefix in R.SYSTEM_PREFIXES)


# ============================================================================
#  Слой 3: что разрешено без вопросов
# ============================================================================

def _read_only_program(prog: str, flags: list[str]) -> bool:
    """Программа из белого списка и её флаги не меняют файлы."""
    if any(f in R.UNSAFE_FLAGS or f.startswith(("-exec", "--exec", "--delete"))
           for f in flags):
        return False
    # `sed -i` правит файл на месте; `sed -n` — просто печать, это чтение.
    if prog == "sed" and any(f == "-i" or f.startswith("--in-place") or f.startswith("-i")
                             for f in flags):
        return False
    return True


def _is_read_only(command: str) -> bool:
    """Команда ничего не меняет: ни записи в файлы, ни изменения состояния.

    Консервативно: при любом сомнении возвращаем False — тогда сработает
    политика подтверждений.
    """
    shell, bodies = _split_heredocs(command or "")
    if bodies:
        return False            # внутри heredoc может быть что угодно
    cmd = shell.strip()
    if not cmd:
        return False
    # `2>/dev/null`, `1>&2` — это отбрасывание вывода, а не запись в файл.
    cmd = re.sub(r"\d?>>?\s*/dev/null", " ", cmd)
    cmd = re.sub(r"\d?>&\d", " ", cmd)
    # Настоящая запись в файл, подстановки, бэктики — сразу нет.
    if ">" in cmd or "`" in cmd or "$(" in cmd or "${" in cmd:
        return False
    for raw in _split_shell(cmd):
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
        if prog == "cd":
            continue
        if prog not in R.READ_ONLY_CMDS:
            return False
        if not _read_only_program(prog, parts[1:]):
            return False
    return True


def _is_safe_workflow(command: str) -> bool:
    """Сборка, тесты, локальный git, просмотр состояния служб.

    Проверяется после триггеров подтверждения, поэтому «безопасная программа
    с опасным аргументом» всё равно потребует разрешения.
    """
    shell, _ = _split_heredocs(command or "")
    segs = _segments(shell)
    if not segs:
        return False
    for seg in segs:
        if not _segment_is_safe(seg):
            return False
    return True


def _git_sub_is_safe(args: list[str]) -> bool:
    """Безопасна ли git-команда: подкоманда после глобальных флагов.

    `git -c user.name="AI Agent" commit -m "…"` — обычный коммит, но наивный
    разбор брал первым аргументом «-c» и считал команду неизвестной.
    """
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-c":                 # git -c ключ=значение <подкоманда>
            i += 2
            continue
        if a == "-C":                 # git -C каталог <подкоманда>
            i += 2
            continue
        if a in ("--no-pager", "--bare", "--git-dir", "--work-tree"):
            i += 2 if a in ("--git-dir", "--work-tree") else 1
            continue
        if a.startswith("-"):
            i += 1
            continue
        return a.lower() in R.SAFE_GIT_SUBS
    return False


def _segment_is_safe(seg: _Segment) -> bool:
    prog = seg.prog
    args = seg.args

    if prog in R.READ_ONLY_CMDS:
        return _read_only_program(prog, args)

    if prog == "git":
        return _git_sub_is_safe(args)

    if prog == "curl":
        # Чтение страницы без отправки данных и без записи в файл.
        # `-o /dev/null` — это отбрасывание вывода, а не файл на диске.
        unsafe = False
        for i, a in enumerate(args):
            if a in ("-o", "--output", "-O", "--remote-name"):
                target = args[i + 1] if i + 1 < len(args) else ""
                if not target.startswith("/dev/"):
                    unsafe = True
            elif a in R.CURL_UNSAFE_FLAGS or a.startswith("--data"):
                unsafe = True
            elif a.startswith("-o") and len(a) > 2:          # -o/tmp/x
                if not a[2:].startswith("/dev/"):
                    unsafe = True
        return not unsafe

    if prog in R.SAFE_SUBCOMMANDS:
        allowed = R.SAFE_SUBCOMMANDS[prog]
        if "*" in allowed:
            return True
        sub = args[0].lower() if args else ""
        return sub in allowed

    if prog in R.SAFE_PROGRAMS:
        # `python -c`, `node -e` уже отсечены как инлайн-код выше; здесь —
        # запуск файлов и модулей проекта, это и есть работа агента.
        return True

    if prog in ("cp", "mv", "mkdir", "touch", "rmdir"):
        # Безобидно, если цель не системный путь (проверено в триггерах).
        return True

    if prog in ("sleep", "wait", "true", "false", "test", "["):
        return True

    return False

