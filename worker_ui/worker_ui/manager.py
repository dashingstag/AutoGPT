"""WorkerManager — owns worker configs, runtime state, event broadcast
and persistence."""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from pathlib import Path

from .deliverables import validate_deliverables
from .devin_worker import DevinWorker, find_devin_cli
from .ollama import OllamaClient
from .permissions import WorkspaceJail
from .scoring import write_scorecard
from .series import SeriesConfig, build_series_crew, decide_next_action, inspect_state
from .schemas import (
    Backend,
    CrewConfig,
    CrewInfo,
    CrewStatus,
    CrewStepInfo,
    Event,
    WorkerConfig,
    WorkerInfo,
    WorkerRunState,
    WorkerStatus,
)
from .store import Store
from .worker import Worker


def crew_event_id(crew_id: str) -> str:
    return f"crew_{crew_id}"


class Manager:
    def __init__(self, store: Store, ollama: OllamaClient, workspaces_root: Path):
        self.store = store
        self.ollama = ollama
        self.workspaces_root = Path(workspaces_root)
        self.workspaces_root.mkdir(parents=True, exist_ok=True)
        self._workers: dict[str, Worker] = {}
        self._crew_tasks: dict[str, asyncio.Task] = {}
        self._series_tasks: dict[str, asyncio.Task] = {}
        self._subscribers: set[asyncio.Queue] = set()
        self._caps_cache: dict[str, list[str]] = {}
        self._caps_cached_at = 0.0
        self._persona_cache: dict[str, dict] = {}

    # ------------------------------------------------------------ events
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def _track_run_state(self, ev: Event) -> None:
        if not ev.worker_id or ev.worker_id.startswith("crew_"):
            return
        if self.store.get_config(ev.worker_id) is None:
            return
        state = self.store.get_run_state(ev.worker_id) or WorkerRunState(worker_id=ev.worker_id)
        terminal = {
            WorkerStatus.DONE,
            WorkerStatus.ERROR,
            WorkerStatus.STOPPED,
            WorkerStatus.INTERRUPTED,
        }
        changed = False
        if ev.kind == "status":
            try:
                status = WorkerStatus(ev.status)
            except ValueError:
                return
            if status == WorkerStatus.RUNNING and state.status not in (
                WorkerStatus.RUNNING,
                WorkerStatus.WAITING_INPUT,
            ):
                state.started_at = ev.ts
                state.ended_at = None
                state.result_summary = ""
                state.error = ""
                state.pending_question = ""
            state.status = status
            state.iteration = ev.iteration
            state.error = ev.text if status == WorkerStatus.ERROR else state.error
            if status in terminal:
                state.ended_at = ev.ts
            changed = True
        elif ev.kind == "done":
            state.result_summary = ev.text
            changed = True
        elif ev.kind == "question":
            state.pending_question = ev.text
            changed = True
        elif ev.kind == "answer":
            state.pending_question = ""
            changed = True
        if changed:
            state.updated_at = ev.ts
            self.store.upsert_run_state(state)

    async def emit(self, ev: Event) -> None:
        self._track_run_state(ev)
        self.store.append_event(ev)
        dead = []
        for q in self._subscribers:
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    # ------------------------------------------------------------ models
    async def model_capabilities(self) -> dict[str, list[str]]:
        if time.time() - self._caps_cached_at > 60 or not self._caps_cache:
            try:
                models = await self.ollama.list_models()
                self._caps_cache = {m.name: m.capabilities for m in models}
                # also index without :latest for convenience
                for m in models:
                    if m.name.endswith(":latest"):
                        self._caps_cache.setdefault(m.name[: -len(":latest")], m.capabilities)
                self._caps_cached_at = time.time()
            except Exception:
                pass
        return self._caps_cache

    async def model_show(self, model: str) -> dict:
        """Return Ollama /api/show data for a model, cached per model for 60 s.

        Custom models (story-*, ia-*) carry creator personas in their Modelfile
        SYSTEM. Ollama discards them when the request contains its own system
        message — which the harness always sends — so the persona is merged into
        the harness system prompt instead of being silently dropped. The same
        show payload carries the model's supported thinking values.
        """
        if time.time() - self._caps_cached_at <= 60 and model in self._persona_cache:
            return self._persona_cache[model]
        data: dict = {}
        try:
            fetched = await self.ollama.show_model(model)
            if isinstance(fetched, dict):
                data = fetched
        except Exception:
            data = {}
        self._persona_cache[model] = data
        return data

    async def model_persona(self, model: str) -> str:
        data = await self.model_show(model)
        return str(data.get("system") or "").strip()

    async def model_thinking_values(self, model: str) -> list:
        data = await self.model_show(model)
        thinking = data.get("thinking")
        if isinstance(thinking, dict):
            values = thinking.get("values")
            if isinstance(values, list):
                return values
        return []

    # ------------------------------------------------------------ crud
    def list_workers(self) -> list[WorkerInfo]:
        return [self.info_for(c.id) for c in self.store.list_configs()]

    def info_for(self, worker_id: str) -> WorkerInfo | None:
        cfg = self.store.get_config(worker_id)
        if cfg is None:
            return None
        rt = self._workers.get(worker_id)
        if rt is None:
            state = self.store.get_run_state(worker_id)
            if state is None:
                return WorkerInfo(config=cfg, status=WorkerStatus.IDLE)
            return WorkerInfo(
                config=cfg,
                status=state.status,
                iteration=state.iteration,
                started_at=state.started_at,
                ended_at=state.ended_at,
                result_summary=state.result_summary,
                error=state.error,
                pending_question=state.pending_question,
            )
        return WorkerInfo(
            config=cfg,
            status=rt.status,
            iteration=rt.iteration,
            started_at=rt.started_at,
            ended_at=rt.ended_at,
            result_summary=rt.result_summary,
            error=rt.error,
            pending_question=rt.pending_question,
        )

    def workspace_for(self, cfg: WorkerConfig) -> Path:
        if cfg.workspace.strip():
            return Path(cfg.workspace)
        slug = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in cfg.name.lower())
        slug = slug.strip("-") or "worker"
        return self.workspaces_root / f"{slug}-{cfg.id[:6]}"

    def _validate_config(self, cfg: WorkerConfig) -> None:
        if cfg.backend == Backend.OLLAMA and not cfg.model.strip():
            raise ValueError("ollama workers need a model — pick one from your ollama list")
        if cfg.devin_permission_mode not in ("accept-edits", "smart", "dangerous"):
            raise ValueError(f"unknown permission mode: {cfg.devin_permission_mode}")
        if not cfg.workspace.strip():
            return  # auto-created workspace — always fine
        ws = Path(cfg.workspace)
        if not ws.exists():
            raise ValueError(
                f"workspace folder does not exist: {cfg.workspace} — "
                "pick an existing folder or create it first"
            )
        if not ws.is_dir():
            raise ValueError(f"workspace path is not a folder: {cfg.workspace}")

    async def create_worker(self, cfg: WorkerConfig) -> WorkerInfo:
        self._validate_config(cfg)
        cfg.updated_at = time.time()
        self.store.upsert_config(cfg)
        ws = self.workspace_for(cfg)
        ws.mkdir(parents=True, exist_ok=True)
        await self.emit(
            Event(worker_id=cfg.id, kind="info", text=f"Worker '{cfg.name}' created")
        )
        return self.info_for(cfg.id)

    async def update_worker(self, worker_id: str, patch: dict) -> WorkerInfo | None:
        cfg = self.store.get_config(worker_id)
        if cfg is None:
            return None
        rt = self._workers.get(worker_id)
        if rt and rt.status in (WorkerStatus.RUNNING, WorkerStatus.WAITING_INPUT):
            raise ValueError("cannot edit a running worker — stop it first")
        data = cfg.model_dump()
        data.update({k: v for k, v in patch.items() if k in data and k != "id"})
        cfg = WorkerConfig.model_validate(data)
        self._validate_config(cfg)
        cfg.updated_at = time.time()
        self.store.upsert_config(cfg)
        self._workers.pop(worker_id, None)  # force fresh runtime on next start
        await self.emit(
            Event(worker_id=cfg.id, kind="info", text=f"Worker '{cfg.name}' updated")
        )
        return self.info_for(cfg.id)

    async def delete_worker(self, worker_id: str) -> bool:
        rt = self._workers.get(worker_id)
        if rt:
            await rt.stop()
        self._workers.pop(worker_id, None)
        existed = self.store.get_config(worker_id) is not None
        self.store.delete_config(worker_id)
        self.store.delete_events(worker_id)
        return existed

    # ------------------------------------------------------------ control
    async def start_worker(self, worker_id: str) -> WorkerInfo | None:
        cfg = self.store.get_config(worker_id)
        if cfg is None:
            return None
        ws = self.workspace_for(cfg)
        ws.mkdir(parents=True, exist_ok=True)
        rt = self._workers.get(worker_id)
        active = rt is not None and rt.status in (WorkerStatus.RUNNING, WorkerStatus.WAITING_INPUT)
        if cfg.backend == Backend.DEVIN:
            if not active:
                if rt is None:
                    devin_path = find_devin_cli()
                    if not devin_path:
                        await self.emit(
                            Event(
                                worker_id=worker_id,
                                kind="error",
                                text="devin CLI not found — install it or add it to PATH",
                            )
                        )
                        return self.info_for(worker_id)
                    rt = DevinWorker(cfg, [devin_path], self.emit, ws)
                    self._workers[worker_id] = rt
                # reuse the same runtime across restarts so --continue sequencing survives
                rt.cfg = cfg
                await rt.start()
            return self.info_for(worker_id)
        caps = (await self.model_capabilities()).get(cfg.model, [])
        persona = await self.model_persona(cfg.model)
        thinking_values = await self.model_thinking_values(cfg.model)
        if rt is None or not active:
            rt = Worker(
                cfg,
                self.ollama,
                self.emit,
                ws,
                model_capabilities=caps,
                model_system=persona,
                thinking_values=thinking_values,
            )
            self._workers[worker_id] = rt
        await rt.start()
        return self.info_for(worker_id)

    async def stop_worker(self, worker_id: str) -> WorkerInfo | None:
        rt = self._workers.get(worker_id)
        if rt:
            await rt.stop()
            await self.emit(
                Event(worker_id=worker_id, kind="info", text="Stopped by user")
            )
        return self.info_for(worker_id)

    async def answer_worker(self, worker_id: str, text: str) -> bool:
        rt = self._workers.get(worker_id)
        if not rt:
            return False
        return rt.answer(text)

    async def message_worker(self, worker_id: str, text: str) -> bool:
        rt = self._workers.get(worker_id)
        if not rt:
            return False
        if rt.status == WorkerStatus.WAITING_INPUT:
            return rt.answer(text)
        rt.inject_message(text)
        # devin workers accept follow-ups after completion: restart as a continuation
        cfg = self.store.get_config(worker_id)
        if (
            cfg
            and cfg.backend == Backend.DEVIN
            and rt.status in (WorkerStatus.DONE, WorkerStatus.STOPPED, WorkerStatus.IDLE)
        ):
            await rt.start()
        return True

    # ------------------------------------------------------------ crews
    def workspace_for_crew(self, crew: CrewConfig) -> Path:
        if crew.workspace.strip():
            return Path(crew.workspace)
        slug = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in crew.name.lower())
        slug = slug.strip("-") or "crew"
        return self.workspaces_root / f"crew-{slug}-{crew.id[:6]}"

    def _validate_crew_shape(self, crew: CrewConfig) -> None:
        if not crew.steps:
            raise ValueError("a crew needs at least one step")
        keys = [s.key.strip() for s in crew.steps]
        if any(not k for k in keys):
            raise ValueError("crew step keys must not be empty")
        if len(keys) != len(set(keys)):
            raise ValueError("crew step keys must be unique")
        key_set = set(keys)
        for step in crew.steps:
            missing = [dep for dep in step.depends_on if dep not in key_set]
            if missing:
                raise ValueError(
                    f"step '{step.key}' depends on unknown step(s): {', '.join(missing)}"
                )
        indegree = {key: 0 for key in keys}
        dependents = {key: [] for key in keys}
        for step in crew.steps:
            indegree[step.key] = len(step.depends_on)
            for dep in step.depends_on:
                dependents[dep].append(step.key)
        ready = [key for key, count in indegree.items() if count == 0]
        seen = 0
        while ready:
            key = ready.pop()
            seen += 1
            for child in dependents[key]:
                indegree[child] -= 1
                if indegree[child] == 0:
                    ready.append(child)
        if seen != len(keys):
            raise ValueError("crew dependencies contain a cycle")

    async def create_crew(
        self, crew: CrewConfig, worker_cfgs: dict[str, WorkerConfig]
    ) -> CrewInfo:
        self._validate_crew_shape(crew)
        missing_cfgs = [s.key for s in crew.steps if s.key not in worker_cfgs]
        if missing_cfgs:
            raise ValueError("missing worker configs for step(s): " + ", ".join(missing_cfgs))
        if crew.workspace.strip():
            ws = Path(crew.workspace)
            if not ws.exists():
                raise ValueError(f"crew workspace folder does not exist: {crew.workspace}")
            if not ws.is_dir():
                raise ValueError(f"crew workspace path is not a folder: {crew.workspace}")
            crew.workspace = str(ws)
        else:
            crew.workspace = str(self.workspace_for_crew(crew))
        Path(crew.workspace).mkdir(parents=True, exist_ok=True)

        preserve_worker_workspaces = bool(crew.metadata.get("preserve_worker_workspaces"))
        for step in crew.steps:
            cfg = worker_cfgs[step.key]
            if not preserve_worker_workspaces or not cfg.workspace.strip():
                cfg.workspace = crew.workspace
            cfg.crew_id = crew.id
            cfg.crew_step = step.key
            if not cfg.name.strip() or cfg.name == "Worker":
                cfg.name = step.name
            self._validate_config(cfg)
            cfg.updated_at = time.time()
            self.store.upsert_config(cfg)
            step.worker_id = cfg.id

        crew.updated_at = time.time()
        self.store.upsert_crew(crew)
        await self.emit_crew(crew.id, "info", f"Crew '{crew.name}' created")
        return self.info_for_crew(crew.id)

    def list_crews(self) -> list[CrewInfo]:
        return [self.info_for_crew(c.id) for c in self.store.list_crews()]

    def info_for_crew(self, crew_id: str) -> CrewInfo | None:
        crew = self.store.get_crew(crew_id)
        if crew is None:
            return None
        task = self._crew_tasks.get(crew_id)
        running = task is not None and not task.done()
        steps: list[CrewStepInfo] = []
        for step in crew.steps:
            worker_info = self.info_for(step.worker_id) if step.worker_id else None
            if worker_info is None:
                steps.append(
                    CrewStepInfo(
                        key=step.key,
                        name=step.name,
                        worker_id=step.worker_id,
                        depends_on=step.depends_on,
                        status=WorkerStatus.ERROR,
                        error="worker configuration is missing",
                    )
                )
                continue
            steps.append(
                CrewStepInfo(
                    key=step.key,
                    name=step.name,
                    worker_id=step.worker_id,
                    depends_on=step.depends_on,
                    worker_name=worker_info.config.name,
                    status=worker_info.status,
                    iteration=worker_info.iteration,
                    started_at=worker_info.started_at,
                    ended_at=worker_info.ended_at,
                    error=worker_info.error,
                    result_summary=worker_info.result_summary,
                    deliverables=worker_info.config.deliverables,
                )
            )
        return CrewInfo(
            config=crew,
            status=CrewStatus.RUNNING if running else crew.status,
            error=crew.error,
            started_at=crew.started_at,
            ended_at=crew.ended_at,
            steps=steps,
        )

    async def emit_crew(
        self, crew_id: str, kind: str, text: str = "", status: str = ""
    ) -> None:
        await self.emit(
            Event(
                worker_id=crew_event_id(crew_id),
                kind=kind,
                text=text,
                status=status,
            )
        )

    async def start_crew(self, crew_id: str, restart: bool = False) -> CrewInfo | None:
        crew = self.store.get_crew(crew_id)
        if crew is None:
            return None
        task = self._crew_tasks.get(crew_id)
        if task is not None and not task.done():
            return self.info_for_crew(crew_id)
        active = []
        for step in crew.steps:
            info = self.info_for(step.worker_id) if step.worker_id else None
            if info and info.status in (WorkerStatus.RUNNING, WorkerStatus.WAITING_INPUT):
                active.append(info.config.name)
        if active:
            raise ValueError(
                "cannot start crew while member worker(s) are already running: "
                + ", ".join(active)
            )
        crew.status = CrewStatus.RUNNING
        crew.error = ""
        crew.started_at = time.time()
        crew.ended_at = None
        crew.updated_at = time.time()
        self.store.upsert_crew(crew)
        await self.emit_crew(crew_id, "status", status=CrewStatus.RUNNING.value)
        mode = "restarted from scratch" if restart else "started"
        await self.emit_crew(crew_id, "info", f"Crew '{crew.name}' {mode}")
        self._crew_tasks[crew_id] = asyncio.create_task(self._run_crew(crew_id, restart=restart))
        return self.info_for_crew(crew_id)

    async def _wait_worker_terminal(self, worker_id: str) -> WorkerInfo:
        while True:
            info = self.info_for(worker_id)
            if info is None:
                raise RuntimeError(f"worker {worker_id} disappeared")
            if info.status in (
                WorkerStatus.IDLE,
                WorkerStatus.DONE,
                WorkerStatus.ERROR,
                WorkerStatus.STOPPED,
                WorkerStatus.INTERRUPTED,
            ):
                return info
            await asyncio.sleep(0.4)

    async def _run_crew(self, crew_id: str, restart: bool = False) -> None:
        crew = self.store.get_crew(crew_id)
        if crew is None:
            return
        concurrency = max(0, crew.max_concurrency)
        semaphore = asyncio.Semaphore(concurrency) if concurrency else None

        async def run_step(step) -> tuple[bool, str]:
            dependency_failures = []
            for dep in step.depends_on:
                dep_ok, dep_message = await step_tasks[dep]
                if not dep_ok:
                    dependency_failures.append(f"{dep}: {dep_message}")
            if dependency_failures:
                message = "skipped because dependencies failed — " + "; ".join(dependency_failures)
                await self.emit_crew(crew_id, "error", f"↷ {step.name}: {message}")
                return False, message

            cfg = self.store.get_config(step.worker_id)
            if cfg is None:
                message = "worker configuration is missing"
                await self.emit_crew(crew_id, "error", f"✕ {step.name}: {message}")
                return False, message
            if not restart:
                prior = self.info_for(step.worker_id)
                if prior is not None and prior.status == WorkerStatus.DONE:
                    ws = self.workspace_for(cfg)
                    problems = validate_deliverables(WorkspaceJail(ws), cfg.deliverables)
                    if not problems:
                        summary = prior.result_summary or "step already complete"
                        await self.emit_crew(crew_id, "info", f"↷ {step.name}: reusing completed result — {summary}")
                        return True, summary
                    await self.emit_crew(
                        crew_id,
                        "info",
                        f"↻ {step.name}: previous result no longer validates — rerunning",
                    )
            if semaphore is not None:
                await semaphore.acquire()
            try:
                await self.emit_crew(crew_id, "info", f"▶ {step.name} started")
                try:
                    await self.start_worker(step.worker_id)
                    info = await self._wait_worker_terminal(step.worker_id)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    message = f"orchestrator could not run worker — {type(e).__name__}: {e}"
                    await self.emit_crew(crew_id, "error", f"✕ {step.name}: {message}")
                    return False, message
            finally:
                if semaphore is not None:
                    semaphore.release()

            if info.status != WorkerStatus.DONE:
                detail = info.error or info.status.value
                message = f"worker did not complete successfully ({detail})"
                await self.emit_crew(crew_id, "error", f"✕ {step.name}: {message}")
                return False, message

            ws = self.workspace_for(cfg)
            problems = validate_deliverables(WorkspaceJail(ws), cfg.deliverables)
            if problems:
                message = "deliverables missing or inadequate — " + "; ".join(problems)
                await self.emit_crew(crew_id, "error", f"✕ {step.name}: {message}")
                return False, message

            summary = info.result_summary or "step complete"
            await self.emit_crew(crew_id, "info", f"✓ {step.name}: {summary}")
            return True, summary

        try:
            step_tasks = {
                step.key: asyncio.create_task(run_step(step), name=f"crew-{crew_id}-{step.key}")
                for step in crew.steps
            }
            outcomes = await asyncio.gather(*step_tasks.values())
            results = dict(zip(step_tasks.keys(), outcomes))
            failures = [f"{key}: {message}" for key, (ok, message) in results.items() if not ok]
            fresh = self.store.get_crew(crew_id) or crew
            fresh.ended_at = time.time()
            fresh.updated_at = time.time()
            if failures:
                fresh.status = CrewStatus.ERROR
                fresh.error = "; ".join(failures)
                self.store.upsert_crew(fresh)
                await self.emit_crew(crew_id, "status", status=CrewStatus.ERROR.value)
                await self.emit_crew(
                    crew_id,
                    "error",
                    "Crew finished with failures:\n" + "\n".join(failures),
                )
            else:
                fresh.status = CrewStatus.DONE
                fresh.error = ""
                self.store.upsert_crew(fresh)
                await self.emit_crew(crew_id, "status", status=CrewStatus.DONE.value)
                await self.emit_crew(crew_id, "done", "Crew completed all coordinated steps")
                if fresh.metadata.get("write_scorecard") or fresh.metadata.get("template") == "novel_series":
                    try:
                        target = int(fresh.metadata.get("target_score", 90))
                        report = write_scorecard(Path(fresh.workspace), target)
                        await self.emit_crew(
                            crew_id,
                            "info",
                            f"Council average score: {report['average']}/100 "
                            f"across {report['review_count']} reviews "
                            f"({'PASS' if report['passes'] else 'FAIL'})",
                        )
                    except Exception as score_error:
                        await self.emit_crew(
                            crew_id,
                            "error",
                            f"Could not write Council scorecard: {type(score_error).__name__}: {score_error}",
                        )
                kb_root = str(fresh.metadata.get("kb_rebuild_root") or "").strip()
                if kb_root:
                    await self._kb_rebuild_after_crew(crew_id, kb_root)
        except asyncio.CancelledError:
            for step in crew.steps:
                if not step.worker_id:
                    continue
                info = self.info_for(step.worker_id)
                if info and info.status in (WorkerStatus.RUNNING, WorkerStatus.WAITING_INPUT):
                    await self.stop_worker(step.worker_id)
            fresh = self.store.get_crew(crew_id) or crew
            fresh.status = CrewStatus.STOPPED
            fresh.error = "stopped by user"
            fresh.ended_at = time.time()
            fresh.updated_at = time.time()
            self.store.upsert_crew(fresh)
            await self.emit_crew(crew_id, "status", status=CrewStatus.STOPPED.value)
            await self.emit_crew(crew_id, "info", "Crew stopped by user")
            raise
        except Exception as e:
            fresh = self.store.get_crew(crew_id) or crew
            fresh.status = CrewStatus.ERROR
            fresh.error = f"orchestrator error: {type(e).__name__}: {e}"
            fresh.ended_at = time.time()
            fresh.updated_at = time.time()
            self.store.upsert_crew(fresh)
            await self.emit_crew(crew_id, "status", status=CrewStatus.ERROR.value)
            await self.emit_crew(crew_id, "error", fresh.error)
        finally:
            self._crew_tasks.pop(crew_id, None)

    async def stop_crew(self, crew_id: str) -> CrewInfo | None:
        crew = self.store.get_crew(crew_id)
        if crew is None:
            return None
        task = self._crew_tasks.get(crew_id)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for step in crew.steps:
            if step.worker_id:
                await self.stop_worker(step.worker_id)
        if crew.status == CrewStatus.RUNNING:
            crew.status = CrewStatus.STOPPED
            crew.error = "stopped by user"
            crew.ended_at = time.time()
            crew.updated_at = time.time()
            self.store.upsert_crew(crew)
        return self.info_for_crew(crew_id)

    async def delete_crew(self, crew_id: str) -> bool:
        crew = self.store.get_crew(crew_id)
        if crew is None:
            return False
        await self.stop_crew(crew_id)
        for step in crew.steps:
            if step.worker_id:
                await self.delete_worker(step.worker_id)
        self.store.delete_crew(crew_id)
        self.store.delete_events(crew_event_id(crew_id))
        return True


    async def _kb_rebuild_after_crew(self, crew_id: str, kb_root: str) -> None:
        """Run the knowledge-base build/validation scripts directly.

        Story workers never get shell access for graph maintenance — the
        harness itself runs the two deterministic scripts once the curation
        crew completes, so the ontology and visualiser data always reflect
        the curated markdown without exposing a shell to the model.
        """
        root = Path(kb_root)
        build = root / "Knowledge Base" / "Tools" / "build_ontology.py"
        validate = root / "Knowledge Base" / "Tools" / "validate_ontology.py"
        if not build.exists():
            await self.emit_crew(crew_id, "info", "knowledge graph: build script not found — skipping rebuild")
            return
        await self.emit_crew(crew_id, "info", "knowledge graph: rebuilding ontology…")
        for script, label in ((build, "build"), (validate, "validate")):
            if not script.exists():
                continue
            try:
                proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    str(script),
                    cwd=str(script.parent.parent),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                try:
                    out, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
                except asyncio.TimeoutError:
                    proc.kill()
                    await self.emit_crew(crew_id, "error", f"knowledge graph {label}: timed out after 120s")
                    continue
                text_out = (out or b"").decode("utf-8", errors="replace").strip()
                tail = "\n".join(text_out.splitlines()[-6:]) if text_out else "(no output)"
                ok = proc.returncode == 0
                await self.emit_crew(
                    crew_id,
                    "info" if ok else "error",
                    f"knowledge graph {label} {'completed' if ok else f'failed (exit {proc.returncode})'}:\n{tail}",
                )
            except Exception as e:
                await self.emit_crew(
                    crew_id,
                    "error",
                    f"knowledge graph {label} could not run: {type(e).__name__}: {e}",
                )

    # ------------------------------------------------------------ series autopilot
    def list_series(self) -> list[SeriesConfig]:
        return self.store.list_series()

    def get_series(self, series_id: str) -> SeriesConfig | None:
        cfg = self.store.get_series(series_id)
        if cfg is not None and series_id in self._series_tasks:
            task = self._series_tasks[series_id]
            if task.done() and cfg.status == "running":
                cfg.status = "paused"
                cfg.error = "driver task ended unexpectedly"
                self.store.upsert_series(cfg)
        return cfg

    async def create_series(self, cfg: SeriesConfig) -> SeriesConfig:
        if not cfg.workspace.strip():
            raise ValueError("workspace is required")
        root = Path(cfg.workspace)
        if not root.exists() or not root.is_dir():
            raise ValueError(f"workspace folder does not exist: {cfg.workspace}")
        work_abs = cfg.work_abs()
        if not work_abs.exists() or not work_abs.is_dir():
            raise ValueError(f"work folder does not exist: {work_abs}")
        if not (cfg.default_model.strip() or cfg.architect_model.strip() or cfg.writer_model.strip()):
            raise ValueError("at least a default model or per-role models are required")
        if not cfg.name.strip():
            cfg.name = f"{cfg.work_title} — series autopilot"
        cfg.updated_at = time.time()
        self.store.upsert_series(cfg)
        return cfg

    async def delete_series(self, series_id: str) -> bool:
        cfg = self.store.get_series(series_id)
        if cfg is None:
            return False
        if cfg.status == "running":
            raise ValueError("cannot delete a running series — stop it first")
        self.store.delete_series(series_id)
        return True

    async def start_series(self, series_id: str) -> SeriesConfig | None:
        cfg = self.store.get_series(series_id)
        if cfg is None:
            return None
        task = self._series_tasks.get(series_id)
        if task is not None and not task.done():
            return cfg
        cfg.status = "running"
        cfg.error = ""
        cfg.stop_mode = ""
        cfg.consecutive_failures = 0
        cfg.record("info", "series driver started")
        self.store.upsert_series(cfg)
        self._series_tasks[series_id] = asyncio.create_task(self._run_series(series_id))
        return cfg

    async def stop_series(self, series_id: str, mode: str = "graceful") -> SeriesConfig | None:
        cfg = self.store.get_series(series_id)
        if cfg is None:
            return None
        if mode not in ("graceful", "immediate"):
            raise ValueError("stop mode must be graceful or immediate")
        task = self._series_tasks.get(series_id)
        active = task is not None and not task.done()
        cfg.stop_mode = mode
        cfg.record("info", f"stop requested ({mode})")
        if not active or cfg.status != "running":
            cfg.status = "stopped"
            cfg.stop_mode = ""
        elif mode == "immediate" and cfg.current_crew_id:
            await self.stop_crew(cfg.current_crew_id)
        self.store.upsert_series(cfg)
        return cfg

    async def resume_series(self) -> int:
        """Restart drivers for series left running when the server last stopped."""
        resumed = 0
        for cfg in self.store.list_series():
            if cfg.status in ("running", "interrupted"):
                cfg.status = "running"
                cfg.error = ""
                cfg.stop_mode = ""
                cfg.record("info", "series driver resumed after server restart")
                self.store.upsert_series(cfg)
                self._series_tasks[cfg.id] = asyncio.create_task(self._run_series(cfg.id))
                resumed += 1
        return resumed

    async def _wait_crew_terminal(self, crew_id: str, series_id: str) -> str:
        """Await a crew's terminal status, honoring immediate series stops."""
        while True:
            info = self.info_for_crew(crew_id)
            if info is None:
                return "deleted"  # crew removed underneath the driver — treat as terminal
            if info.status in (
                CrewStatus.DONE,
                CrewStatus.ERROR,
                CrewStatus.STOPPED,
                CrewStatus.INTERRUPTED,
            ):
                return info.status.value
            cfg = self.store.get_series(series_id)
            if cfg is not None and cfg.stop_mode == "immediate":
                await self.stop_crew(crew_id)
            await asyncio.sleep(2.0)

    async def _run_series(self, series_id: str) -> None:
        try:
            while True:
                cfg = self.store.get_series(series_id)
                if cfg is None:
                    return
                if cfg.status in ("paused", "stopped", "finished"):
                    # terminal driver states — pause/stop must actually halt the
                    # spawn loop, otherwise the driver keeps creating crews
                    return
                if cfg.stop_mode:
                    cfg.status = "stopped"
                    cfg.current_crew_id = ""
                    cfg.record("info", f"series stopped ({cfg.stop_mode})")
                    cfg.stop_mode = ""
                    self.store.upsert_series(cfg)
                    return

                # finish any in-flight crew first (e.g. after a server restart)
                if cfg.current_crew_id:
                    pending = self.store.get_crew(cfg.current_crew_id)
                    if pending is not None and pending.status in (CrewStatus.RUNNING, CrewStatus.INTERRUPTED):
                        crew_id = pending.id
                        if pending.status == CrewStatus.INTERRUPTED:
                            cfg.record("info", f"resuming interrupted crew '{pending.name}' — completed steps are reused")
                            self.store.upsert_series(cfg)
                            try:
                                await self.start_crew(crew_id, restart=False)
                            except ValueError as e:
                                cfg.record("error", f"could not resume crew: {e}")
                                cfg.current_crew_id = ""
                                self.store.upsert_series(cfg)
                                continue
                        status = await self._wait_crew_terminal(crew_id, series_id)
                        self._after_crew(series_id, crew_id, status)
                        continue
                    cfg.current_crew_id = ""
                    self.store.upsert_series(cfg)

                state = inspect_state(cfg)
                action = decide_next_action(cfg, state)
                if action is None:
                    cfg.status = "finished"
                    cfg.record("done", f"target chapter {cfg.target_chapter} reached and no chapter below {cfg.target_score}/100 — series complete")
                    self.store.upsert_series(cfg)
                    return

                cfg.record("action", f"{action['type']}: {action['reason']}")
                self.store.upsert_series(cfg)
                try:
                    crew, workers, description = build_series_crew(cfg, action, self.store)
                except Exception as e:
                    cfg.consecutive_failures += 1
                    cfg.record("error", f"could not build crew for {action['type']}: {type(e).__name__}: {e}")
                    if cfg.consecutive_failures >= 3:
                        cfg.status = "paused"
                        cfg.error = "paused after 3 consecutive build failures"
                        self.store.upsert_series(cfg)
                        return
                    self.store.upsert_series(cfg)
                    await asyncio.sleep(10)
                    continue

                try:
                    await self.create_crew(crew, workers)
                except ValueError as e:
                    cfg.consecutive_failures += 1
                    cfg.record("error", f"could not create crew: {e}")
                    if cfg.consecutive_failures >= 3:
                        cfg.status = "paused"
                        cfg.error = "paused after 3 consecutive failures"
                        self.store.upsert_series(cfg)
                        return
                    self.store.upsert_series(cfg)
                    await asyncio.sleep(10)
                    continue

                cfg.current_crew_id = crew.id
                cfg.record("info", f"crew started: {description}")
                self.store.upsert_series(cfg)
                try:
                    await self.start_crew(crew.id)
                except ValueError as e:
                    cfg.consecutive_failures += 1
                    cfg.record("error", f"could not start crew: {e}")
                    cfg.current_crew_id = ""
                    self.store.upsert_series(cfg)
                    continue
                status = await self._wait_crew_terminal(crew.id, series_id)
                self._after_crew(series_id, crew.id, status, action)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            cfg = self.store.get_series(series_id)
            if cfg is not None:
                cfg.status = "paused"
                cfg.error = f"driver error: {type(e).__name__}: {e}"
                cfg.record("error", cfg.error)
                self.store.upsert_series(cfg)

    def _after_crew(self, series_id: str, crew_id: str, status: str, action: dict | None = None) -> None:
        fresh = self.store.get_series(series_id)
        if fresh is None:
            return
        if action is None:
            meta = self.store.get_crew(crew_id)
            kind = (meta.metadata.get("action") if meta else "") or ""
            action = {"type": kind}
        if fresh.stop_mode == "immediate" or status == CrewStatus.STOPPED.value:
            fresh.status = "stopped"
            fresh.current_crew_id = ""
            fresh.stop_mode = ""
            fresh.record("info", "series stopped (immediate)")
            self.store.upsert_series(fresh)
            return
        fresh.current_crew_id = ""
        if status == CrewStatus.DONE.value:
            fresh.consecutive_failures = 0
            kind = action.get("type", "")
            fresh.last_action = kind
            if kind == "write":
                fresh.chapters_written += int(action.get("count", 1))
            elif kind == "refine":
                fresh.refinements += 1
            elif kind == "arc":
                fresh.arc_overhauls += 1
                try:
                    fresh.arc_baseline = inspect_state(fresh)["latest"]
                except Exception:
                    pass
            fresh.record("done", f"crew completed ({kind or 'resumed crew'})")
        else:
            fresh.consecutive_failures += 1
            fresh.record("error", f"crew ended with status {status} (failure {fresh.consecutive_failures}/3)")
            if fresh.consecutive_failures >= 3:
                fresh.status = "paused"
                fresh.error = "paused after 3 consecutive crew failures — investigate the last crew, then start the series again"
        self.store.upsert_series(fresh)

    # ------------------------------------------------------------ lifecycle
    async def shutdown(self) -> None:
        for task in list(self._series_tasks.values()):
            if not task.done():
                task.cancel()
        for task in list(self._series_tasks.values()):
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for task in list(self._crew_tasks.values()):
            if not task.done():
                task.cancel()
        for task in list(self._crew_tasks.values()):
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for rt in list(self._workers.values()):
            if rt.status in (WorkerStatus.RUNNING, WorkerStatus.WAITING_INPUT):
                await rt.stop()

    def mark_interrupted(self) -> None:
        """On boot, workers have no runtime state — nothing to do, but this
        documents that a previously running worker simply reverts to idle."""
