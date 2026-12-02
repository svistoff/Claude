"""Счётчик расхода за сессию: сумма всех запусков чата под окном ввода.

Раньше показывался расход только последнего шага, и человек не видел,
сколько весь разговор стоил суммарно. Теперь RunState переносит
session_usage между запусками, а событие usage несёт обе суммы.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.agent.loop import run_agent
from app.agent.runtime import RunState, RunRegistry
from app.llm.base import LLMProvider
from app.tools.base import ToolContext


class FakeProvider(LLMProvider):
    """Отдаёт usage и финальный ответ."""

    def __init__(self, inp: int, out: int):
        self.model = "fake"
        self.inp = inp
        self.out = out

    async def stream(self, messages, tools=None):
        yield {"type": "usage", "input": self.inp, "output": self.out, "cache_hit": 0}
        yield {"type": "text", "delta": "готово"}
        yield {"type": "finish", "reason": "stop"}


def _ctx(root: Path) -> ToolContext:
    from app.config import AppConfig
    return ToolContext(project_name="t", project_root=root, config=AppConfig())


def _collect(run: RunState, provider, ctx, cfg):
    async def go():
        events = []
        async for ev in run_agent(run=run, provider=provider, ctx=ctx,
                                  history=[{"role": "user", "content": "x"}], config=cfg):
            events.append(ev)
        return events
    return asyncio.run(go())


def test_usage_event_contains_session(tmp_path: Path):
    cfg = _ctx(tmp_path).config
    run = RunState(session_id="s1")
    events = _collect(run, FakeProvider(100, 50), _ctx(tmp_path), cfg)
    usage = [e for e in events if e["type"] == "usage"]
    assert usage, "нет события usage"
    ev = usage[-1]
    assert ev["input_tokens"] == 100
    assert ev["session"]["input_tokens"] == 100
    assert ev["session"]["output_tokens"] == 50


def test_session_accumulates_across_runs(tmp_path: Path):
    """Второй запуск того же чата продолжает счётчик, а не обнуляет."""
    cfg = _ctx(tmp_path).config
    registry = RunRegistry()

    run1 = registry.create("conv1")
    _collect(run1, FakeProvider(100, 50), _ctx(tmp_path), cfg)

    run2 = registry.create("conv1")
    events = _collect(run2, FakeProvider(200, 80), _ctx(tmp_path), cfg)
    usage = [e for e in events if e["type"] == "usage"][-1]
    assert usage["session"]["input_tokens"] == 300      # 100 + 200
    assert usage["session"]["output_tokens"] == 130     # 50 + 80
    # Расход последнего шага остался отдельным.
    assert usage["input_tokens"] == 200


def test_different_chats_have_separate_counters(tmp_path: Path):
    cfg = _ctx(tmp_path).config
    registry = RunRegistry()

    run_a = registry.create("chatA")
    _collect(run_a, FakeProvider(500, 100), _ctx(tmp_path), cfg)

    run_b = registry.create("chatB")
    events = _collect(run_b, FakeProvider(10, 5), _ctx(tmp_path), cfg)
    usage = [e for e in events if e["type"] == "usage"][-1]
    assert usage["session"]["input_tokens"] == 10       # чужой расход не влез


def test_registry_create_carries_usage(tmp_path: Path):
    """create() переносит session_usage старого запуска в новый.

    usage текущего запуска не переносится отдельно: loop пишет его и в
    session_usage тоже, иначе получилось бы задвоение.
    """
    registry = RunRegistry()
    old = registry.create("conv")
    old.usage.add(100, 50, 10)
    old.session_usage.add(1000, 500, 100)

    new = registry.create("conv")
    assert new.session_usage.input_tokens == 1000
    assert new.session_usage.output_tokens == 500
    assert new.session_usage.cache_hit_tokens == 100
