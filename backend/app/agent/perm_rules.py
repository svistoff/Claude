"""Правила определения опасных команд — данные, без логики.

Вынесено отдельно от `permissions.py`, чтобы правила было легко читать и
править: здесь только шаблоны и списки, никакого кода принятия решений.
"""

from __future__ import annotations

import re

# --- Слой 1: запрещено навсегда ---------------------------------------------
# Катастрофа, которую нельзя допустить даже с подтверждением пользователя.
CATASTROPHIC: list[tuple[str, str]] = [
    (r":\(\)\s*\{.*\|\s*:.*\}", "fork bomb"),
    (r"\bmkfs(\.\w+)?\b", "форматирование файловой системы"),
    (r"\bdd\b[^\n]*\bif=/dev/(zero|random|urandom)\b", "запись мусора на диск"),
    (r">\s*/dev/(sd|nvme|hd)", "запись напрямую на диск"),
    (r"\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+/(\s|$)", "удаление корня файловой системы"),
]

# --- Слой 2: удаление и уничтожение данных -----------------------------------
# Ищем по всему тексту команды, каким бы способом это ни делалось. Именно
# этого не хватало: проверялась подстрока «rm -rf», а
# `python3 -c "import shutil; shutil.rmtree('/var/www')"` проходил молча.
DESTRUCTIVE: list[tuple[str, str]] = [
    (r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+)+", "удаление файлов"),
    (r"\brmtree\b", "удаление папки из кода"),
    (r"\bos\.(remove|unlink|rmdir)\b", "удаление файла из кода"),
    (r"\bshutil\.(rmtree|move)\b", "перемещение или удаление из кода"),
    (r"\.unlink\w*\s*\(", "удаление файла из кода"),
    (r"\bunlink\b", "удаление файла"),
    (r"\btruncate\b", "обнуление файла"),
    (r"\bshred\b", "уничтожение файла"),
    (r"\bDROP\s+(TABLE|DATABASE|SCHEMA)\b", "удаление таблицы или базы"),
    (r"\bDELETE\s+FROM\b", "удаление записей в базе"),
]

# --- Системные пути -----------------------------------------------------------
# Запись сюда ломает сервисы, ключи и самого агента. Внутри проекта писать
# можно — это обычная работа (write_file тоже работает без вопроса).
SYSTEM_PREFIXES: tuple[str, ...] = (
    "/etc/", "/usr/", "/bin/", "/sbin/", "/boot/", "/lib", "/root/",
    "/var/lib/", "/var/log/", "/var/spool/", "/opt/ai-agent",
    "/home/", "~/.ssh", ".ssh/", "~/.bashrc", "~/.profile", "~/.config",
)

# Признаки записи в файл вообще.
WRITE_ANYWHERE = re.compile(
    r"(>>?|\|\s*tee\b|\btee\s+-a?\b|\bcp\b|\bmv\b|\binstall\b)", re.I)

# --- Обёртки -----------------------------------------------------------------
# Запускают произвольную программу — доверять нельзя, только подтверждение.
DANGEROUS_WRAPPERS = {"xargs", "parallel", "eval", "exec", "watch", "su", "doas"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
# Безобидные обёртки: сдвигают программу, но смысла не меняют.
NEUTRAL_WRAPPERS = {"timeout", "nice", "ionice", "nohup", "command", "builtin",
                    "stdbuf"}

# --- Инлайн-код ---------------------------------------------------------------
# Строкой можно передать что угодно, включая удаление файлов.
INLINE_CODE = re.compile(
    r"\b(python3?|perl|ruby|node|php|deno|bun)\s+(-[a-z]*[ce]\b|--eval\b|--command\b)",
    re.I)

# Выход из кода в оболочку или в систему: такие конструкции нельзя разрешать
# без подтверждения, даже если сам код выглядит безобидно.
SHELL_ESCAPE = re.compile(
    r"(\bos\.system\b|\bos\.popen\b|\bsubprocess\b|\bpty\b|\bPopen\b|"
    r"\bexec\s*\(|\beval\s*\(|\bcompile\s*\(|\b__import__\b|\bimportlib\b|"
    r"\bchild_process\b|\bexecSync\b|\bspawnSync\b|"
    r"open\s*\([^)]*['\"][wa])",
    re.I)

# --- Опасные подкоманды управления системой ----------------------------------
DANGEROUS_SUBCOMMANDS: list[tuple[str, str]] = [
    (r"\bsystemctl\s+(stop|restart|disable|mask|kill|isolate|poweroff|reboot)\b",
     "остановка или перезапуск службы"),
    (r"\bsupervisorctl\s+(stop|restart|remove)\b", "остановка процесса supervisor"),
    (r"\bservice\s+\S+\s+(stop|restart)\b", "остановка службы"),
    (r"\b(apt|apt-get|yum|dnf|apk)\s+(install|remove|purge|upgrade|dist-upgrade|autoremove)\b",
     "изменение пакетов системы"),
    (r"\bdocker\s+(rm|rmi|stop|kill|prune)\b", "удаление docker-контейнеров"),
    (r"\bdocker\s+system\s+prune\b", "очистка docker"),
    (r"\b(kill|killall|pkill)\b", "завершение процессов"),
    (r"\b(shutdown|reboot|halt|poweroff)\b", "выключение сервера"),
    (r"\bchmod\s+(-R\s+)?[0-7]{3,4}\b", "смена прав доступа"),
    (r"\bchown\s+(-R\s+)?\S+", "смена владельца файлов"),
    (r"\b(useradd|userdel|usermod|passwd|chpasswd)\b", "изменение учётной записи"),
    (r"\b(iptables|ufw|firewall-cmd|nft)\b", "изменение firewall"),
    (r"\bgit\s+(push|reset\s+--hard|clean\s+-[a-z]*f)\b", "отправка или откат кода"),
    (r"\bpip\s+uninstall\b", "удаление python-библиотеки"),
    (r"\bnpm\s+(publish|unpublish)\b", "публикация пакета"),
    (r"\bcrontab\s+-[re]\b", "изменение расписания"),
]

# --- Опасные программы --------------------------------------------------------
# Проверяются по ИМЕНИ программы, а не по слову в любом месте команды:
# `cat /etc/nginx/nginx.conf` — это чтение конфига, а не запуск nginx.
# Раньше проверка шла по всему тексту, и бот спрашивал разрешение на чтение
# собственных конфигов.
DANGEROUS_PROGRAMS: dict[str, str] = {
    "nginx": "правка или перезапуск веб-сервера",
    "certbot": "выпуск или обновление сертификата",
    "iptables": "изменение firewall",
    "ufw": "изменение firewall",
    "firewall-cmd": "изменение firewall",
    "nft": "изменение firewall",
}

# --- Только чтение ------------------------------------------------------------
# Программы, которые ничего не меняют. Список намеренно узкий: программа
# обязана быть безопасной, а вся команда (включая части после ; && |) должна
# состоять только из таких программ.
READ_ONLY_CMDS = {
    "ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "wc", "pwd",
    "stat", "file", "tree", "df", "du", "free", "ps", "uname", "whoami", "id",
    "date", "uptime", "hostname", "which", "echo", "printf", "sort", "uniq",
    "cut", "tr", "diff", "md5sum", "sha256sum", "sha1sum", "basename", "dirname",
    "realpath", "readlink", "ss", "netstat", "nproc", "lscpu", "sed",
    # Просмотр и преобразование вывода без изменения файлов.
    "gzip", "gunzip", "zcat", "base64", "jq", "nl", "column", "find",
    "xxd", "od", "strings", "seq", "comm", "join", "paste", "expand", "fold",
    "tac", "rev", "yes", "env", "printenv", "type", "hash", "locale",
}

# Флаги, превращающие «чтение» в изменение.
UNSAFE_FLAGS = ("-delete", "--delete", "-exec", "--exec")

# --- Безопасная рабочая рутина ------------------------------------------------
# То, что агент делает постоянно и что не может сломать сервер: сборка,
# тесты, локальный git. Проверяется ПОСЛЕ триггеров подтверждения, поэтому
# опасное содержимое всё равно потребует разрешения.
SAFE_PROGRAMS = {
    "pytest", "ruff", "flake8", "mypy", "black", "isort", "coverage",
    "make", "cmake", "gcc", "g++", "node", "npm", "npx", "yarn", "pnpm",
    "tsc", "eslint", "prettier", "python", "python3", "pip", "pip3",
    "uvicorn", "gunicorn", "uv", "poetry",
}
# Git-подкоманды, безопасные локально.
SAFE_GIT_SUBS = {
    "status", "log", "diff", "show", "branch", "add", "commit", "fetch",
    "remote", "stash", "rev-parse", "describe", "tag", "config", "init",
    "mv", "checkout", "switch", "merge", "rebase", "pull", "ls-files",
    "cat-file", "blame", "shortlog", "reflog", "worktree", "ls-remote",
    "archive", "gc", "fsck", "count-objects", "check-ignore", "grep",
    "for-each-ref", "var", "help", "version", "whatchanged", "diff-tree",
}
# Безопасные подкоманды системных утилит (только чтение состояния).
SAFE_SUBCOMMANDS: dict[str, set[str]] = {
    "systemctl": {"status", "show", "is-active", "is-enabled", "is-failed",
                  "list-units", "list-unit-files", "cat", "show-environment"},
    "supervisorctl": {"status", "tail", "avail"},
    "docker": {"ps", "logs", "images", "inspect", "stats", "version", "info",
               "compose"},
    "journalctl": {"*"},
    "service": {"*"},
}
# Флаги curl, которые превращают чтение в отправку/скачивание.
CURL_UNSAFE_FLAGS = ("-o", "-O", "--output", "--remote-name", "-d", "--data",
                     "--data-raw", "--data-binary", "-F", "--form", "-T",
                     "--upload-file", "-X", "--request")
