"""Crew orchestration and novel-template tests."""

import asyncio
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from worker_ui.schemas import WorkerRunState, WorkerStatus
from worker_ui.server import create_app


@pytest.fixture()
def app(tmp_path):
    return create_app(
        data_dir=tmp_path / "data",
        workspaces_root=tmp_path / "ws",
        ollama_url="http://localhost:11434",
    )


@pytest.fixture()
async def client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def crew_payload(workspace):
    return {
        "name": "Test Crew",
        "workspace": str(workspace),
        "steps": [
            {
                "key": "first",
                "name": "First",
                "worker": {
                    "name": "First",
                    "model": "m",
                    "task": "write one",
                    "deliverables": [{"path": "one.txt", "min_bytes": 3}],
                },
            },
            {
                "key": "second",
                "name": "Second",
                "depends_on": ["first"],
                "worker": {
                    "name": "Second",
                    "model": "m",
                    "task": "write two",
                    "deliverables": [{"path": "two.txt", "min_bytes": 3}],
                },
            },
        ],
    }


@pytest.mark.asyncio
async def test_create_generic_crew(client: AsyncClient, tmp_path):
    resp = await client.post("/api/crews", json=crew_payload(tmp_path))
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    assert crew["status"] == "idle"
    assert [s["key"] for s in crew["steps"]] == ["first", "second"]
    assert crew["steps"][1]["depends_on"] == ["first"]
    worker_ids = {s["worker_id"] for s in crew["steps"]}
    assert len(worker_ids) == 2

    workers = (await client.get("/api/workers")).json()
    members = [w for w in workers if w["config"]["id"] in worker_ids]
    assert len(members) == 2
    assert {w["config"]["workspace"] for w in members} == {str(tmp_path)}
    assert {w["config"]["crew_id"] for w in members} == {crew["config"]["id"]}


@pytest.mark.asyncio
async def test_crew_cycle_rejected(client: AsyncClient, tmp_path):
    payload = crew_payload(tmp_path)
    payload["steps"][0]["depends_on"] = ["second"]
    payload["steps"][1]["depends_on"] = ["first"]
    resp = await client.post("/api/crews", json=payload)
    assert resp.status_code == 400
    assert "cycle" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_novel_crew_template(client: AsyncClient, tmp_path):
    body = {
        "workspace": str(tmp_path),
        "project": "Story of Cycles",
        "work_title": "The Azure Peak Lens",
        "entry_title": "The Lens at the Azure Peak",
        "form": "chapter",
        "entry_number": 1,
        "premise": "A warden must win a lens from shadow weavers.",
        "default_model": "m",
        "architect_model": "m",
        "writer_model": "m",
        "council_model": "m",
        "editor_model": "m",
        "continuity_model": "m",
        "draft_min_chars": 800,
    }
    resp = await client.post("/api/crews/novel", json=body)
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    keys = [s["key"] for s in crew["steps"]]
    assert keys == ["architect", "writer_01", "council_01", "editor_01", "final_council_01", "continuity"]
    by_key = {s["key"]: s for s in crew["steps"]}
    assert by_key["writer_01"]["depends_on"] == ["architect"]
    assert by_key["council_01"]["depends_on"] == ["writer_01"]
    assert by_key["editor_01"]["depends_on"] == ["council_01"]
    assert by_key["final_council_01"]["depends_on"] == ["editor_01"]
    assert set(by_key["continuity"]["depends_on"]) == {"editor_01", "final_council_01"}
    assert crew["config"]["max_concurrency"] == 3
    assert crew["config"]["metadata"]["template"] == "novel_series"

    workers = (await client.get("/api/workers")).json()
    writer = next(w for w in workers if w["config"]["crew_step"] == "writer_01")
    assert writer["config"]["deliverables"][0]["path"].endswith("Chapter 1 - The Lens at the Azure Peak - Draft.md")
    assert writer["config"]["deliverables"][0]["min_bytes"] == 800
    assert "exit pressure" in writer["config"]["deliverables"][0]["must_not_contain"]
    assert "The scene needed" in writer["config"]["deliverables"][0]["must_not_contain"]
    editor = next(w for w in workers if w["config"]["crew_step"] == "editor_01")
    final_deliverable = next(d for d in editor["config"]["deliverables"] if d["path"].endswith("Chapter 1 - The Lens at the Azure Peak.md"))
    assert "Elder of Characters" in final_deliverable["must_not_contain"]
    assert "Persona score:" in final_deliverable["must_not_contain"]

    final = tmp_path / "Story of Cycles" / "The Azure Peak Lens" / "Chapters" / "Chapter 1 - The Lens at the Azure Peak.md"
    final.parent.mkdir(parents=True)
    final.write_text("existing user manuscript", encoding="utf-8")
    conflict = await client.post("/api/crews/novel", json=body)
    assert conflict.status_code == 409
    assert "refusing to overwrite" in conflict.json()["detail"]


@pytest.mark.asyncio
async def test_crew_orchestrator_runs_dependency_graph(app, client: AsyncClient, tmp_path, monkeypatch):
    resp = await client.post("/api/crews", json=crew_payload(tmp_path))
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    manager = app.state.manager
    starts = []

    async def fake_start(worker_id):
        starts.append(worker_id)
        cfg = manager.store.get_config(worker_id)
        for item in cfg.deliverables:
            path = tmp_path / item.path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x" * max(1, item.min_bytes), encoding="utf-8")
        manager._workers[worker_id] = SimpleNamespace(
            status=WorkerStatus.DONE,
            iteration=1,
            started_at=1.0,
            ended_at=2.0,
            result_summary="fake complete",
            error="",
            pending_question="",
        )
        return manager.info_for(worker_id)

    monkeypatch.setattr(manager, "start_worker", fake_start)
    start = await client.post(f"/api/crews/{crew['config']['id']}/start")
    assert start.status_code == 200, start.text

    deadline = asyncio.get_running_loop().time() + 5
    while asyncio.get_running_loop().time() < deadline:
        info = (await client.get(f"/api/crews/{crew['config']['id']}")).json()
        if info["status"] in ("done", "error", "stopped"):
            break
        await asyncio.sleep(0.05)
    assert info["status"] == "done", info
    assert len(starts) == 2
    steps = {s["key"]: s for s in info["steps"]}
    first_id = steps["first"]["worker_id"]
    second_id = steps["second"]["worker_id"]
    assert starts.index(first_id) < starts.index(second_id)
    assert (tmp_path / "one.txt").exists()
    assert (tmp_path / "two.txt").exists()


@pytest.mark.asyncio
async def test_crew_resume_skips_completed_valid_steps(app, client: AsyncClient, tmp_path, monkeypatch):
    resp = await client.post("/api/crews", json=crew_payload(tmp_path))
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    manager = app.state.manager
    steps = {s["key"]: s for s in crew["steps"]}
    first_id = steps["first"]["worker_id"]
    second_id = steps["second"]["worker_id"]
    (tmp_path / "one.txt").write_text("already complete", encoding="utf-8")
    manager.store.upsert_run_state(
        WorkerRunState(
            worker_id=first_id,
            status=WorkerStatus.DONE,
            iteration=3,
            started_at=1.0,
            ended_at=2.0,
            result_summary="first step finished",
        )
    )

    starts = []

    async def fake_start(worker_id):
        starts.append(worker_id)
        cfg = manager.store.get_config(worker_id)
        for item in cfg.deliverables:
            path = tmp_path / item.path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x" * max(1, item.min_bytes), encoding="utf-8")
        manager._workers[worker_id] = SimpleNamespace(
            status=WorkerStatus.DONE,
            iteration=1,
            started_at=3.0,
            ended_at=4.0,
            result_summary="fake complete",
            error="",
            pending_question="",
        )
        return manager.info_for(worker_id)

    monkeypatch.setattr(manager, "start_worker", fake_start)
    start = await client.post(f"/api/crews/{crew['config']['id']}/start")
    assert start.status_code == 200, start.text

    deadline = asyncio.get_running_loop().time() + 5
    while asyncio.get_running_loop().time() < deadline:
        info = (await client.get(f"/api/crews/{crew['config']['id']}")).json()
        if info["status"] in ("done", "error", "stopped"):
            break
        await asyncio.sleep(0.05)
    assert info["status"] == "done", info
    assert starts == [second_id]
    assert steps and info["steps"][0]["result_summary"] == "first step finished"

    starts.clear()
    restart = await client.post(f"/api/crews/{crew['config']['id']}/start?restart=true")
    assert restart.status_code == 200, restart.text
    deadline = asyncio.get_running_loop().time() + 5
    while asyncio.get_running_loop().time() < deadline:
        info = (await client.get(f"/api/crews/{crew['config']['id']}")).json()
        if info["status"] in ("done", "error", "stopped"):
            break
        await asyncio.sleep(0.05)
    assert info["status"] == "done", info
    assert set(starts) == {first_id, second_id}


def test_legacy_novel_builder_propagates_thinking(tmp_path):
    from worker_ui.novel_crew import NovelCrewSpec, build_novel_crew

    spec = NovelCrewSpec(
        workspace=str(tmp_path),
        work_title="Thinking Smoke",
        premise="A archivist discovers a memory tax.",
        chapter_count=1,
        default_model="m",
        draft_min_chars=800,
        thinking=True,
    )
    crew, workers, _protected = build_novel_crew(spec)
    assert crew.metadata["thinking"] is True
    assert workers
    assert all(worker.thinking is True for worker in workers.values())


def test_prose_roles_carry_repeat_penalty_and_other_roles_do_not(tmp_path):
    from worker_ui.novel_crew import NovelCrewSpec, build_novel_crew

    spec = NovelCrewSpec(
        workspace=str(tmp_path),
        project="P",
        work_title="W",
        premise="premise",
        architect_model="m",
        writer_model="m",
        council_model="m",
        editor_model="m",
        continuity_model="m",
    )
    _crew, workers, _protected = build_novel_crew(spec)
    writers = [w for k, w in workers.items() if k.startswith("writer_")]
    editors = [w for k, w in workers.items() if k.startswith("editor_")]
    others = [w for k, w in workers.items() if not k.startswith(("writer_", "editor_"))]
    assert writers and editors and others
    assert all(w.repeat_penalty == 1.05 for w in writers)
    assert all(w.repeat_penalty == 1.05 for w in editors)
    assert all(w.repeat_penalty is None for w in others)
