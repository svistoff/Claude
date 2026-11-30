"""Человеческие описания действий агента для запроса подтверждения.

Зачем: раньше в подтверждении показывалась сама команда — «git push -u origin
feature/x», «rm -rf /var/www/old». Пользователь не программист: по коду он не
может оценить риск, поэтому либо жмёт «Разрешить» вслепую, либо «Отменить» из
страха. Здесь команда переводится на обычный язык — что именно произойдёт.

Код команды не выбрасывается: он остаётся в Decision.preview, и в интерфейсе
его можно посмотреть по кнопке «Показать команду».
"""

from __future__ import annotations

import re

# Что человек читает в диалоге: одна-две фразы без технического жаргона.
MAX_LEN = 400


def _first_target(words: list[str]) -> str:
    """Первый «осмысленный» аргумент — путь, имя пакета, имя сервиса."""
    for w in words:
        if not w or w.startswith("-"):
            continue
        return w.strip("'\"")
    return ""


def _paths(words: list[str], limit: int = 3) -> str:
    """До `limit` аргументов, похожих на пути/имена (без флагов)."""
    items = [w.strip("'\"") for w in words if w and not w.startswith("-")]
    if not items:
        return ""
    shown = ", ".join(items[:limit])
    if len(items) > limit:
        shown += f" и ещё {len(items) - limit}"
    return shown


def _split_segments(command: str) -> list[list[str]]:
    """Разбить команду на простые части: «a && b; c | d» → [[a],[b],[c],[d]]."""
    segs: list[list[str]] = []
    for raw in re.split(r"\|\||&&|;|\||\n", command or ""):
        parts = raw.strip().split()
        if parts:
            segs.append(parts)
    return segs


def _describe_segment(parts: list[str]) -> str:
    """Описание одной простой команды человеческим языком."""
    prog = parts[0].lower().rsplit("/", 1)[-1]
    args = parts[1:]
    low_all = " ".join(parts).lower()

    # --- Удаление файлов и папок ---
    if prog == "rm":
        target = _paths(args)
        recursive = any(
            f in ("-r", "-R", "-rf", "-fr", "-rfv", "-rfd")
            or (f.startswith("-") and not f.startswith("--") and "r" in f.lower())
            for f in args
        )
        if recursive:
            return (f"Удалить папку целиком вместе со всем содержимым: "
                    f"{target or 'указанный путь'}. Восстановить это будет нельзя.")
        return f"Удалить файлы: {target or 'указанные файлы'}. Восстановить будет нельзя."

    if prog == "find" and ("-delete" in args or "-exec" in args):
        target = _first_target(args)
        return (f"Найти файлы по условию{(' в ' + target) if target else ''} и удалить их "
                f"(или запустить над ними другую программу). Файлы пропадут безвозвратно.")

    if prog == "truncate":
        return f"Очистить содержимое файла: {_paths(args) or 'указанный файл'}."

    if prog == "shred":
        return f"Уничтожить файл без возможности восстановления: {_paths(args)}."

    # --- Установка и удаление программ ---
    if prog in ("apt", "apt-get", "yum", "dnf", "apk"):
        sub = args[0].lower() if args else ""
        pkgs = _paths(args[1:])
        if sub in ("install", "add"):
            return (f"Установить программу на сервер: {pkgs or 'пакет'}. "
                    f"Будет скачивание из интернета и изменение системы.")
        if sub in ("remove", "purge", "autoremove", "erase"):
            return f"Удалить программу с сервера: {pkgs or 'пакет'}."
        if sub in ("upgrade", "dist-upgrade", "full-upgrade"):
            return ("Обновить все программы на сервере. Обычно безопасно, но может "
                    "потребовать перезапуска сервисов.")
    if prog == "pip" and args[:1] and args[0].lower() in ("install", "uninstall"):
        sub = args[0].lower()
        pkgs = _paths(args[1:])
        return (f"Установить python-библиотеку: {pkgs}" if sub == "install"
                else f"Удалить python-библиотеку: {pkgs}")
    if prog == "npm" and args[:1] and args[0].lower() in ("install", "i", "uninstall"):
        return f"Изменить набор библиотек проекта: {_paths(args[1:])}"

    # --- Службы и сервисы ---
    if prog == "systemctl":
        sub = args[0].lower() if args else ""
        svc = _first_target(args[1:])
        mapping = {
            "restart": (f"Перезапустить службу «{svc}». На несколько секунд она станет "
                        f"недоступна — сайт или бот могут не отвечать в этот момент."),
            "stop": f"Остановить службу «{svc}». Пока вы её не включите, она работать не будет.",
            "start": f"Запустить службу «{svc}».",
            "disable": (f"Отключить автозапуск службы «{svc}» — после перезагрузки сервера "
                        f"она не поднимется."),
            "enable": f"Включить автозапуск службы «{svc}».",
            "mask": f"Полностью заблокировать службу «{svc}» — её нельзя будет запустить случайно.",
            "reload": f"Перечитать настройки службы «{svc}» без полной остановки.",
        }
        if sub in mapping:
            return mapping[sub]
    if prog == "supervisorctl":
        sub = args[0].lower() if args else ""
        svc = _first_target(args[1:])
        if sub in ("stop", "restart"):
            return (f"{'Остановить' if sub == 'stop' else 'Перезапустить'} "
                    f"процесс «{svc}» под управлением supervisor.")
    if prog in ("kill", "pkill"):
        return "Принудительно завершить запущенный процесс. Незаконченная работа пропадёт."

    # --- Сервер и сеть ---
    if prog in ("shutdown", "reboot", "poweroff", "halt"):
        return ("Перезагрузить или выключить сервер. На это время ВСЕ сайты и боты "
                "на нём перестанут работать.")
    if prog in ("iptables", "ufw", "firewall-cmd"):
        return ("Изменить правила сетевого доступа (firewall). Можно случайно закрыть "
                "доступ к серверу или к сайтам.")
    if prog in ("userdel", "useradd", "usermod", "passwd", "chpasswd"):
        return f"Изменить учётную запись на сервере: {_paths(args) or 'пользователь'}."
    if prog in ("mkfs", "fdisk", "parted", "mkswap"):
        return "Изменить разметку или файловую систему диска — данные на нём могут быть потеряны."
    if prog.startswith("dd") and "if=" in low_all:
        return "Побайтово перезаписать диск или файл — данные могут быть уничтожены."

    # --- Права на файлы ---
    if prog in ("chmod", "chown", "chgrp"):
        recursive = any(f.startswith("-") and "R" in f for f in args)
        positional = [a for a in args if not a.startswith("-")]
        target = _paths(positional[1:] if len(positional) > 1 else positional)
        what = "права доступа" if prog == "chmod" else "владельца"
        return (f"Сменить {what} у файлов: {target or 'указанные файлы'}"
                + (" — рекурсивно, то есть у всех вложенных файлов и папок." if recursive else "."))

    # --- Docker ---
    if prog == "docker":
        joined = " ".join(a.lower() for a in args[:2])
        if "system prune" in joined:
            return ("Очистить Docker: удалить все остановленные контейнеры, сети и "
                    "неиспользуемые образы. Освободит место на диске.")
        sub = args[0].lower() if args else ""
        name = _first_target(args[1:])
        if sub == "rm":
            return f"Удалить docker-контейнер «{name}». Сервис в нём перестанет работать."
        if sub == "rmi":
            return f"Удалить docker-образ «{name}»."
        if sub in ("stop", "kill"):
            return f"Остановить контейнер «{name}» — сервис в нём перестанет отвечать."

    # --- Веб-сервер и сертификаты ---
    if prog == "nginx":
        return ("Изменить или перезапустить веб-сервер nginx. Сайты могут на несколько "
                "секунд стать недоступны; при ошибке в настройках — надолго.")
    if prog == "certbot":
        return ("Выпустить или обновить HTTPS-сертификат для сайта. Обычно безопасно; "
                "на время проверки домена сайт должен быть доступен.")

    if prog in ("mysql", "psql", "sqlite3", "mongo", "redis-cli"):
        return f"Выполнить запрос к базе данных через {prog}. Данные могут измениться."

    if prog == "git":
        return _describe_git(args)

    # Неизвестная программа, которая что-то меняет.
    return f"Выполнить на сервере программу «{prog}» с параметрами: {_paths(args[:4]) or '—'}."


def _describe_git(args: list[str]) -> str:
    sub = args[0].lower() if args else ""
    rest_l = [a.lower() for a in args]
    if sub == "push":
        to_protected = any(b in rest_l for b in ("main", "master"))
        branch = _first_target([a for a in args[1:]
                                if not a.startswith("-") and a not in ("origin", "upstream")])
        if to_protected:
            return ("Отправить изменения в ОСНОВНУЮ ветку проекта на GitHub. "
                    "Это меняет главную версию кода, которую видят все.")
        where = f" в ветку «{branch}»" if branch else ""
        return f"Отправить сохранённые изменения кода на GitHub{where}."
    if sub == "reset" and "--hard" in rest_l:
        return ("Отменить изменения и вернуть код к выбранному сохранению. "
                "Всё, что не было сохранено, пропадёт безвозвратно.")
    if sub in ("checkout", "clean") and any(f in rest_l for f in ("-f", "--force", "-fd")):
        return "Принудительно перезаписать или удалить файлы проекта — несохранённые правки пропадут."
    if sub == "commit":
        return "Сохранить изменения кода в истории проекта (локально, без отправки на GitHub)."
    if sub in ("merge", "rebase"):
        return f"Объединить изменения из другой ветки ({sub}). Возможны конфликты в коде."
    return f"Выполнить git-операцию «{sub}» над кодом проекта."


# Порядок «что важнее предупредить», если в команде несколько действий.
_PRIORITY = (
    "rm", "find", "truncate", "shred", "mkfs", "dd", "shutdown", "reboot",
    "systemctl", "supervisorctl", "apt", "apt-get", "docker", "iptables",
    "chmod", "chown", "certbot", "nginx", "userdel", "passwd", "git", "kill",
)


def _segment_rank(seg: list[str]) -> float | None:
    """Насколько важно предупредить именно об этой части команды.

    Меньше — важнее. Для git смотрим подкоманду: в цепочке
    «git add && git commit && git push» предупреждать надо о push, а не об add.
    """
    prog = seg[0].lower().rsplit("/", 1)[-1]
    if prog not in _PRIORITY:
        return None
    rank = float(_PRIORITY.index(prog))
    if prog == "git":
        sub = seg[1].lower() if len(seg) > 1 else ""
        if sub in ("push", "reset", "clean", "checkout", "merge", "rebase"):
            rank -= 0.5          # отправка/отмена — важнее локальных add/commit
        else:
            rank += 0.5
    return rank


def describe_terminal(command: str) -> str:
    """Человеческое описание того, что сделает команда терминала."""
    command = (command or "").strip()
    if not command:
        return "Выполнить команду на сервере."

    segments = _split_segments(command)
    chosen: list[str] | None = None
    best: float | None = None
    for seg in segments:
        rank = _segment_rank(seg)
        if rank is not None and (best is None or rank < best):
            best, chosen = rank, seg
    if chosen is None:
        chosen = segments[0] if segments else [command]

    text = _describe_segment(chosen)
    if len(segments) > 1:
        text += f" (Всего в одной команде {len(segments)} действий.)"
    return text[:MAX_LEN]


def describe_browser(action: str, args: dict) -> str:
    target = (args.get("text") or args.get("selector") or args.get("value") or "").strip()
    url = args.get("url") or ""
    where = f" на странице {url}" if url else ""
    label = f" «{target[:60]}»" if target else ""
    if action == "click":
        return (f"Нажать на кнопку или ссылку{label}{where}. "
                f"Это может что-то удалить, отправить или оплатить.")
    if action == "type":
        return f"Ввести текст в поле{label}{where}."
    if action == "select":
        return f"Выбрать значение в списке{label}{where}."
    return f"Выполнить действие «{action}» в браузере{where}."


def describe_github(args: dict) -> str:
    if str(args.get("action", "")).lower() == "create_pr":
        title = args.get("title") or "без названия"
        return (f"Отправить изменения кода на GitHub как запрос на слияние "
                f"(Pull Request) «{title}». Коллеги увидят их в репозитории.")
    return f"Выполнить операцию с GitHub: {args.get('action', '')}."


def describe(name: str, args: dict, reason: str = "") -> str:
    """Главная точка входа: человеческое описание действия."""
    try:
        if name == "terminal":
            return describe_terminal(str(args.get("command", "")))
        if name == "git":
            a = args.get("args", [])
            args_list = a if isinstance(a, list) else str(a).split()
            return _describe_git([str(x) for x in args_list])
        if name == "browser":
            return describe_browser(str(args.get("action", "")), args)
        if name == "github":
            return describe_github(args)
    except Exception:  # noqa: BLE001 — описание не должно мешать безопасности
        pass
    return reason or "Выполнить действие на сервере."
