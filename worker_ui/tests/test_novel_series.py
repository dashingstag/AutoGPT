"""Multi-chapter novel crews, confinement, scoring, and UI wiring."""

import asyncio
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from worker_ui.permissions import JailError, WorkspaceJail
from worker_ui.schemas import CrewConfig, CrewStep, WorkerConfig, WorkerStatus
from worker_ui.scoring import build_scorecard, extract_overall_score, write_scorecard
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


def test_overall_score_extraction_variants():
    assert extract_overall_score("Overall score: 91/100") == 91
    assert extract_overall_score("**Overall score:** 94/100") == 94
    assert extract_overall_score("## Overall score - 88/100") == 88
    assert extract_overall_score("Mandate score: 97/100") is None


def test_scorecard_aggregates_council_reviews(tmp_path):
    review_dir = tmp_path / "Draft" / "Reviews"
    review_dir.mkdir(parents=True)
    for chapter, score in [(1, 91), (2, 93), (3, 95)]:
        (review_dir / f"Chapter {chapter} - Council Review.md").write_text(
            f"## Scores\nMandate score: {score}/100\n"
            f"Cultivation score: {score}/100\nContest score: {score}/100\n"
            f"Overall score: {score}/100\n",
            encoding="utf-8",
        )
    (review_dir / "Chapter 1 - Final Council Review.md").write_text(
        "## Scores\nOverall score: 97/100\n", encoding="utf-8"
    )
    report = write_scorecard(tmp_path, 90)
    assert report["chapters"][0]["average"] == 97.0
    assert report["average"] == 95.0
    assert report["chapter_count"] == 3
    assert report["review_count"] == 3
    assert report["passes"] is True
    assert (tmp_path / "Draft" / "Council Scorecard.md").exists()


def test_jail_reads_reference_root_but_writes_only_primary_workspace(tmp_path):
    reference = tmp_path / "Novel"
    work = tmp_path / "Novel" / "Story of Cycles" / "Confined Work"
    reference.mkdir(parents=True)
    work.mkdir(parents=True)
    (reference / "Structure.md").write_text("rules", encoding="utf-8")
    jail = WorkspaceJail(work, read_roots=[reference])

    assert jail.resolve_for_read("Structure.md") == (reference / "Structure.md").resolve()
    assert jail.resolve_for_write("Structure.md") == (work / "Structure.md").resolve()
    with pytest.raises(JailError):
        jail.resolve_for_write(str(reference / "Structure.md"))
    with pytest.raises(JailError):
        jail.resolve_for_write("../Structure.md")


@pytest.mark.asyncio
async def test_ten_chapter_novel_crew_is_confined_and_scored(client: AsyncClient, tmp_path):
    body = {
        "workspace": str(tmp_path),
        "project": "Story of Cycles",
        "work_title": "Ten Chapter Test",
        "entry_title": "The First Gate",
        "form": "chapter",
        "entry_number": 1,
        "chapter_count": 10,
        "premise": "A warden must protect a lens through ten escalating contests.",
        "default_model": "m",
        "architect_model": "m",
        "writer_model": "m",
        "council_model": "m",
        "editor_model": "m",
        "continuity_model": "m",
        "draft_min_chars": 800,
        "target_score": 90,
        "max_parallel": 2,
    }
    resp = await client.post("/api/crews/novel", json=body)
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    assert crew["config"]["max_concurrency"] == 2
    assert crew["config"]["metadata"]["chapter_count"] == 10
    assert crew["config"]["metadata"]["target_score"] == 90
    assert len(crew["steps"]) == 42  # architect + 4 roles per chapter + continuity

    work_dir = tmp_path / "Story of Cycles" / "Ten Chapter Test"
    assert work_dir.exists()
    assert crew["config"]["workspace"] == str(work_dir.resolve())

    steps = {s["key"]: s for s in crew["steps"]}
    editor_keys = [key for key in steps if key.startswith("editor_")]
    assert len(editor_keys) == 10
    final_keys = [key for key in steps if key.startswith("final_council_")]
    assert len(final_keys) == 10
    assert set(steps["continuity"]["depends_on"]) == set(editor_keys + final_keys)
    for n in range(1, 11):
        tag = f"{n:02d}"
        assert steps[f"writer_{tag}"]["depends_on"] == ["architect"]
        assert steps[f"council_{tag}"]["depends_on"] == [f"writer_{tag}"]
        assert steps[f"editor_{tag}"]["depends_on"] == [f"council_{tag}"]
        assert steps[f"final_council_{tag}"]["depends_on"] == [f"editor_{tag}"]

    workers = (await client.get("/api/workers")).json()
    members = [w for w in workers if w["config"]["crew_id"] == crew["config"]["id"]]
    assert len(members) == 42
    assert {w["config"]["workspace"] for w in members} == {str(work_dir.resolve())}
    assert {tuple(w["config"]["read_only_roots"]) for w in members} == {(str(tmp_path.resolve()),)}
    architect = next(w for w in members if w["config"]["crew_step"] == "architect")
    assert "Structure.md" in architect["config"]["required_reads"]
    assert "Xianxia Story Council.md" in architect["config"]["required_reads"]
    assert architect["config"]["context_tokens"] == 16384
    writer = next(w for w in members if w["config"]["crew_step"] == "writer_01")
    assert writer["config"]["required_reads"] == [
        "Index.md",
        "Plan/00 - Series Arc.md",
        "Plan/Council Packet - Series.md",
        "Plan/01 - The First Gate.md",
    ]

    final_deliverables = []
    for worker in members:
        for item in worker["config"]["deliverables"]:
            assert not item["path"].startswith("../")
            assert "Story of Cycles/" not in item["path"].replace("\\", "/")
            if item["path"].startswith("Chapters/"):
                final_deliverables.append(item["path"])
    assert len(final_deliverables) == 10

    review_dir = work_dir / "Draft" / "Reviews"
    review_dir.mkdir(parents=True)
    for n in range(1, 11):
        (review_dir / f"Chapter {n} - Council Review.md").write_text(
            "## Scores\nOverall score: 95/100\n", encoding="utf-8"
        )
    score = await client.get(f"/api/crews/{crew['config']['id']}/scorecard")
    assert score.status_code == 200
    assert score.json()["average"] == 95.0
    assert score.json()["passes"] is True


def test_scorecard_averages_multiple_persona_reviews_as_fallback(tmp_path):
    review_dir = tmp_path / "Draft" / "Reviews"
    review_dir.mkdir(parents=True)
    (review_dir / "Chapter 1 - Council - Elder of Characters.md").write_text(
        """Persona score: 80/100
Overall score: 80/100
""", encoding="utf-8"
    )
    (review_dir / "Chapter 1 - Council - Elder of Readers.md").write_text(
        """Persona score: 90/100
Overall score: 90/100
""", encoding="utf-8"
    )
    report = build_scorecard(tmp_path, 70)
    assert report["review_count"] == 2
    assert report["chapters"] == [{"chapter": 1, "average": 85.0, "count": 2}]
    assert report["average"] == 85.0


def test_ui_exposes_and_submits_chapter_goal():
    root = __file__.replace("\\", "/").rsplit("/tests/", 1)[0]
    html = open(root + "/worker_ui/static/index.html", encoding="utf-8").read()
    app_js = open(root + "/worker_ui/static/app.js", encoding="utf-8").read()
    assert 'id="c-chapter-count"' in html
    assert 'id="c-target-score"' in html
    assert 'chapter_count: parseInt(document.getElementById("c-chapter-count")' in app_js
    assert 'target_score: parseInt(document.getElementById("c-target-score")' in app_js


@pytest.mark.asyncio
async def test_crew_max_concurrency_limits_parallel_workers(app, tmp_path):
    manager = app.state.manager
    crew = CrewConfig(
        name="Limited",
        workspace=str(tmp_path),
        max_concurrency=1,
        steps=[
            CrewStep(key="a", name="A"),
            CrewStep(key="b", name="B"),
            CrewStep(key="c", name="C"),
        ],
    )
    cfgs = {}
    for key in ("a", "b", "c"):
        cfgs[key] = WorkerConfig(
            name=key,
            model="m",
            task="test",
            deliverables=[{"path": f"{key}.txt", "min_bytes": 1}],
        )
    await manager.create_crew(crew, cfgs)
    active = 0
    max_active = 0

    async def fake_start(worker_id):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        cfg = manager.store.get_config(worker_id)
        rt = SimpleNamespace(
            status=WorkerStatus.RUNNING,
            iteration=1,
            started_at=1.0,
            ended_at=None,
            result_summary="",
            error="",
            pending_question="",
        )
        manager._workers[worker_id] = rt

        async def finish():
            nonlocal active
            await asyncio.sleep(0.05)
            for item in cfg.deliverables:
                (tmp_path / item.path).write_text("x", encoding="utf-8")
            rt.status = WorkerStatus.DONE
            rt.ended_at = 2.0
            rt.result_summary = "done"
            active -= 1

        asyncio.create_task(finish())
        return manager.info_for(worker_id)

    original = manager.start_worker
    manager.start_worker = fake_start
    try:
        await manager.start_crew(crew.id)
        await manager._crew_tasks[crew.id]
    finally:
        manager.start_worker = original
    assert max_active == 1
    assert manager.store.get_crew(crew.id).status.value == "done"


class SequenceOllama:
    def __init__(self, results):
        self.results = list(results)

    async def chat(self, *args, **kwargs):
        if not self.results:
            raise AssertionError("fake Ollama sequence exhausted")
        return self.results.pop(0)


@pytest.mark.asyncio
async def test_required_reads_gate_writes_and_finish(tmp_path):
    from worker_ui.ollama import ChatResult, ToolCall
    from worker_ui.worker import Worker

    (tmp_path / "rules.txt").write_text("read me first", encoding="utf-8")
    cfg = WorkerConfig(
        name="reader",
        model="m",
        task="write output",
        required_reads=["rules.txt"],
        deliverables=[{"path": "out.txt", "min_bytes": 1}],
        max_iterations=8,
    )
    fake = SequenceOllama(
        [
            ChatResult(tool_calls=[ToolCall(name="write_file", arguments={"path": "out.txt", "content": "x"})]),
            ChatResult(tool_calls=[ToolCall(name="read_file", arguments={"path": "rules.txt"})]),
            ChatResult(tool_calls=[ToolCall(name="write_file", arguments={"path": "out.txt", "content": "x"})]),
            ChatResult(tool_calls=[ToolCall(name="finish", arguments={"summary": "done"})]),
        ]
    )
    events = []

    async def emit(event):
        events.append(event)

    worker = Worker(cfg, fake, emit, tmp_path, model_capabilities=["tools"])
    await worker.start()
    for _ in range(100):
        if worker.status in {WorkerStatus.DONE, WorkerStatus.ERROR, WorkerStatus.STOPPED}:
            break
        await asyncio.sleep(0.02)
    assert worker.status == WorkerStatus.DONE, worker.error
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "x"
    results = [e for e in events if e.kind == "tool_result"]
    assert any("required reading incomplete" in e.result for e in results)
    assert not any(e.tool == "finish" and "required reading incomplete" in e.result for e in results)


def test_jail_normalizes_percent_encoded_spaces(tmp_path):
    jail = WorkspaceJail(tmp_path)
    assert jail.resolve_for_write("Plan/01%20-%20Opening.md") == (
        tmp_path / "Plan" / "01 - Opening.md"
    ).resolve()
