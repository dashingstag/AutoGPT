"""DevinWorker machinery tests using the mock devin CLI (no auth needed)."""

import asyncio
import sys
from pathlib import Path

import pytest

from worker_ui.devin_worker import DevinWorker, build_command
from worker_ui.schemas import Backend, Event, WorkerConfig, WorkerStatus

MOCK = [sys.executable, str(Path(__file__).parent / "mock_devin.py")]


def make_cfg(**kw) -> WorkerConfig:
    kw.setdefault("backend", Backend.DEVIN)
    kw.setdefault("task", "do the thing")
    kw.setdefault("devin_model", "swe")
    return WorkerConfig(**kw)


class Collector:
    def __init__(self):
        self.events: list[Event] = []

    async def __call__(self, ev: Event) -> None:
        self.events.append(ev)

    def kinds(self):
        return [e.kind for e in self.events]


def test_build_command_structure():
    cfg = make_cfg(devin_model="swe", devin_permission_mode="smart")
    cmd = build_command(cfg, ["/bin/devin"], "the prompt", continuation=False)
    assert cmd[0] == "/bin/devin"
    assert "--model" in cmd and cmd[cmd.index("--model") + 1] == "swe"
    assert cmd[cmd.index("--permission-mode") + 1] == "smart"
    assert "--respect-workspace-trust" in cmd
    assert "-p" in cmd
    assert "--continue" not in cmd
    assert cmd[-2:] == ["--", "the prompt"]


def test_build_command_continuation():
    cmd = build_command(make_cfg(), ["devin"], "p", continuation=True)
    assert "--continue" in cmd


async def run_worker(tmp_path, cfg, wait=30):
    events = Collector()
    w = DevinWorker(cfg, MOCK, events, tmp_path)
    await w.start()
    for _ in range(int(wait * 10)):
        if w.status in (WorkerStatus.DONE, WorkerStatus.ERROR, WorkerStatus.STOPPED):
            break
        await asyncio.sleep(0.1)
    return w, events


@pytest.mark.asyncio
async def test_full_turn_completes(tmp_path):
    w, events = await run_worker(tmp_path, make_cfg())
    assert w.status == WorkerStatus.DONE, f"status={w.status} err={w.error}"
    assert (tmp_path / "mock-work.txt").exists()
    assert "turn 1" in (tmp_path / "mock-work.txt").read_text()
    assert "assistant" in events.kinds()
    assert "done" in events.kinds()
    assert w.iteration == 1


@pytest.mark.asyncio
async def test_continuation_uses_continue_flag(tmp_path):
    w, events = await run_worker(tmp_path, make_cfg())
    assert w.status == WorkerStatus.DONE
    # follow-up: inject and restart (what the manager does)
    w.inject_message("now do more")
    await w.start()
    for _ in range(300):
        if w.status == WorkerStatus.DONE:
            break
        await asyncio.sleep(0.1)
    assert w.status == WorkerStatus.DONE
    assert w._turns_completed == 2
    content = (tmp_path / "mock-work.txt").read_text()
    assert "now do more" in content


@pytest.mark.asyncio
async def test_nonzero_exit_is_error(tmp_path):
    w, events = await run_worker(tmp_path, make_cfg(task="FAILME please"))
    assert w.status == WorkerStatus.ERROR
    assert "exited with code 3" in w.error


@pytest.mark.asyncio
async def test_stop_mid_run(tmp_path):
    events = Collector()
    w = DevinWorker(make_cfg(task="SLOW task"), MOCK, events, tmp_path)
    await w.start()
    await asyncio.sleep(1.5)  # let the process actually start
    await w.stop()
    assert w.status == WorkerStatus.STOPPED


@pytest.mark.asyncio
async def test_followup_during_run_chains_turns(tmp_path):
    events = Collector()
    cfg = make_cfg()
    w = DevinWorker(cfg, MOCK, events, tmp_path)
    await w.start()
    # inject while the first turn is running
    await asyncio.sleep(0.5)
    w.inject_message("extra instruction")
    for _ in range(300):
        if w.status == WorkerStatus.DONE:
            break
        await asyncio.sleep(0.1)
    assert w.status == WorkerStatus.DONE
    assert w._turns_completed == 2
    assert "extra instruction" in (tmp_path / "mock-work.txt").read_text()


# ---------------------------------------------------------------- API level

@pytest.mark.asyncio
async def test_devin_worker_via_api(tmp_path, monkeypatch):
    """Full manager path: create a devin worker over REST, run it to done."""
    from httpx import ASGITransport, AsyncClient
    from worker_ui import manager as manager_mod
    from worker_ui.server import create_app

    monkeypatch.setattr(manager_mod, "find_devin_cli", lambda: "mock-devin")
    # manager wraps the path as [path]; we need python + script, so patch DevinWorker instead
    real_init = manager_mod.DevinWorker.__init__

    def patched_init(self, cfg, devin_cmd, emit, workspace):
        real_init(self, cfg, MOCK, emit, workspace)

    monkeypatch.setattr(manager_mod.DevinWorker, "__init__", patched_init)

    app = create_app(
        data_dir=tmp_path / "data",
        workspaces_root=tmp_path / "ws",
        ollama_url="http://localhost:11434",
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/workers",
            json={"name": "D", "backend": "devin", "task": "do api things", "devin_model": "swe"},
        )
        assert resp.status_code == 200, resp.text
        wid = resp.json()["config"]["id"]

        resp = await client.post(f"/api/workers/{wid}/start")
        assert resp.status_code == 200

        for _ in range(300):
            info = (await client.get(f"/api/workers/{wid}")).json()
            if info["status"] in ("done", "error", "stopped"):
                break
            await asyncio.sleep(0.1)
        assert info["status"] == "done", info.get("error")

        ws = (await client.get(f"/api/workers/{wid}/files")).json()
        names = {f["path"].replace("\\", "/") for f in ws["files"]}
        assert "mock-work.txt" in names

        # follow-up message after done restarts as continuation
        resp = await client.post(f"/api/workers/{wid}/message", json={"text": "and more"})
        assert resp.status_code == 200
        for _ in range(300):
            info = (await client.get(f"/api/workers/{wid}")).json()
            if info["status"] in ("done", "error", "stopped") and info["iteration"] >= 2:
                break
            await asyncio.sleep(0.1)
        assert info["status"] == "done"
        assert info["iteration"] == 2
