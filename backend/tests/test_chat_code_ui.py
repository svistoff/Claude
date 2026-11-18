"""Блоки кода в веб-чате: короткие, со своей прокруткой и кнопкой «Скопировать».

Проверяем не картинку, а контракт: разметку блока, наличие кнопок и то, что
длинный код по высоте ограничен (иначе на телефоне ответ превращается в
«простыню», до кнопки «Скопировать» не добраться).
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.agent.prompts import SYSTEM_PROMPT

client = TestClient(app)
FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


def _js() -> str:
    return (FRONTEND / "app.js").read_text(encoding="utf-8")


def _css() -> str:
    return (FRONTEND / "styles.css").read_text(encoding="utf-8")


def test_code_block_has_copy_button():
    js = _js()
    assert 'class="copy-code' in js
    assert "Скопировать</button>" in js
    # Копируется именно код из <pre>, а не вся разметка блока.
    assert "copyText(pre.textContent)" in js


def test_long_code_block_is_folded_with_toggle():
    js = _js()
    assert "CODE_FOLD_LINES" in js
    assert 'class="code-toggle' in js                  # «Развернуть»
    assert "setCodeExpanded" in js
    assert 'md-code-wrap' in js and '" long"' in js    # пометка длинного блока


def test_code_block_scrolls_itself():
    css = _css()
    block = re.search(r"pre\.md-code\s*\{([^}]*)\}", css)
    assert block, "нет стилей блока кода"
    body = block.group(1)
    assert "max-height" in body, "длинный код не ограничен по высоте"
    assert re.search(r"overflow:\s*auto", body), "у блока кода нет своей прокрутки"
    # Развёрнутый блок показывает код целиком.
    assert re.search(r"\.md-code-wrap\.expanded pre\.md-code\s*\{[^}]*max-height:\s*none", css)
    # Панель с кнопкой липнет к верху — кнопка видна при прокрутке длинного кода.
    bar = re.search(r"\.md-code-bar\s*\{([^}]*)\}", css)
    assert bar and "position: sticky" in bar.group(1)


def test_static_files_are_served_with_the_fix():
    js = client.get("/static/app.js")
    assert js.status_code == 200 and "copy-code" in js.text and "code-toggle" in js.text
    css = client.get("/static/styles.css")
    assert css.status_code == 200 and "md-code-bar" in css.text and "max-height" in css.text


def test_prompt_keeps_code_short():
    # Агент не должен вываливать файлы целиком — только короткие фрагменты.
    assert "Не вставляй файлы целиком" in SYSTEM_PROMPT
    assert "20 строк" in SYSTEM_PROMPT
