"""Knowledge-graph curation steps for story crews.

When the workspace contains the standard `Knowledge Base/` ontology, story
production crews (write batches and refinement passes) append a graph curator
worker that curates the entities, relationships and chronology of the finished
manuscripts into `Knowledge Base/Ontology`. The worker is jailed inside the
ontology folder and reads manuscripts through the read-only workspace root.

The deterministic rebuild/validation of the ontology is NOT the model's job:
the manager runs `Tools/build_ontology.py` and `Tools/validate_ontology.py`
itself after the crew completes (see `_kb_rebuild_after_crew`), so no story
worker ever needs shell access for graph maintenance. The curator reads
`extraction-report.md` from previous builds, which makes repeated curation
passes self-healing: unresolved references and extraction warnings from the
last cycle are repaired in the next one.
"""

from __future__ import annotations

from pathlib import Path

from .novel_crew import NovelCrewSpec, deliverable, make_worker, work_paths
from .schemas import CrewStep, WorkerConfig
from .worldbuilding_crew import knowledge_base_layout

GRAPH_REPORT_DIR = "crew-reports"  # inside the ontology jail, matching the worldbuilding crew pattern


def kb_layout_for(settings: dict) -> dict[str, object] | None:
    """Return the KB layout when the reference root holds a complete standard KB."""
    root = settings.get("reference_root") or ""
    if not root:
        return None
    layout = knowledge_base_layout(root)
    if layout["mode"] != "knowledge_base":
        return None
    return layout


def graph_included(settings: dict) -> bool:
    """Graph curation is on unless explicitly disabled and the KB exists."""
    if not settings.get("include_graph", True):
        return False
    return kb_layout_for(settings) is not None


def chapter_listing(chapters: list[dict]) -> str:
    return "\n".join(f"- `{ch['final']}`" for ch in chapters)


def graph_curator_prompt(
    spec: NovelCrewSpec,
    base: dict[str, str],
    chapters: list[dict],
    context: str,
    refinement: bool,
) -> str:
    prefix = chapters[0]["prefix"] if chapters else ("Chapter" if spec.form == "chapter" else "Story")
    numbers = ", ".join(f"{ch['prefix']} {ch['number']}" for ch in chapters)
    mode = "refinement" if refinement else "production"
    report = report_path_for(spec, chapters, refinement)
    final_dir = "Chapters" if spec.form == "chapter" else "Stories"
    refine_note = (
        "These manuscripts were REVISED by a refinement pass. Focus on what changed: updated entity states, corrected relationships, new names or revelations the revision introduced. Do not re-curate what is already accurate — refine existing entity pages and rows instead of duplicating them."
        if refinement
        else "These manuscripts are newly finished. Curate everything important they introduce or change."
    )
    return f"""
You are the Knowledge Graph Curator for an ongoing story work. A {mode} crew just finished work on: {numbers}.

{context}

YOUR ROLE
Curate what these manuscripts establish into the workspace knowledge graph. You are jailed inside `Knowledge Base/Ontology` — write paths relative to it (for example `entities/shen-yan.md`, `relationships.md`). Read manuscripts, the work index and continuity artifacts through the read-only workspace root using workspace-root-relative paths such as `{spec.project}/{spec.work_title}/{final_dir}/...` — the exact manuscript paths:

{chapter_listing(chapters)}

READ FIRST
- `Knowledge Base/AGENTS.md` — the curation rules you must follow exactly (entity page frontmatter, evidence format, table shapes, quality bar)
- `Knowledge Base/Graph/node-types.json` — controlled entity types; never invent types
- `Knowledge Base/Graph/edge-types.json` — controlled predicates; never invent predicates
- `index.md` — the existing entity index (avoid duplicates; prefer aliases)
- `extraction-report.md` — warnings and unresolved references from the LAST build. Repair what these manuscripts touch: if a warning involves an entity or reference these chapters establish, fix it now.
- `{spec.project}/{spec.work_title}/Index.md` and `{spec.project}/{spec.work_title}/{base['ledger']}` if present — the work's own registers

{refine_note}

CURATE IN SEPARATE STEPS — do not mix the roles:

STEP 1 — Entities (`entities/`): for every important NEW or CHANGED person, creature, organisation, location, artefact and concept in these manuscripts, create or update the entity page following `templates/entity-template.md`: correct controlled type, aliases, status `curated` (or `canon` when the manuscript states it outright), confidence, `curation: curated`, and concise canon notes inside the CURATED NOTES block with evidence references in the form `relative/path.md#L10` where possible. Never write inside GENERATED blocks. Mention-only background noise does not deserve a page; important means plot-relevant.

STEP 2 — Relationships (`relationships.md`): append rows for evidence-backed semantic relationships these manuscripts establish or change — possession, membership, kinship, debts, enmity, allegiance, location, creation. Exact evidence references are mandatory. Never treat mere co-occurrence as a relationship; use the weakest accurate predicate when uncertain and explain in the notes column. No pipe characters inside cells.

STEP 3 — Chronology (`history.md`): append rows for the manuscripts' major events in story order — use the next integer `order` values after the current maximum, semicolon-separated participants and locations, evidence references. Chapter-level granularity is right: one row per major event, not per scene.

STEP 4 — Report (`{report}`): write a curation report with sections `## Entities curated`, `## Relationships added`, `## Chronology rows added`, `## Extraction warnings addressed`, `## Left unresolved` — honest accounts of what was done and deliberately skipped.

RULES
- Do NOT run shell commands or rebuild anything — the harness rebuilds and validates the ontology after the crew finishes.
- Do NOT edit generated files (`ontology.json`, `index.md` generated blocks, `extraction-report.md`).
- Bibliography rows are needed only when these manuscripts introduce a reusable external source — usually they do not.
- Verify every file you write before finishing.
""".strip()


def report_path_for(spec: NovelCrewSpec, chapters: list[dict], refinement: bool) -> str:
    first = chapters[0]["number"] if chapters else 0
    last = chapters[-1]["number"] if chapters else first
    prefix = chapters[0]["prefix"] if chapters else "Chapter"
    label = "Refinement" if refinement else "Production"
    work = spec.work_title.replace("/", "-")
    if first == last:
        return f"{GRAPH_REPORT_DIR}/{work} - {prefix} {first} - {label} Graph Curation.md"
    return f"{GRAPH_REPORT_DIR}/{work} - {prefix}s {first}-{last} - {label} Graph Curation.md"


def add_graph_curation(
    spec: NovelCrewSpec,
    base: dict[str, str],
    chapters: list[dict],
    context: str,
    workers: dict[str, WorkerConfig],
    steps: list[CrewStep],
    depends_on: list[str],
    settings: dict,
    refinement: bool = False,
) -> bool:
    """Append the graph curator step. Returns True when the step was added."""
    if not chapters or not graph_included(settings):
        return False
    layout = kb_layout_for(settings)
    ontology = layout["ontology"]
    reference_root = settings["reference_root"]
    report = report_path_for(spec, chapters, refinement)

    reads = [
        "Knowledge Base/AGENTS.md",
        "Knowledge Base/Graph/node-types.json",
        "Knowledge Base/Graph/edge-types.json",
        "index.md",
        "extraction-report.md",
    ]
    workers["graph_curator"] = make_worker(
        "Knowledge Graph Curator",
        graph_curator_prompt(spec, base, chapters, context, refinement),
        settings.get("continuity_model") or settings.get("architect_model") or settings["default_model"],
        [
            deliverable(report, 400, ["## Entities curated", "## Relationships added"]),
            deliverable("relationships.md", 200),
            deliverable("history.md", 200),
        ],
        70,
        0.3,
        reference_root,
        reads,
        16384,
    )
    # jail the curator inside the ontology folder — writes cannot escape it
    workers["graph_curator"].workspace = str(ontology)
    steps.append(CrewStep(key="graph_curator", name="Knowledge Graph Curator", depends_on=list(depends_on)))
    return True
