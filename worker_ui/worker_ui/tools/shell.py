"""Shell tool — runs commands in the worker's workspace. Disabled unless
the worker is created with shell access. NOT jailed: a shell command can
reach anything the user account can reach, so this stays opt-in.

Windows note: the server usually runs windowless (pythonw), so console
children would each pop a visible console window. CREATE_NO_WINDOW
suppresses that — output is streamed to the Worker Studio terminal instead.
"""

from __future__ import annotations

import asyncio
import sys
import time
from typing import Any

from . import Tool, ToolContext

MAX_OUTPUT_CHARS = 12000
# cap live-terminal event spam; the full output still goes to the model
MAX_STREAM_FLUSHES = 120
FLUSH_INTERVAL = 0.15

CREATE_NO_WINDOW = 0x08000000


async def run_shell(ctx: ToolContext, args: dict[str, Any]) -> str:
    command = str(args.get("command", "")).strip()
    if not command:
        return "ERROR: empty command"
    timeout = max(5, min(int(args.get("timeout", ctx.shell_timeout) or ctx.shell_timeout), 300))
    shell_cmd = (
        ["powershell.exe", "-NoProfile", "-Command", command]
        if sys.platform == "win32"
        else ["bash", "-c", command]
    )
    popen_kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = CREATE_NO_WINDOW

    if ctx.emit:
        await ctx.emit("term_cmd", command)
    try:
        proc = await asyncio.create_subprocess_exec(
            *shell_cmd,
            cwd=ctx.workspace,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **popen_kwargs,
        )
    except OSError as e:
        if ctx.emit:
            await ctx.emit("term_end", f"could not start: {e}", ok=False)
        return f"ERROR: could not start process: {e}"

    collected = bytearray()
    pending: list[str] = []
    flushes = 0
    last_flush = time.monotonic()

    async def flush(final: bool = False) -> None:
        nonlocal flushes, last_flush
        if not ctx.emit or not pending:
            return
        if flushes >= MAX_STREAM_FLUSHES:
            pending.clear()
            return
        now = time.monotonic()
        if not final and now - last_flush < FLUSH_INTERVAL:
            return
        text = "".join(pending)
        pending.clear()
        flushes += 1
        last_flush = now
        await ctx.emit("term_out", text)

    timed_out = False
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                proc.kill()
                break
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
            except asyncio.TimeoutError:
                timed_out = True
                proc.kill()
                break
            if not line:
                break
            collected.extend(line)
            pending.append(line.decode("utf-8", errors="replace"))
            await flush()
        await proc.wait()
    finally:
        await flush(final=True)

    if timed_out:
        if ctx.emit:
            await ctx.emit("term_end", f"timed out after {timeout}s — killed", ok=False)
        return f"ERROR: command timed out after {timeout}s and was killed"

    text = bytes(collected).decode("utf-8", errors="replace")
    if len(text) > MAX_OUTPUT_CHARS:
        text = text[:MAX_OUTPUT_CHARS] + f"\n[truncated — output was {len(text)} chars]"
    rc = proc.returncode
    if ctx.emit:
        await ctx.emit("term_end", f"exit code {rc}", ok=(rc == 0))
    header = f"exit code: {rc}"
    return f"{header}\n{text}" if text else header


SHELL_TOOLS: list[Tool] = [
    Tool(
        name="run_shell",
        description=(
            "Run a shell command in the workspace directory. Use it for scripting, "
            "running programs, installing packages, git, etc. Long output is truncated. "
            "Commands time out after `timeout` seconds (max 300)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The command to run"},
                "timeout": {"type": "integer", "description": "Seconds before kill (default 60, max 300)"},
            },
            "required": ["command"],
        },
        handler=run_shell,
        requires="shell",
    )
]
