"""Regression tests for graded thinking levels: resolution, plumbing, UI hooks."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from worker_ui.worker import resolve_think_param
from worker_ui.recipes import RecipeCreateSpec, build_recipe
from worker_ui.schemas import WorkerConfig

GRADED = ["low", "medium", "high", "xhigh"]


def cfg(**kw):
    base = dict(id="w1", name="w", model="m", task="t")
    base.update(kw)
    return WorkerConfig(**base)


def test_unsupported_model_returns_none():
    assert resolve_think_param(cfg(thinking=True, thinking_level="low"), [], GRADED) is None


def test_boolean_thinking_passthrough():
    assert resolve_think_param(cfg(thinking=True), ["thinking"], GRADED) is True
    assert resolve_think_param(cfg(thinking=False), ["thinking"], GRADED) is False


def test_graded_level_passes_through_on_graded_model():
    assert resolve_think_param(cfg(thinking_level="low"), ["thinking"], GRADED) == "low"
    assert resolve_think_param(cfg(thinking_level="xhigh"), ["thinking"], GRADED) == "xhigh"


def test_level_implies_thinking_even_when_bool_off():
    assert resolve_think_param(cfg(thinking=False, thinking_level="medium"), ["thinking"], GRADED) == "medium"


def test_unsupported_level_degrades_to_boolean_true():
    # boolean-only model advertises [false, true] — a level cannot apply
    assert resolve_think_param(cfg(thinking_level="low"), ["thinking"], [False, True]) is True


def test_level_case_and_whitespace_normalized():
    assert resolve_think_param(cfg(thinking_level="  Medium "), ["thinking"], GRADED) == "medium"


def test_empty_values_means_fetch_unknown_passes_user_value():
    # /api/show failure leaves the value list empty; respect the explicit user choice
    assert resolve_think_param(cfg(thinking_level="low"), ["thinking"], []) == "low"


def test_high_is_not_advertised_by_qwen35_so_degrades():
    # qwen3.5 advertises [false, low, medium, xhigh] — "high" must degrade to True
    values = [False, "low", "medium", "xhigh"]
    assert resolve_think_param(cfg(thinking_level="high"), ["thinking"], values) is True


def test_recipe_propagates_thinking_level(tmp_path):
    spec = RecipeCreateSpec(
        recipe="coding",
        workspace=str(tmp_path),
        model="mimo-v2.6:9b",
        coding_objective="test objective",
        thinking=True,
        thinking_level="low",
    )
    crew, workers, _ = build_recipe(spec)
    assert crew.metadata.get("thinking_level") == "low"
    levels = {w.thinking_level for w in workers.values()}
    assert levels == {"low"}, levels


def test_recipe_without_level_leaves_workers_empty(tmp_path):
    spec = RecipeCreateSpec(recipe="coding", workspace=str(tmp_path), model="mimo-v2.6:9b", coding_objective="test objective", thinking=True)
    crew, workers, _ = build_recipe(spec)
    assert all(not w.thinking_level for w in workers.values())
    assert all(w.thinking for w in workers.values())


def test_ui_worker_modal_thinking_select():
    html = (Path(__file__).resolve().parent.parent / "worker_ui" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="f-thinking"' in html
    assert '<select id="f-thinking">' in html
    for level in ("low", "medium", "xhigh"):
        assert f'value="{level}"' in html
    # qwen3.5 advertises no "high" level — the UI must not offer it
    assert 'value="high"' not in html


def test_ui_worker_modal_sampling_inputs():
    html = (Path(__file__).resolve().parent.parent / "worker_ui" / "static" / "index.html").read_text(encoding="utf-8")
    for fid in ("f-top-p", "f-top-k", "f-min-p", "f-repeat-penalty", "f-presence-penalty", "f-seed"):
        assert f'id="{fid}"' in html, fid


def test_ui_crew_modal_thinking_select():
    html = (Path(__file__).resolve().parent.parent / "worker_ui" / "static" / "index.html").read_text(encoding="utf-8")
    assert '<select id="c-thinking">' in html


def test_appjs_thinking_and_sampling_hooks():
    js = (Path(__file__).resolve().parent.parent / "worker_ui" / "static" / "app.js").read_bytes().decode("utf-8", errors="replace")
    for needle in ("applyThinkingSelect", "collectSamplingInputs", "fillSamplingInputs", "thinkingSelectValue", "thinking_level"):
        assert needle in js, needle


def test_api_body_accepts_sampling_and_level():
    from worker_ui.server import CreateWorkerBody
    from worker_ui.schemas import WorkerConfig
    body = CreateWorkerBody(
        name="w", task="t", model="m",
        thinking=True, thinking_level="low",
        top_p=0.9, top_k=64, min_p=0.05, repeat_penalty=1.05, presence_penalty=0.1, seed=42,
    )
    cfg = WorkerConfig(**body.model_dump())
    assert cfg.thinking_level == "low"
    assert cfg.top_p == 0.9 and cfg.top_k == 64 and cfg.min_p == 0.05
    assert cfg.repeat_penalty == 1.05 and cfg.presence_penalty == 0.1 and cfg.seed == 42


def test_api_body_defaults_leave_sampling_unset():
    from worker_ui.server import CreateWorkerBody
    from worker_ui.schemas import WorkerConfig
    cfg = WorkerConfig(**CreateWorkerBody(name="w", task="t", model="m").model_dump())
    assert cfg.thinking_level == ""
    assert cfg.top_p is None and cfg.top_k is None and cfg.repeat_penalty is None and cfg.seed is None
