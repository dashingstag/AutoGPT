"""Series autopilot tests: scheduling decisions, discovery, builders, store, API."""

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from worker_ui.series import (
    SeriesConfig,
    build_series_crew,
    decide_next_action,
    inspect_state,
    series_settings,
)
from worker_ui.server import create_app
from worker_ui.store import Store


def make_cfg(tmp_path, **kw):
    base = dict(
        workspace=str(tmp_path),
        project="Story of Will",
        work_title="The Will of Fortune",
        target_chapter=20,
        target_score=90,
        write_batch=3,
        arc_every=5,
        default_model="architect-model",
        writer_model="writer-model",
    )
    base.update(kw)
    return SeriesConfig(**base)


def make_work(tmp_path, chapters=(0, 1, 2), subfolder=True):
    work = tmp_path / "Story of Will" / "The Will of Fortune"
    (work / "Plan").mkdir(parents=True, exist_ok=True)
    (work / "Draft" / "Reviews").mkdir(parents=True, exist_ok=True)
    (work / "Index.md").write_text("# Index\n\nThe Will of Fortune\n", encoding="utf-8")
    folder = work / "Chapters" / "Book One" if subfolder else work / "Chapters"
    folder.mkdir(parents=True, exist_ok=True)
    for n in chapters:
        title = "Prologue - The Silver Thread" if n == 0 else f"Chapter {n} Title"
        (folder / f"Chapter {n} - {title}.md").write_text("prose " * 200, encoding="utf-8")
    return work


# ------------------------------------------------------------- decision logic

def test_genesis_comes_first(tmp_path):
    cfg = make_cfg(tmp_path)
    state = {"latest": 10, "entries": [], "below": [], "scores": {}, "arc_exists": False, "since_arc": 0}
    action = decide_next_action(cfg, state)
    assert action["type"] == "arc" and action["genesis"] is True


def test_arc_overhaul_at_cadence(tmp_path):
    cfg = make_cfg(tmp_path)
    state = {"latest": 10, "entries": [], "below": [], "scores": {}, "arc_exists": True, "since_arc": 5}
    action = decide_next_action(cfg, state)
    assert action["type"] == "arc" and action["genesis"] is False


def test_write_batch_clamped_to_target(tmp_path):
    cfg = make_cfg(tmp_path)
    state = {"latest": 18, "entries": [], "below": [], "scores": {}, "arc_exists": True, "since_arc": 0}
    action = decide_next_action(cfg, state)
    assert action["type"] == "write"
    assert action["start"] == 19 and action["count"] == 2  # 20 - 18, not full batch of 3


def test_refinement_interleaves_after_write(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.last_action = "write"
    state = {"latest": 10, "entries": [], "below": [(4, 72.0), (1, 60.0)], "scores": {}, "arc_exists": True, "since_arc": 0}
    action = decide_next_action(cfg, state)
    assert action["type"] == "refine"
    assert action["chapter"] == 1  # lowest score first


def test_no_double_refinement_while_writing(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.last_action = "refine"
    state = {"latest": 10, "entries": [], "below": [(1, 60.0)], "scores": {}, "arc_exists": True, "since_arc": 0}
    action = decide_next_action(cfg, state)
    assert action["type"] == "write"


def test_refinement_rotation_after_target_reached(tmp_path):
    cfg = make_cfg(tmp_path)
    state = {"latest": 20, "entries": [], "below": [(7, 80.0)], "scores": {}, "arc_exists": True, "since_arc": 0}
    action = decide_next_action(cfg, state)
    assert action["type"] == "refine" and action["chapter"] == 7


def test_finished_when_target_met_and_nothing_below(tmp_path):
    cfg = make_cfg(tmp_path)
    state = {"latest": 20, "entries": [], "below": [], "scores": {}, "arc_exists": True, "since_arc": 0}
    assert decide_next_action(cfg, state) is None


# ------------------------------------------------------------- state inspection

def test_inspect_discovers_volume_subfolder_chapters(tmp_path):
    make_work(tmp_path, chapters=(0, 1, 2), subfolder=True)
    cfg = make_cfg(tmp_path)
    state = inspect_state(cfg)
    assert state["latest"] == 2
    assert len(state["entries"]) == 3
    assert state["arc_exists"] is False


def test_inspect_marks_unscored_chapters_below_target(tmp_path):
    make_work(tmp_path, chapters=(1, 2), subfolder=False)
    cfg = make_cfg(tmp_path)
    state = inspect_state(cfg)
    assert (1, 0.0) in state["below"] and (2, 0.0) in state["below"]


def test_inspect_reads_final_council_scores(tmp_path):
    work = make_work(tmp_path, chapters=(1,), subfolder=False)
    (work / "Draft" / "Reviews" / "Chapter 1 - Final Council Review.md").write_text(
        "## Scores\nOverall score: 95/100\n", encoding="utf-8"
    )
    cfg = make_cfg(tmp_path)
    state = inspect_state(cfg)
    assert state["scores"].get(1) == 95
    assert state["below"] == []  # 95 > target 90


# ------------------------------------------------------------- crew building

def test_arc_genesis_crew_builds(tmp_path):
    make_work(tmp_path, chapters=(0, 1), subfolder=True)
    cfg = make_cfg(tmp_path)
    state = inspect_state(cfg)
    action = decide_next_action(cfg, state)
    assert action["type"] == "arc"
    crew, workers, description = build_series_crew(cfg, action)
    assert crew.metadata["series_id"] == cfg.id
    assert crew.metadata["action"] == "arc"
    paths = [d.path for w in workers.values() for d in w.deliverables]
    assert "Plan/00 - Series Arc.md" in paths
    assert "Plan/Council Packet - Series.md" in paths
    # recent manuscripts from the volume subfolder are required reading
    reads = [r for w in workers.values() for r in w.required_reads]
    assert any("Book One" in r for r in reads)


def test_write_crew_chains_batches(tmp_path):
    work = make_work(tmp_path, chapters=(0, 1), subfolder=True)
    (work / "Plan" / "00 - Series Arc.md").write_text("# Arc\n\n## Exit\n", encoding="utf-8")
    (work / "Plan" / "Council Packet - Series.md").write_text("Story Core Gate\n", encoding="utf-8")
    cfg = make_cfg(tmp_path)
    action = {"type": "write", "start": 2, "count": 2}
    crew, workers, description = build_series_crew(cfg, action)
    keys = [s.key for s in crew.steps]
    assert "planner_02" in keys and "writer_02" in keys and "planner_03" in keys
    # chapter 3's planner waits for chapter 2's pipeline so canon accrues in order
    planner03 = next(s for s in crew.steps if s.key == "planner_03")
    assert planner03.depends_on, "chapter batches must chain"
    assert crew.metadata["series_id"] == cfg.id


def test_refine_crew_edits_subfolder_manuscript_in_place(tmp_path):
    make_work(tmp_path, chapters=(0, 1), subfolder=True)
    cfg = make_cfg(tmp_path)
    action = {"type": "refine", "chapter": 0, "score": 0.0}
    crew, workers, description = build_series_crew(cfg, action)
    editor = workers["refinement_editor"]
    targets = [d.path for d in editor.deliverables if "Chapter" in d.path]
    assert any("Book One" in t for t in targets), targets


def test_series_settings_shape_matches_infer_settings(tmp_path):
    cfg = make_cfg(tmp_path)
    settings = series_settings(cfg)
    for key in (
        "reference_root", "project", "work", "work_abs", "form", "premise",
        "default_model", "architect_model", "writer_model", "council_model",
        "editor_model", "continuity_model", "draft_min_chars", "target_score",
        "max_parallel", "council_mode", "council_members", "thinking",
    ):
        assert key in settings, key


# ------------------------------------------------------------- store round-trip

def test_store_series_roundtrip(tmp_path):
    store = Store(tmp_path / "data")
    cfg = SeriesConfig(workspace="C:/x", project="P", work_title="W", target_chapter=100)
    cfg.log.append({"at": 1.0, "kind": "info", "text": "hello"})
    store.upsert_series(cfg)
    store2 = Store(tmp_path / "data")
    loaded = store2.get_series(cfg.id)
    assert loaded is not None
    assert loaded.target_chapter == 100
    assert loaded.log[0]["text"] == "hello"


def test_running_series_marked_interrupted_on_reload(tmp_path):
    store = Store(tmp_path / "data")
    cfg = SeriesConfig(workspace="C:/x", project="P", work_title="W", status="running")
    store.upsert_series(cfg)
    store2 = Store(tmp_path / "data")
    loaded = store2.get_series(cfg.id)
    assert loaded.status == "interrupted"
    assert loaded.stop_mode == ""


# ------------------------------------------------------------- API lifecycle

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


async def test_series_crud_validation(tmp_path, client):
    make_work(tmp_path, chapters=(1,), subfolder=False)
    body = {
        "workspace": str(tmp_path),
        "project": "Story of Will",
        "work_title": "The Will of Fortune",
        "target_chapter": 20,
        "default_model": "architect-model",
        "writer_model": "writer-model",
    }
    resp = await client.post("/api/series", json=body)
    assert resp.status_code == 200, resp.text
    created = resp.json()
    assert created["status"] == "idle"
    assert created["name"]  # auto-named

    resp = await client.get(f"/api/series/{created['id']}")
    assert resp.status_code == 200
    detail = resp.json()
    assert detail["progress"]["latest_chapter"] == 1
    assert detail["progress"]["arc_exists"] is False

    resp = await client.post("/api/series", json={**body, "work_title": "Nonexistent Work"})
    assert resp.status_code == 400

    resp = await client.delete(f"/api/series/{created['id']}")
    assert resp.status_code == 200
    resp = await client.get(f"/api/series/{created['id']}")
    assert resp.status_code == 404


async def test_series_stop_modes_validate(tmp_path, client):
    make_work(tmp_path, chapters=(1,), subfolder=False)
    body = {
        "workspace": str(tmp_path),
        "project": "Story of Will",
        "work_title": "The Will of Fortune",
        "default_model": "architect-model",
    }
    resp = await client.post("/api/series", json=body)
    created = resp.json()
    resp = await client.post(f"/api/series/{created['id']}/stop", json={"mode": "bogus"})
    assert resp.status_code == 400
    resp = await client.post(f"/api/series/{created['id']}/stop", json={"mode": "graceful"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "stopped"


async def test_series_list_endpoint(tmp_path, client):
    resp = await client.get("/api/series")
    assert resp.status_code == 200
    assert resp.json() == []


# ------------------------------------------------------------- UI hooks

def test_series_ui_hooks_present():
    root = Path(__file__).resolve().parents[1]
    html = (root / "worker_ui" / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (root / "worker_ui" / "static" / "app.js").read_bytes().decode("utf-8", errors="replace")
    for element_id in [
        "btn-new-series", "series-list", "series-view", "series-modal-overlay",
        "s-workspace", "s-project", "s-work-title", "s-target-chapter", "s-target-score",
        "s-write-batch", "s-arc-every", "s-architect-model", "s-writer-model",
        "s-council-model", "s-editor-model", "s-continuity-model", "s-thinking",
        "btn-series-start", "btn-series-stop-graceful", "btn-series-stop-now", "btn-series-delete",
        "sv-log", "sv-progress", "sv-detail",
    ]:
        assert f'id="{element_id}"' in html, element_id
    for fragment in [
        "refreshSeries", "selectSeries", "renderSeriesView", "openSeriesModal",
        "/api/series", 'mode: "graceful"', 'mode: "immediate"',
    ]:
        assert fragment in app_js, fragment


# ------------------------------------------------------------- knowledge graph integration

def make_kb(root: Path):
    kb = root / "Knowledge Base"
    (kb / "Ontology" / "templates").mkdir(parents=True, exist_ok=True)
    (kb / "Graph").mkdir(parents=True, exist_ok=True)
    (kb / "Tools").mkdir(parents=True, exist_ok=True)
    (kb / "AGENTS.md").write_text("# KB rules\n", encoding="utf-8")
    (kb / "Ontology" / "templates" / "entity-template.md").write_text("template\n", encoding="utf-8")
    for name in ("relationships.md", "history.md", "bibliography.md"):
        (kb / "Ontology" / name).write_text("| a | b |\n|---|---|\n" + "x" * 220, encoding="utf-8")
    (kb / "Graph" / "node-types.json").write_text("{}", encoding="utf-8")
    (kb / "Graph" / "edge-types.json").write_text("{}", encoding="utf-8")
    (kb / "Tools" / "build_ontology.py").write_text("print('ok')\n", encoding="utf-8")
    (kb / "Tools" / "validate_ontology.py").write_text("print('ok')\n", encoding="utf-8")


def test_graph_curator_added_when_kb_complete(tmp_path):
    make_work(tmp_path, chapters=(0, 1), subfolder=True)
    (tmp_path / "Story of Will" / "The Will of Fortune" / "Plan" / "00 - Series Arc.md").write_text("# Arc\n\n## Exit\n", encoding="utf-8")
    (tmp_path / "Story of Will" / "The Will of Fortune" / "Plan" / "Council Packet - Series.md").write_text("Story Core Gate\n", encoding="utf-8")
    make_kb(tmp_path)
    cfg = make_cfg(tmp_path)
    crew, workers, _ = build_series_crew(cfg, {"type": "write", "start": 2, "count": 1})
    keys = [s.key for s in crew.steps]
    assert "graph_curator" in keys
    gc = workers["graph_curator"]
    assert gc.workspace.endswith("Ontology")
    assert gc.allow_shell is False
    assert crew.metadata.get("kb_rebuild_root")
    step = next(s for s in crew.steps if s.key == "graph_curator")
    assert step.depends_on == ["continuity"]


def test_graph_curator_absent_without_kb(tmp_path):
    make_work(tmp_path, chapters=(0, 1), subfolder=True)
    cfg = make_cfg(tmp_path)
    crew, workers, _ = build_series_crew(cfg, {"type": "write", "start": 2, "count": 1})
    assert "graph_curator" not in [s.key for s in crew.steps]
    assert not crew.metadata.get("kb_rebuild_root")


def test_graph_curator_opt_out(tmp_path):
    make_work(tmp_path, chapters=(0, 1), subfolder=True)
    make_kb(tmp_path)
    cfg = make_cfg(tmp_path, include_graph=False)
    crew, workers, _ = build_series_crew(cfg, {"type": "write", "start": 2, "count": 1})
    assert "graph_curator" not in [s.key for s in crew.steps]


def test_refinement_crew_also_curates(tmp_path):
    make_work(tmp_path, chapters=(0, 1), subfolder=True)
    make_kb(tmp_path)
    cfg = make_cfg(tmp_path)
    crew, workers, _ = build_series_crew(cfg, {"type": "refine", "chapter": 1, "score": 50.0})
    assert "graph_curator" in [s.key for s in crew.steps]


def test_series_ui_graph_checkbox_present():
    root = Path(__file__).resolve().parents[1]
    html = (root / "worker_ui" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="s-include-graph"' in html
    app_js = (root / "worker_ui" / "static" / "app.js").read_bytes().decode("utf-8", errors="replace")
    assert "include_graph" in app_js


def test_driver_exits_when_series_paused(tmp_path):
    """Regression: pausing set status but the driver loop never checked it,
    so crews kept spawning (failures climbed 3->6 in production)."""
    import asyncio
    from worker_ui.manager import Manager
    from worker_ui.ollama import OllamaClient
    from worker_ui.series import SeriesConfig

    make_work(tmp_path, chapters=(0, 1), subfolder=True)
    store = Store(tmp_path / "data")
    manager = Manager(store, OllamaClient("http://localhost:11434"), tmp_path / "ws")
    cfg = SeriesConfig(
        workspace=str(tmp_path), project="Story of Will", work_title="The Will of Fortune",
        target_chapter=20, default_model="mimo-v2.6:9b", status="paused",
    )
    store.upsert_series(cfg)

    async def run():
        await asyncio.wait_for(manager._run_series(cfg.id), timeout=5)

    asyncio.run(run())
    assert store.list_crews() == [], "paused driver must not spawn crews"


def test_driver_exits_when_series_stopped_or_finished(tmp_path):
    import asyncio
    from worker_ui.manager import Manager
    from worker_ui.ollama import OllamaClient
    from worker_ui.series import SeriesConfig

    make_work(tmp_path, chapters=(0, 1), subfolder=True)
    for status in ("stopped", "finished"):
        store = Store(tmp_path / f"data-{status}")
        manager = Manager(store, OllamaClient("http://localhost:11434"), tmp_path / "ws")
        cfg = SeriesConfig(
            workspace=str(tmp_path), project="Story of Will", work_title="The Will of Fortune",
            target_chapter=20, default_model="mimo-v2.6:9b", status=status,
        )
        store.upsert_series(cfg)

        async def run():
            await asyncio.wait_for(manager._run_series(cfg.id), timeout=5)

        asyncio.run(run())
        assert store.list_crews() == [], f"{status} driver must not spawn crews"
