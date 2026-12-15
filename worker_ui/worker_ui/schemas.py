"""Pydantic schemas for worker configuration, runtime state and events."""

from __future__ import annotations

import time
import uuid
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def now() -> float:
    return time.time()


class WorkerStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    WAITING_INPUT = "waiting_input"
    DONE = "done"
    ERROR = "error"
    STOPPED = "stopped"
    INTERRUPTED = "interrupted"  # was running when the server last stopped


class ToolMode(str, Enum):
    AUTO = "auto"  # native if the model advertises tool support, else text
    NATIVE = "native"
    TEXT = "text"


class Backend(str, Enum):
    OLLAMA = "ollama"
    DEVIN = "devin"


class Deliverable(BaseModel):
    """A file a worker must produce before it is allowed to finish."""

    path: str
    min_bytes: int = 1
    must_contain: list[str] = Field(default_factory=list)
    must_not_contain: list[str] = Field(default_factory=list)
    json_required: dict[str, str] = Field(default_factory=dict)


class WorkerConfig(BaseModel):
    id: str = Field(default_factory=new_id)
    name: str = "Worker"
    backend: Backend = Backend.OLLAMA
    model: str = ""
    task: str = ""
    workspace: str = ""  # absolute path; empty means auto under workspaces/
    max_iterations: int = 40
    temperature: float = 0.7
    context_tokens: int = 0  # 0 uses the model/runtime default
    # Optional sampling overrides. None means the parameter is not sent, so the
    # model's own Modelfile tuning (or runtime default) applies. This is what
    # lets custom per-role models keep their baked-in sampler settings while
    # still allowing per-worker tuning from crews or the API.
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    min_p: Optional[float] = None
    repeat_penalty: Optional[float] = None
    presence_penalty: Optional[float] = None
    seed: Optional[int] = None
    thinking: bool = False
    # Graded thinking effort for models that support it (e.g. qwen3.5-family
    # values low/medium/xhigh). Empty means the boolean `thinking` toggle rules.
    # A non-empty level implies thinking is on; if the model only supports
    # boolean thinking, any level degrades to boolean on.
    thinking_level: str = ""
    tool_mode: ToolMode = ToolMode.AUTO
    allow_shell: bool = False
    allow_web: bool = False
    allow_ask_user: bool = False
    shell_timeout: int = 60
    system_prompt_extra: str = ""
    deliverables: list[Deliverable] = Field(default_factory=list)
    read_only_roots: list[str] = Field(default_factory=list)
    required_reads: list[str] = Field(default_factory=list)
    crew_id: str = ""
    crew_step: str = ""
    # devin-cli backend settings
    devin_model: str = "swe"  # short name or pinned version, passed to --model
    devin_permission_mode: str = "dangerous"  # accept-edits | smart | dangerous
    created_at: float = Field(default_factory=now)
    updated_at: float = Field(default_factory=now)


class WorkerInfo(BaseModel):
    """Config plus runtime status, as exposed over the API."""

    config: WorkerConfig
    status: WorkerStatus = WorkerStatus.IDLE
    iteration: int = 0
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    result_summary: str = ""
    error: str = ""
    pending_question: str = ""


class WorkerRunState(BaseModel):
    """Last known run state for a worker, persisted independently of its config."""

    worker_id: str
    status: WorkerStatus = WorkerStatus.IDLE
    iteration: int = 0
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    result_summary: str = ""
    error: str = ""
    pending_question: str = ""
    updated_at: float = Field(default_factory=now)


class CrewStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    STOPPED = "stopped"
    INTERRUPTED = "interrupted"


class CrewStep(BaseModel):
    """One node in a crew dependency graph."""

    key: str
    name: str
    worker_id: str = ""
    depends_on: list[str] = Field(default_factory=list)


class CrewConfig(BaseModel):
    id: str = Field(default_factory=new_id)
    name: str = "Crew"
    workspace: str = ""
    steps: list[CrewStep] = Field(default_factory=list)
    max_concurrency: int = 0  # 0 means unlimited parallelism
    metadata: dict[str, Any] = Field(default_factory=dict)
    status: CrewStatus = CrewStatus.IDLE
    error: str = ""
    created_at: float = Field(default_factory=now)
    updated_at: float = Field(default_factory=now)
    started_at: Optional[float] = None
    ended_at: Optional[float] = None


class CrewStepInfo(BaseModel):
    key: str
    name: str
    worker_id: str
    depends_on: list[str] = Field(default_factory=list)
    worker_name: str = ""
    status: WorkerStatus = WorkerStatus.IDLE
    iteration: int = 0
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    error: str = ""
    result_summary: str = ""
    deliverables: list[Deliverable] = Field(default_factory=list)


class CrewInfo(BaseModel):
    config: CrewConfig
    status: CrewStatus = CrewStatus.IDLE
    error: str = ""
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    steps: list[CrewStepInfo] = Field(default_factory=list)


EventKind = Literal[
    "status",
    "info",
    "assistant",
    "thinking",
    "token",
    "tool_call",
    "tool_result",
    "question",
    "answer",
    "user_message",
    "error",
    "done",
    "term_cmd",
    "term_out",
    "term_end",
]


class Event(BaseModel):
    worker_id: str
    kind: EventKind
    ts: float = Field(default_factory=now)
    # generic payload fields; not all are used by every kind
    text: str = ""
    tool: str = ""
    call_id: str = ""
    arguments: dict[str, Any] = Field(default_factory=dict)
    result: str = ""
    ok: bool = True
    iteration: int = 0
    status: str = ""


class ModelInfo(BaseModel):
    name: str
    size: int = 0
    parameter_size: str = ""
    family: str = ""
    capabilities: list[str] = Field(default_factory=list)

    @property
    def supports_tools(self) -> bool:
        return "tools" in self.capabilities

    @property
    def supports_thinking(self) -> bool:
        return "thinking" in self.capabilities
