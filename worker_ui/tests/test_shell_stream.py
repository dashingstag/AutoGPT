"""Shell tool: live terminal events, output capture with CREATE_NO_WINDOW."""

import pytest

from worker_ui.permissions import WorkspaceJail
from worker_ui.tools import ToolContext
from worker_ui.tools.shell import run_shell


class EmitLog:
    def __init__(self):
        self.events = []

    async def __call__(self, kind, text="", **fields):
        self.events.append({"kind": kind, "text": text, **fields})

    def kinds(self):
        return [e["kind"] for e in self.events]


def ctx(root, emit):
    return ToolContext(jail=WorkspaceJail(root), workspace=str(root), emit=emit)


@pytest.mark.asyncio
async def test_shell_emits_terminal_event_sequence(tmp_path):
    emit = EmitLog()
    out = await run_shell(ctx(tmp_path, emit), {"command": "Write-Output 'hello-stream'"})
    assert "exit code: 0" in out
    assert "hello-stream" in out
    kinds = emit.kinds()
    assert kinds[0] == "term_cmd"
    assert "term_out" in kinds
    assert kinds[-1] == "term_end"
    cmd_ev = emit.events[0]
    assert cmd_ev["text"] == "Write-Output 'hello-stream'"
    out_text = "".join(e["text"] for e in emit.events if e["kind"] == "term_out")
    assert "hello-stream" in out_text
    end_ev = emit.events[-1]
    assert end_ev["ok"] is True
    assert "exit code 0" in end_ev["text"]


@pytest.mark.asyncio
async def test_shell_failure_marks_end_not_ok(tmp_path):
    emit = EmitLog()
    out = await run_shell(ctx(tmp_path, emit), {"command": "exit 3"})
    assert "exit code: 3" in out
    assert emit.events[-1]["kind"] == "term_end"
    assert emit.events[-1]["ok"] is False


@pytest.mark.asyncio
async def test_shell_timeout(tmp_path):
    emit = EmitLog()
    out = await run_shell(ctx(tmp_path, emit), {"command": "Start-Sleep 30", "timeout": 5})
    assert "timed out" in out
    assert emit.events[-1]["kind"] == "term_end"
    assert emit.events[-1]["ok"] is False


@pytest.mark.asyncio
async def test_shell_works_without_emit(tmp_path):
    out = await run_shell(ctx(tmp_path, None), {"command": "Write-Output 'plain'"})
    assert "exit code: 0" in out
    assert "plain" in out
