"""Series autopilot — continuous story production toward a target chapter.

A series run drives the existing continuation builders in a loop: write the
next batch of chapters, interleave refinement passes over below-target
chapters, and periodically overhaul the series arc so chapter-by-chapter
invention is re-consolidated into a coherent forward plan. The loop ends when
the target chapter exists and no chapter is below the target score, or when
the user stops it.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from .continuation import (
    ContinueCrewBody,
    build_next_chapters_crew,
    build_refinement_crew,
    final_entries,
)
from .novel_crew import (
    NovelCrewSpec,
    clean_relative_folder,
    deliverable,
    make_worker,
    safe_part,
    work_paths,
)
from .schemas import CrewConfig, CrewStep, WorkerConfig
from .scoring import build_scorecard

SERIES_STATUSES = ("idle", "running", "paused", "finished", "stopped")


def new_series_id() -> str:
    return uuid.uuid4().hex[:12]


class SeriesConfig(BaseModel):
    id: str = Field(default_factory=new_series_id)
    name: str = "Series"
    workspace: str = ""  # novel workspace root, e.g. C:\Workspace\Novel
    project: str = ""
    work_title: str = ""
    form: Literal["chapter", "story"] = "chapter"
    target_chapter: int = Field(default=100, ge=1, le=999)
    target_score: int = Field(default=90, ge=1, le=100)
    write_batch: int = Field(default=3, ge=1, le=10)
    arc_every: int = Field(default=10, ge=2, le=100)
    premise: str = ""
    default_model: str = ""
    architect_model: str = ""
    writer_model: str = ""
    council_model: str = ""
    editor_model: str = ""
    continuity_model: str = ""
    draft_min_chars: int = Field(default=2500, ge=300, le=100000)
    max_parallel: int = Field(default=3, ge=1, le=10)
    council_mode: Literal["panel", "compact", "full"] = "compact"
    council_members: list[str] = Field(default_factory=list)
    thinking: bool = False
    thinking_level: str = ""
    include_graph: bool = True
    status: str = "idle"
    error: str = ""
    current_crew_id: str = ""
    last_action: str = ""
    arc_baseline: int = 0  # highest final entry number when the arc last ran
    consecutive_failures: int = 0
    chapters_written: int = 0
    refinements: int = 0
    arc_overhauls: int = 0
    stop_mode: str = ""  # "", "graceful", "immediate"
    log: list[dict] = Field(default_factory=list)
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)

    def work_abs(self) -> Path:
        project_rel = clean_relative_folder(self.project, "Story of Cycles")
        work_folder = safe_part(self.work_title, "Untitled Work")
        return (Path(self.workspace) / project_rel / work_folder).resolve()

    def record(self, kind: str, text: str) -> None:
        self.log.append({"at": round(time.time(), 1), "kind": kind, "text": text})
        if len(self.log) > 200:
            self.log = self.log[-200:]
        self.updated_at = time.time()


class CreateSeriesBody(BaseModel):
    name: str = ""
    workspace: str
    project: str = "Story of Cycles"
    work_title: str
    form: Literal["chapter", "story"] = "chapter"
    target_chapter: int = Field(default=100, ge=1, le=999)
    target_score: int = Field(default=90, ge=1, le=100)
    write_batch: int = Field(default=3, ge=1, le=10)
    arc_every: int = Field(default=10, ge=2, le=100)
    premise: str = ""
    default_model: str = ""
    architect_model: str = ""
    writer_model: str = ""
    council_model: str = ""
    editor_model: str = ""
    continuity_model: str = ""
    draft_min_chars: int = Field(default=2500, ge=300, le=100000)
    max_parallel: int = Field(default=3, ge=1, le=10)
    council_mode: Literal["panel", "compact", "full"] = "compact"
    council_members: list[str] = Field(default_factory=list)
    thinking: bool = False
    thinking_level: str = ""
    include_graph: bool = True
    auto_start: bool = False


def series_settings(cfg: SeriesConfig) -> dict:
    """Settings dict in the exact shape continuation.infer_settings produces."""
    return {
        "reference_root": str(Path(cfg.workspace).resolve()),
        "project": cfg.project,
        "work": cfg.work_title,
        "work_abs": cfg.work_abs(),
        "form": cfg.form,
        "premise": cfg.premise.strip()
        or "Continue the existing work using Index.md, the series arc, the Council Ledger and the continuity report as canon.",
        "default_model": cfg.default_model,
        "architect_model": cfg.architect_model or cfg.default_model,
        "writer_model": cfg.writer_model or cfg.default_model,
        "council_model": cfg.council_model or cfg.default_model,
        "editor_model": cfg.editor_model or cfg.default_model,
        "continuity_model": cfg.continuity_model or cfg.default_model,
        "draft_min_chars": cfg.draft_min_chars,
        "target_score": cfg.target_score,
        "max_parallel": cfg.max_parallel,
        "council_mode": cfg.council_mode,
        "council_members": list(cfg.council_members),
        "thinking": cfg.thinking,
        "thinking_level": cfg.thinking_level,
        "include_graph": cfg.include_graph,
    }


def make_series_spec(cfg: SeriesConfig, entry_number: int, count: int) -> NovelCrewSpec:
    settings = series_settings(cfg)
    return NovelCrewSpec(
        workspace=settings["reference_root"],
        project=cfg.project,
        work_title=cfg.work_title,
        form=cfg.form,
        entry_number=entry_number,
        chapter_count=count,
        premise=settings["premise"],
        default_model=cfg.default_model,
        architect_model=settings["architect_model"],
        writer_model=settings["writer_model"],
        council_model=settings["council_model"],
        editor_model=settings["editor_model"],
        continuity_model=settings["continuity_model"],
        draft_min_chars=cfg.draft_min_chars,
        target_score=cfg.target_score,
        max_parallel=cfg.max_parallel,
        council_mode=cfg.council_mode,
        council_members=cfg.council_members,
        thinking=cfg.thinking,
        overwrite=True,
    )


def inspect_state(cfg: SeriesConfig) -> dict:
    """Scan the work folder: finished entries, council scores, arc presence."""
    work_abs = cfg.work_abs()
    entries = final_entries(work_abs, cfg.form)
    latest = entries[-1][0] if entries else 0
    report = build_scorecard(work_abs, cfg.target_score)
    scored = {row["chapter"]: row["average"] for row in report["chapters"]}
    finished_numbers = [number for number, _title, _path in entries]
    below = []
    for number in finished_numbers:
        score = scored.get(number)
        if score is None:
            below.append((number, 0.0))
        elif score <= cfg.target_score:
            below.append((number, score))
    below.sort(key=lambda item: (item[1], item[0]))
    spec = make_series_spec(cfg, max(latest, 1), 1)
    base = work_paths(spec)
    arc_exists = (work_abs / base["series_arc"]).exists()
    return {
        "latest": latest,
        "entries": entries,
        "below": below,
        "scores": scored,
        "arc_exists": arc_exists,
        "since_arc": max(0, latest - cfg.arc_baseline),
    }


def decide_next_action(cfg: SeriesConfig, state: dict) -> Optional[dict]:
    """Pure scheduling decision.

    Priority: arc genesis before anything; arc overhaul when the horizon of
    unconsolidated chapters reaches arc_every; writing forward otherwise, but
    never two write batches in a row while below-target chapters exist; once
    the target chapter exists, refinement cycles until nothing is below target.
    """
    prefix = "chapter" if cfg.form == "chapter" else "story"
    if not state["arc_exists"]:
        return {"type": "arc", "genesis": True, "reason": "no series arc exists yet"}
    if state["since_arc"] >= cfg.arc_every:
        return {
            "type": "arc",
            "genesis": False,
            "reason": f"{state['since_arc']} chapters written since the last arc consolidation",
        }
    below = sorted(state["below"], key=lambda item: (item[1], item[0]))
    if state["latest"] < cfg.target_chapter:
        if cfg.last_action == "write" and below:
            return {
                "type": "refine",
                "chapter": below[0][0],
                "score": below[0][1],
                "reason": "interleaving refinement after a write batch",
            }
        start = state["latest"] + 1
        count = min(cfg.write_batch, cfg.target_chapter - state["latest"])
        return {
            "type": "write",
            "start": start,
            "count": count,
            "reason": f"writing {prefix}s {start}-{start + count - 1}",
        }
    if below:
        return {
            "type": "refine",
            "chapter": below[0][0],
            "score": below[0][1],
            "reason": "target chapter reached; refining below-target chapters",
        }
    return None


def apply_series_thinking(cfg: SeriesConfig, workers: dict[str, WorkerConfig]) -> None:
    for worker in workers.values():
        if cfg.thinking:
            worker.thinking = True
        if cfg.thinking_level.strip():
            worker.thinking_level = cfg.thinking_level.strip().lower()


def arc_architect_prompt(cfg: SeriesConfig, genesis: bool, state: dict) -> str:
    spec = make_series_spec(cfg, max(state["latest"], 1), 1)
    base = work_paths(spec)
    prefix = "chapter" if cfg.form == "chapter" else "story"
    canon_files = "\n".join(
        f"- `{path}`"
        for path in [
            "Index.md",
            base["series_arc"],
            base["series_packet"],
            base["ledger"],
            base["continuity"],
            "Plan/Book One Framework.md",
            "Plan/Book One Outline.md",
        ]
    )
    if genesis:
        mission = (
            f"This work has finished {prefix}s but NO series arc yet. Your job is genesis: "
            "read everything that exists, infer the deep architecture the manuscripts embody, "
            f"and write the series arc that honestly continues it toward {prefix} {cfg.target_chapter}."
        )
    else:
        mission = (
            f"The series has advanced {state['since_arc']} {prefix}s beyond the last consolidation. "
            "Your job is overhaul: read what the "
            f"{prefix}s actually did (not what older plans intended), consolidate the emerged canon, "
            "repair contradictions in the forward plan, and rewrite the series arc so the road to "
            f"{prefix} {cfg.target_chapter} is coherent again."
        )
    return f"""
You are the Series Architect for the ongoing work "{cfg.work_title}" ({cfg.project}).

SERIES PREMISE
{series_settings(cfg)['premise']}

MISSION
{mission}

READ FIRST — the canon constraint set, in this order:
{canon_files}
Then skim the most recent finished {prefix} manuscripts in the work folder (the last two or three), the newest Council reviews in `Draft/Reviews/`, and any existing refinement verdicts. Read `Xianxia Story Council.md`, `Story Toolkit.md` and `Structure.md` at the workspace root for craft constraints. If a file does not exist yet, note that and continue — do not stall.

WRITE OR REWRITE THESE FILES
1. `{base['series_arc']}` — the series architecture. Required sections:
   ## Series premise and promise
   ## Arc map — the road to {prefix} {cfg.target_chapter} in movements of roughly ten {prefix}s, each movement named with its engine and payoff
   ## The next movement — the immediately upcoming {prefix}s in concrete detail: escalation ladder, opposition adaptation, cost curve, mystery reveals owed
   ## Threads and promises — every open promise, debt, mystery and consequence with the {prefix} it must pay off by
   ## Power and cost rules — what the cultivation/fortune system permits and forbids, so no future {prefix} cheats
   ## Exit — where this arc map must NOT go yet (later-phase cosmology constraints)
   Treat finished manuscripts as canon: never contradict them. Where a manuscript deviated from older plans, the manuscripts win — re-plan around them.
2. `{base['series_packet']}` — the series Council packet following `Story Council/Templates/Council Packet.md`: Story Core Gate, engine declaration, continuity inputs (promises, questions, power rules, inherited consequences, relationship balances, emotional residue, institutional pressure, opposition adaptation) that every future {prefix} inherits.

Keep both documents tight and operational — they are read by every downstream worker. Verify both files exist with the required sections before finishing.
""".strip()


def build_arc_crew(cfg: SeriesConfig, genesis: bool, state: dict) -> tuple[CrewConfig, dict[str, WorkerConfig]]:
    settings = series_settings(cfg)
    spec = make_series_spec(cfg, max(state["latest"], 1), 1)
    base = work_paths(spec)
    work_abs = cfg.work_abs()

    reads = [
        "Index.md",
        base["ledger"],
        "Plan/Book One Framework.md",
        "Plan/Book One Outline.md",
    ]
    if not genesis:
        reads = [base["series_arc"], base["series_packet"]] + reads
    reads = [path for path in reads if (work_abs / path).exists()]
    recent = state["entries"][-3:] if state["entries"] else []
    for _number, _title, path in recent:
        try:
            reads.append(str(path.relative_to(work_abs)).replace("\\", "/"))
        except ValueError:
            pass
    reference_root = settings["reference_root"]

    workers: dict[str, WorkerConfig] = {}
    workers["arc_architect"] = make_worker(
        "Series Arc Architect",
        arc_architect_prompt(cfg, genesis, state),
        settings["architect_model"],
        [
            deliverable(base["series_arc"], 1400, ["## Arc map", "## Exit"]),
            deliverable(base["series_packet"], 900, ["Story Core Gate"]),
        ],
        80,
        0.45,
        reference_root,
        reads,
        16384,
    )
    steps = [CrewStep(key="arc_architect", name="Series arc architect")]
    apply_series_thinking(cfg, workers)
    kind = "genesis" if genesis else "overhaul"
    crew = CrewConfig(
        name=f"{cfg.work_title} — series arc {kind}",
        workspace=str(work_abs),
        steps=steps,
        max_concurrency=cfg.max_parallel,
        metadata={
            "template": "series_autopilot",
            "recipe": "story",
            "series_id": cfg.id,
            "action": "arc",
            "project": cfg.project,
            "work_title": cfg.work_title,
        },
    )
    return crew, workers


def build_series_crew(cfg: SeriesConfig, action: dict, store=None) -> tuple[CrewConfig, dict[str, WorkerConfig], str]:
    """Build the next crew for one scheduler action. Returns (crew, workers, description)."""
    settings = series_settings(cfg)
    if action["type"] == "arc":
        crew, workers = build_arc_crew(cfg, action.get("genesis", False), inspect_state(cfg))
        description = "series arc genesis" if action.get("genesis") else "series arc overhaul"
        return crew, workers, description

    if action["type"] == "write":
        body = ContinueCrewBody(
            action="write_next_chapters",
            chapter=action["start"],
            count=action["count"],
            instructions="",
            target_score=cfg.target_score,
        )
        crew, workers = build_next_chapters_crew(None, body, store, settings=settings)
        description = f"write chapters {action['start']}-{action['start'] + action['count'] - 1}"
    else:
        body = ContinueCrewBody(
            action="refine_chapter",
            chapter=action["chapter"],
            instructions="",
            target_score=cfg.target_score,
        )
        crew, workers = build_refinement_crew(None, body, store, settings=settings)
        description = f"refine chapter {action['chapter']} (score {action.get('score', '?')})"

    apply_series_thinking(cfg, workers)
    crew.metadata.update(
        {
            "template": "series_autopilot",
            "series_id": cfg.id,
            "action": action["type"],
        }
    )
    return crew, workers, description
