"""Interactive tools: ask_user (opt-in) and finish (always available)."""

from __future__ import annotations

from typing import Any

from ..deliverables import validate_deliverables
from . import Tool, ToolContext

# sentinel returned inside the worker loop when finish is invoked
FINISH_SENTINEL = "__WORKER_FINISH__"


async def ask_user(ctx: ToolContext, args: dict[str, Any]) -> str:
    question = str(args.get("question", "")).strip()
    if not question:
        return "ERROR: empty question"
    if ctx.ask_user is None:
        return "ERROR: asking the user is not enabled for this worker"
    answer = await ctx.ask_user(question)
    return f"User answered: {answer}"


async def finish(ctx: ToolContext, args: dict[str, Any]) -> str:
    problems = validate_deliverables(ctx.jail, ctx.deliverables)
    if problems:
        details = "\n".join(f"- {p}" for p in problems)
        return (
            "ERROR: cannot finish yet — required deliverables are missing or inadequate:\n"
            + details
            + "\nWrite or repair these files with write_file/append_file, verify them "
            "with read_file, then call finish again."
        )
    summary = str(args.get("summary", "")).strip() or "Task finished."
    return f"{FINISH_SENTINEL}{summary}"


INTERACTIVE_TOOLS: list[Tool] = [
    Tool(
        name="ask_user",
        description=(
            "Ask the human operator a question and wait for their answer. Use when you "
            "are genuinely blocked on a decision only the user can make — not for "
            "routine updates."
        ),
        parameters={
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "The question to ask"},
            },
            "required": ["question"],
        },
        handler=ask_user,
        requires="ask_user",
    ),
    Tool(
        name="finish",
        description=(
            "Mark the task as complete. Call this ONLY when the task is fully done. "
            "Provide a concise summary of what was accomplished."
        ),
        parameters={
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "What was accomplished"},
            },
            "required": ["summary"],
        },
        handler=finish,
    ),
]
