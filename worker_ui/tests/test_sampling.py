"""Sampling-parameter plumbing and custom-model persona merging tests."""

import json

import pytest

from worker_ui.schemas import WorkerConfig
from worker_ui.worker import build_system_prompt


def test_sampling_fields_default_to_none():
    cfg = WorkerConfig(name="w", model="m", task="t")
    for field in ("top_p", "top_k", "min_p", "repeat_penalty", "presence_penalty", "seed"):
        assert getattr(cfg, field) is None


def test_sampling_fields_accept_overrides():
    cfg = WorkerConfig(
        name="w", model="m", task="t",
        top_p=0.9, top_k=40, min_p=0.05, repeat_penalty=1.1, presence_penalty=0.2, seed=7,
    )
    assert cfg.top_p == 0.9
    assert cfg.top_k == 40
    assert cfg.min_p == 0.05
    assert cfg.repeat_penalty == 1.1
    assert cfg.presence_penalty == 0.2
    assert cfg.seed == 7


def test_system_prompt_merges_model_persona():
    cfg = WorkerConfig(name="w", model="m", task="do the task")
    prompt = build_system_prompt(cfg, [], False, "You are a ruthless critic of fiction.")
    assert "MODEL PERSONA" in prompt
    assert "ruthless critic" in prompt
    assert prompt.index("MODEL PERSONA") < prompt.index("YOUR TASK")


def test_system_prompt_without_persona_unchanged():
    cfg = WorkerConfig(name="w", model="m", task="do the task")
    prompt = build_system_prompt(cfg, [], False)
    assert "MODEL PERSONA" not in prompt


@pytest.mark.asyncio
async def test_chat_payload_includes_only_set_sampling_options(monkeypatch):
    from worker_ui.ollama import OllamaClient

    captured = {}

    class FakeResponse:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            yield json.dumps({
                "message": {"role": "assistant", "content": "done"},
                "done": True,
                "eval_count": 1,
                "prompt_eval_count": 1,
            })

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, json=None):
            captured["payload"] = json
            return FakeResponse()

    monkeypatch.setattr("worker_ui.ollama.httpx.AsyncClient", FakeClient)
    client = OllamaClient()
    await client.chat(
        model="m",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.5,
        sampling={"top_p": 0.9, "top_k": None, "repeat_penalty": 1.05, "seed": 3},
    )
    options = captured["payload"]["options"]
    assert options["temperature"] == 0.5
    assert options["top_p"] == 0.9
    assert options["repeat_penalty"] == 1.05
    assert options["seed"] == 3
    assert "top_k" not in options
    assert "num_ctx" not in options


@pytest.mark.asyncio
async def test_manager_fetches_and_caches_model_persona(tmp_path):
    from worker_ui.manager import Manager
    from worker_ui.store import Store

    class FakeOllama:
        def __init__(self):
            self.show_calls = 0

        async def show_model(self, model):
            self.show_calls += 1
            if model == "missing-model":
                return {}
            return {"system": "You are a meticulous continuity auditor."}

    fake = FakeOllama()
    manager = Manager(Store(tmp_path / "data"), fake, tmp_path / "ws")
    first = await manager.model_persona("story-continuity")
    assert first == "You are a meticulous continuity auditor."
    # force-fresh caps timestamp so the cache path is exercised
    import worker_ui.manager as mgr_mod
    manager._caps_cached_at = mgr_mod.time.time()
    second = await manager.model_persona("story-continuity")
    assert second == first
    assert fake.show_calls == 1

    empty = await manager.model_persona("missing-model")
    assert empty == ""


@pytest.mark.asyncio
async def test_manager_persona_graceful_when_show_fails(tmp_path):
    from worker_ui.manager import Manager
    from worker_ui.store import Store

    class FailingOllama:
        async def show_model(self, model):
            raise RuntimeError("ollama down")

    manager = Manager(Store(tmp_path / "data"), FailingOllama(), tmp_path / "ws")
    assert await manager.model_persona("anything") == ""
