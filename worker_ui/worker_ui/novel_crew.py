"""Novel-writing crew template.

Builds a dependency graph of ordinary workers that follow the repository
conventions in a Novel workspace: planning artifacts in Plan/, drafts and
reviews in Draft/, finished manuscripts in Chapters/ or Stories/.

Novel crews are write-confined to the selected work folder. The enclosing
Novel repository is exposed as a read-only reference root so workers can read
Structure.md, Story Bible.md and the Council documents without being able to
modify them.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .schemas import CrewConfig, CrewStep, Deliverable, WorkerConfig

INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

ARC_TITLES = [
    "The Inciting Breach",
    "The First Cost",
    "The Opposing Design",
    "The Hidden Lever",
    "The Narrow Passage",
    "The False Victory",
    "The Price of Knowledge",
    "The Breaking Formation",
    "The Last Reversal",
    "The Consequence of the Cycle",
]


COUNCIL_MEMBER_DEFS = [
    {
        "key": "01",
        "display": "Elder of Heavens Mandate",
        "path": "Story Council/01 - Elder of Heavens Mandate.md",
        "focus": "story core, transformation engine, causality, theme, consequence and whether the chapter deepens the Dao of the story",
    },
    {
        "key": "02",
        "display": "Elder of Characters",
        "path": "Story Council/02 - Elder of Characters.md",
        "focus": "motivation, agency, false belief, relationships, choices, consistency, cost and emotional residue",
    },
    {
        "key": "03",
        "display": "Elder of Conflict",
        "path": "Story Council/03 - Elder of Conflict.md",
        "focus": "opposition legitimacy, asymmetric objectives, escalation, failure states, pressure and meaningful reversals",
    },
    {
        "key": "04",
        "display": "Elder of Cultivation",
        "path": "Story Council/04 - Elder of Cultivation.md",
        "focus": "power rules, progression logic, resources, limits, costs, counters and cultivation consequences",
    },
    {
        "key": "05",
        "display": "Elder of Worldbuilding",
        "path": "Story Council/05 - Elder of Worldbuilding.md",
        "focus": "institutions, geography, social constraints, cosmology consistency and world-level cause and effect",
    },
    {
        "key": "06",
        "display": "Elder of Mystery",
        "path": "Story Council/06 - Elder of Mystery.md",
        "focus": "clues, secrets, information asymmetry, fair setup, revelation timing and unanswered questions",
    },
    {
        "key": "07",
        "display": "Elder of Emotion",
        "path": "Story Council/07 - Elder of Emotion.md",
        "focus": "emotional truth, resonance, vulnerability, catharsis, restraint and emotional continuity",
    },
    {
        "key": "08",
        "display": "Elder of Battles",
        "path": "Story Council/08 - Elder of Battles.md",
        "focus": "contest design, tactics, terrain, adaptation, reversals, cost, failure states and intelligent opposition",
    },
    {
        "key": "09",
        "display": "Elder of Pacing",
        "path": "Story Council/09 - Elder of Pacing.md",
        "focus": "scene rhythm, compression, tension curve, transitions, propulsion and exit pressure",
    },
    {
        "key": "10",
        "display": "Elder of Readers",
        "path": "Story Council/10 - Elder of Readers.md",
        "focus": "clarity, readability, reader hunger, memorability, promise keeping and audience experience",
    },
    {
        "key": "11",
        "display": "Elder of Devils Advocate",
        "path": "Story Council/11 - Elder of Devils Advocate.md",
        "focus": "weakness detection, convenience, contradictions, inflated praise, missing cost and failure modes other reviewers excuse",
    },
]
COMPACT_COUNCIL_KEYS = ["01", "02", "04", "08", "10"]


class NovelCrewSpec(BaseModel):
    workspace: str
    project: str = "Story of Cycles"
    work_title: str
    entry_title: str = ""
    form: Literal["chapter", "story"] = "chapter"
    entry_number: int = Field(default=1, ge=0, le=999)  # 0 is valid: prologues are numbered 0
    chapter_count: int = Field(default=1, ge=1, le=50)
    premise: str
    default_model: str = ""
    architect_model: str = ""
    writer_model: str = ""
    council_model: str = ""
    editor_model: str = ""
    continuity_model: str = ""
    draft_min_chars: int = Field(default=2500, ge=300, le=100000)
    target_score: int = Field(default=90, ge=1, le=100)
    max_parallel: int = Field(default=3, ge=1, le=10)
    council_mode: Literal["panel", "compact", "full"] = "panel"
    council_members: list[str] = Field(default_factory=list)
    thinking: bool = False
    overwrite: bool = False


def safe_part(value: str, fallback: str = "Untitled") -> str:
    text = INVALID_FILENAME_CHARS.sub("-", value).strip().strip(".")
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"-{2,}", "-", text)
    return (text or fallback)[:90].rstrip(" .") or fallback


def clean_relative_folder(value: str, fallback: str) -> str:
    text = value.replace("\\", "/").strip().strip("/")
    if not text:
        return fallback
    if text.startswith("../") or "/../" in text or text == "..":
        raise ValueError("project folder must stay inside the workspace")
    return "/".join(safe_part(part) for part in text.split("/") if part.strip())


def deliverable(
    path: str,
    min_bytes: int,
    contains: list[str] | None = None,
    json_required: dict[str, str] | None = None,
    forbidden: list[str] | None = None,
) -> Deliverable:
    return Deliverable(
        path=path,
        min_bytes=min_bytes,
        must_contain=contains or [],
        must_not_contain=forbidden or [],
        json_required=json_required or {},
    )


PROHIBITED_MANUSCRIPT_META = [
    "exit pressure",
    "Exit pressure",
    "Exit Pressure",
    "scene needed",
    "The scene needed",
    "Battle design notes",
    "Council Packet",
    "Council review",
    "Council reviewer",
    "Smallest effective directives",
    "Persona score:",
    "Overall score:",
    "Mandate score:",
    "Cultivation score:",
    "Contest score:",
    "## Tribunal",
    "## Fatal directives",
    "## Revision decisions",
    "Elder of Heavens Mandate",
    "Elder of Characters",
    "Elder of Conflict",
    "Elder of Cultivation",
    "Elder of Worldbuilding",
    "Elder of Mystery",
    "Elder of Emotion",
    "Elder of Battles",
    "Elder of Pacing",
    "Elder of Readers",
    "Elder of Devils Advocate",
]


def prefix_for(spec: NovelCrewSpec) -> str:
    return "Chapter" if spec.form == "chapter" else "Story"


def chapter_number_at(spec: NovelCrewSpec, offset: int) -> int:
    return spec.entry_number + offset


def chapter_title_at(spec: NovelCrewSpec, offset: int) -> str:
    if offset == 0 and spec.entry_title.strip():
        return safe_part(spec.entry_title, "Opening")
    if offset < len(ARC_TITLES):
        return ARC_TITLES[offset]
    return f"Turn of the Cycle {offset + 1}"


def work_paths(spec: NovelCrewSpec) -> dict[str, str]:
    project_rel = clean_relative_folder(spec.project, "Story of Cycles")
    work_folder = safe_part(spec.work_title, "Untitled Work")
    work_rel = f"{project_rel}/{work_folder}"
    work_abs = str((Path(spec.workspace) / project_rel / work_folder).resolve())
    return {
        "project_rel": project_rel,
        "work_folder": work_folder,
        "work_rel": work_rel,
        "work_abs": work_abs,
        "index": "Index.md",
        "series_arc": "Plan/00 - Series Arc.md",
        "series_packet": "Plan/Council Packet - Series.md",
        "ledger": "Plan/Council Ledger.md",
        "continuity": "Draft/Series Continuity Report.md",
        "scorecard": "Draft/Council Scorecard.md",
    }


def chapter_paths(spec: NovelCrewSpec, number: int, title: str) -> dict[str, str | int]:
    prefix = prefix_for(spec)
    final_dir = "Chapters" if spec.form == "chapter" else "Stories"
    return {
        "number": number,
        "title": title,
        "prefix": prefix,
        "outline": f"Plan/{number:02d} - {title}.md",
        "draft": f"Draft/{prefix} {number} - {title} - Draft.md",
        "review": f"Draft/Reviews/{prefix} {number} - Council Review.md",
        "verdict": f"Draft/{prefix} {number} - Council Verdict.md",
        "final": f"{final_dir}/{prefix} {number} - {title}.md",
    }


def council_members_for(spec: NovelCrewSpec) -> list[dict[str, str]]:
    """Resolve the Story Council personas that should act as workers."""
    if spec.council_mode == "panel":
        return []
    if spec.council_members:
        selected = []
        for raw in spec.council_members:
            item = raw.strip()
            if not item:
                continue
            match = next(
                (
                    member
                    for member in COUNCIL_MEMBER_DEFS
                    if item in {member["key"], member["display"], member["path"]}
                    or item.lower() in member["display"].lower()
                ),
                None,
            )
            if match:
                selected.append(match)
            elif item.lower().endswith(".md"):
                stem = Path(item).stem
                display = re.sub(r"^\d+\s*-\s*", "", stem)
                selected.append(
                    {
                        "key": safe_part(stem[:2], "00"),
                        "display": display,
                        "path": item.replace("\\", "/"),
                        "focus": "the specialized perspective defined in this persona file",
                    }
                )
        if selected:
            return selected
    if spec.council_mode == "full":
        return list(COUNCIL_MEMBER_DEFS)
    wanted = set(COMPACT_COUNCIL_KEYS)
    return [member for member in COUNCIL_MEMBER_DEFS if member["key"] in wanted]


def elder_review_path(chapter: dict[str, str | int], member: dict[str, str]) -> str:
    elder = safe_part(member["display"], "Council Elder")
    return f"Draft/Reviews/{chapter['prefix']} {chapter['number']} - Council - {elder}.md"


def review_paths_for(spec: NovelCrewSpec, chapter: dict[str, str | int]) -> list[str]:
    members = council_members_for(spec)
    if not members:
        return [str(chapter["review"])]
    return [elder_review_path(chapter, member) for member in members]


def all_chapters(spec: NovelCrewSpec) -> list[dict[str, str | int]]:
    return [
        chapter_paths(spec, chapter_number_at(spec, offset), chapter_title_at(spec, offset))
        for offset in range(spec.chapter_count)
    ]


def protected_output_paths(spec: NovelCrewSpec) -> list[str]:
    """Output paths relative to the enclosing Novel workspace, for conflict checks."""
    base = work_paths(spec)
    paths = [
        base["index"],
        base["series_arc"],
        base["series_packet"],
        base["ledger"],
        base["continuity"],
    ]
    for chapter in all_chapters(spec):
        paths.extend(
            [
                str(chapter["outline"]),
                str(chapter["draft"]),
                *review_paths_for(spec, chapter),
                str(chapter["verdict"]),
                str(chapter["final"]),
                f"Draft/Reviews/{chapter['prefix']} {chapter['number']} - Final Council Review.md",
            ]
        )
    return [f"{base['work_rel']}/{path}" for path in paths]


def shared_context(spec: NovelCrewSpec) -> str:
    return f"""
NOVEL WORKSPACE CONTEXT
- Your writable workspace is exactly the selected work folder. Every path you write must be relative to that folder. Writes to `..`, absolute paths, or anywhere else in the Novel repository are mechanically denied.
- The enclosing Novel repository is available only as read-only reference material. Read `Structure.md`, `Story Bible.md`, `Story Toolkit.md`, `Xianxia Story Council.md`, and `Story Council/Templates/Council Packet.md` by those names when needed; do not attempt to write them.
- Follow `Structure.md`: planning artifacts belong in `Plan/`, drafts and reviews in `Draft/`, finished manuscripts in `Chapters/` or `Stories/`.
- Treat `Story Bible.md` and the workspace instructions as the canon and setting constraint. Do not assume the Heavenly Cycle Realm or any particular project unless those instructions or the premise establish it.
- Invent missing details in service of the strongest story, but stay consistent with the workspace cosmology and the user's theme.
- The user wants files written on disk, not merely a chat response.

USER PREMISE
{spec.premise.strip()}
""".strip()


def make_worker(
    name: str,
    task: str,
    model: str,
    deliverables: list[Deliverable],
    max_iterations: int,
    temperature: float,
    reference_root: str,
    required_reads: list[str] | None = None,
    context_tokens: int = 12000,
    repeat_penalty: float | None = None,
) -> WorkerConfig:
    return WorkerConfig(
        name=name,
        model=model,
        task=task,
        max_iterations=max_iterations,
        temperature=temperature,
        context_tokens=context_tokens,
        repeat_penalty=repeat_penalty,
        thinking=False,
        allow_shell=False,
        allow_web=False,
        allow_ask_user=False,
        deliverables=deliverables,
        read_only_roots=[reference_root],
        required_reads=required_reads or [],
    )


def architect_prompt(spec: NovelCrewSpec, base: dict[str, str], chapters: list[dict[str, str | int]], context: str) -> str:
    prefix = prefix_for(spec)
    outlines = "\n".join(
        f"- `{ch['outline']}` — concrete treatment for {prefix} {ch['number']}, `{ch['title']}`"
        for ch in chapters
    )
    toc = "\n".join(f"- {prefix} {ch['number']}: {ch['title']}" for ch in chapters)
    return f"""
You are the Story Architect and series orchestrator for a coordinated novel-writing crew.

{context}

YOUR ROLE
Create the planning foundation for a {spec.chapter_count}-{prefix.lower()} work. Read `Structure.md`, `Story Bible.md`, and enough of `Story Toolkit.md`, `Xianxia Story Council.md`, and `Story Council/Templates/Council Packet.md` to apply the user's system faithfully. These are read-only reference files outside your writable work folder.

FIXED CHAPTER TITLES
The output filenames are fixed at crew creation time. Treat these as working titles and shape the story around them; do not rename files.
{toc}

WRITE THESE FILES
1. `{base['index']}` — the work register: premise, full table of contents, character register, power/opposition register, current status, and chapter status list.
2. `{base['series_arc']}` — a series-level arc of at least several hundred words: transformation engine, progression engine, central mystery/contest, escalation ladder, act structure, ending promise, how each chapter propels the next, and an exact `## Exit pressure` section describing the series exit-pressure rotation.
3. `{base['series_packet']}` — a completed series-level Council Packet. It must explicitly pass or fail the Story Core Gate, name transformation/progression engines, chapter propulsion strategy, exit-pressure rotation, and Elder assignments.
4. Write one outline for every chapter:
{outlines}

OUTLINE REQUIREMENTS
Every outline must include scene sequence, desire/obstruction/consequence, contest or battle design where relevant, power/cost logic, mystery or reveal logic, emotional turn, consequence, continuity inputs from prior chapters, and a `## Exit pressure` section naming the exact exit pressure. If validation asks for a correction, make the smallest repair and preserve the outline's detail; do not compress it into a thin summary.

QUALITY BAR
- The plan must be specific enough that each writer can draft without asking questions.
- Do not write manuscript prose yourself.
- Write only inside the current work folder. Do not update the parent project index or any root framework file.
- Verify the files with read_file before finishing.
""".strip()


def writer_prompt(spec: NovelCrewSpec, base: dict[str, str], chapter: dict[str, str | int], context: str) -> str:
    return f"""
You are the Draft Writer for {chapter['prefix']} {chapter['number']} in a coordinated novel-writing crew.

{context}

YOUR ROLE
Read these planning artifacts before writing:
- `{base['index']}`
- `{base['series_arc']}`
- `{base['series_packet']}`
- `{chapter['outline']}`

Write the complete first draft of {chapter['prefix']} {chapter['number']}, `{chapter['title']}`, to:
`{chapter['draft']}`

REQUIREMENTS
- Target at least {spec.draft_min_chars} characters of polished, scene-level prose.
- Write actual scenes with concrete action, dialogue or interiority, sensory pressure, and clear causality; do not write a synopsis or outline.
- The central contest may be a duel, siege, chase, negotiation, examination, heist, auction, debate, infiltration, or clash of supernatural powers. Make objectives asymmetric and adaptation matter.
- Establish what the protagonist wants before the contest, give the opposition legitimate reasons, use terrain or circumstance actively, include a meaningful reversal, and make cost persist.
- Avoid unexplained powers, convenient opponent incompetence, and repetitive attack-counterattack choreography.
- End on the unresolved pressure or hook specified in the outline, but dramatize it through consequence and image rather than naming the structural label.
- Keep the draft as clean scene-level prose only; do not include review notes, battle design notes, process commentary, outline bullets, or structural labels. Battle logic and exit pressure should be embodied in the scenes, never named as craft machinery. Do not write phrases such as "the exit pressure mounted" or "the scene needed a reversal"; write the actual pressure, reversal, and cost instead.
- This is a draft for Council review, not the final manuscript.
- For a long file, write it in chunks using write_file then append_file. Verify the complete file exists before finishing.
""".strip()


def council_prompt(spec: NovelCrewSpec, base: dict[str, str], chapter: dict[str, str | int], context: str) -> str:
    return f"""
You are the Council Reviewer for {chapter['prefix']} {chapter['number']} in a coordinated novel-writing crew.

{context}

YOUR ROLE
Read the draft `{chapter['draft']}`, outline `{chapter['outline']}`, and series Council packet `{base['series_packet']}` exactly once each. The packet is the architect's distilled application of the root Council constitution for this series; use it as the review constitution rather than re-reading large framework files. Then write one precise Council review to:
`{chapter['review']}`

REVIEW STRUCTURE — use exactly these sections:
## Mandate, Character, Emotion
## Cultivation, World, Mystery
## Contest, Pacing, Reader
## Smallest effective directives
## Scores

FOCUS
- Mandate/Character/Emotion: causality, long arcs, theme, motivation, agency, false belief, choices, cost, emotional residue.
- Cultivation/World/Mystery: power rules, resources, limits, costs, counters, institutions, geography, clues, secrets, information asymmetry, fair setup.
- Contest/Pacing/Reader: objectives, tactics, terrain, reversals, stakes, failure states, intelligent opposition, rhythm, hooks, clarity, memorability, reader hunger.

SCORING REQUIREMENTS
In `## Scores`, use exactly these lines with integer values from 0 to 100:
Mandate score: NN/100
Cultivation score: NN/100
Contest score: NN/100
Overall score: NN/100

Be honest and evidence-based. Use the full rubric; reserve scores above 90 for work that is already excellent, not merely adequate. The crew target average is above {spec.target_score}/100, but do not inflate the score. Do not edit the draft. Verify the review file before finishing.
""".strip()


def persona_council_prompt(
    spec: NovelCrewSpec,
    base: dict[str, str],
    chapter: dict[str, str | int],
    member: dict[str, str],
    context: str,
) -> str:
    review = elder_review_path(chapter, member)
    return f"""
You are the {member['display']} acting as a Council Worker for {chapter['prefix']} {chapter['number']} in a coordinated novel-writing crew.

{context}

YOUR PERSONA
Read your persona definition `{member['path']}` exactly once before judging. Your assigned lens is: {member['focus']}.
Then read the draft `{chapter['draft']}`, outline `{chapter['outline']}`, and series Council packet `{base['series_packet']}` exactly once each. Judge through your persona's specialty; do not try to write a generic all-purpose review and do not edit the manuscript.

WRITE THIS FILE
`{review}`

Use exactly these sections:
## Persona judgment
## Evidence
## Smallest effective directives
## Scores

In `## Persona judgment`, state whether the chapter succeeds specifically through your lens.
In `## Evidence`, cite concrete manuscript details: scenes, choices, tactics, power costs, emotional turns, pacing moments, or missing evidence. Avoid generic praise.
In `## Smallest effective directives`, give only the corrections your persona considers most important.
In `## Scores`, use exactly these lines with integer values from 0 to 100:
Persona score: NN/100
Overall score: NN/100

Be honest and evidence-based. Reserve scores above 90 for work that is already excellent, not merely adequate. Verify the review file before finishing.
""".strip()


def final_council_prompt(spec: NovelCrewSpec, base: dict[str, str], chapter: dict[str, str | int], context: str) -> str:
    review_lines = "\n".join(f"- `{path}`" for path in review_paths_for(spec, chapter))
    return f"""
You are the Final Council Judge for {chapter['prefix']} {chapter['number']} in a coordinated novel-writing crew.

{context}

YOUR ROLE
Read the finished manuscript `{chapter['final']}`, the revision verdict `{chapter['verdict']}`, and the original Council review file(s):
{review_lines}

Judge the revised final manuscript honestly against `Xianxia Story Council.md` and the series Council packet `{base['series_packet']}`. Do not edit the manuscript.

WRITE THIS FILE
`Draft/Reviews/{chapter['prefix']} {chapter['number']} - Final Council Review.md`

Use exactly these sections:
## Post-revision judgment
## Evidence
## Remaining risks
## Scores

In `## Post-revision judgment`, say whether the revision resolved the original Council's fatal, structural, enhancement and polish directives.
In `## Evidence`, cite concrete manuscript strengths and remaining weaknesses rather than generic praise.
In `## Scores`, use exactly these lines with integer values from 0 to 100:
Mandate score: NN/100
Cultivation score: NN/100
Contest score: NN/100
Overall score: NN/100

Reserve scores above 90 for revised work that is genuinely excellent: scene-level causality, intelligent opposition, clear power cost, emotional consequence, readable prose and a strong exit hook. Do not inflate the score merely because revision occurred. Verify the file before finishing.
""".strip()



def editor_prompt(spec: NovelCrewSpec, base: dict[str, str], chapter: dict[str, str | int], context: str) -> str:
    review_lines = "\n".join(f"- Council review: `{path}`" for path in review_paths_for(spec, chapter))
    return f"""
You are the Revision Editor for {chapter['prefix']} {chapter['number']} in a coordinated novel-writing crew.

{context}

YOUR ROLE
Read each of these once before revising:
- Draft: `{chapter['draft']}`
{review_lines}
- Council packet: `{base['series_packet']}`
- Outline: `{chapter['outline']}`

WRITE THESE FILES
1. `{chapter['verdict']}` — synthesize the Council verdict using exactly these sections:
   `## Tribunal estimate`, `## Fatal directives`, `## Structural directives`,
   `## Enhancement directives`, `## Polish directives`, and `## Revision decisions`.
   In Revision decisions, say what you changed and what you intentionally did not change.
   Use `None` rather than omitting an empty directive section. This is a meta-review
   of the manuscript draft, not an in-universe council or fictional governance document.
2. `{chapter['final']}` — the finished manuscript for {chapter['prefix']} {chapter['number']}, `{chapter['title']}`.

REVISION RULES
- Read each input file once. Do not repeatedly re-read the same inputs; after reading them, write the verdict and manuscript.
- Apply the smallest effective revision that fixes structural problems, but do not compress the draft into a synopsis.
- Preserve strong images, lines, tactics and emotional turns from the draft; revise scenes rather than summarizing them.
- The final manuscript must be scene-level narrative prose with concrete action, dialogue or interiority where the draft uses them. It must not read like an outline, review, synopsis, or meta-commentary about the story.
- The final manuscript must be clean prose; do not include review notes, Elder comments, scoring lines, battle design notes, planning labels, or meta-commentary in it. Council directives must be translated into scene-level changes, never copied or discussed in the manuscript. Structural beats such as exit pressure must be embodied narratively, not labelled or narrated as craft machinery.
- Target at least {spec.draft_min_chars} characters of manuscript prose unless the draft itself was shorter.
- Causality, character logic, power cost, contest reversal and exit pressure must all survive revision.
- For long files, write them in chunks using write_file then append_file rather than emitting one very large tool call.
- Verify both files before finishing.
""".strip()


def continuity_prompt(spec: NovelCrewSpec, base: dict[str, str], chapters: list[dict[str, str | int]], context: str) -> str:
    finals = "\n".join(f"- `{ch['final']}`" for ch in chapters)
    verdicts = "\n".join(f"- `{ch['verdict']}`" for ch in chapters)
    return f"""
You are the Continuity Keeper in a coordinated novel-writing crew.

{context}

YOUR ROLE
Read `{base['index']}`, `{base['series_arc']}`, and the chapter verdicts:
{verdicts}

Do not read the full final manuscripts unless a verdict is missing or directly contradictory; the verdicts are your primary continuity evidence. Final manuscript paths, for exceptional spot-checks only:
{finals}

WRITE OR UPDATE THESE FILES
1. `{base['index']}` — update the table of contents, character register, power/opposition register, chapter status and current status for all {spec.chapter_count} entries.
2. `{base['ledger']}` — create the persistent Council Ledger with promises, questions, power rules, character consequences, emotional residue, opposition state, escalation, hook rotation, theme and reader-memory entries.
3. `{base['continuity']}` — a compact report listing exactly what continuity facts future workers must inherit, organized by chapter.

RULES
- Read each shared register or ledger once before writing it. Do not repeatedly re-read the same inputs.
- Preserve relevant existing content inside this work folder; do not write outside it.
- Do not edit final manuscripts.
- Verify the files before finishing.
""".strip()


def build_novel_crew(spec: NovelCrewSpec) -> tuple[CrewConfig, dict[str, WorkerConfig], list[str]]:
    base = work_paths(spec)
    chapters = all_chapters(spec)
    work = safe_part(spec.work_title, "Untitled Work")
    reference_root = str(Path(spec.workspace).resolve())

    def model(value: str) -> str:
        return (value or spec.default_model).strip()

    context = shared_context(spec)
    workers: dict[str, WorkerConfig] = {}
    steps: list[CrewStep] = []

    architect_deliverables = [
        deliverable(base["index"], 700, [work]),
        deliverable(base["series_arc"], 1400, ["## Exit"]),
        deliverable(base["series_packet"], 900, ["Story Core Gate"]),
    ] + [
        deliverable(str(ch["outline"]), 1000, ["## Exit"]) for ch in chapters
    ]
    workers["architect"] = make_worker(
        "Series Architect",
        architect_prompt(spec, base, chapters, context),
        model(spec.architect_model),
        architect_deliverables,
        85,
        0.45,
        reference_root,
        [
            "Structure.md",
            "Story Bible.md",
            "Story Toolkit.md",
            "Xianxia Story Council.md",
            "Story Council/Index.md",
            "Story Council/Templates/Council Packet.md",
        ],
        16384,
    )
    steps.append(CrewStep(key="architect", name="Series Architect"))

    editor_keys = []
    for ch in chapters:
        n = int(ch["number"])
        tag = f"{n:02d}"
        writer_key = f"writer_{tag}"
        council_key = f"council_{tag}"
        editor_key = f"editor_{tag}"
        editor_keys.append(editor_key)

        workers[writer_key] = make_worker(
            f"Draft Writer {n}",
            writer_prompt(spec, base, ch, context),
            model(spec.writer_model),
            [
                deliverable(
                    str(ch["draft"]),
                    spec.draft_min_chars,
                    forbidden=PROHIBITED_MANUSCRIPT_META,
                )
            ],
            65,
            0.75,
            reference_root,
            [
                base["index"],
                base["series_arc"],
                base["series_packet"],
                str(ch["outline"]),
            ],
            repeat_penalty=1.05,
        )
        steps.append(
            CrewStep(
                key=writer_key,
                name=f"{ch['prefix']} {n} writer",
                depends_on=["architect"],
            )
        )

        council_keys = []
        members = council_members_for(spec)
        if members:
            for member in members:
                member_key = f"council_{tag}_{member['key']}"
                council_keys.append(member_key)
                member_review = elder_review_path(ch, member)
                workers[member_key] = make_worker(
                    f"{member['display']} {n}",
                    persona_council_prompt(spec, base, ch, member, context),
                    model(spec.council_model),
                    [deliverable(member_review, 700, ["Overall score:"])],
                    50,
                    0.3,
                    reference_root,
                    [
                        member["path"],
                        str(ch["draft"]),
                        str(ch["outline"]),
                        base["series_packet"],
                    ],
                )
                steps.append(
                    CrewStep(
                        key=member_key,
                        name=f"{ch['prefix']} {n} {member['display']}",
                        depends_on=[writer_key],
                    )
                )
        else:
            council_keys.append(council_key)
            workers[council_key] = make_worker(
                f"Council Reviewer {n}",
                council_prompt(spec, base, ch, context),
                model(spec.council_model),
                [
                    deliverable(
                        str(ch["review"]),
                        900,
                        ["Mandate score:", "Cultivation score:", "Contest score:", "Overall score:"],
                    )
                ],
                50,
                0.3,
                reference_root,
                [
                    str(ch["draft"]),
                    str(ch["outline"]),
                    base["series_packet"],
                ],
            )
            steps.append(
                CrewStep(
                    key=council_key,
                    name=f"{ch['prefix']} {n} council",
                    depends_on=[writer_key],
                )
            )

        workers[editor_key] = make_worker(
            f"Revision Editor {n}",
            editor_prompt(spec, base, ch, context),
            model(spec.editor_model),
            [
                deliverable(
                    str(ch["verdict"]),
                    800,
                    ["## Tribunal estimate", "## Structural directives", "## Revision decisions"],
                ),
                deliverable(
                    str(ch["final"]),
                    max(800, int(spec.draft_min_chars * 0.85)),
                    forbidden=PROHIBITED_MANUSCRIPT_META,
                ),
            ],
            60,
            0.55,
            reference_root,
            [
                str(ch["draft"]),
                *review_paths_for(spec, ch),
                base["series_packet"],
                str(ch["outline"]),
            ],
            repeat_penalty=1.05,
        )
        steps.append(
            CrewStep(
                key=editor_key,
                name=f"{ch['prefix']} {n} editor",
                depends_on=council_keys,
            )
        )

        final_council_key = f"final_council_{tag}"
        final_review = f"Draft/Reviews/{ch['prefix']} {n} - Final Council Review.md"
        workers[final_council_key] = make_worker(
            f"Final Council Judge {n}",
            final_council_prompt(spec, base, ch, context),
            model(spec.council_model),
            [
                deliverable(
                    final_review,
                    600,
                    ["Mandate score:", "Cultivation score:", "Contest score:", "Overall score:"],
                )
            ],
            40,
            0.25,
            reference_root,
            [
                str(ch["final"]),
                *review_paths_for(spec, ch),
                str(ch["verdict"]),
            ],
        )
        steps.append(
            CrewStep(
                key=final_council_key,
                name=f"{ch['prefix']} {n} final council",
                depends_on=[editor_key],
            )
        )

    final_council_keys = [f"final_council_{int(ch['number']):02d}" for ch in chapters]
    workers["continuity"] = make_worker(
        "Continuity Keeper",
        continuity_prompt(spec, base, chapters, context),
        model(spec.continuity_model),
        [
            deliverable(base["index"], 700, [work]),
            deliverable(base["ledger"], 700),
            deliverable(base["continuity"], 500),
        ],
        60,
        0.35,
        reference_root,
        [base["index"], base["series_arc"]] + [str(ch["verdict"]) for ch in chapters],
        16384,
    )
    steps.append(
        CrewStep(
            key="continuity",
            name="Continuity Keeper",
            depends_on=editor_keys + final_council_keys,
        )
    )

    crew = CrewConfig(
        name=f"{work} — {spec.chapter_count} {prefix_for(spec).lower()}{'s' if spec.chapter_count != 1 else ''}",
        workspace=base["work_abs"],
        steps=steps,
        max_concurrency=spec.max_parallel,
        metadata={
            "template": "novel_series",
            "chapter_count": spec.chapter_count,
            "target_score": spec.target_score,
            "work_title": work,
            "project": base["project_rel"],
            "council_mode": spec.council_mode,
            "council_members": [member["display"] for member in council_members_for(spec)],
        },
    )
    if spec.thinking:
        for worker in workers.values():
            worker.thinking = True
    crew.metadata["thinking"] = spec.thinking
    return crew, workers, protected_output_paths(spec)
