"""Tests for the directory browser and workspace validation."""

import sys
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from worker_ui.browse import browse, list_roots, make_dir
from worker_ui.server import create_app


def test_list_roots_nonempty():
    roots = list_roots()
    assert len(roots) >= 1
    if sys.platform == "win32":
        assert any(r.path.startswith("C:") for r in roots)


def test_browse_empty_shows_roots():
    result = browse("")
    assert result.is_root_level
    assert result.parent is None
    assert len(result.entries) >= 1


def test_browse_lists_only_dirs(tmp_path: Path):
    (tmp_path / "adir").mkdir()
    (tmp_path / "zdir").mkdir()
    (tmp_path / "afile.txt").write_text("x")
    result = browse(str(tmp_path))
    names = [e.name for e in result.entries]
    assert names == ["adir", "zdir"]  # sorted, files excluded
    assert not result.error
    assert result.path == str(tmp_path)


def test_browse_nonexistent_reports_error(tmp_path: Path):
    result = browse(str(tmp_path / "nope-not-here"))
    assert result.error == "folder does not exist"
    assert result.entries == []


def test_browse_parent_chain(tmp_path: Path):
    child = tmp_path / "child"
    child.mkdir()
    result = browse(str(child))
    assert result.parent == str(tmp_path)


def test_browse_skips_system_noise(tmp_path: Path):
    (tmp_path / "$RECYCLE.BIN").mkdir()
    (tmp_path / "System Volume Information").mkdir()
    (tmp_path / "real").mkdir()
    result = browse(str(tmp_path))
    assert [e.name for e in result.entries] == ["real"]


def test_make_dir_creates_nested(tmp_path: Path):
    target = tmp_path / "a" / "b" / "c"
    out = make_dir(str(target))
    assert target.is_dir()
    assert Path(out) == target


def test_make_dir_empty_rejected():
    with pytest.raises(ValueError):
        make_dir("   ")


# ---------------------------------------------------------------- API level

@pytest.fixture()
async def client(tmp_path):
    app = create_app(
        data_dir=tmp_path / "data",
        workspaces_root=tmp_path / "ws",
        ollama_url="http://localhost:11434",
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_browse_api(client: AsyncClient, tmp_path: Path):
    resp = await client.get("/api/browse", params={"path": str(tmp_path)})
    assert resp.status_code == 200
    assert "entries" in resp.json()


@pytest.mark.asyncio
async def test_mkdir_api(client: AsyncClient, tmp_path: Path):
    target = str(tmp_path / "fresh" / "nested")
    resp = await client.post("/api/browse/mkdir", json={"path": target})
    assert resp.status_code == 200
    assert Path(resp.json()["path"]).is_dir()


@pytest.mark.asyncio
async def test_mkdir_api_empty_rejected(client: AsyncClient):
    resp = await client.post("/api/browse/mkdir", json={"path": ""})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_create_worker_bad_workspace_rejected(client: AsyncClient, tmp_path: Path):
    missing = str(tmp_path / "does-not-exist-anywhere")
    resp = await client.post(
        "/api/workers",
        json={"name": "W", "model": "m", "task": "t", "workspace": missing},
    )
    assert resp.status_code == 400
    assert "does not exist" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_create_worker_existing_workspace_accepted(client: AsyncClient, tmp_path: Path):
    existing = tmp_path / "real-ws"
    existing.mkdir()
    resp = await client.post(
        "/api/workers",
        json={"name": "W", "model": "m", "task": "t", "workspace": str(existing)},
    )
    assert resp.status_code == 200
    assert resp.json()["config"]["workspace"] == str(existing)


@pytest.mark.asyncio
async def test_update_worker_bad_workspace_rejected(client: AsyncClient, tmp_path: Path):
    created = (
        await client.post("/api/workers", json={"name": "W", "model": "m", "task": "t"})
    ).json()
    wid = created["config"]["id"]
    resp = await client.patch(
        f"/api/workers/{wid}", json={"workspace": str(tmp_path / "nope-nope-nope")}
    )
    assert resp.status_code == 400 or resp.status_code == 409
