"""Recipe-driven crew construction tests."""

import json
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


@pytest.mark.asyncio
async def test_recipe_catalog_lists_builtin_recipes(client: AsyncClient):
    resp = await client.get("/api/recipes")
    assert resp.status_code == 200
    recipes = {item["id"]: item for item in resp.json()}
    assert {"story", "setup", "coding"} <= set(recipes)
    assert recipes["story"]["kind"] == "story"
    assert any(item["key"] == "story_thread" for item in recipes["story"]["inputs"])
    assert recipes["setup"]["source"] == "builtin"
    assert recipes["coding"]["source"] == "builtin"


@pytest.mark.asyncio
async def test_story_recipe_blank_workspace_includes_setup_and_persona_council(client: AsyncClient, tmp_path):
    body = {
        "recipe": "story",
        "workspace": str(tmp_path),
        "target_folder": "Story of Cycles/Recipe Smoke",
        "story_thread": "A cartographer discovers that maps are taxing memories.",
        "theme": "hopeful progression fantasy",
        "chapter_count": 1,
        "council_mode": "compact",
        "model": "m",
        "draft_min_chars": 800,
    }
    resp = await client.post("/api/crews/recipe", json=body)
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    keys = [s["key"] for s in crew["steps"]]
    assert keys[:5] == ["setup_interpreter", "setup_framework", "setup_council", "setup_handoff", "architect"]
    by_key = {s["key"]: s for s in crew["steps"]}
    assert by_key["architect"]["depends_on"] == ["setup_handoff"]
    council_keys = [key for key in keys if key.startswith("council_01_")]
    assert len(council_keys) == 5
    assert set(by_key["editor_01"]["depends_on"]) == set(council_keys)
    assert crew["config"]["metadata"]["recipe"] == "story"
    assert crew["config"]["metadata"]["setup_included"] is True

    workers = (await client.get("/api/workers")).json()
    members = [w for w in workers if w["config"]["crew_id"] == crew["config"]["id"]]
    root = str(tmp_path)
    target = str((tmp_path / "Story of Cycles" / "Recipe Smoke").resolve())
    assert str(tmp_path.resolve()) in {w["config"]["workspace"] for w in members}
    assert target in {w["config"]["workspace"] for w in members}
    writer = next(w for w in members if w["config"]["crew_step"] == "writer_01")
    assert writer["config"]["workspace"] == target
    setup_worker = next(w for w in members if w["config"]["crew_step"] == "setup_interpreter")
    assert setup_worker["config"]["workspace"] == str(tmp_path.resolve())
    elder = next(w for w in members if w["config"]["crew_step"] == "council_01_02")
    assert "Story Council/02 - Elder of Characters.md" in elder["config"]["required_reads"]
    architect = next(w for w in members if w["config"]["crew_step"] == "architect")
    assert "CrewSetup/Handoff.md" in architect["config"]["required_reads"]


@pytest.mark.asyncio
async def test_imported_story_crew_manifest_is_listed_and_can_configure_council(client: AsyncClient, tmp_path):
    folder = tmp_path / "Story Crew"
    folder.mkdir()
    manifest = {
        "schema": "worker-studio-crew/v1",
        "id": "story",
        "kind": "story",
        "name": "Imported Xianxia Story Crew",
        "description": "Workspace-customized story recipe",
        "inputs": [],
        "config": {
            "council_mode": "full",
            "pipeline": ["architect", "writers", "council", "editors", "final_council", "continuity"],
        },
    }
    (folder / "crew.json").write_text(json.dumps(manifest), encoding="utf-8")

    listed = await client.get("/api/recipes", params={"workspace": str(tmp_path)})
    assert listed.status_code == 200
    story = next(item for item in listed.json() if item["id"] == "story")
    assert story["source"] == "workspace"
    assert story["name"] == "Imported Xianxia Story Crew"

    body = {
        "recipe": "story",
        "workspace": str(tmp_path),
        "target_folder": "Story of Cycles/Imported Manifest Run",
        "story_thread": "A keeper of broken bells hunts a silent god.",
        "chapter_count": 1,
        "model": "m",
    }
    created = await client.post("/api/crews/recipe", json=body)
    assert created.status_code == 200, created.text
    keys = [s["key"] for s in created.json()["steps"]]
    council_keys = [key for key in keys if key.startswith("council_01_")]
    assert len(council_keys) == 11


@pytest.mark.asyncio
async def test_setup_recipe_builds_handoff_contract(client: AsyncClient, tmp_path):
    body = {
        "recipe": "setup",
        "workspace": str(tmp_path),
        "requirement": "Prepare a workspace for a serialized progression fantasy about time taxes.",
        "target_folder": "Story of Cycles/Time Taxes",
        "model": "m",
    }
    resp = await client.post("/api/crews/recipe", json=body)
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    keys = [s["key"] for s in crew["steps"]]
    assert keys == ["setup_interpreter", "setup_framework", "setup_council", "setup_handoff"]
    workers = (await client.get("/api/workers")).json()
    handoff = next(w for w in workers if w["config"]["crew_step"] == "setup_handoff")
    paths = [d["path"] for d in handoff["config"]["deliverables"]]
    assert "Story Crew/crew.json" in paths
    assert "CrewSetup/Recipe Config.json" in paths
    assert "CrewSetup/Handoff.md" in paths
    manifest_deliverable = next(d for d in handoff["config"]["deliverables"] if d["path"] == "Story Crew/crew.json")
    assert manifest_deliverable["json_required"] == {"schema": "worker-studio-crew/v1", "kind": "story"}


@pytest.mark.asyncio
async def test_coding_recipe_can_reuse_setup_crew_and_preserves_target_workspace(client: AsyncClient, tmp_path):
    body = {
        "recipe": "coding",
        "workspace": str(tmp_path),
        "target_folder": "app",
        "coding_objective": "Add a small parser and tests.",
        "test_command": "pytest -q",
        "include_setup": True,
        "model": "m",
    }
    resp = await client.post("/api/crews/recipe", json=body)
    assert resp.status_code == 200, resp.text
    crew = resp.json()
    keys = [s["key"] for s in crew["steps"]]
    assert keys[:3] == ["setup_interpreter", "setup_framework", "setup_handoff"]
    by_key = {s["key"]: s for s in crew["steps"]}
    assert by_key["survey"]["depends_on"] == ["setup_handoff"]
    assert by_key["plan"]["depends_on"] == ["survey"]
    assert by_key["implement"]["depends_on"] == ["plan"]
    assert by_key["verify"]["depends_on"] == ["implement"]
    assert by_key["review"]["depends_on"] == ["verify"]

    workers = (await client.get("/api/workers")).json()
    members = [w for w in workers if w["config"]["crew_id"] == crew["config"]["id"]]
    target = str((tmp_path / "app").resolve())
    implementer = next(w for w in members if w["config"]["crew_step"] == "implement")
    assert implementer["config"]["workspace"] == target
    setup_worker = next(w for w in members if w["config"]["crew_step"] == "setup_interpreter")
    assert setup_worker["config"]["workspace"] == str(tmp_path.resolve())
    verifier = next(w for w in members if w["config"]["crew_step"] == "verify")
    assert verifier["config"]["allow_shell"] is True


@pytest.mark.asyncio
async def test_imported_story_pipeline_rewires_worker_graph(client: AsyncClient, tmp_path):
    folder = tmp_path / "Story Crew"
    folder.mkdir(exist_ok=True)
    manifest = {
        "schema": "worker-studio-crew/v1",
        "id": "story",
        "kind": "story",
        "name": "Fast Story Pipeline",
        "inputs": [],
        "config": {
            "council_mode": "compact",
            "pipeline": ["architect", "writers", "council", "editors"],
        },
    }
    (folder / "crew.json").write_text(json.dumps(manifest), encoding="utf-8")
    body = {
        "recipe": "story",
        "workspace": str(tmp_path),
        "target_folder": "Story of Cycles/Pipeline Run",
        "story_thread": "A clockmaker owes interest on borrowed hours.",
        "chapter_count": 1,
        "model": "m",
    }
    created = await client.post("/api/crews/recipe", json=body)
    assert created.status_code == 200, created.text
    keys = [s["key"] for s in created.json()["steps"]]
    assert not any(key.startswith("final_council_") for key in keys)
    assert "continuity" not in keys
    assert created.json()["config"]["metadata"]["pipeline"] == ["architect", "writers", "council", "editors"]


def test_recipe_ui_preserves_stable_automation_hooks():
    root = Path(__file__).resolve().parents[1]
    html = (root / "worker_ui" / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (root / "worker_ui" / "static" / "app.js").read_text(encoding="utf-8")
    for element_id in [
        "c-recipe",
        "c-workspace",
        "c-target-folder",
        "c-chapter-count",
        "c-premise",
        "c-requirement",
        "c-coding-objective",
        "btn-save-crew",
    ]:
        assert f'id="{element_id}"' in html
    assert 'data-recipe-field="story_thread"' in html
    assert 'data-recipe-field="target_folder"' in html
    assert 'api("POST", "/api/crews/recipe"' in app_js
    assert 'document.getElementById("c-chapter-count")' in app_js
