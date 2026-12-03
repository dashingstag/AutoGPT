"""Tool registry: every capability a worker can use, with a JSON schema
for the model and an async handler for execution."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from pydantic import BaseModel, Field

from ..permissions import WorkspaceJail
from ..schemas import Deliverable


class ToolContext(BaseModel):
    """Everything a tool handler needs at runtime."""

    model_config = {"arbitrary_types_allowed": True}

    jail: WorkspaceJail
    workspace: str
    shell_timeout: int = 60
    ask_user: Callable[[str], Awaitable[str]] | None = None
    deliverables: list[Deliverable] = Field(default_factory=list)
    # bound by the worker runtime: emit(kind, text, **event-fields) — may be None
    emit: Callable[..., Awaitable[None]] | None = None


Handler = Callable[[ToolContext, dict[str, Any]], Awaitable[str]]


class Tool(BaseModel):
    model_config = {"arbitrary_types_allowed": True}

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Handler
    requires: str | None = None  # "shell" | "web" | "ask_user" | None

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


from .files import FILE_TOOLS  # noqa: E402
from .interactive import INTERACTIVE_TOOLS  # noqa: E402
from .shell import SHELL_TOOLS  # noqa: E402
from .web import WEB_TOOLS  # noqa: E402

ALL_TOOLS: list[Tool] = [*FILE_TOOLS, *SHELL_TOOLS, *WEB_TOOLS, *INTERACTIVE_TOOLS]


def tools_for_worker(
    allow_shell: bool, allow_web: bool, allow_ask_user: bool
) -> list[Tool]:
    enabled = {"shell": allow_shell, "web": allow_web, "ask_user": allow_ask_user}
    return [t for t in ALL_TOOLS if t.requires is None or enabled.get(t.requires, False)]


def describe_tools_text(tools: list[Tool]) -> str:
    """Human/model-readable description used in text-mode tool calling."""
    import json

    parts = []
    for t in tools:
        parts.append(
            f"### {t.name}\n{t.description}\n"
            f"Parameters (JSON Schema):\n{json.dumps(t.parameters, indent=2)}"
        )
    return "\n\n".join(parts)
