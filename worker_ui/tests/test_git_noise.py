"""Workspace listings must prune VCS internals (.git & co) everywhere."""

import asyncio

import pytest

from worker_ui.permissions import WorkspaceJail, walk_workspace
from worker_ui.tools import ToolContext
from worker_ui.tools.files import list_folder


def make_repo(root):
    (root / ".git" / "objects" / "ab").mkdir(parents=True)
    (root / ".git" / "objects" / "ab" / "cdef1234").write_text("blob")
    (root / ".git" / "refs").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main")
    (root / ".svn").mkdir()
    (root / ".svn" / "entries").write_text("x")
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("print('hi')")
    (root / "README.md").write_text("# project")


def names(root):
    return sorted(p.name for p in walk_workspace(root))


def test_walk_prunes_vcs_dirs(tmp_path):
    make_repo(tmp_path)
    found = names(tmp_path)
    assert "main.py" in found
    assert "README.md" in found
    assert "src" in found
    assert ".git" not in found
    assert ".svn" not in found
    assert "HEAD" not in found
    assert "cdef1234" not in found
    assert "objects" not in found


def ctx(root):
    return ToolContext(jail=WorkspaceJail(root), workspace=str(root))


@pytest.mark.asyncio
async def test_list_folder_nonrecursive_hides_git(tmp_path):
    make_repo(tmp_path)
    out = await list_folder(ctx(tmp_path), {"path": "."})
    assert ".git" not in out
    assert ".svn" not in out
    assert "README.md" in out
    assert "src/" in out


@pytest.mark.asyncio
async def test_list_folder_recursive_prunes_git_contents(tmp_path):
    make_repo(tmp_path)
    out = await list_folder(ctx(tmp_path), {"path": ".", "recursive": True})
    assert "src/main.py" in out or "src\main.py" in out
    assert "HEAD" not in out
    assert "cdef1234" not in out
    assert ".git" not in out
    assert "objects" not in out


@pytest.mark.asyncio
async def test_api_files_endpoint_prunes_git(tmp_path):
    from httpx import ASGITransport, AsyncClient
    from worker_ui.server import create_app

    repo = tmp_path / "repo"
    repo.mkdir()
    make_repo(repo)

    app = create_app(
        data_dir=tmp_path / "data",
        workspaces_root=tmp_path / "ws",
        ollama_url="http://localhost:11434",
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/workers",
            json={"name": "W", "model": "qwen3:8b", "task": "t", "workspace": str(repo)},
        )
        assert resp.status_code == 200, resp.text
        wid = resp.json()["config"]["id"]
        files = (await client.get(f"/api/workers/{wid}/files")).json()["files"]
        paths = [f["path"].replace("\\", "/") for f in files]
        assert any(p.endswith("src/main.py") for p in paths)
        assert any(p.endswith("README.md") for p in paths)
        assert not any(".git" in p or ".svn" in p for p in paths), paths
