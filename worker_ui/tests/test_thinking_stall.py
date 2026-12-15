"""Regression: thinking-only empty responses must not kill workers.

Production failure 2026-12-15: a thinking-enabled planner composed its answer
inside the reasoning until generation hit the num_ctx wall — empty content,
no tool calls, generic 'use tools' nudge couldn't break the loop, worker died
after 3 strikes. The nudge must now explain WHY output vanished."""

import asyncio
from pathlib import Path

import pytest

from worker_ui.ollama import ChatResult
from worker_ui.schemas import WorkerConfig
from worker_ui.worker import Worker, WorkerStatus


class ScriptedOllama:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def chat(self, model, messages, **kw):
        self.calls.append(messages)
        if self.results:
            return self.results.pop(0)
        return ChatResult(content="", tool_calls=[{"id": "1", "name": "finish", "arguments": {"summary": "done"}}])


def make_worker(tmp_path, ollama):
    events = []

    async def emit(ev):
        events.append(ev)

    cfg = WorkerConfig(
        name="t", model="m", task="write x", workspace=str(tmp_path),
        thinking=True, max_iterations=12,
    )
    w = Worker(cfg, ollama, emit, tmp_path, model_capabilities=["tools", "thinking"])
    return w, events


@pytest.mark.asyncio
async def test_thinking_only_responses_get_targeted_nudge(tmp_path):
    from worker_ui.ollama import ToolCall

    def thinking_only():
        return ChatResult(content="", thinking="long consolidation " * 100, tool_calls=[])

    def finishing():
        return ChatResult(content="", tool_calls=[ToolCall(id="1", name="finish", arguments={"summary": "done"})])

    ollama = ScriptedOllama([thinking_only(), thinking_only(), finishing()])
    w, events = make_worker(tmp_path, ollama)
    await w.start()
    await asyncio.wait_for(w._task, timeout=10)
    assert w.status == WorkerStatus.DONE, f"expected DONE, got {w.status}: {w.error}"
    # the second LLM call's messages must include the targeted nudge
    assert len(ollama.calls) >= 2
    nudges = [m["content"] for m in ollama.calls[1] if m.get("role") == "user" and "reasoning" in m.get("content", "")]
    assert nudges, "targeted thinking-nudge missing"
    assert "150 words" in nudges[0]


@pytest.mark.asyncio
async def test_plain_text_still_gets_generic_nudge(tmp_path):
    from worker_ui.ollama import ToolCall

    def plain():
        return ChatResult(content="sorry, I cannot do that", tool_calls=[])

    def finishing():
        return ChatResult(content="", tool_calls=[ToolCall(id="1", name="finish", arguments={"summary": "done"})])

    ollama = ScriptedOllama([plain(), finishing()])
    w, events = make_worker(tmp_path, ollama)
    await w.start()
    await asyncio.wait_for(w._task, timeout=10)
    assert w.status == WorkerStatus.DONE
    nudges = [m["content"] for m in ollama.calls[1] if m.get("role") == "user"]
    assert any("act with tools" in n for n in nudges)
    assert not any("150 words" in n for n in nudges)
