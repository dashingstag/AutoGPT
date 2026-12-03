"""WorkerManager — owns worker configs, runtime state, event broadcast
and persistence."""

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path

from .deliverables import validate_deliverables
from .devin_worker import DevinWorker, find_devin_cli
from .ollama import OllamaClient
from .permissions import WorkspaceJail
from .scoring import write_scorecard
from .schemas import (
    Backend,
    CrewConfig,
    CrewInfo,
    CrewStatus,
    CrewStepInfo,
    Event,
    WorkerConfig,
    WorkerInfo,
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
        self._subscribers: set[asyncio.Queue] = set()
        self._caps_cache: dict[str, list[str]] = {}
        self._caps_cached_at = 0.0

    # ------------------------------------------------------------ events
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    async def emit(self, ev: Event) -> None:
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

    # ------------------------------------------------------------ crud
    def list_workers(self) -> list[WorkerInfo]:
        return [self.info_for(c.id) for c in self.store.list_configs()]

    def info_for(self, worker_id: str) -> WorkerInfo | None:
        cfg = self.store.get_config(worker_id)
        if cfg is None:
            return None
        rt = self._workers.get(worker_id)
        if rt is None:
            return WorkerInfo(config=cfg, status=WorkerStatus.IDLE)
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
        if rt is None or not active:
            rt = Worker(cfg, self.ollama, self.emit, ws, model_capabilities=caps)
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

    async def start_crew(self, crew_id: str) -> CrewInfo | None:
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
        await self.emit_crew(crew_id, "info", f"Crew '{crew.name}' started")
        self._crew_tasks[crew_id] = asyncio.create_task(self._run_crew(crew_id))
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

    async def _run_crew(self, crew_id: str) -> None:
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
                if fresh.metadata.get("template") == "novel_series":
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

    # ------------------------------------------------------------ lifecycle
    async def shutdown(self) -> None:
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
