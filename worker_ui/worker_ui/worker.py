"""The worker: an autonomous agent loop that uses Ollama chat with tools
to complete a task inside a jailed workspace."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from .deliverables import describe_deliverables
from .ollama import OllamaClient, OllamaError, merge_tool_calls
from .permissions import JailError, SensitiveFileError, WorkspaceJail
from .schemas import Event, WorkerConfig, WorkerStatus, ToolMode
from .tools import Tool, ToolContext, describe_tools_text, tools_for_worker
from .tools.interactive import FINISH_SENTINEL

MAX_STALLS = 3
MAX_LLM_RETRIES = 2

WRITE_GATE_TOOLS = {"write_file", "append_file", "edit_file", "delete_file", "finish"}


def normalize_read_key(path: str) -> str:
    normalized = str(path).strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.casefold()

EmitCallback = Callable[[Event], Awaitable[None]]


def build_system_prompt(
    cfg: WorkerConfig, tools: list[Tool], text_mode: bool
) -> str:
    parts = [
        f"You are {cfg.name}, an autonomous worker running on the user's local machine.",
        "You complete tasks step by step using tools. Rules:",
        "- Use tools to do real work. Never claim you did something you did not actually do with a tool.",
        "- Files live in your workspace; always use relative paths.",
        "- When the task is fully complete, call the finish tool with a concise summary.",
        "- Never write long essays to the user instead of working — act with tools.",
        "- If a tool call fails, read the error, adjust, and try a different approach. Do not repeat the same failing call.",
        "- Verify your work before finishing (e.g. read back files you wrote).",
    ]
    if cfg.deliverables:
        parts.append(
            "\nREQUIRED DELIVERABLES — the finish tool will reject completion until "
            "each of these files exists and satisfies its requirements:\n"
            + describe_deliverables(cfg.deliverables)
            + "\nWrite real content into these files. Do not merely describe the content "
            "in chat or in the finish summary."
        )
    if cfg.required_reads:
        parts.append(
            "\nREQUIRED READING — read each of these files with read_file before any "
            "write/edit/append/delete call and before finish. Writes and finish are "
            "mechanically rejected until every file has been read:\n"
            + "\n".join(f"- {path}" for path in cfg.required_reads)
        )
    if cfg.allow_ask_user:
        parts.append(
            "- If you are truly blocked on a decision only the user can make, use ask_user. Otherwise decide yourself."
        )
    if cfg.system_prompt_extra.strip():
        parts.append("\nAdditional instructions from the user:\n" + cfg.system_prompt_extra.strip())
    parts.append(f"\nYOUR TASK:\n{cfg.task}")
    if text_mode:
        parts.append(
            """
CRITICAL — TOOL CALLING PROTOCOL:
This model has no native tool calling, so you must emit tool calls as JSON.
To use a tool, your ENTIRE response must be exactly one JSON object, nothing else:
{"tool_call": {"name": "<tool_name>", "arguments": {<args>}}}
No markdown fences, no commentary, one tool per response.
To finish: {"tool_call": {"name": "finish", "arguments": {"summary": "..."}}}
If you write plain text instead, nothing happens — it does not advance the task.
For long markdown files, do not try to fit the whole document into one response:
first use write_file with the opening chunk, then use append_file for additional
chunks of roughly 1000-2000 characters each. Every response must still be one
valid JSON object; newline characters inside JSON strings must be escaped.

AVAILABLE TOOLS:

"""
            + describe_tools_text(tools)
        )
    return "\n".join(parts)


def escape_control_chars_in_strings(text: str) -> str:
    """Escape raw control characters inside JSON strings.

    Text-mode models often emit markdown with literal newlines inside a JSON
    string. Strict JSON rejects that even though the intended call is obvious.
    """
    out: list[str] = []
    in_str = False
    escape = False
    escapes = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}
    for ch in text:
        if escape:
            out.append(ch)
            escape = False
            continue
        if ch == "\\":
            out.append(ch)
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            out.append(ch)
            continue
        if in_str and ch in escapes:
            out.append(escapes[ch])
            continue
        if in_str and ord(ch) < 32:
            out.append(f"\\u{ord(ch):04x}")
            continue
        out.append(ch)
    return "".join(out)


def parse_tool_call_json(text: str) -> dict[str, Any] | None:
    for candidate in (text, escape_control_chars_in_strings(text)):
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and "tool_call" in data:
            call = data["tool_call"]
            if isinstance(call, dict):
                return call
    return None


def extract_text_tool_call(content: str) -> dict[str, Any] | None:
    """Extract a {"tool_call": {...}} JSON object from model output."""
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        lines = [l for l in lines if not l.strip().startswith("```")]
        text = "\n".join(lines).strip()
    direct = parse_tool_call_json(text)
    if direct is not None:
        return direct
    # scan for a balanced JSON object containing "tool_call"
    start = text.find('{"tool_call"')
    if start == -1:
        start = text.find('{ "tool_call"')
    if start == -1:
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return parse_tool_call_json(text[start : i + 1])
    return None


class Worker:
    def __init__(
        self,
        cfg: WorkerConfig,
        ollama: OllamaClient,
        emit: EmitCallback,
        workspace: Path,
        model_capabilities: list[str] | None = None,
    ):
        self.cfg = cfg
        self.ollama = ollama
        self.emit = emit
        self.workspace = Path(workspace)
        self.jail = WorkspaceJail(
            self.workspace,
            read_roots=[Path(root) for root in self.cfg.read_only_roots],
        )
        self.model_capabilities = model_capabilities or []

        self.status = WorkerStatus.IDLE
        self.iteration = 0
        self.result_summary = ""
        self.error = ""
        self.pending_question = ""
        self.started_at: float | None = None
        self.ended_at: float | None = None

        self._stop_requested = False
        self._task: asyncio.Task | None = None
        self._answer_event = asyncio.Event()
        self._answer_text = ""
        self._inbox: asyncio.Queue[str] = asyncio.Queue()

    # ------------------------------------------------------------ properties
    def resolve_tool_mode(self) -> ToolMode:
        if self.cfg.tool_mode != ToolMode.AUTO:
            return self.cfg.tool_mode
        return (
            ToolMode.NATIVE
            if "tools" in self.model_capabilities
            else ToolMode.TEXT
        )

    # ------------------------------------------------------------ control
    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_requested = False
        self._answer_event.clear()
        self.status = WorkerStatus.RUNNING
        self.started_at = time.time()
        self.ended_at = None
        self.error = ""
        self.iteration = 0
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop_requested = True
        self._answer_event.set()  # release any pending ask_user wait
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    def answer(self, text: str) -> bool:
        if self.status != WorkerStatus.WAITING_INPUT:
            return False
        self._answer_text = text
        self.pending_question = ""
        self._answer_event.set()
        return True

    def inject_message(self, text: str) -> None:
        self._inbox.put_nowait(text)

    # ------------------------------------------------------------ main loop
    async def _run(self) -> None:
        tools = tools_for_worker(
            self.cfg.allow_shell, self.cfg.allow_web, self.cfg.allow_ask_user
        )
        mode = self.resolve_tool_mode()
        text_mode = mode == ToolMode.TEXT
        system = build_system_prompt(self.cfg, tools, text_mode)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": f"Begin the task now: {self.cfg.task}"},
        ]
        tool_schemas = None if text_mode else [t.schema() for t in tools]
        tool_by_name = {t.name: t for t in tools}
        read_counts: dict[str, int] = {}
        completed_reads: set[str] = set()
        stalls = 0
        llm_errors = 0
        finished = False

        await self.emit(
            Event(
                worker_id=self.cfg.id,
                kind="info",
                text=f"Worker started — model {self.cfg.model}, "
                f"tool mode: {mode.value}, workspace: {self.workspace}",
            )
        )
        await self._emit_status()

        try:
            while self.iteration < self.cfg.max_iterations and not finished:
                if self._stop_requested:
                    break
                # drain user inbox messages into the conversation
                while not self._inbox.empty():
                    try:
                        note = self._inbox.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    messages.append({"role": "user", "content": note})
                    await self.emit(
                        Event(worker_id=self.cfg.id, kind="user_message", text=note)
                    )

                self.iteration += 1
                think_param: bool | None = None
                if "thinking" in self.model_capabilities:
                    think_param = self.cfg.thinking

                async def stream_cb(field: str, piece: str) -> None:
                    await self.emit(
                        Event(
                            worker_id=self.cfg.id,
                            kind="token",
                            tool=field,
                            text=piece,
                            iteration=self.iteration,
                        )
                    )

                try:
                    result = await self.ollama.chat(
                        model=self.cfg.model,
                        messages=messages,
                        tools=tool_schemas,
                        temperature=self.cfg.temperature,
                        context_tokens=self.cfg.context_tokens,
                        think=think_param,
                        stream_cb=stream_cb,
                    )
                    llm_errors = 0
                except OllamaError as e:
                    llm_errors += 1
                    await self.emit(
                        Event(
                            worker_id=self.cfg.id,
                            kind="error",
                            text=f"LLM call failed (attempt {llm_errors}): {e}",
                            iteration=self.iteration,
                        )
                    )
                    if llm_errors > MAX_LLM_RETRIES:
                        self.error = f"LLM unreachable: {e}"
                        self.status = WorkerStatus.ERROR
                        await self._emit_status()
                        return
                    self.iteration -= 1  # don't burn an iteration on transport errors
                    await asyncio.sleep(4 * llm_errors)
                    continue

                if result.thinking:
                    await self.emit(
                        Event(
                            worker_id=self.cfg.id,
                            kind="thinking",
                            text=result.thinking,
                            iteration=self.iteration,
                        )
                    )

                # ----- text-mode tool extraction
                text_call = None
                if text_mode and result.content:
                    text_call = extract_text_tool_call(result.content)

                if result.content and not text_call:
                    messages.append({"role": "assistant", "content": result.content})
                    await self.emit(
                        Event(
                            worker_id=self.cfg.id,
                            kind="assistant",
                            text=result.content,
                            iteration=self.iteration,
                        )
                    )

                calls: list[tuple[str, dict[str, Any]]] = []
                if text_mode:
                    if text_call:
                        name = str(text_call.get("name", ""))
                        args = text_call.get("arguments") or {}
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except json.JSONDecodeError:
                                args = {}
                        calls.append((name, args))
                        messages.append({"role": "assistant", "content": result.content})
                else:
                    native = merge_tool_calls(result.tool_calls)
                    if native:
                        messages.append(
                            {
                                "role": "assistant",
                                "content": result.content,
                                "tool_calls": [
                                    {
                                        "id": tc.id,
                                        "function": {
                                            "name": tc.name,
                                            "arguments": tc.arguments,
                                        },
                                    }
                                    for tc in native
                                ],
                            }
                        )
                        calls = [(tc.name, tc.arguments) for tc in native]

                if not calls:
                    stalls += 1
                    if stalls >= MAX_STALLS:
                        self.error = (
                            "Model is not using tools — it responded with plain text "
                            f"{MAX_STALLS} times in a row. Try enabling a different "
                            "model or rephrasing the task."
                        )
                        self.status = WorkerStatus.ERROR
                        await self._emit_status()
                        return
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "You must act with tools, not plain text. Either call a "
                                "tool to keep working, or call finish(summary) if the "
                                "task is 100% complete."
                            ),
                        }
                    )
                    continue
                stalls = 0

                # ----- execute tool calls
                for name, args in calls:
                    await self.emit(
                        Event(
                            worker_id=self.cfg.id,
                            kind="tool_call",
                            tool=name,
                            arguments=args,
                            iteration=self.iteration,
                        )
                    )
                    missing_reads = [
                        path
                        for path in self.cfg.required_reads
                        if normalize_read_key(path) not in completed_reads
                    ]
                    if name in WRITE_GATE_TOOLS and missing_reads:
                        out = (
                            "ERROR: required reading incomplete. Before writing, editing, "
                            "deleting or finishing, read each required file with read_file: "
                            + ", ".join(missing_reads)
                        )
                        ok = False
                    elif name == "read_file":
                        read_key = str(args.get("path", ""))
                        read_counts[read_key] = read_counts.get(read_key, 0) + 1
                        if read_counts[read_key] > 2:
                            out = (
                                f"ERROR: you already read {read_key!r}. Do not read the same file again; "
                                "use the information already in context, write the required deliverables, "
                                "or call finish if they are complete."
                            )
                            ok = False
                        else:
                            out, ok = await self._execute(tool_by_name, name, args)
                            if ok and not out.startswith("ERROR"):
                                completed_reads.add(normalize_read_key(read_key))
                    else:
                        out, ok = await self._execute(tool_by_name, name, args)
                    await self.emit(
                        Event(
                            worker_id=self.cfg.id,
                            kind="tool_result",
                            tool=name,
                            result=out[:6000],
                            ok=ok,
                            iteration=self.iteration,
                        )
                    )
                    if out.startswith(FINISH_SENTINEL):
                        self.result_summary = out[len(FINISH_SENTINEL) :]
                        finished = True
                        if text_mode:
                            messages.append(
                                {"role": "user", "content": f"[tool result: {name}]\nOK"}
                            )
                        break
                    if text_mode:
                        messages.append(
                            {
                                "role": "user",
                                "content": f"[tool result: {name}]\n{out}",
                            }
                        )
                    else:
                        messages.append(
                            {"role": "tool", "name": name, "content": out}
                        )

                if finished:
                    break

            if self._stop_requested:
                self.status = WorkerStatus.STOPPED
            elif finished:
                self.status = WorkerStatus.DONE
                await self.emit(
                    Event(
                        worker_id=self.cfg.id,
                        kind="done",
                        text=self.result_summary,
                    )
                )
            else:
                self.error = (
                    f"Reached the iteration limit ({self.cfg.max_iterations}) "
                    "without finishing. Increase max iterations or narrow the task."
                )
                self.status = WorkerStatus.ERROR
        except asyncio.CancelledError:
            self.status = WorkerStatus.STOPPED
            raise
        except Exception as e:  # safety net: never leak a dead task silently
            self.error = f"unexpected error: {type(e).__name__}: {e}"
            self.status = WorkerStatus.ERROR
            await self.emit(Event(worker_id=self.cfg.id, kind="error", text=self.error))
        finally:
            self.ended_at = time.time()
            await self._emit_status()

    # ------------------------------------------------------------ execution
    async def _execute(
        self, tool_by_name: dict[str, Tool], name: str, args: dict[str, Any]
    ) -> tuple[str, bool]:
        tool = tool_by_name.get(name)
        if tool is None:
            return f"ERROR: unknown tool '{name}'", False

        async def ask_user(question: str) -> str:
            self.pending_question = question
            self.status = WorkerStatus.WAITING_INPUT
            await self.emit(
                Event(worker_id=self.cfg.id, kind="question", text=question)
            )
            await self._emit_status()
            self._answer_event.clear()
            await self._answer_event.wait()
            if self._stop_requested:
                raise asyncio.CancelledError()
            answer = self._answer_text
            self.status = WorkerStatus.RUNNING
            await self.emit(Event(worker_id=self.cfg.id, kind="answer", text=answer))
            await self._emit_status()
            return answer

        async def tool_emit(kind: str, text: str = "", **fields) -> None:
            await self.emit(
                Event(worker_id=self.cfg.id, kind=kind, text=text, iteration=self.iteration, **fields)
            )

        ctx = ToolContext(
            jail=self.jail,
            workspace=str(self.workspace),
            shell_timeout=self.cfg.shell_timeout,
            ask_user=ask_user if self.cfg.allow_ask_user else None,
            deliverables=self.cfg.deliverables,
            emit=tool_emit,
        )
        try:
            out = await tool.handler(ctx, args)
        except (JailError, SensitiveFileError) as e:
            return f"ERROR: permission denied — {e}", False
        except asyncio.CancelledError:
            raise
        except Exception as e:
            return f"ERROR: tool crashed — {type(e).__name__}: {e}", False
        ok = not out.startswith("ERROR") or out.startswith(FINISH_SENTINEL)
        return out, ok

    async def _emit_status(self) -> None:
        await self.emit(
            Event(
                worker_id=self.cfg.id,
                kind="status",
                status=self.status.value,
                iteration=self.iteration,
                text=self.error,
            )
        )
