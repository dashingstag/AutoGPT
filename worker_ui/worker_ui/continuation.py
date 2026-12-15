"""Continuation crews for completed story-production crews.

A continuation never mutates or restarts the finished crew. It builds a new,
linked crew whose workers inherit the prior crew's workspace, models, Council
configuration and markdown artifacts.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .novel_crew import (
    ARC_TITLES,
    PROHIBITED_MANUSCRIPT_META,
    NovelCrewSpec,
    chapter_paths,
    council_members_for,
    council_prompt,
    deliverable,
    editor_prompt,
    elder_review_path,
    final_council_prompt,
    make_worker,
    persona_council_prompt,
    prefix_for,
    review_paths_for,
    safe_part,
    shared_context,
    work_paths,
    writer_prompt,
)
from .schemas import CrewConfig, CrewInfo, CrewStep, WorkerConfig
from .story_graph import add_graph_curation


class ContinueCrewBody(BaseModel):
    action: Literal["refine_chapter", "write_next_chapter", "write_next_chapters"]
    chapter: int | None = Field(default=None, ge=0, le=999)  # 0 is valid: prologues are numbered 0
    count: int = Field(default=1, ge=1, le=10)
    instructions: str = ""
    entry_title: str = ""
    target_score: int | None = Field(default=None, ge=1, le=100)
    auto_start: bool = False


ENTRY_FILE_RE = re.compile(r"^(Chapter|Story)\s+(\d+)\s+-\s+(.+)\.md$", re.IGNORECASE)


def parse_entry_filename(path: Path) -> tuple[int, str] | None:
    match = ENTRY_FILE_RE.match(path.name)
    if not match:
        return None
    return int(match.group(2)), match.group(3).strip()


def final_entries(work_abs: Path, form: str) -> list[tuple[int, str, Path]]:
    folder = work_abs / ("Chapters" if form == "chapter" else "Stories")
    entries = []
    if folder.exists():
        # recursive: works may organize manuscripts in volume subfolders
        # (e.g. Chapters/Book One/) while others write flat into Chapters/
        for path in folder.rglob("*.md"):
            parsed = parse_entry_filename(path)
            if parsed:
                entries.append((parsed[0], parsed[1], path))
    return sorted(entries)


def draft_entries(work_abs: Path) -> list[tuple[int, str, Path]]:
    entries = []
    folder = work_abs / "Draft"
    pattern = re.compile(r"^(Chapter|Story)\s+(\d+)\s+-\s+(.+)\s+-\s+Draft\.md$", re.IGNORECASE)
    if folder.exists():
        for path in folder.glob("*.md"):
            match = pattern.match(path.name)
            if match:
                entries.append((int(match.group(2)), match.group(3).strip(), path))
    return sorted(entries)


def outline_title(work_abs: Path, number: int) -> str:
    for path in sorted((work_abs / "Plan").glob(f"{number:02d} - *.md")):
        return path.stem[len(f"{number:02d} - "):].strip()
    return ""


def fallback_title(number: int) -> str:
    index = min(max(number - 1, 0), len(ARC_TITLES) - 1)
    return ARC_TITLES[index]


def extract_premise(tasks: list[str]) -> str:
    for task in tasks:
        match = re.search(r"USER PREMISE\s*\n(.*?)(?:\n\s*\nYOUR ROLE|\n\s*\nCONTINUATION MODE|\Z)", task, re.DOTALL)
        if match and match.group(1).strip():
            return match.group(1).strip()
    return "Continue the existing work using Index.md, Plan/00 - Series Arc.md, the Council Ledger and the continuity report as canon."


def infer_reference_root(source: CrewInfo, configs: list[WorkerConfig]) -> str:
    roots = []
    for cfg in configs:
        roots.extend(root for root in cfg.read_only_roots if root.strip())
    if roots:
        return str(Counter(roots).most_common(1)[0][0])

    target = str(source.config.metadata.get("target_folder") or "").replace("\\", "/").strip("/")
    workspace = Path(source.config.workspace).resolve()
    if target:
        parts = [part for part in target.split("/") if part]
        root = workspace
        for _ in parts:
            root = root.parent
        return str(root)
    return str(workspace.parent.parent if workspace.parent != workspace else workspace)


def infer_project_and_work(source: CrewInfo) -> tuple[str, str]:
    metadata = source.config.metadata
    project = str(metadata.get("project") or "").strip()
    work = str(metadata.get("work_title") or "").strip()
    target = str(metadata.get("target_folder") or "").replace("\\", "/").strip("/")
    if target and (not project or not work):
        parts = [part for part in target.split("/") if part]
        if parts and not work:
            work = parts[-1]
        if len(parts) > 1 and not project:
            project = "/".join(parts[:-1])
    if not work:
        work = Path(source.config.workspace).name or "Untitled Work"
    if not project:
        project = "Story of Cycles"
    return project, work


def infer_form(source: CrewInfo, work_abs: Path) -> str:
    if final_entries(work_abs, "story"):
        return "story"
    for step in source.steps:
        for item in step.deliverables:
            if item.path.startswith("Stories/"):
                return "story"
    return "chapter"


def step_model(source: CrewInfo, configs_by_step: dict[str, WorkerConfig], predicate, fallback: str = "") -> str:
    for step in source.steps:
        cfg = configs_by_step.get(step.key)
        if cfg and predicate(step.key) and cfg.model.strip():
            return cfg.model.strip()
    return fallback


def infer_settings(source: CrewInfo, store) -> dict:
    configs = []
    configs_by_step = {}
    for step in source.steps:
        cfg = store.get_config(step.worker_id) if step.worker_id else None
        if cfg:
            configs.append(cfg)
            configs_by_step[step.key] = cfg

    work_abs = Path(source.config.workspace).resolve()
    reference_root = infer_reference_root(source, configs)
    project, work = infer_project_and_work(source)
    form = infer_form(source, work_abs)
    premise = extract_premise([cfg.task for cfg in configs])

    architect = step_model(source, configs_by_step, lambda key: key == "architect" or key.startswith("planner_"))
    writer = step_model(source, configs_by_step, lambda key: key.startswith("writer_"), architect)
    council = step_model(
        source,
        configs_by_step,
        lambda key: key.startswith("council_") or key.startswith("final_council_"),
        writer or architect,
    )
    editor = step_model(source, configs_by_step, lambda key: key.startswith("editor_") or key == "refinement_editor", writer or architect)
    continuity = step_model(source, configs_by_step, lambda key: key == "continuity", editor or writer or architect)
    default = architect or writer or council or editor or continuity

    draft_min = 2500
    for step in source.steps:
        if step.key.startswith("writer_"):
            cfg = configs_by_step.get(step.key)
            if cfg and cfg.deliverables:
                draft_min = max(300, cfg.deliverables[0].min_bytes)
                break

    metadata = source.config.metadata
    return {
        "reference_root": reference_root,
        "project": project,
        "work": work,
        "work_abs": work_abs,
        "form": form,
        "premise": premise,
        "default_model": default,
        "architect_model": architect or default,
        "writer_model": writer or default,
        "council_model": council or default,
        "editor_model": editor or default,
        "continuity_model": continuity or default,
        "draft_min_chars": int(metadata.get("draft_min_chars") or draft_min),
        "target_score": int(metadata.get("target_score") or 90),
        "max_parallel": int(source.config.max_concurrency or metadata.get("max_parallel") or 3),
        "council_mode": metadata.get("council_mode") or "compact",
        "council_members": list(metadata.get("council_members") or []),
        "thinking": bool(metadata.get("thinking") or any(cfg.thinking for cfg in configs)),
    }


def make_spec(settings: dict, entry_number: int, count: int, target_score: int | None) -> NovelCrewSpec:
    return NovelCrewSpec(
        workspace=settings["reference_root"],
        project=settings["project"],
        work_title=settings["work"],
        form=settings["form"],
        entry_number=entry_number,
        chapter_count=count,
        premise=settings["premise"],
        default_model=settings["default_model"],
        architect_model=settings["architect_model"],
        writer_model=settings["writer_model"],
        council_model=settings["council_model"],
        editor_model=settings["editor_model"],
        continuity_model=settings["continuity_model"],
        draft_min_chars=settings["draft_min_chars"],
        target_score=target_score or settings["target_score"],
        max_parallel=settings["max_parallel"],
        council_mode=settings["council_mode"],
        council_members=settings["council_members"],
        thinking=settings["thinking"],
        overwrite=True,
    )


def continuation_context(spec: NovelCrewSpec, instructions: str) -> str:
    extra = instructions.strip() or "No additional user instructions were supplied."
    return shared_context(spec) + f"""

CONTINUATION MODE
This crew continues an existing work. Treat the current files in the work folder as canon. Do not restart the series, replace the whole architecture, or discard prior consequences.

USER CONTINUATION INSTRUCTIONS
{extra}
"""


def existing_required(work_abs: Path, paths: list[str]) -> list[str]:
    return [path for path in paths if (work_abs / path).exists()]


def chapter_title_for(work_abs: Path, number: int, requested: str = "") -> str:
    if requested.strip():
        return safe_part(requested, fallback_title(number))
    return outline_title(work_abs, number) or fallback_title(number)


def refinement_analyst_prompt(spec: NovelCrewSpec, base: dict[str, str], chapter: dict, context: str, instructions: str, manuscript: str | None = None) -> str:
    manuscript = manuscript or str(chapter["final"])
    reviews = "\n".join(f"- `{path}`" for path in review_paths_for(spec, chapter))
    return f"""
You are the Refinement Analyst for {chapter['prefix']} {chapter['number']} in an existing story work.

{context}

YOUR ROLE
Read the best available manuscript `{manuscript}` and the available review/continuity artifacts:
- Revision verdict: `{chapter['verdict']}`
- Council review file(s):
{reviews}
- Final Council review: `Draft/Reviews/{chapter['prefix']} {chapter['number']} - Final Council Review.md` if present
- Council Ledger: `{base['ledger']}` if present
- Continuity report: `{base['continuity']}` if present

Write `Draft/Refinements/{chapter['prefix']} {chapter['number']} - Refinement Plan.md` with exactly these sections:
## Current strengths to preserve
## Blocking problems
## Council directives still unresolved
## User-directed changes
## Smallest effective revision plan
## Regression risks

Use concrete evidence from the manuscript and reviews. Distinguish blocking problems from optional polish. The plan must be specific enough for the editor to revise without rereading every review repeatedly. Do not edit the manuscript yourself. Verify the file before finishing.
""".strip()


def refinement_editor_prompt(spec: NovelCrewSpec, base: dict[str, str], chapter: dict, context: str, archive: str, manuscript: str | None = None) -> str:
    manuscript = manuscript or str(chapter["final"])
    return f"""
You are the Refinement Editor for {chapter['prefix']} {chapter['number']} in an existing story work.

{context}

YOUR ROLE
Read the current manuscript `{manuscript}`, the refinement plan `Draft/Refinements/{chapter['prefix']} {chapter['number']} - Refinement Plan.md`, the prior verdict `{chapter['verdict']}` if present, and continuity artifacts `{base['ledger']}` / `{base['continuity']}` if present.

WRITE THESE FILES IN ORDER
1. `{archive}` — before changing anything, copy the current manuscript exactly into this archive file. Because there is no copy tool, read the manuscript once and write the same content here.
2. `Draft/Refinements/{chapter['prefix']} {chapter['number']} - Refinement Verdict.md` — sections: `## Changes made`, `## Directives resolved`, `## Directives intentionally deferred`, `## Continuity effects`.
3. `{chapter['final']}` — overwrite it with the refined manuscript.

REVISION RULES
- Apply the smallest effective revision that solves blocking problems and the user's continuation instructions.
- Preserve strong scenes, images, tactics, dialogue and emotional turns; do not compress the chapter into a synopsis.
- The refined manuscript must be clean scene-level prose only. It must not contain review notes, Elder comments, scoring lines, planning labels, battle-design notes, process commentary, or craft machinery such as named exit pressure.
- Maintain continuity with prior chapters and preserve consequences unless the refinement plan explicitly corrects a contradiction.
- For long files, write in chunks using write_file then append_file.
- Verify all three files before finishing.
""".strip()


def refinement_final_council_prompt(spec: NovelCrewSpec, chapter: dict, context: str) -> str:
    final_review = f"Draft/Reviews/{chapter['prefix']} {chapter['number']} - Final Council Review.md"
    return f"""
You are the Final Council Judge re-judging the refined {chapter['prefix']} {chapter['number']}.

{context}

YOUR ROLE
Read the refined manuscript `{chapter['final']}`, the refinement plan `Draft/Refinements/{chapter['prefix']} {chapter['number']} - Refinement Plan.md`, and the refinement verdict `Draft/Refinements/{chapter['prefix']} {chapter['number']} - Refinement Verdict.md`. Compare them with any earlier Council reviews you can read once.

Overwrite `{final_review}` with exactly these sections:
## Post-revision judgment
## Evidence
## Remaining risks
## Scores

Judge whether the refinement actually resolved the blocking problems and user-directed changes. Do not inflate the score merely because revision occurred. In `## Scores`, use exactly:
Mandate score: NN/100
Cultivation score: NN/100
Contest score: NN/100
Overall score: NN/100

Do not edit the manuscript. Verify the review before finishing.
""".strip()


def continuation_continuity_prompt(spec: NovelCrewSpec, base: dict[str, str], chapters: list[dict], context: str, refinement: bool = False) -> str:
    verdicts = "\n".join(f"- `{ch['verdict']}`" for ch in chapters)
    labels = "\n".join(f"- {ch['prefix']} {ch['number']}: `{ch['final']}`" for ch in chapters)
    mode = "refinement" if refinement else "continuation"
    entry_word = "entry" if len(chapters) == 1 else "entries"
    return f"""
You are the Continuity Keeper updating an existing story work after a {mode} crew.

{context}

YOUR ROLE
Read `{base['index']}`, `{base['ledger']}`, `{base['continuity']}` if present, and the verdicts for the affected {entry_word}:
{verdicts}

Affected final manuscript paths, for exceptional spot-checks only:
{labels}

WRITE OR UPDATE THESE FILES
1. `{base['index']}` — preserve prior entries and update the table of contents, character register, power/opposition register, chapter status and current status for the affected {entry_word}.
2. `{base['ledger']}` — update promises, questions, power rules, consequences, emotional residue, opposition state, escalation, hook rotation, theme and reader-memory entries.
3. `{base['continuity']}` — maintain a compact continuity handoff for future workers. Prioritize durable facts and unresolved consequences; do not summarize every scene.

RULES
- Read each shared register or ledger once before writing it. Do not repeatedly re-read the same inputs.
- Preserve prior continuity facts unless the new work explicitly superseded them.
- Do not edit final manuscripts.
- Verify the files before finishing.
""".strip()


def continuation_planner_prompt(spec: NovelCrewSpec, base: dict[str, str], chapter: dict, previous: dict | None, context: str) -> str:
    previous_lines = "This is the first continuation entry; use the existing final chapter and continuity artifacts as the prior state."
    if previous:
        previous_lines = f"Prior entry: {previous['prefix']} {previous['number']} — final `{previous['final']}`, verdict `{previous['verdict']}`."
    return f"""
You are the Continuation Chapter Planner for {chapter['prefix']} {chapter['number']} in an existing story work.

{context}

YOUR ROLE
Plan only {chapter['prefix']} {chapter['number']}, `{chapter['title']}`. Do not restart the series architecture and do not write manuscript prose.

Read these artifacts once:
- `{base['index']}`
- `{base['series_arc']}`
- `{base['series_packet']}`
- `{base['ledger']}` if present
- `{base['continuity']}` if present
{previous_lines}

WRITE THIS FILE
`{chapter['outline']}`

If the outline already exists, update and strengthen it rather than discarding useful material. It must include:
## Scene sequence
## Desire obstruction consequence
## Contest or pressure design
## Power cost and progression logic
## Mystery or reveal logic
## Emotional turn
## Continuity inputs
## Exit pressure

The plan must continue the actual consequences of prior chapters, establish a concrete contest or pressure for this entry, and end with pressure that propels the next entry. Verify the outline before finishing.
""".strip()


def continuation_writer_prompt(spec: NovelCrewSpec, base: dict[str, str], chapter: dict, previous: dict | None, context: str) -> str:
    prompt = writer_prompt(spec, base, chapter, context)
    prior = ""
    if previous:
        prior = f"\n- Previous final manuscript: `{previous['final']}`\n- Previous verdict: `{previous['verdict']}`"
    return prompt + f"""

CONTINUATION-SPECIFIC REQUIREMENTS
- Also use `{base['ledger']}` and `{base['continuity']}` when present.{prior}
- Continue actual consequences, emotional residue, power costs and opposition state rather than resetting the situation.
- Do not contradict established facts merely to create novelty. If tension arises from a contradiction, make the contradiction itself part of the mystery or cost only when prior artifacts support that reading.
"""


def previous_artifact_reads(work_abs: Path, previous: dict | None) -> list[str]:
    if not previous:
        return []
    final = str(previous["final"])
    verdict = str(previous["verdict"])
    reads = []
    if (work_abs / final).exists():
        reads.append(final)
    if verdict and (work_abs / verdict).exists():
        reads.append(verdict)
    return reads


def continuation_final_review_path(chapter: dict) -> str:
    return f"Draft/Reviews/{chapter['prefix']} {chapter['number']} - Final Council Review.md"


def add_common_chapter_workers(
    spec: NovelCrewSpec,
    base: dict[str, str],
    chapter: dict,
    context: str,
    workers: dict[str, WorkerConfig],
    steps: list[CrewStep],
    writer_depends: list[str],
    reference_root: str,
) -> tuple[str, str]:
    n = int(chapter["number"])
    tag = f"{n:02d}"
    writer_key = f"writer_{tag}"
    editor_key = f"editor_{tag}"
    final_key = f"final_council_{tag}"

    workers[writer_key] = make_worker(
        f"Draft Writer {n}",
        chapter["writer_prompt"],
        spec.writer_model or spec.default_model,
        [deliverable(str(chapter["draft"]), spec.draft_min_chars, forbidden=PROHIBITED_MANUSCRIPT_META)],
        65,
        0.75,
        reference_root,
        chapter["writer_reads"],
    )
    steps.append(CrewStep(key=writer_key, name=f"{chapter['prefix']} {n} writer", depends_on=writer_depends))

    council_keys = []
    members = council_members_for(spec)
    if members:
        for member in members:
            member_key = f"council_{tag}_{member['key']}"
            council_keys.append(member_key)
            member_review = elder_review_path(chapter, member)
            workers[member_key] = make_worker(
                f"{member['display']} {n}",
                persona_council_prompt(spec, base, chapter, member, context),
                spec.council_model or spec.default_model,
                [deliverable(member_review, 700, ["Overall score:"])],
                50,
                0.3,
                reference_root,
                [member["path"], str(chapter["draft"]), str(chapter["outline"]), base["series_packet"]],
            )
            steps.append(CrewStep(key=member_key, name=f"{chapter['prefix']} {n} {member['display']}", depends_on=[writer_key]))
    else:
        council_key = f"council_{tag}"
        council_keys.append(council_key)
        workers[council_key] = make_worker(
            f"Council Reviewer {n}",
            council_prompt(spec, base, chapter, context),
            spec.council_model or spec.default_model,
            [deliverable(str(chapter["review"]), 900, ["Mandate score:", "Cultivation score:", "Contest score:", "Overall score:"])],
            50,
            0.3,
            reference_root,
            [str(chapter["draft"]), str(chapter["outline"]), base["series_packet"]],
        )
        steps.append(CrewStep(key=council_key, name=f"{chapter['prefix']} {n} council", depends_on=[writer_key]))

    workers[editor_key] = make_worker(
        f"Revision Editor {n}",
        editor_prompt(spec, base, chapter, context),
        spec.editor_model or spec.default_model,
        [
            deliverable(str(chapter["verdict"]), 800, ["## Tribunal estimate", "## Structural directives", "## Revision decisions"]),
            deliverable(str(chapter["final"]), max(800, int(spec.draft_min_chars * 0.85)), forbidden=PROHIBITED_MANUSCRIPT_META),
        ],
        60,
        0.55,
        reference_root,
        [str(chapter["draft"]), *review_paths_for(spec, chapter), base["series_packet"], str(chapter["outline"])],
    )
    steps.append(CrewStep(key=editor_key, name=f"{chapter['prefix']} {n} editor", depends_on=council_keys))

    final_review = continuation_final_review_path(chapter)
    workers[final_key] = make_worker(
        f"Final Council Judge {n}",
        final_council_prompt(spec, base, chapter, context),
        spec.council_model or spec.default_model,
        [deliverable(final_review, 600, ["Mandate score:", "Cultivation score:", "Contest score:", "Overall score:"])],
        40,
        0.25,
        reference_root,
        [str(chapter["final"]), *review_paths_for(spec, chapter), str(chapter["verdict"])],
    )
    steps.append(CrewStep(key=final_key, name=f"{chapter['prefix']} {n} final council", depends_on=[editor_key]))
    return writer_key, final_key


def apply_thinking(spec: NovelCrewSpec, workers: dict[str, WorkerConfig]) -> None:
    level = getattr(spec, "thinking_level", "") or ""
    for worker in workers.values():
        if spec.thinking:
            worker.thinking = True
        if level.strip():
            worker.thinking_level = level.strip().lower()


def continuation_metadata(source: CrewInfo | None, settings: dict, body: ContinueCrewBody, start: int, count: int) -> dict:
    return {
        "template": "story_continuation",
        "recipe": "story",
        "continuation_kind": body.action,
        "continues_crew_id": source.config.id if source is not None else "",
        "base_crew_name": source.config.name if source is not None else "",
        "entry_number": start,
        "chapter_count": count,
        "target_score": body.target_score or settings["target_score"],
        "work_title": settings["work"],
        "project": settings["project"],
        "target_folder": (source.config.metadata.get("target_folder", "") if source is not None else f"{settings['project']}/{settings['work']}"),
        "council_mode": settings["council_mode"],
        "council_members": settings["council_members"],
        "thinking": settings["thinking"],
        "write_scorecard": True,
        "preserve_worker_workspaces": True,
    }


def build_refinement_crew(source: CrewInfo | None, body: ContinueCrewBody, store, settings: dict | None = None) -> tuple[CrewConfig, dict[str, WorkerConfig]]:
    settings = settings or infer_settings(source, store)
    work_abs = settings["work_abs"]
    entries = final_entries(work_abs, settings["form"])
    drafts = draft_entries(work_abs)
    if not entries and not drafts and body.chapter is None:
        raise ValueError("no chapter/story manuscript or draft exists to refine")
    number = body.chapter if body.chapter is not None else (entries[-1][0] if entries else drafts[-1][0])
    final_titles = {entry_number: entry_title for entry_number, entry_title, _path in entries}
    draft_titles = {entry_number: entry_title for entry_number, entry_title, _path in drafts}
    title = final_titles.get(number) or draft_titles.get(number) or chapter_title_for(work_abs, number)
    spec = make_spec(settings, number, 1, body.target_score)
    base = work_paths(spec)
    chapter = chapter_paths(spec, number, title)
    # resolve the manuscript's real location: entries may live in volume
    # subfolders (Chapters/Book One/) rather than at the standard flat path
    real_entry = next((path for entry_number, _t, path in entries if entry_number == number), None)
    final_exists = real_entry is not None
    draft_exists = (work_abs / str(chapter["draft"])).exists()
    if not final_exists and not draft_exists:
        raise ValueError(f"cannot refine {chapter['final']}: neither final manuscript nor draft exists")
    if final_exists:
        manuscript = str(real_entry.relative_to(work_abs)).replace("\\", "/")
    else:
        manuscript = str(chapter["draft"])
    # the editor revises in place when a final manuscript exists; a draft-only
    # refinement promotes to the standard flat final path. Rebinding the chapter's
    # final path makes every downstream prompt, deliverable and read use the real
    # manuscript location (e.g. Chapters/Book One/) rather than the flat default.
    revision_target = manuscript if final_exists else str(chapter["final"])
    chapter = dict(chapter)
    chapter["final"] = revision_target

    context = continuation_context(spec, body.instructions)
    workers: dict[str, WorkerConfig] = {}
    steps: list[CrewStep] = []
    reference_root = settings["reference_root"]
    refinement_plan = f"Draft/Refinements/{chapter['prefix']} {number} - Refinement Plan.md"
    refinement_verdict = f"Draft/Refinements/{chapter['prefix']} {number} - Refinement Verdict.md"
    revisions_dir = work_abs / "Draft" / "Revisions"
    prior_archives = sorted(revisions_dir.glob(f"{chapter['prefix']} {number} - Before Refinement *.md")) if revisions_dir.exists() else []
    archive = f"Draft/Revisions/{chapter['prefix']} {number} - Before Refinement {len(prior_archives) + 1:02d}.md"

    analyst_reads = existing_required(
        work_abs,
        [manuscript, str(chapter["verdict"]), continuation_final_review_path(chapter), *review_paths_for(spec, chapter), base["ledger"], base["continuity"]],
    )
    workers["refinement_analyst"] = make_worker(
        f"Refinement Analyst {number}",
        refinement_analyst_prompt(spec, base, chapter, context, body.instructions, manuscript),
        settings["architect_model"],
        [deliverable(refinement_plan, 600, ["## Blocking problems", "## Smallest effective revision plan"])],
        45,
        0.3,
        reference_root,
        analyst_reads,
        14000,
    )
    steps.append(CrewStep(key="refinement_analyst", name=f"{chapter['prefix']} {number} refinement analysis"))

    editor_reads = existing_required(
        work_abs,
        [manuscript, str(chapter["verdict"]), base["ledger"], base["continuity"]],
    )
    editor_reads.append(refinement_plan)
    workers["refinement_editor"] = make_worker(
        f"Refinement Editor {number}",
        refinement_editor_prompt(spec, base, chapter, context, archive, manuscript),
        settings["editor_model"],
        [
            deliverable(archive, 100),
            deliverable(refinement_verdict, 400, ["## Changes made", "## Continuity effects"]),
            deliverable(str(chapter["final"]), max(800, int(spec.draft_min_chars * 0.85)), forbidden=PROHIBITED_MANUSCRIPT_META),
        ],
        65,
        0.5,
        reference_root,
        editor_reads,
        16384,
    )
    steps.append(CrewStep(key="refinement_editor", name=f"{chapter['prefix']} {number} refinement editor", depends_on=["refinement_analyst"]))

    workers["refinement_final_council"] = make_worker(
        f"Refinement Final Council {number}",
        refinement_final_council_prompt(spec, chapter, context),
        settings["council_model"],
        [deliverable(continuation_final_review_path(chapter), 600, ["Mandate score:", "Cultivation score:", "Contest score:", "Overall score:"])],
        40,
        0.25,
        reference_root,
        [str(chapter["final"]), refinement_plan, refinement_verdict],
    )
    steps.append(CrewStep(key="refinement_final_council", name=f"{chapter['prefix']} {number} refinement final council", depends_on=["refinement_editor"]))

    continuity_reads = existing_required(work_abs, [base["index"], base["ledger"], base["continuity"]])
    continuity_reads += [refinement_verdict, continuation_final_review_path(chapter)]
    continuity_chapter = dict(chapter)
    continuity_chapter["verdict"] = refinement_verdict
    workers["continuity"] = make_worker(
        "Continuity Keeper",
        continuation_continuity_prompt(spec, base, [continuity_chapter], context, refinement=True),
        settings["continuity_model"],
        [deliverable(base["index"], 500), deliverable(base["ledger"], 500), deliverable(base["continuity"], 400)],
        55,
        0.3,
        reference_root,
        continuity_reads,
        16384,
    )
    steps.append(CrewStep(key="continuity", name="Continuity Keeper", depends_on=["refinement_final_council"]))

    graph_added = add_graph_curation(
        spec, base, [chapter], context, workers, steps, ["continuity"], settings, refinement=True,
    )

    apply_thinking(spec, workers)
    crew = CrewConfig(
        name=f"{settings['work']} — refine {chapter['prefix'].lower()} {number}",
        workspace=str(work_abs),
        steps=steps,
        max_concurrency=settings["max_parallel"],
        metadata=continuation_metadata(source, settings, body, number, 1),
    )
    if graph_added:
        crew.metadata["kb_rebuild_root"] = settings["reference_root"]
    return crew, workers


def build_next_chapters_crew(source: CrewInfo | None, body: ContinueCrewBody, store, settings: dict | None = None) -> tuple[CrewConfig, dict[str, WorkerConfig]]:
    settings = settings or infer_settings(source, store)
    work_abs = settings["work_abs"]
    entries = final_entries(work_abs, settings["form"])
    if not entries:
        raise ValueError("cannot write the next chapter because no finished prior chapter/story manuscript exists")
    start = body.chapter or entries[-1][0] + 1
    count = body.count if body.action == "write_next_chapters" else 1
    if count < 1:
        raise ValueError("count must be at least 1")

    spec = make_spec(settings, start, count, body.target_score)
    base = work_paths(spec)
    prefix = prefix_for(spec)
    chapters = []
    entry_titles = {number: title for number, title, _path in entries}
    for offset in range(count):
        number = start + offset
        requested = body.entry_title if offset == 0 else ""
        title = chapter_title_for(work_abs, number, requested)
        chapter = chapter_paths(spec, number, title)
        if (work_abs / str(chapter["final"])).exists():
            raise ValueError(f"{chapter['final']} already exists; use refine_chapter instead")
        chapters.append(chapter)

    context = continuation_context(spec, body.instructions)
    workers: dict[str, WorkerConfig] = {}
    steps: list[CrewStep] = []
    reference_root = settings["reference_root"]
    previous = None
    previous_number = start - 1
    if previous_number in entry_titles:
        previous = chapter_paths(spec, previous_number, entry_titles[previous_number])

    final_keys = []
    prior_completion_key = None
    for chapter in chapters:
        n = int(chapter["number"])
        tag = f"{n:02d}"
        planner_key = f"planner_{tag}"
        planner_deps = [prior_completion_key] if prior_completion_key else []
        planner_reads = [base["index"], base["series_arc"], base["series_packet"]]
        planner_reads += existing_required(work_abs, [base["ledger"], base["continuity"]])
        planner_reads += previous_artifact_reads(work_abs, previous)
        workers[planner_key] = make_worker(
            f"Continuation Planner {n}",
            continuation_planner_prompt(spec, base, chapter, previous, context),
            settings["architect_model"],
            [deliverable(str(chapter["outline"]), 800, ["## Scene sequence", "## Exit"])],
            50,
            0.4,
            reference_root,
            planner_reads,
            14000,
        )
        steps.append(CrewStep(key=planner_key, name=f"{prefix} {n} continuation planner", depends_on=planner_deps))

        writer_reads = [base["index"], base["series_arc"], base["series_packet"], str(chapter["outline"])]
        writer_reads += existing_required(work_abs, [base["ledger"], base["continuity"]])
        writer_reads += previous_artifact_reads(work_abs, previous)
        chapter = dict(chapter)
        chapter["writer_prompt"] = continuation_writer_prompt(spec, base, chapter, previous, context)
        chapter["writer_reads"] = writer_reads
        _writer_key, final_key = add_common_chapter_workers(
            spec,
            base,
            chapter,
            context,
            workers,
            steps,
            [planner_key],
            reference_root,
        )
        final_keys.append(final_key)
        prior_completion_key = final_key
        previous = chapter

    continuity_reads = existing_required(work_abs, [base["index"], base["series_arc"], base["ledger"], base["continuity"]]) + [str(ch["verdict"]) for ch in chapters]
    workers["continuity"] = make_worker(
        "Continuity Keeper",
        continuation_continuity_prompt(spec, base, chapters, context),
        settings["continuity_model"],
        [deliverable(base["index"], 500), deliverable(base["ledger"], 500), deliverable(base["continuity"], 400)],
        65,
        0.3,
        reference_root,
        continuity_reads,
        16384,
    )
    steps.append(CrewStep(key="continuity", name="Continuity Keeper", depends_on=final_keys))

    graph_added = add_graph_curation(
        spec, base, chapters, context, workers, steps, ["continuity"], settings, refinement=False,
    )

    apply_thinking(spec, workers)
    if count == 1:
        name = f"{settings['work']} — write {prefix.lower()} {start}"
    else:
        name = f"{settings['work']} — write {prefix.lower()}s {start}–{start + count - 1}"
    crew = CrewConfig(
        name=name,
        workspace=str(work_abs),
        steps=steps,
        max_concurrency=settings["max_parallel"],
        metadata=continuation_metadata(source, settings, body, start, count),
    )
    if graph_added:
        crew.metadata["kb_rebuild_root"] = settings["reference_root"]
    return crew, workers


def is_story_crew(source: CrewInfo) -> bool:
    metadata = source.config.metadata
    return metadata.get("recipe") == "story" or metadata.get("template") in {"novel_series", "story_recipe", "story_continuation"}


def build_story_continuation(source: CrewInfo, body: ContinueCrewBody, store, settings: dict | None = None) -> tuple[CrewConfig, dict[str, WorkerConfig]]:
    if settings is None and not is_story_crew(source):
        raise ValueError("only story crews currently support continuation")
    if body.action == "refine_chapter":
        return build_refinement_crew(source, body, store, settings=settings)
    return build_next_chapters_crew(source, body, store, settings=settings)
