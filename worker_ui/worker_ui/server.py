"""FastAPI server: REST API + WebSocket event stream + static SPA hosting."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .browse import browse, make_dir
from .devin_worker import find_devin_cli
from .manager import Manager, crew_event_id
from .novel_crew import NovelCrewSpec, build_novel_crew
from .ollama import OllamaClient
from .permissions import WorkspaceJail, walk_workspace
from .recipes import RecipeCreateSpec, build_recipe, recipe_definitions
from .continuation import ContinueCrewBody, build_story_continuation
from .series import CreateSeriesBody, SeriesConfig, inspect_state
from .schemas import CrewConfig, CrewStep, Deliverable, Event, WorkerConfig
from .scoring import build_scorecard, write_scorecard
from .store import Store

STATIC_DIR = Path(__file__).parent / "static"

_devin_auth_cache: dict = {"checked_at": 0.0, "logged_in": False}


async def devin_auth_status(devin_path: str | None) -> bool:
    """Best-effort check whether the devin CLI is authenticated (cached 60s)."""
    import time

    if not devin_path:
        return False
    if time.time() - _devin_auth_cache["checked_at"] < 60:
        return _devin_auth_cache["logged_in"]
    logged_in = False
    try:
        proc = await asyncio.create_subprocess_exec(
            devin_path, "auth", "status",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
        text = out.decode("utf-8", errors="replace").lower()
        logged_in = "not logged in" not in text and proc.returncode == 0
    except (OSError, asyncio.TimeoutError):
        pass
    _devin_auth_cache["checked_at"] = time.time()
    _devin_auth_cache["logged_in"] = logged_in
    return logged_in


class CreateWorkerBody(BaseModel):
    name: str = "Worker"
    backend: str = "ollama"
    model: str = ""
    task: str
    workspace: str = ""
    max_iterations: int = 40
    temperature: float = 0.7
    thinking: bool = False
    tool_mode: str = "auto"
    allow_shell: bool = False
    allow_web: bool = False
    allow_ask_user: bool = False
    shell_timeout: int = 60
    system_prompt_extra: str = ""
    deliverables: list[Deliverable] = Field(default_factory=list)
    read_only_roots: list[str] = Field(default_factory=list)
    required_reads: list[str] = Field(default_factory=list)
    context_tokens: int = 0
    devin_model: str = "swe"
    devin_permission_mode: str = "dangerous"
    thinking_level: str = ""
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    repeat_penalty: float | None = None
    presence_penalty: float | None = None
    seed: int | None = None


class CreateCrewStepBody(BaseModel):
    key: str
    name: str
    depends_on: list[str] = Field(default_factory=list)
    worker: CreateWorkerBody


class CreateCrewBody(BaseModel):
    name: str
    workspace: str = ""
    max_concurrency: int = 0
    steps: list[CreateCrewStepBody]


class MessageBody(BaseModel):
    text: str


def create_app(data_dir: Path, workspaces_root: Path, ollama_url: str) -> FastAPI:
    store = Store(data_dir)
    ollama = OllamaClient(ollama_url)
    manager = Manager(store, ollama, workspaces_root)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        resumed = await manager.resume_series()
        if resumed:
            print(f"resumed {resumed} series autopilot run(s)")
        yield
        await manager.shutdown()

    app = FastAPI(title="Worker Studio", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def no_cache_static(request, call_next):
        """Force revalidation of static assets.

        The SPA is edited iteratively without a build step, so heuristic browser
        caching otherwise serves stale JS/CSS for days. `no-cache` still allows
        etag-based revalidation, keeping reloads cheap on localhost.
        """
        response = await call_next(request)
        if request.url.path.startswith("/static/") or request.url.path in ("/", "/index.html"):
            response.headers["Cache-Control"] = "no-cache"
        return response
    app.state.manager = manager
    app.state.ollama = ollama

    # ------------------------------------------------------------ meta
    @app.get("/api/health")
    async def health():
        ok = await ollama.health()
        models = []
        if ok:
            try:
                models = await ollama.list_models()
            except Exception:
                ok = False
        devin_path = find_devin_cli()
        return {
            "ollama_ok": ok,
            "ollama_url": ollama_url,
            "model_count": len(models),
            "devin_cli": devin_path or "",
            "devin_authed": await devin_auth_status(devin_path),
        }

    @app.get("/api/models")
    async def models():
        try:
            return [m.model_dump() for m in await ollama.list_models()]
        except Exception as e:
            raise HTTPException(503, f"Ollama unavailable: {e}")

    # ------------------------------------------------------------ workers
    @app.get("/api/workers")
    async def list_workers():
        return [w.model_dump(mode="json") for w in manager.list_workers()]

    @app.post("/api/workers")
    async def create_worker(body: CreateWorkerBody):
        cfg = WorkerConfig(**body.model_dump())
        try:
            info = await manager.create_worker(cfg)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return info.model_dump(mode="json")

    def get_or_404(worker_id: str):
        info = manager.info_for(worker_id)
        if info is None:
            raise HTTPException(404, "worker not found")
        return info

    @app.get("/api/workers/{worker_id}")
    async def get_worker(worker_id: str):
        return get_or_404(worker_id).model_dump(mode="json")

    @app.patch("/api/workers/{worker_id}")
    async def update_worker(worker_id: str, patch: dict):
        try:
            info = await manager.update_worker(worker_id, patch)
        except ValueError as e:
            raise HTTPException(409, str(e))
        if info is None:
            raise HTTPException(404, "worker not found")
        return info.model_dump(mode="json")

    @app.delete("/api/workers/{worker_id}")
    async def delete_worker(worker_id: str):
        if not await manager.delete_worker(worker_id):
            raise HTTPException(404, "worker not found")
        return {"deleted": True}

    @app.post("/api/workers/{worker_id}/start")
    async def start_worker(worker_id: str):
        get_or_404(worker_id)
        info = await manager.start_worker(worker_id)
        return info.model_dump(mode="json")

    @app.post("/api/workers/{worker_id}/stop")
    async def stop_worker(worker_id: str):
        get_or_404(worker_id)
        info = await manager.stop_worker(worker_id)
        return info.model_dump(mode="json")

    @app.post("/api/workers/{worker_id}/answer")
    async def answer_worker(worker_id: str, body: MessageBody):
        get_or_404(worker_id)
        ok = await manager.answer_worker(worker_id, body.text)
        if not ok:
            raise HTTPException(409, "worker is not waiting for an answer")
        return {"answered": True}

    @app.post("/api/workers/{worker_id}/message")
    async def message_worker(worker_id: str, body: MessageBody):
        get_or_404(worker_id)
        ok = await manager.message_worker(worker_id, body.text)
        if not ok:
            raise HTTPException(409, "worker is not running")
        return {"sent": True}

    @app.get("/api/workers/{worker_id}/events")
    async def worker_events(worker_id: str, limit: int = 500):
        get_or_404(worker_id)
        return [
            e.model_dump(mode="json")
            for e in manager.store.read_events(worker_id, limit=limit)
        ]

    @app.post("/api/workers/{worker_id}/clear_events")
    async def clear_events(worker_id: str):
        get_or_404(worker_id)
        manager.store.clear_events(worker_id)
        return {"cleared": True}

    # ------------------------------------------------------------ crews
    @app.get("/api/crews")
    async def list_crews():
        return [c.model_dump(mode="json") for c in manager.list_crews()]

    @app.post("/api/crews")
    async def create_crew(body: CreateCrewBody):
        crew = CrewConfig(
            name=body.name,
            workspace=body.workspace,
            max_concurrency=body.max_concurrency,
            steps=[
                CrewStep(key=s.key, name=s.name, depends_on=s.depends_on)
                for s in body.steps
            ],
        )
        worker_cfgs = {
            s.key: WorkerConfig(**s.worker.model_dump()) for s in body.steps
        }
        try:
            info = await manager.create_crew(crew, worker_cfgs)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return info.model_dump(mode="json")

    @app.get("/api/recipes")
    async def list_recipes(workspace: str = ""):
        return [
            item.model_dump(mode="json")
            for item in recipe_definitions(workspace if workspace.strip() else None)
        ]

    @app.post("/api/crews/recipe")
    async def create_recipe_crew(body: RecipeCreateSpec):
        reference_root = Path(body.workspace)
        if not reference_root.exists() or not reference_root.is_dir():
            raise HTTPException(400, f"Recipe workspace folder does not exist: {body.workspace}")
        try:
            crew, worker_cfgs, protected = build_recipe(body)
        except ValueError as e:
            raise HTTPException(400, str(e))
        conflicts = [rel for rel in protected if (reference_root / rel).exists()]
        if conflicts and not body.overwrite:
            raise HTTPException(
                409,
                "refusing to overwrite existing recipe files: "
                + ", ".join(conflicts[:8])
                + (" …" if len(conflicts) > 8 else "")
                + " — enable overwrite, choose another target folder, or remove the conflicting files",
            )
        try:
            Path(crew.workspace).mkdir(parents=True, exist_ok=True)
            info = await manager.create_crew(crew, worker_cfgs)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return info.model_dump(mode="json")

    @app.post("/api/crews/novel")
    async def create_novel_crew(body: NovelCrewSpec):
        reference_root = Path(body.workspace)
        if not reference_root.exists() or not reference_root.is_dir():
            raise HTTPException(400, f"Novel workspace folder does not exist: {body.workspace}")
        try:
            crew, worker_cfgs, protected = build_novel_crew(body)
        except ValueError as e:
            raise HTTPException(400, str(e))
        conflicts = [rel for rel in protected if (reference_root / rel).exists()]
        if conflicts and not body.overwrite:
            raise HTTPException(
                409,
                "refusing to overwrite existing novel files: "
                + ", ".join(conflicts[:8])
                + (" …" if len(conflicts) > 8 else "")
                + " — enable overwrite or change the entry number/title",
            )
        try:
            # The crew workspace is the write-confined work folder itself. Create
            # it here so a brand-new work can be started from the UI.
            Path(crew.workspace).mkdir(parents=True, exist_ok=True)
            info = await manager.create_crew(crew, worker_cfgs)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return info.model_dump(mode="json")

    @app.post("/api/crews/{crew_id}/continue")
    async def continue_crew(crew_id: str, body: ContinueCrewBody):
        source = get_crew_or_404(crew_id)
        if source.status == "running":
            raise HTTPException(409, "cannot continue a crew while it is still running")
        try:
            crew, worker_cfgs = build_story_continuation(source, body, manager.store)
            start = int(crew.metadata.get("entry_number") or 1)
            end = start + int(crew.metadata.get("chapter_count") or 1) - 1
            workspace_key = os.path.normcase(str(Path(crew.workspace).resolve()))
            for existing in manager.list_crews():
                metadata = existing.config.metadata
                if metadata.get("template") != "story_continuation":
                    continue
                if existing.status not in {"idle", "running"}:
                    continue
                if os.path.normcase(str(Path(existing.config.workspace).resolve())) != workspace_key:
                    continue
                other_start = int(metadata.get("entry_number") or 1)
                other_end = other_start + int(metadata.get("chapter_count") or 1) - 1
                if start <= other_end and other_start <= end:
                    raise HTTPException(
                        409,
                        "a pending or running continuation crew already targets overlapping chapter(s) "
                        f"{other_start}–{other_end}: {existing.config.name}. Start, stop, or delete that crew first.",
                    )
            Path(crew.workspace).mkdir(parents=True, exist_ok=True)
            info = await manager.create_crew(crew, worker_cfgs)
            if body.auto_start:
                info = await manager.start_crew(info.config.id)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return info.model_dump(mode="json")

    def get_crew_or_404(crew_id: str):
        info = manager.info_for_crew(crew_id)
        if info is None:
            raise HTTPException(404, "crew not found")
        return info

    @app.get("/api/crews/{crew_id}")
    async def get_crew(crew_id: str):
        return get_crew_or_404(crew_id).model_dump(mode="json")

    @app.post("/api/crews/{crew_id}/start")
    async def start_crew(crew_id: str, restart: bool = False):
        get_crew_or_404(crew_id)
        try:
            info = await manager.start_crew(crew_id, restart=restart)
        except ValueError as e:
            raise HTTPException(409, str(e))
        return info.model_dump(mode="json")

    @app.post("/api/crews/{crew_id}/stop")
    async def stop_crew(crew_id: str):
        get_crew_or_404(crew_id)
        info = await manager.stop_crew(crew_id)
        return info.model_dump(mode="json")

    @app.delete("/api/crews/{crew_id}")
    async def delete_crew(crew_id: str):
        if not await manager.delete_crew(crew_id):
            raise HTTPException(404, "crew not found")
        return {"deleted": True}

    @app.get("/api/crews/{crew_id}/events")
    async def crew_events(crew_id: str, limit: int = 500):
        get_crew_or_404(crew_id)
        return [
            e.model_dump(mode="json")
            for e in manager.store.read_events(crew_event_id(crew_id), limit=limit)
        ]


    @app.get("/api/crews/{crew_id}/scorecard")
    async def crew_scorecard(crew_id: str, write: bool = False):
        info = get_crew_or_404(crew_id)
        target = int(info.config.metadata.get("target_score", 90))
        workspace = Path(info.config.workspace)
        if write:
            return write_scorecard(workspace, target)
        return build_scorecard(workspace, target)

    @app.post("/api/crews/{crew_id}/clear_events")
    async def clear_crew_events(crew_id: str):
        get_crew_or_404(crew_id)
        manager.store.clear_events(crew_event_id(crew_id))
        return {"cleared": True}

    # ------------------------------------------------------------ workspace files
    def jail_for(worker_id: str) -> WorkspaceJail:
        info = get_or_404(worker_id)
        ws = manager.workspace_for(info.config)
        return WorkspaceJail(ws)

    @app.get("/api/workers/{worker_id}/files")
    async def list_files(worker_id: str):
        jail = jail_for(worker_id)
        root = jail.root
        if not root.exists():
            return {"files": []}
        entries = []
        # prune VCS internals (.git & co) during the walk — otherwise a repo's
        # object files consume the whole cap and real files never surface
        # breadth-first ordering: with the cap, shallow structure must win over
        # deep trees or large repos would hide whole top-level directories
        def _sort_key(p: Path) -> tuple:
            try:
                depth = len(p.relative_to(root).parts)
            except ValueError:
                depth = 99
            return (depth, str(p).lower())

        for p in sorted(walk_workspace(root), key=_sort_key)[:1000]:
            try:
                rel = jail.relative(p)
            except ValueError:
                continue
            entries.append(
                {
                    "path": rel,
                    "dir": p.is_dir(),
                    "size": p.stat().st_size if p.is_file() else 0,
                }
            )
        return {"files": entries, "workspace": str(root)}

    @app.get("/api/workers/{worker_id}/file")
    async def read_file(worker_id: str, path: str):
        jail = jail_for(worker_id)
        try:
            p = jail.resolve_for_read(path)
        except PermissionError as e:
            raise HTTPException(403, str(e))
        if not p.exists() or not p.is_file():
            raise HTTPException(404, "file not found")
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            raise HTTPException(500, f"cannot read file: {e}")
        return {"path": jail.relative(p), "content": text[:100_000], "truncated": len(text) > 100_000}

    # ------------------------------------------------------------ filesystem browsing
    @app.get("/api/browse")
    async def browse_dirs(path: str = ""):
        return browse(path).model_dump()

    @app.post("/api/browse/mkdir")
    async def mkdir(body: dict):
        path = str(body.get("path", ""))
        try:
            norm = make_dir(path)
        except (ValueError, OSError) as e:
            raise HTTPException(400, f"cannot create folder: {e}")
        return {"path": norm}

    @app.post("/api/workers/{worker_id}/open_workspace")
    async def open_workspace(worker_id: str):
        """Open the worker's workspace folder in the OS file manager."""
        info = get_or_404(worker_id)
        ws = manager.workspace_for(info.config)
        ws.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "win32":
                os.startfile(str(ws))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(ws)])
            else:
                subprocess.Popen(["xdg-open", str(ws)])
        except OSError as e:
            raise HTTPException(500, f"cannot open file manager: {e}")
        return {"opened": str(ws)}

    # ------------------------------------------------------------ websocket
    # ------------------------------------------------------------ series autopilot
    def series_or_404(series_id: str) -> SeriesConfig:
        cfg = manager.get_series(series_id)
        if cfg is None:
            raise HTTPException(404, "series not found")
        return cfg

    def series_json(cfg: SeriesConfig, progress: bool = False) -> dict:
        data = cfg.model_dump(mode="json")
        data["driver_active"] = cfg.id in manager._series_tasks and not manager._series_tasks[cfg.id].done()
        if progress:
            try:
                state = inspect_state(cfg)
                data["progress"] = {
                    "latest_chapter": state["latest"],
                    "below_target": [{"chapter": n, "score": s} for n, s in state["below"]],
                    "scores": state["scores"],
                    "arc_exists": state["arc_exists"],
                    "since_arc": state["since_arc"],
                }
            except Exception as e:
                data["progress"] = {"error": f"{type(e).__name__}: {e}"}
        return data

    @app.get("/api/series")
    async def list_series():
        return [series_json(cfg) for cfg in manager.list_series()]

    @app.post("/api/series")
    async def create_series(body: CreateSeriesBody):
        cfg = SeriesConfig(**body.model_dump(exclude={"auto_start"}))
        try:
            cfg = await manager.create_series(cfg)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if body.auto_start:
            await manager.start_series(cfg.id)
            cfg = manager.get_series(cfg.id) or cfg
        return series_json(cfg)

    @app.get("/api/series/{series_id}")
    async def get_series(series_id: str):
        return series_json(series_or_404(series_id), progress=True)

    @app.post("/api/series/{series_id}/start")
    async def start_series(series_id: str):
        series_or_404(series_id)
        cfg = await manager.start_series(series_id)
        return series_json(cfg, progress=False)

    @app.post("/api/series/{series_id}/stop")
    async def stop_series(series_id: str, body: dict | None = None):
        series_or_404(series_id)
        mode = (body or {}).get("mode", "graceful")
        try:
            cfg = await manager.stop_series(series_id, mode)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return series_json(cfg, progress=False)

    @app.delete("/api/series/{series_id}")
    async def delete_series(series_id: str):
        try:
            ok = await manager.delete_series(series_id)
        except ValueError as e:
            raise HTTPException(409, str(e))
        if not ok:
            raise HTTPException(404, "series not found")
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        q = manager.subscribe()
        try:
            while True:
                ev: Event = await q.get()
                await websocket.send_text(ev.model_dump_json())
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        except Exception:
            pass
        finally:
            manager.unsubscribe(q)

    # ------------------------------------------------------------ static SPA
    @app.get("/")
    async def index():
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    return app
