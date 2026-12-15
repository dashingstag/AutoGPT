"""Worldbuilding crew template.

Builds a dependency graph that develops world canon through parallel domain
specialists, consolidates it into a world bible, and then curates a knowledge
graph from the result. When the selected workspace already has the standard
`Knowledge Base/` ontology, graph workers curate that ontology in place;
otherwise they produce portable markdown graph artifacts inside the world
folder.
"""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field

from .novel_crew import clean_relative_folder, deliverable, safe_part
from .schemas import CrewConfig, CrewStep, Deliverable, WorkerConfig


class WorldbuildingCrewSpec(BaseModel):
    workspace: str
    target_folder: str = ""
    world_title: str = ""
    objective: str
    theme: str = ""
    default_model: str = ""
    architect_model: str = ""
    specialist_model: str = ""
    council_model: str = ""
    editor_model: str = ""
    graph_model: str = ""
    max_parallel: int = Field(default=3, ge=1, le=10)
    run_graph_commands: bool = False


CANON_ARTIFACTS = {
    "index": "Index.md",
    "foundation": "Canon/01 - World Foundation.md",
    "cosmology": "Canon/02 - Cosmology and Geography.md",
    "society": "Canon/03 - Peoples, Cultures and Institutions.md",
    "history": "Canon/04 - History and Timeline.md",
    "systems": "Canon/05 - Systems, Economy and Conflicts.md",
    "consistency": "Canon/Consistency Review.md",
    "entities": "Canon/Entity Register.md",
    "graph_handoff": "Canon/Graph Handoff.md",
    "world_bible": "World Bible.md",
}

PORTABLE_GRAPH_ARTIFACTS = {
    "entities": "Graph/entities.md",
    "relationships": "Graph/relationships.md",
    "history": "Graph/history.md",
    "bibliography": "Graph/bibliography.md",
    "validation": "Graph/Validation Report.md",
}

SPECIALISTS = [
    {
        "key": "cosmology",
        "name": "Cosmology Cartographer",
        "artifact": CANON_ARTIFACTS["cosmology"],
        "brief": "cosmology, geography, environment, travel, climate, spatial constraints, and the physical or metaphysical shape of the world",
        "sections": [
            "## Cosmology",
            "## Geography",
            "## Environment and travel",
            "## Spatial constraints",
            "## Entity candidates",
            "## Open questions",
        ],
    },
    {
        "key": "society",
        "name": "Society and Institutions Curator",
        "artifact": CANON_ARTIFACTS["society"],
        "brief": "peoples, cultures, customs, institutions, factions, religions, social classes, legitimacy, daily life, and political pressure",
        "sections": [
            "## Peoples",
            "## Cultures and daily life",
            "## Institutions and factions",
            "## Power and legitimacy",
            "## Entity candidates",
            "## Open questions",
        ],
    },
    {
        "key": "history",
        "name": "History Keeper",
        "artifact": CANON_ARTIFACTS["history"],
        "brief": "timeline, ages, turning points, causes, consequences, historical myths, unresolved wounds, and how the past shapes the present",
        "sections": [
            "## Timeline",
            "## Causes and consequences",
            "## Living consequences",
            "## Contested history",
            "## Entity candidates",
            "## Open questions",
        ],
    },
    {
        "key": "systems",
        "name": "Systems and Conflict Designer",
        "artifact": CANON_ARTIFACTS["systems"],
        "brief": "power systems, technology, magic or supernatural rules where present, economy, resources, costs, constraints, conflicts, and reusable story engines",
        "sections": [
            "## Power and technology",
            "## Economy and resources",
            "## Costs and limits",
            "## Conflicts and story engines",
            "## Entity candidates",
            "## Open questions",
        ],
    },
]

GRAPH_REPORTS = {
    "entities": "Entity Curation",
    "relationships": "Relationship Curation",
    "chronology": "Chronology Curation",
    "bibliography": "Bibliography Curation",
    "qa": "Graph QA",
}

CONTROLLED_ENTITY_TYPES = (
    "character, creature, location, organisation, artefact, concept, cosmic_entity, craft_concept, event, realm, regime, source, or unclassified"
)


def split_worldbuilding_target(spec: WorldbuildingCrewSpec) -> tuple[str, str, str]:
    """Return (relative target folder, world title, absolute target folder)."""
    root = Path(spec.workspace).resolve()
    fallback_title = safe_part(spec.world_title, "New World")
    if spec.target_folder.strip():
        raw_target = spec.target_folder.strip()
        target_path = Path(raw_target)
        if target_path.is_absolute():
            try:
                raw_target = str(target_path.resolve().relative_to(root))
            except ValueError as e:
                raise ValueError("target folder must stay inside the selected workspace") from e
        rel = clean_relative_folder(raw_target, f"Worldbuilding/{fallback_title}")
    else:
        rel = clean_relative_folder(f"Worldbuilding/{fallback_title}", "Worldbuilding/New World")
    parts = [part for part in rel.replace("\\", "/").split("/") if part]
    folder_title = parts[-1] if parts else fallback_title
    title = safe_part(spec.world_title or folder_title, folder_title)
    return rel, title, str((root / rel).resolve())


def knowledge_base_layout(workspace: str) -> dict[str, object]:
    root = Path(workspace).resolve()
    kb = root / "Knowledge Base"
    ontology = kb / "Ontology"
    tools = kb / "Tools"
    complete = (
        (kb / "AGENTS.md").exists()
        and ontology.exists()
        and (ontology / "templates" / "entity-template.md").exists()
        and (ontology / "relationships.md").exists()
        and (ontology / "history.md").exists()
        and (ontology / "bibliography.md").exists()
        and (kb / "Graph" / "node-types.json").exists()
        and (kb / "Graph" / "edge-types.json").exists()
    )
    commands_available = (tools / "build_ontology.py").exists() and (tools / "validate_ontology.py").exists()
    return {
        "root": root,
        "kb": kb,
        "ontology": ontology,
        "mode": "knowledge_base" if complete else "portable",
        "commands_available": commands_available,
    }


def report_path(world_title: str, label: str) -> str:
    return f"crew-reports/{safe_part(world_title, 'World')} - {label}.md"


def existing_framework_reads(root: Path) -> list[str]:
    candidates = [
        "Structure.md",
        "Story Bible.md",
        "Story Toolkit.md",
        "Xianxia Story Council.md",
    ]
    return [path for path in candidates if (root / path).exists()]


def make_worldbuilding_worker(
    name: str,
    task: str,
    model: str,
    deliverables: list[Deliverable],
    max_iterations: int,
    temperature: float,
    reference_root: str,
    workspace: str,
    required_reads: list[str] | None = None,
    context_tokens: int = 12000,
    allow_shell: bool = False,
) -> WorkerConfig:
    return WorkerConfig(
        name=name,
        model=model,
        task=task,
        workspace=workspace,
        max_iterations=max_iterations,
        temperature=temperature,
        context_tokens=context_tokens,
        thinking=False,
        allow_shell=allow_shell,
        allow_web=False,
        allow_ask_user=False,
        deliverables=deliverables,
        read_only_roots=[reference_root] if reference_root else [],
        required_reads=required_reads or [],
    )


def shared_world_context(spec: WorldbuildingCrewSpec, target_rel: str, world_title: str) -> str:
    theme = spec.theme.strip() or "not specified; infer a coherent tone from the objective"
    return f"""
WORLDBUILDING CREW CONTEXT
- World title: {world_title}
- Target folder inside the selected workspace: `{target_rel}`
- Canon workers write only inside the target folder. The enclosing workspace is available only as read-only reference material.
- Invent missing details boldly, but keep every invention consistent with the user's objective, any existing workspace canon, and the crew's own earlier artifacts.
- The user wants durable markdown files on disk, not merely chat responses.
- Prefer specific, usable canon over generic genre boilerplate: names, constraints, costs, institutions, places, tensions, and consequences a storyteller can immediately use.
- If a domain does not apply literally (for example magic in a non-magical world), interpret it through the closest analogous system such as technology, politics, economics, social power, or information.

USER WORLDBUILDING OBJECTIVE
{spec.objective.strip()}

THEME / TONE
{theme}
""".strip()


def architect_prompt(context: str, framework_reads: list[str]) -> str:
    if framework_reads:
        refs = "\n".join(f"- `{path}`" for path in framework_reads)
        read_instruction = "Read these existing workspace reference files first and treat them as constraints where relevant:\n" + refs
    else:
        read_instruction = "No existing workspace framework files were found; establish a compact canon foundation from the user objective."
    return f"""
You are the World Architect for a coordinated worldbuilding crew.

{context}

YOUR ROLE
{read_instruction}

WRITE THESE FILES
1. `{CANON_ARTIFACTS['index']}` — the worldbuilding register with exactly these sections: `## Premise`, `## Artifact map`, `## Canon status`, `## Open questions`.
2. `{CANON_ARTIFACTS['foundation']}` — the foundation every specialist must inherit, with exactly these sections: `## Core premise`, `## World pillars`, `## Laws and constraints`, `## Tone and themes`, `## Canon boundaries`, `## Story engines`, `## Entity candidates`, `## Open questions`.

QUALITY BAR
- Make the foundation concrete enough that four specialists can work in parallel without contradicting one another.
- Name the world's non-negotiable rules and the boundaries they must not blur.
- Include a compact entity-candidate table using types from: {CONTROLLED_ENTITY_TYPES}.
- Do not write the whole world bible yourself; leave domain detail to specialists.
- Verify both files with read_file before finishing.
""".strip()


def specialist_prompt(context: str, specialist: dict) -> str:
    sections = "\n".join(f"- `{section}`" for section in specialist["sections"])
    return f"""
You are the {specialist['name']} in a coordinated worldbuilding crew.

{context}

YOUR DOMAIN
{specialist['brief']}

Read `{CANON_ARTIFACTS['index']}` and `{CANON_ARTIFACTS['foundation']}` before writing. Stay inside your domain while using the foundation's non-negotiable rules. Where another domain must answer a dependency, record it under Open questions instead of inventing a contradiction.

WRITE THIS FILE
`{specialist['artifact']}`

Use exactly these sections:
{sections}

REQUIREMENTS
- Produce specific canon: names, places, institutions, mechanisms, constraints and consequences, not broad genre advice.
- Explain cause and effect. Every important power, custom, place or historical fact should create a constraint or story opportunity.
- The `## Entity candidates` section must contain a markdown table with columns `| entity | type | status | aliases | summary | source section |`; use types from: {CONTROLLED_ENTITY_TYPES}.
- Mark uncertain ideas as `hypothesis` rather than canon.
- Verify the file with read_file before finishing.
""".strip()


def consistency_prompt(context: str) -> str:
    artifacts = "\n".join(
        f"- `{CANON_ARTIFACTS[key]}`"
        for key in ("foundation", "cosmology", "society", "history", "systems")
    )
    return f"""
You are the Consistency Council for a coordinated worldbuilding crew.

{context}

Read each canon artifact exactly once before judging:
{artifacts}

WRITE THIS FILE
`{CANON_ARTIFACTS['consistency']}`

Use exactly these sections:
## Contradictions
## Missing logic
## Canon decisions
## Smallest effective directives
## Entity merge advice
## Open questions

FOCUS
- Catch contradictions in geography, chronology, power costs, institutional authority, cultural behavior, scale, names, and cause/effect.
- Distinguish fatal contradictions from enriching tension. Do not flatten productive ambiguity.
- Where possible, make the smallest canon decision that preserves the strongest ideas.
- Do not edit the source artifacts; the editor will apply your directives.
- Verify the review file before finishing.
""".strip()


def editor_prompt(context: str) -> str:
    artifacts = "\n".join(
        f"- `{CANON_ARTIFACTS[key]}`"
        for key in ("foundation", "cosmology", "society", "history", "systems", "consistency")
    )
    return f"""
You are the World Bible Editor for a coordinated worldbuilding crew.

{context}

Read each input artifact exactly once:
{artifacts}

WRITE THESE FILES
1. `{CANON_ARTIFACTS['world_bible']}` — the consolidated world bible. Use exactly these sections:
   `## Premise and pillars`, `## Cosmology and geography`, `## Peoples, cultures and institutions`, `## History and timeline`, `## Power, economy and resources`, `## Conflicts and story engines`, `## Canon rules and constraints`, `## Open questions`.
2. `{CANON_ARTIFACTS['entities']}` — the canonical entity register. Use exactly sections `## Entity register`, `## Merge and alias decisions`, `## Unresolved candidates`. The entity table columns must be `| entity | type | status | aliases | summary | source artifact |`, using types from: {CONTROLLED_ENTITY_TYPES}.
3. `{CANON_ARTIFACTS['graph_handoff']}` — a knowledge-graph handoff with exactly these sections:
   `## Entities`, `## Relationships`, `## Timeline events`, `## Bibliography`, `## Import notes`, `## Open graph questions`.
   Use markdown tables. Relationships columns: `| subject | predicate | object | evidence | notes |`. Timeline columns: `| label | order | summary | participants | locations | evidence | status |`. Bibliography columns: `| title | type | creator | publisher | year | url | notes | evidence |`.
4. `{CANON_ARTIFACTS['index']}` — update the register so the artifact map and canon status reflect the finished world bible.

REVISION RULES
- Apply the Consistency Council's smallest effective directives; do not merely concatenate the specialist artifacts.
- Preserve the strongest concrete details and remove duplication, contradiction and filler.
- Evidence paths in the graph handoff should be workspace-relative paths to the canon artifacts in the target folder whenever possible; do not fabricate precise line numbers.
- If there are no external sources, write `None` in the Bibliography table rather than omitting the section.
- Verify all four files with read_file before finishing.
""".strip()


def kb_entity_prompt(context: str, target_rel: str, report: str) -> str:
    return f"""
You are the Canon Curator for the workspace knowledge graph.

{context}

Your writable workspace is `Knowledge Base/Ontology`. Write ontology files with paths relative to that folder, such as `entities/example.md` and `{report}`. Read world-canon files through the read-only workspace root using workspace-relative paths such as `{target_rel}/{CANON_ARTIFACTS['graph_handoff']}`.

Read these files before writing:
- `Knowledge Base/AGENTS.md`
- `Knowledge Base/Graph/node-types.json`
- `Knowledge Base/Ontology/templates/entity-template.md`
- `{target_rel}/{CANON_ARTIFACTS['entities']}`
- `{target_rel}/{CANON_ARTIFACTS['graph_handoff']}`

YOUR ROLE
Curate the important entities from the graph handoff into `Knowledge Base/Ontology/entities/`.

RULES
- Search existing entity files or indexes before creating anything; prefer aliases and updates over duplicates.
- Prioritize the central entities rather than mechanically importing every minor mention: usually 12–30 entities are enough.
- Use a type defined in `Graph/node-types.json`; set `status` to `curated` or `canon`, confidence honestly, and `curation: curated`.
- Write nuanced canon notes only inside `<!-- BEGIN CURATED NOTES -->` blocks. Never write inside `<!-- BEGIN GENERATED -->` blocks.
- Keep IDs stable for existing entities. If two candidates are duplicates, choose a survivor and record the alias decision.
- Do not edit `relationships.md`, `history.md`, or `bibliography.md`; later specialist workers handle those.

WRITE THIS REPORT
`{report}` with exactly sections `## Created or updated`, `## Existing entities reused`, `## Merge or alias decisions`, `## Skipped or uncertain`, `## Risks`.
Verify the report before finishing.
""".strip()


def portable_entity_prompt(context: str) -> str:
    return f"""
You are the Entity Curator for a portable markdown knowledge graph.

{context}

Read `{CANON_ARTIFACTS['entities']}` and `{CANON_ARTIFACTS['graph_handoff']}`. Write `{PORTABLE_GRAPH_ARTIFACTS['entities']}` with exactly sections `## Entities`, `## Merge and alias decisions`, `## Import notes`.

The `## Entities` section must contain a markdown table with columns `| id | label | type | status | aliases | summary | evidence |`. Use stable lowercase hyphenated IDs such as `entity:example-name`, and types from: {CONTROLLED_ENTITY_TYPES}. Prefer the central entities over every minor mention. Verify the file before finishing.
""".strip()


def relationship_prompt(context: str, target_rel: str, mode: str, report: str) -> str:
    if mode == "knowledge_base":
        output_instruction = f"""
Your writable workspace is `Knowledge Base/Ontology`. Update `relationships.md` in place and write the report `{report}`.
Read `Knowledge Base/AGENTS.md`, `Knowledge Base/Graph/edge-types.json`, `relationships.md`, and `{target_rel}/{CANON_ARTIFACTS['graph_handoff']}` before writing.
Insert new curated rows into the existing curated relationship table before `<!-- BEGIN GENERATED -->`. Use edit_file with the exact generated marker as the anchor; never rewrite or edit the generated block. Even if the file is truncated when read, the standard marker is `<!-- BEGIN GENERATED -->`.
Write the report with exactly sections `## Rows added`, `## Existing relationships reused`, `## Rejected or uncertain`, `## Risks`.
""".strip()
    else:
        output_instruction = f"""
Write `{PORTABLE_GRAPH_ARTIFACTS['relationships']}` as a portable relationship table.
Read `{CANON_ARTIFACTS['graph_handoff']}` and `{PORTABLE_GRAPH_ARTIFACTS['entities']}` before writing.
Use exactly sections `## Relationships` and `## Rejected or uncertain`.
""".strip()
    return f"""
You are the Relationship Curator for the worldbuilding knowledge graph.

{context}

{output_instruction}

RULES
- Use only precise predicates supported by the handoff or, in a Knowledge Base workspace, defined in `Graph/edge-types.json`. When uncertain, use the weakest accurate relationship such as `related_to` and explain uncertainty in notes.
- Never treat co-occurrence as canon.
- Every curated row needs evidence pointing to a workspace-relative canon file when possible. Do not invent exact line numbers.
- Use markdown table columns `| subject | predicate | object | evidence | notes |` and do not use pipe characters inside cells.
Verify the output file before finishing.
""".strip()


def chronology_prompt(context: str, target_rel: str, mode: str, report: str) -> str:
    if mode == "knowledge_base":
        output_instruction = f"""
Your writable workspace is `Knowledge Base/Ontology`. Update `history.md` in place and write the report `{report}`.
Read `Knowledge Base/AGENTS.md`, `history.md`, and `{target_rel}/{CANON_ARTIFACTS['graph_handoff']}` before writing.
Insert new curated rows into the existing curated history table before `<!-- BEGIN GENERATED -->` using edit_file with the generated marker as the anchor; never edit the generated block.
Write the report with exactly sections `## Events added`, `## Existing events reused`, `## Ordering decisions`, `## Risks`.
""".strip()
    else:
        output_instruction = f"""
Write `{PORTABLE_GRAPH_ARTIFACTS['history']}` as a portable chronology table.
Read `{CANON_ARTIFACTS['graph_handoff']}` before writing. Use exactly sections `## Timeline events` and `## Ordering decisions`.
""".strip()
    return f"""
You are the Chronology Curator for the worldbuilding knowledge graph.

{context}

{output_instruction}

RULES
- Use markdown table columns `| label | order | summary | participants | locations | evidence | status |`.
- `order` is numeric and lower happens earlier. Leave room between rows when sequence is uncertain.
- Participants and locations are semicolon-separated entity labels.
- Use canon/draft/hypothesis honestly; do not promote uncertain history to canon.
- Do not use pipe characters inside cells.
Verify the output file before finishing.
""".strip()


def bibliography_prompt(context: str, target_rel: str, mode: str, report: str) -> str:
    if mode == "knowledge_base":
        output_instruction = f"""
Your writable workspace is `Knowledge Base/Ontology`. Update `bibliography.md` in place and write the report `{report}`.
Read `Knowledge Base/AGENTS.md`, `bibliography.md`, and `{target_rel}/{CANON_ARTIFACTS['graph_handoff']}` before writing.
Insert new curated rows into the existing curated bibliography table before `<!-- BEGIN GENERATED -->` using edit_file with the generated marker as the anchor; never edit the generated block. If the handoff has no external sources, do not edit the table; write that decision in the report.
Write the report with exactly sections `## Sources added`, `## Existing sources reused`, `## No-source decision`, `## Risks`.
""".strip()
    else:
        output_instruction = f"""
Write `{PORTABLE_GRAPH_ARTIFACTS['bibliography']}` as a portable bibliography table.
Read `{CANON_ARTIFACTS['graph_handoff']}` before writing. Use exactly sections `## Bibliography` and `## No-source decision`.
""".strip()
    return f"""
You are the Bibliography Curator for the worldbuilding knowledge graph.

{context}

{output_instruction}

RULES
- Use markdown table columns `| title | type | creator | publisher | year | url | notes | evidence |`.
- One row per source, not one row per source list.
- Use `None` rather than inventing source metadata.
- Do not use pipe characters inside cells.
Verify the output file before finishing.
""".strip()


def graph_qa_prompt(context: str, target_rel: str, mode: str, report: str, run_commands: bool, reports: list[str]) -> str:
    if mode == "knowledge_base":
        report_reads = "\n".join(f"- `{path}`" for path in reports)
        if run_commands:
            command_instruction = """
Run these commands exactly once each with run_shell, capturing their output:
1. `python "../Tools/build_ontology.py"`
2. `python "../Tools/validate_ontology.py"`
If validation reports errors caused by files this crew curated, repair only the offending curated rows/entity pages and rerun validation once. Read `extraction-report.md` when present and include important warnings in the QA report. Never hand-edit generated files or generated markdown blocks.
""".strip()
        else:
            command_instruction = """
Shell validation is disabled for this crew. Do not run commands. Instead inspect the curation reports and ontology files for contract violations, especially generated-block edits, missing evidence, duplicate entities, unknown predicates, malformed tables, and missing required sections. State clearly that the build/validator was not run.
""".strip()
        reads = f"""
Read the graph handoff `{target_rel}/{CANON_ARTIFACTS['graph_handoff']}` and these curation reports:
{report_reads}
""".strip()
    else:
        command_instruction = """
Inspect the portable graph artifacts for malformed tables, duplicate IDs, references to missing entities, missing evidence, uncertain canon promoted too strongly, and contradictions with the graph handoff. Portable mode has no build command; state that validation is manual.
""".strip()
        reads = f"""
Read `{CANON_ARTIFACTS['graph_handoff']}` and these graph artifacts:
- `{PORTABLE_GRAPH_ARTIFACTS['entities']}`
- `{PORTABLE_GRAPH_ARTIFACTS['relationships']}`
- `{PORTABLE_GRAPH_ARTIFACTS['history']}`
- `{PORTABLE_GRAPH_ARTIFACTS['bibliography']}`
""".strip()
    return f"""
You are the QA Curator for the worldbuilding knowledge graph.

{context}

{reads}

WRITE THIS FILE
`{report if mode == 'knowledge_base' else PORTABLE_GRAPH_ARTIFACTS['validation']}`

Use exactly sections `## Commands or checks`, `## Evidence`, `## Repairs`, `## Verdict`, `## Remaining risks`.

CHECKS
{command_instruction}

Be strict. Do not claim validation passed unless the evidence in the report supports it. Verify the QA report before finishing.
""".strip()


def build_worldbuilding_crew(spec: WorldbuildingCrewSpec) -> tuple[CrewConfig, dict[str, WorkerConfig], list[str]]:
    root = Path(spec.workspace).resolve()
    objective = spec.objective.strip()
    if not objective:
        raise ValueError("worldbuilding objective is required")
    target_rel, world_title, target_abs = split_worldbuilding_target(spec)
    layout = knowledge_base_layout(spec.workspace)
    graph_mode = str(layout["mode"])
    ontology_abs = str((layout["ontology"]).resolve())
    reference_root = str(root)

    def model(value: str) -> str:
        return (value or spec.default_model).strip()

    context = shared_world_context(spec, target_rel, world_title)
    workers: dict[str, WorkerConfig] = {}
    steps: list[CrewStep] = []
    protected = []

    def protect_target(path: str) -> None:
        protected.append(f"{target_rel}/{path}")

    for path in CANON_ARTIFACTS.values():
        protect_target(path)

    framework_reads = existing_framework_reads(root)
    architect = architect_prompt(context, framework_reads)
    workers["architect"] = make_worldbuilding_worker(
        "World Architect",
        architect,
        model(spec.architect_model),
        [
            deliverable(CANON_ARTIFACTS["index"], 500, ["## Premise", "## Artifact map", world_title]),
            deliverable(CANON_ARTIFACTS["foundation"], 900, ["## Core premise", "## World pillars", "## Entity candidates"]),
        ],
        45,
        0.45,
        reference_root,
        target_abs,
        framework_reads,
        14000,
    )
    steps.append(CrewStep(key="architect", name="Architect world foundation"))

    specialist_keys = []
    for specialist in SPECIALISTS:
        key = str(specialist["key"])
        specialist_keys.append(key)
        workers[key] = make_worldbuilding_worker(
            str(specialist["name"]),
            specialist_prompt(context, specialist),
            model(spec.specialist_model),
            [deliverable(str(specialist["artifact"]), 1000, [specialist["sections"][0], "## Entity candidates"])],
            45,
            0.6,
            reference_root,
            target_abs,
            [CANON_ARTIFACTS["index"], CANON_ARTIFACTS["foundation"]],
        )
        steps.append(CrewStep(key=key, name=str(specialist["name"]), depends_on=["architect"]))

    workers["consistency"] = make_worldbuilding_worker(
        "Consistency Council",
        consistency_prompt(context),
        model(spec.council_model),
        [deliverable(CANON_ARTIFACTS["consistency"], 700, ["## Contradictions", "## Canon decisions"])],
        40,
        0.3,
        reference_root,
        target_abs,
        [CANON_ARTIFACTS[key] for key in ("foundation", "cosmology", "society", "history", "systems")],
        14000,
    )
    steps.append(CrewStep(key="consistency", name="Review world consistency", depends_on=specialist_keys))

    workers["editor"] = make_worldbuilding_worker(
        "World Bible Editor",
        editor_prompt(context),
        model(spec.editor_model),
        [
            deliverable(CANON_ARTIFACTS["world_bible"], 1800, ["## Premise and pillars", "## History and timeline", "## Canon rules and constraints"]),
            deliverable(CANON_ARTIFACTS["entities"], 650, ["## Entity register", "| entity | type | status | aliases | summary | source artifact |"]),
            deliverable(CANON_ARTIFACTS["graph_handoff"], 650, ["## Entities", "## Relationships", "## Timeline events", "## Bibliography"]),
            deliverable(CANON_ARTIFACTS["index"], 500, ["## Premise", "## Artifact map"]),
        ],
        60,
        0.45,
        reference_root,
        target_abs,
        [CANON_ARTIFACTS[key] for key in ("foundation", "cosmology", "society", "history", "systems", "consistency")],
        16384,
    )
    steps.append(CrewStep(key="editor", name="Consolidate world bible", depends_on=["consistency"]))

    graph_model = model(spec.graph_model)
    graph_workspace = ontology_abs if graph_mode == "knowledge_base" else target_abs
    graph_reports = {key: report_path(world_title, label) for key, label in GRAPH_REPORTS.items()}

    if graph_mode == "knowledge_base":
        protected.extend(
            [
                f"Knowledge Base/Ontology/{graph_reports['entities']}",
                f"Knowledge Base/Ontology/{graph_reports['relationships']}",
                f"Knowledge Base/Ontology/{graph_reports['chronology']}",
                f"Knowledge Base/Ontology/{graph_reports['bibliography']}",
                f"Knowledge Base/Ontology/{graph_reports['qa']}",
            ]
        )
        entity_reads = [
            "Knowledge Base/AGENTS.md",
            "Knowledge Base/Graph/node-types.json",
            "Knowledge Base/Ontology/templates/entity-template.md",
            f"{target_rel}/{CANON_ARTIFACTS['entities']}",
            f"{target_rel}/{CANON_ARTIFACTS['graph_handoff']}",
        ]
        workers["graph_entities"] = make_worldbuilding_worker(
            "Knowledge Graph Canon Curator",
            kb_entity_prompt(context, target_rel, graph_reports["entities"]),
            graph_model,
            [deliverable(graph_reports["entities"], 450, ["## Created or updated", "## Existing entities reused"])],
            65,
            0.3,
            reference_root,
            graph_workspace,
            entity_reads,
            16384,
        )
    else:
        for path in PORTABLE_GRAPH_ARTIFACTS.values():
            protect_target(path)
        workers["graph_entities"] = make_worldbuilding_worker(
            "Knowledge Graph Entity Curator",
            portable_entity_prompt(context),
            graph_model,
            [deliverable(PORTABLE_GRAPH_ARTIFACTS["entities"], 650, ["## Entities", "| id | label | type | status | aliases | summary | evidence |"])],
            50,
            0.3,
            reference_root,
            graph_workspace,
            [CANON_ARTIFACTS["entities"], CANON_ARTIFACTS["graph_handoff"]],
            14000,
        )
    steps.append(CrewStep(key="graph_entities", name="Curate graph entities", depends_on=["editor"]))

    table_specs = [
        ("graph_relationships", "Relationship Curator", relationship_prompt, "relationships"),
        ("graph_chronology", "Chronology Curator", chronology_prompt, "chronology"),
        ("graph_bibliography", "Bibliography Curator", bibliography_prompt, "bibliography"),
    ]
    table_keys = []
    for key, display, prompt_fn, report_key in table_specs:
        table_keys.append(key)
        if graph_mode == "knowledge_base":
            output = graph_reports[report_key]
            contains = ["## Rows added" if report_key == "relationships" else "##", "## Risks"]
            if report_key == "chronology":
                contains = ["## Events added", "## Risks"]
            elif report_key == "bibliography":
                contains = ["## Sources added", "## Risks"]
            reads = [
                "Knowledge Base/AGENTS.md",
                f"{target_rel}/{CANON_ARTIFACTS['graph_handoff']}",
            ]
            if report_key == "relationships":
                reads.extend(["Knowledge Base/Graph/edge-types.json", "relationships.md"])
            elif report_key == "chronology":
                reads.append("history.md")
            else:
                reads.append("bibliography.md")
            min_bytes = 320
        else:
            output = PORTABLE_GRAPH_ARTIFACTS[report_key if report_key != "chronology" else "history"]
            contains = ["##"]
            reads = [CANON_ARTIFACTS["graph_handoff"]]
            if report_key == "relationships":
                reads.append(PORTABLE_GRAPH_ARTIFACTS["entities"])
            min_bytes = 350
        workers[key] = make_worldbuilding_worker(
            display,
            prompt_fn(context, target_rel, graph_mode, output),
            graph_model,
            [deliverable(output, min_bytes, contains)],
            45,
            0.25,
            reference_root,
            graph_workspace,
            reads,
            14000,
        )
        steps.append(CrewStep(key=key, name=display, depends_on=["graph_entities"]))

    run_commands = bool(spec.run_graph_commands and layout["commands_available"] and graph_mode == "knowledge_base")
    qa_report = graph_reports["qa"]
    qa_output = qa_report if graph_mode == "knowledge_base" else PORTABLE_GRAPH_ARTIFACTS["validation"]
    qa_reads = []
    if graph_mode == "knowledge_base":
        qa_reads = [f"{target_rel}/{CANON_ARTIFACTS['graph_handoff']}"] + [
            graph_reports[key] for key in ("entities", "relationships", "chronology", "bibliography")
        ]
    else:
        qa_reads = [CANON_ARTIFACTS["graph_handoff"]] + [
            PORTABLE_GRAPH_ARTIFACTS[key] for key in ("entities", "relationships", "history", "bibliography")
        ]
    workers["graph_qa"] = make_worldbuilding_worker(
        "Knowledge Graph QA",
        graph_qa_prompt(
            context,
            target_rel,
            graph_mode,
            qa_report,
            run_commands,
            [graph_reports[key] for key in ("entities", "relationships", "chronology", "bibliography")],
        ),
        graph_model,
        [deliverable(qa_output, 400, ["## Commands or checks", "## Evidence", "## Verdict"])],
        45,
        0.2,
        reference_root,
        graph_workspace,
        qa_reads,
        14000,
        allow_shell=run_commands,
    )
    steps.append(CrewStep(key="graph_qa", name="Validate knowledge graph", depends_on=table_keys))

    crew = CrewConfig(
        name=f"Worldbuilding — {world_title}",
        workspace=target_abs,
        steps=steps,
        max_concurrency=spec.max_parallel,
        metadata={
            "recipe": "worldbuilding",
            "template": "worldbuilding_recipe",
            "world_title": world_title,
            "target_folder": target_rel,
            "theme": spec.theme,
            "graph_mode": graph_mode,
            "graph_commands_requested": spec.run_graph_commands,
            "graph_commands_enabled": run_commands,
            "graph_commands_available": bool(layout["commands_available"]),
            "preserve_worker_workspaces": True,
        },
    )
    return crew, workers, protected
