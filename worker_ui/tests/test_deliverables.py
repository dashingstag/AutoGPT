"""Deliverable enforcement tests."""

import pytest

from worker_ui.deliverables import validate_deliverables
from worker_ui.permissions import WorkspaceJail
from worker_ui.schemas import Deliverable
from worker_ui.tools import ToolContext
from worker_ui.tools.interactive import FINISH_SENTINEL, finish


@pytest.mark.asyncio
async def test_finish_rejects_missing_required_file(tmp_path):
    jail = WorkspaceJail(tmp_path)
    ctx = ToolContext(
        jail=jail,
        workspace=str(tmp_path),
        deliverables=[Deliverable(path="out.md", min_bytes=5)],
    )
    out = await finish(ctx, {"summary": "done"})
    assert out.startswith("ERROR: cannot finish yet")
    assert "out.md" in out


@pytest.mark.asyncio
async def test_finish_accepts_valid_required_file(tmp_path):
    jail = WorkspaceJail(tmp_path)
    ctx = ToolContext(
        jail=jail,
        workspace=str(tmp_path),
        deliverables=[
            Deliverable(path="out.md", min_bytes=5, must_contain=["# Title"])
        ],
    )
    (tmp_path / "out.md").write_text("# Title\n\ncontent", encoding="utf-8")
    out = await finish(ctx, {"summary": "done"})
    assert out == f"{FINISH_SENTINEL}done"


@pytest.mark.asyncio
async def test_finish_rejects_missing_required_text(tmp_path):
    jail = WorkspaceJail(tmp_path)
    ctx = ToolContext(
        jail=jail,
        workspace=str(tmp_path),
        deliverables=[
            Deliverable(path="out.md", min_bytes=5, must_contain=["Story Core Gate"])
        ],
    )
    (tmp_path / "out.md").write_text("# Title\n\ncontent", encoding="utf-8")
    out = await finish(ctx, {"summary": "done"})
    assert "missing required text" in out


def test_json_required_validates_top_level_values(tmp_path):
    target = tmp_path / "crew.json"
    target.write_text('{"schema":"worker-studio-crew/v1","kind":"story"}', encoding="utf-8")
    jail = WorkspaceJail(tmp_path, [])
    assert validate_deliverables(jail, [Deliverable(path="crew.json", json_required={"schema": "worker-studio-crew/v1", "kind": "story"})]) == []

    target.write_text('{"schema":"worker-studio-crew/v1","kind":"worker-studio-crew/v1"}', encoding="utf-8")
    problems = validate_deliverables(jail, [Deliverable(path="crew.json", json_required={"kind": "story"})])
    assert problems and "JSON key 'kind'" in problems[0]

    target.write_text('not json', encoding="utf-8")
    problems = validate_deliverables(jail, [Deliverable(path="crew.json", json_required={"kind": "story"})])
    assert problems and "invalid JSON" in problems[0]


def test_must_not_contain_rejects_prohibited_text(tmp_path):
    target = tmp_path / "chapter.md"
    target.write_text(
        """# Chapter

### Exit Pressure
""", encoding="utf-8"
    )
    jail = WorkspaceJail(tmp_path, [])
    problems = validate_deliverables(
        jail,
        [Deliverable(path="chapter.md", must_not_contain=["### Exit Pressure"])],
    )
    assert problems and "contains prohibited text" in problems[0]
