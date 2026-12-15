"""Story-continuation crew construction tests."""

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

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


async def create_source_story_crew(client: AsyncClient, tmp_path):
    body = {
        "recipe": "story",
        "workspace": str(tmp_path),
        "target_folder": "Story of Cycles/Continuation Smoke",
        "story_thread": "A cartographer discovers that maps are taxing memories.",
        "chapter_count": 1,
        "council_mode": "compact",
        "model": "architect-model",
        "writer_model": "writer-model",
        "council_model": "council-model",
        "editor_model": "editor-model",
        "continuity_model": "continuity-model",
        "draft_min_chars": 800,
        "thinking": True,
    }
    resp = await client.post("/api/crews/recipe", json=body)
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    work = tmp_path / "Story of Cycles" / "Continuation Smoke"
    (work / "Plan").mkdir(parents=True, exist_ok=True)
    (work / "Chapters").mkdir(parents=True, exist_ok=True)
    (work / "Draft" / "Reviews").mkdir(parents=True, exist_ok=True)
    (work / "Index.md").write_text("# Index\n\nContinuation Smoke\n", encoding="utf-8")
    (work / "Plan" / "00 - Series Arc.md").write_text("# Arc\n\n## Exit pressure\n\nmemory tax", encoding="utf-8")
    (work / "Plan" / "Council Packet - Series.md").write_text("Story Core Gate: pass\n", encoding="utf-8")
    (work / "Plan" / "01 - The Inciting Breach.md").write_text("## Exit pressure\n\noutline", encoding="utf-8")
    (work / "Plan" / "Council Ledger.md").write_text("# Ledger\n", encoding="utf-8")
    (work / "Draft" / "Series Continuity Report.md").write_text("# Continuity\n", encoding="utf-8")
    (work / "Draft" / "Chapter 1 - Council Verdict.md").write_text("## Tribunal estimate\n", encoding="utf-8")
    (work / "Chapters" / "Chapter 1 - The Inciting Breach.md").write_text("Final prose " * 100, encoding="utf-8")
    (work / "Draft" / "Reviews" / "Chapter 1 - Final Council Review.md").write_text("Overall score: 91/100\n", encoding="utf-8")
    return crew, work


@pytest.mark.asyncio
async def test_refine_chapter_continuation_builds_linked_refinement_crew(client: AsyncClient, tmp_path):
    source, _work = await create_source_story_crew(client, tmp_path)
    resp = await client.post(
        f"/api/crews/{source['config']['id']}/continue",
        json={"action": "refine_chapter", "instructions": "Make the cost more visible."},
    )
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    assert crew["config"]["id"] != source["config"]["id"]
    assert crew["config"]["metadata"]["continuation_kind"] == "refine_chapter"
    assert crew["config"]["metadata"]["continues_crew_id"] == source["config"]["id"]
    assert crew["config"]["metadata"]["write_scorecard"] is True
    keys = [s["key"] for s in crew["steps"]]
    assert keys == ["refinement_analyst", "refinement_editor", "refinement_final_council", "continuity"]
    by_key = {s["key"]: s for s in crew["steps"]}
    assert by_key["refinement_editor"]["depends_on"] == ["refinement_analyst"]
    assert by_key["continuity"]["depends_on"] == ["refinement_final_council"]

    workers = (await client.get("/api/workers")).json()
    members = [w for w in workers if w["config"]["crew_id"] == crew["config"]["id"]]
    assert all(w["config"]["thinking"] is True for w in members)
    editor = next(w for w in members if w["config"]["crew_step"] == "refinement_editor")
    paths = [d["path"] for d in editor["config"]["deliverables"]]
    assert any(path.startswith("Draft/Revisions/Chapter 1 - Before Refinement") for path in paths)
    assert "Chapters/Chapter 1 - The Inciting Breach.md" in paths
    assert "archive" in editor["config"]["task"].lower()


@pytest.mark.asyncio
async def test_write_next_chapter_continuation_uses_prior_artifacts_and_inherited_models(client: AsyncClient, tmp_path):
    source, _work = await create_source_story_crew(client, tmp_path)
    resp = await client.post(
        f"/api/crews/{source['config']['id']}/continue",
        json={"action": "write_next_chapter", "instructions": "Follow the map debt into the city."},
    )
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    keys = [s["key"] for s in crew["steps"]]
    assert keys[0] == "planner_02"
    assert "writer_02" in keys
    assert "editor_02" in keys
    assert "final_council_02" in keys
    assert keys[-1] == "continuity"
    assert len([key for key in keys if key.startswith("council_02_")]) == 5
    assert crew["config"]["metadata"]["entry_number"] == 2

    workers = (await client.get("/api/workers")).json()
    members = [w for w in workers if w["config"]["crew_id"] == crew["config"]["id"]]
    writer = next(w for w in members if w["config"]["crew_step"] == "writer_02")
    assert writer["config"]["model"] == "writer-model"
    assert "Chapters/Chapter 1 - The Inciting Breach.md" in writer["config"]["required_reads"]
    assert "CONTINUATION-SPECIFIC REQUIREMENTS" in writer["config"]["task"]
    planner = next(w for w in members if w["config"]["crew_step"] == "planner_02")
    assert planner["config"]["model"] == "architect-model"
    assert "Plan/02 - The First Cost.md" in [d["path"] for d in planner["config"]["deliverables"]]


@pytest.mark.asyncio
async def test_write_next_chapters_is_sequential_by_default(client: AsyncClient, tmp_path):
    source, _work = await create_source_story_crew(client, tmp_path)
    resp = await client.post(
        f"/api/crews/{source['config']['id']}/continue",
        json={"action": "write_next_chapters", "count": 2},
    )
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    steps = {s["key"]: s for s in crew["steps"]}
    assert "planner_02" in steps
    assert "planner_03" in steps
    assert steps["planner_03"]["depends_on"] == ["final_council_02"]
    assert steps["continuity"]["depends_on"] == ["final_council_02", "final_council_03"]
    assert crew["config"]["metadata"]["chapter_count"] == 2


@pytest.mark.asyncio
async def test_continuation_rejects_non_story_crew(client: AsyncClient, tmp_path):
    created = await client.post(
        "/api/crews",
        json={
            "name": "Generic",
            "workspace": str(tmp_path),
            "steps": [{"key": "one", "name": "One", "worker": {"name": "One", "model": "m", "task": "t"}}],
        },
    )
    assert created.status_code == 200, created.text
    resp = await client.post(
        f"/api/crews/{created.json()['config']['id']}/continue",
        json={"action": "write_next_chapter"},
    )
    assert resp.status_code == 400
    assert "only story crews" in resp.json()["detail"]


def test_continue_ui_hooks_are_present():
    root = Path(__file__).resolve().parents[1]
    html = (root / "worker_ui" / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (root / "worker_ui" / "static" / "app.js").read_text(encoding="utf-8")
    for element_id in ["btn-crew-continue", "continue-modal-overlay", "cont-action", "cont-count", "cont-instructions", "btn-save-continuation"]:
        assert f'id="{element_id}"' in html
    assert 'api("POST", `/api/crews/${state.selectedCrewId}/continue`' in app_js
    assert "write_next_chapters" in html


@pytest.mark.asyncio
async def test_refine_chapter_can_recover_from_draft_when_final_is_missing(client: AsyncClient, tmp_path):
    source, work = await create_source_story_crew(client, tmp_path)
    final = work / "Chapters" / "Chapter 1 - The Inciting Breach.md"
    final.unlink()
    (work / "Draft" / "Chapter 1 - The Inciting Breach - Draft.md").write_text("Draft prose " * 100, encoding="utf-8")
    resp = await client.post(
        f"/api/crews/{source['config']['id']}/continue",
        json={"action": "refine_chapter"},
    )
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    workers = (await client.get("/api/workers")).json()
    members = [w for w in workers if w["config"]["crew_id"] == crew["config"]["id"]]
    editor = next(w for w in members if w["config"]["crew_step"] == "refinement_editor")
    assert "Draft/Chapter 1 - The Inciting Breach - Draft.md" in editor["config"]["required_reads"]
    assert "Chapters/Chapter 1 - The Inciting Breach.md" in [d["path"] for d in editor["config"]["deliverables"]]


@pytest.mark.asyncio
async def test_pending_overlapping_continuation_is_rejected(client: AsyncClient, tmp_path):
    source, _work = await create_source_story_crew(client, tmp_path)
    body = {"action": "write_next_chapter"}
    first = await client.post(f"/api/crews/{source['config']['id']}/continue", json=body)
    assert first.status_code == 200, first.text
    second = await client.post(f"/api/crews/{source['config']['id']}/continue", json=body)
    assert second.status_code == 409
    assert "overlapping chapter" in second.json()["detail"]
