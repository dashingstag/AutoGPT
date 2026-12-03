"""Devin CLI worker runtime: a worker backed by the Devin CLI agent instead
of the built-in Ollama agent loop.

Mechanics:
- Each turn spawns `devin -p -- <prompt>` with the workspace as cwd.
- The first turn carries the task; later turns pass `--continue` to resume
  the session in that directory.
- stdout is streamed into the console as token events; the final output of
  the last turn becomes the result summary.
- User messages sent mid-run are queued and become continuation turns; a
  message sent after completion re-starts the worker as a continuation.
- No jail: Devin can reach anything the user account can. The permission
  mode flag is the only control knob.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from typing import Awaitable, Callable

from .schemas import Event, WorkerConfig, WorkerStatus

EmitCallback = Callable[[Event], Awaitable[None]]

TURN_GRACE_SECONDS = 2.0  # wait after a turn for late user messages before declaring done


def find_devin_cli() -> str | None:
    """Locate a devin CLI binary: PATH first, then the Devin Desktop bundle."""
    import shutil

    on_path = shutil.which("devin") or shutil.which("devin.exe")
    if on_path:
        return on_path
    if sys.platform == "win32":
        bundled = (
            Path(os.environ.get("LOCALAPPDATA", ""))
            / "Programs/Devin/resources/app/extensions/windsurf/devin/bin/devin.exe"
        )
        if bundled.exists():
            return str(bundled)
    return None


def build_command(cfg: WorkerConfig, devin_cmd: list[str], prompt: str, continuation: bool) -> list[str]:
    cmd = list(devin_cmd)
    if cfg.devin_model.strip():
        cmd += ["--model", cfg.devin_model.strip()]
    cmd += [
        "--permission-mode",
        cfg.devin_permission_mode or "dangerous",
        "--respect-workspace-trust",
        "false",
        "-p",
    ]
    if continuation:
        cmd.append("--continue")
    cmd += ["--", prompt]
    return cmd


class DevinWorker:
    def __init__(
        self,
        cfg: WorkerConfig,
        devin_cmd: list[str],
        emit: EmitCallback,
        workspace: Path,
    ):
        self.cfg = cfg
        self.devin_cmd = list(devin_cmd)
        self.emit = emit
        self.workspace = Path(workspace)

        self.status = WorkerStatus.IDLE
        self.iteration = 0  # counts turns
        self.result_summary = ""
        self.error = ""
        self.pending_question = ""
        self.started_at: float | None = None
        self.ended_at: float | None = None

        self._stop_requested = False
        self._task: asyncio.Task | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._inbox: asyncio.Queue[str] = asyncio.Queue()
        self._turns_completed = 0

    # ------------------------------------------------------------ control
    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_requested = False
        self.status = WorkerStatus.RUNNING
        self.started_at = time.time()
        self.ended_at = None
        self.error = ""
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop_requested = True
        await self._kill_proc()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    def answer(self, text: str) -> bool:
        # devin workers have no ask_user channel; treat answers as guidance
        self.inject_message(text)
        return True

    def inject_message(self, text: str) -> None:
        self._inbox.put_nowait(text)

    # ------------------------------------------------------------ main loop
    async def _run(self) -> None:
        await self.emit(
            Event(
                worker_id=self.cfg.id,
                kind="info",
                text=f"Devin worker started — model {self.cfg.devin_model or '(devin default)'}, "
                f"permission mode {self.cfg.devin_permission_mode}, workspace: {self.workspace}",
            )
        )
        await self._emit_status()

        if self._turns_completed == 0:
            prompt: str | None = self._initial_prompt()
        else:
            # restarted as a continuation: the follow-up message is the prompt
            prompt = await self._drain_inbox()
        try:
            while not self._stop_requested:
                if prompt is None:
                    prompt = await self._collect_followups()
                    if prompt is None:
                        self.status = WorkerStatus.DONE
                        await self.emit(
                            Event(worker_id=self.cfg.id, kind="done", text=self.result_summary or "Turn completed.")
                        )
                        return
                self.iteration += 1
                continuation = self._turns_completed > 0
                rc = await self._run_turn(prompt, continuation)
                prompt = None
                if self._stop_requested:
                    break
                if rc != 0:
                    self.error = f"devin CLI exited with code {rc}"
                    self.status = WorkerStatus.ERROR
                    await self._emit_status()
                    return
                self._turns_completed += 1
                prompt = await self._drain_inbox()
        except asyncio.CancelledError:
            self.status = WorkerStatus.STOPPED
            raise
        except Exception as e:
            self.error = f"unexpected error: {type(e).__name__}: {e}"
            self.status = WorkerStatus.ERROR
            await self.emit(Event(worker_id=self.cfg.id, kind="error", text=self.error))
        finally:
            # reaching here means the loop is over — RUNNING is never correct
            if self.status == WorkerStatus.RUNNING:
                self.status = (
                    WorkerStatus.STOPPED if self._stop_requested else WorkerStatus.DONE
                )
            self.ended_at = time.time()
            await self._emit_status()

    def _initial_prompt(self) -> str:
        prompt = self.cfg.task
        if self.cfg.system_prompt_extra.strip():
            prompt += "\n\nAdditional instructions:\n" + self.cfg.system_prompt_extra.strip()
        return prompt

    async def _drain_inbox(self) -> str | None:
        """Non-blocking drain of queued user messages into one prompt."""
        messages: list[str] = []
        while not self._inbox.empty():
            try:
                messages.append(self._inbox.get_nowait())
            except asyncio.QueueEmpty:
                break
        if not messages:
            return None
        combined = "\n".join(messages)
        await self.emit(Event(worker_id=self.cfg.id, kind="user_message", text=combined))
        return combined

    async def _collect_followups(self) -> str | None:
        """Wait a grace period for queued user messages; returns the next
        prompt or None if the worker is finished."""
        deadline = time.time() + TURN_GRACE_SECONDS
        while time.time() < deadline:
            if not self._inbox.empty() or self._stop_requested:
                break
            await asyncio.sleep(0.25)
        if self._stop_requested:
            return None
        return await self._drain_inbox()

    # ------------------------------------------------------------ subprocess
    async def _run_turn(self, prompt: str, continuation: bool) -> int:
        cmd = build_command(self.cfg, self.devin_cmd, prompt, continuation)
        await self.emit(
            Event(
                worker_id=self.cfg.id,
                kind="info",
                text=f"turn {self.iteration}: launching devin CLI"
                + (" (continuing session)" if continuation else ""),
                iteration=self.iteration,
            )
        )
        popen_kwargs: dict = {}
        if sys.platform == "win32":
            # the server runs windowless — without this each devin CLI child
            # would pop a visible console window
            popen_kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(self.workspace),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=os.environ.copy(),
                **popen_kwargs,
            )
        except OSError as e:
            await self.emit(
                Event(worker_id=self.cfg.id, kind="error", text=f"cannot launch devin CLI: {e}")
            )
            return 127

        output_parts: list[str] = []
        stderr_parts: list[str] = []

        async def stream_stdout() -> None:
            assert self._proc and self._proc.stdout
            while True:
                chunk = await self._proc.stdout.read(1024)
                if not chunk:
                    break
                text = chunk.decode("utf-8", errors="replace")
                output_parts.append(text)
                await self.emit(
                    Event(
                        worker_id=self.cfg.id,
                        kind="token",
                        tool="content",
                        text=text,
                        iteration=self.iteration,
                    )
                )

        async def stream_stderr() -> None:
            assert self._proc and self._proc.stderr
            while True:
                chunk = await self._proc.stderr.read(1024)
                if not chunk:
                    break
                stderr_parts.append(chunk.decode("utf-8", errors="replace"))

        await asyncio.gather(stream_stdout(), stream_stderr())
        rc = await self._proc.wait()
        full_output = "".join(output_parts).strip()
        full_stderr = "".join(stderr_parts).strip()

        if full_output:
            self.result_summary = full_output[-2000:]
            await self.emit(
                Event(
                    worker_id=self.cfg.id,
                    kind="assistant",
                    text=full_output,
                    iteration=self.iteration,
                )
            )
        if full_stderr:
            # devin prints progress/diagnostics to stderr; surface as info unless fatal
            await self.emit(
                Event(
                    worker_id=self.cfg.id,
                    kind="info",
                    text=full_stderr[-1500:],
                    iteration=self.iteration,
                )
            )
        if rc != 0 and not full_output and not full_stderr:
            await self.emit(
                Event(
                    worker_id=self.cfg.id,
                    kind="error",
                    text="devin CLI produced no output — is it logged in? run `devin auth login`",
                )
            )
        self._proc = None
        return rc

    async def _kill_proc(self) -> None:
        proc = self._proc
        if not proc or proc.returncode is not None:
            return
        try:
            if sys.platform == "win32":
                # kill the whole process tree so spawned shell commands die too
                killer = await asyncio.create_subprocess_exec(
                    "taskkill", "/F", "/T", "/PID", str(proc.pid),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    creationflags=0x08000000,  # CREATE_NO_WINDOW
                )
                await killer.wait()
            else:
                proc.kill()
        except (OSError, ProcessLookupError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            pass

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
