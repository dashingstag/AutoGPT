"""API smoke tests — exercises CRUD + control endpoints with a real app
instance (no Ollama needed for these)."""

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
async def test_create_list_get_worker(client: AsyncClient):
    resp = await client.post(
        "/api/workers",
        json={"name": "Smoke", "model": "qwen3:8b", "task": "write a file"},
    )
    assert resp.status_code == 200, resp.text
    created = resp.json()
    wid = created["config"]["id"]
    assert created["status"] == "idle"

    listing = await client.get("/api/workers")
    assert listing.status_code == 200
    assert any(w["config"]["id"] == wid for w in listing.json())

    detail = await client.get(f"/api/workers/{wid}")
    assert detail.status_code == 200
    assert detail.json()["config"]["name"] == "Smoke"


@pytest.mark.asyncio
async def test_update_worker(client: AsyncClient):
    created = (
        await client.post(
            "/api/workers", json={"name": "Upd", "model": "m", "task": "t"}
        )
    ).json()
    wid = created["config"]["id"]
    resp = await client.patch(f"/api/workers/{wid}", json={"max_iterations": 9})
    assert resp.status_code == 200
    assert resp.json()["config"]["max_iterations"] == 9


@pytest.mark.asyncio
async def test_delete_worker(client: AsyncClient):
    created = (
        await client.post(
            "/api/workers", json={"name": "Del", "model": "m", "task": "t"}
        )
    ).json()
    wid = created["config"]["id"]
    resp = await client.delete(f"/api/workers/{wid}")
    assert resp.status_code == 200
    assert (await client.get(f"/api/workers/{wid}")).status_code == 404


@pytest.mark.asyncio
async def test_workspace_files_endpoint_empty(client: AsyncClient):
    created = (
        await client.post(
            "/api/workers", json={"name": "Files", "model": "m", "task": "t"}
        )
    ).json()
    wid = created["config"]["id"]
    resp = await client.get(f"/api/workers/{wid}/files")
    assert resp.status_code == 200
    assert resp.json()["files"] == []


@pytest.mark.asyncio
async def test_file_read_jail_enforced(client: AsyncClient, tmp_path):
    created = (
        await client.post(
            "/api/workers", json={"name": "Jail", "model": "m", "task": "t"}
        )
    ).json()
    wid = created["config"]["id"]
    resp = await client.get(f"/api/workers/{wid}/file", params={"path": "../../x.txt"})
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_missing_worker_404(client: AsyncClient):
    assert (await client.get("/api/workers/nope")).status_code == 404
    assert (await client.post("/api/workers/nope/stop")).status_code == 404


@pytest.mark.asyncio
async def test_events_endpoint(client: AsyncClient):
    created = (
        await client.post(
            "/api/workers", json={"name": "Ev", "model": "m", "task": "t"}
        )
    ).json()
    wid = created["config"]["id"]
    resp = await client.get(f"/api/workers/{wid}/events")
    assert resp.status_code == 200
    # creation itself emits an info event
    assert any(e["kind"] == "info" for e in resp.json())
