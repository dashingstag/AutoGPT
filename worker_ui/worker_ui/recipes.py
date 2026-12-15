"""Recipe-driven crew construction.

A recipe turns a small set of user inputs into a concrete dependency graph of
workers. Built-in recipes cover workspace setup, story production, and a coding
proof of concept. Workspaces can additionally provide a `crew.json` manifest in
a recipe folder (for example `Story Crew/crew.json`) to customize the built-in
story graph and make the recipe visible as an imported workspace recipe.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from .novel_crew import (
    COUNCIL_MEMBER_DEFS,
    NovelCrewSpec,
    build_novel_crew,
    clean_relative_folder,
    deliverable,
    safe_part,
)
from .schemas import CrewConfig, CrewStep, Deliverable, WorkerConfig
from .worldbuilding_crew import WorldbuildingCrewSpec, build_worldbuilding_crew


class RecipeInputDefinition(BaseModel):
    key: str
    label: str
    type: str = "text"
    required: bool = False
    default: Any = ""
    description: str = ""
    options: list[str] = Field(default_factory=list)


class RecipeDefinition(BaseModel):
    id: str
    name: str
    kind: str
    description: str = ""
    source: str = "builtin"
    path: str = ""
    inputs: list[RecipeInputDefinition] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)


class RecipeCreateSpec(BaseModel):
    recipe: str
    workspace: str
    target_folder: str = ""
    requirement: str = ""
    story_thread: str = ""
    theme: str = ""
    chapter_count: int = Field(default=1, ge=1, le=50)
    council_mode: Literal["panel", "compact", "full"] = "compact"
    include_setup: bool = False
    model: str = ""
    architect_model: str = ""
    writer_model: str = ""
    council_model: str = ""
    editor_model: str = ""
    continuity_model: str = ""
    max_parallel: int = Field(default=3, ge=1, le=10)
    thinking: bool = False
    thinking_level: str = ""
    overwrite: bool = False
    # Story compatibility/advanced fields.
    project: str = "Story of Cycles"
    work_title: str = ""
    entry_title: str = ""
    form: Literal["chapter", "story"] = "chapter"
    entry_number: int = Field(default=1, ge=1, le=999)
    draft_min_chars: int = Field(default=2500, ge=300, le=100000)
    target_score: int = Field(default=90, ge=1, le=100)
    # Coding fields.
    coding_objective: str = ""
    test_command: str = ""
    # Worldbuilding fields.
    worldbuilding_objective: str = ""
    run_graph_commands: bool = False
    # Extension point for imported manifests and future recipe-specific fields.
    inputs: dict[str, Any] = Field(default_factory=dict)


def input_def(
    key: str,
    label: str,
    type: str = "text",
    required: bool = False,
    default: Any = "",
    description: str = "",
    options: list[str] | None = None,
) -> RecipeInputDefinition:
    return RecipeInputDefinition(
        key=key,
        label=label,
        type=type,
        required=required,
        default=default,
        description=description,
        options=options or [],
    )


def builtin_recipes() -> list[RecipeDefinition]:
    return [
        RecipeDefinition(
            id="story",
            name="Story Crew",
            kind="story",
            description="Plan, draft, Council-review, revise, score, and continuity-check a multi-chapter story.",
            inputs=[
                input_def("story_thread", "Story thread", "textarea", True, description="Premise, protagonist, opposition, tone and required thread."),
                input_def("target_folder", "Target work folder", "folder", True, "Story of Cycles/New Story"),
                input_def("chapter_count", "Chapter count", "number", True, 1),
                input_def("theme", "Theme", "text", False),
                input_def("council_mode", "Council mode", "select", False, "compact", options=["panel", "compact", "full"]),
                input_def("include_setup", "Initialize blank workspace first", "boolean", False, False),
            ],
        ),
        RecipeDefinition(
            id="worldbuilding",
            name="Worldbuilding Crew",
            kind="worldbuilding",
            description="Develop a world bible with parallel domain specialists, then curate a knowledge graph from the canon.",
            inputs=[
                input_def("worldbuilding_objective", "Worldbuilding objective", "textarea", True, description="Scope, genre, required elements, constraints, and what the world must support."),
                input_def("work_title", "World name", "text", False, description="Used for the target folder when no explicit target is supplied."),
                input_def("target_folder", "Target world folder", "folder", False, "Worldbuilding/New World"),
                input_def("theme", "Theme", "text", False),
                input_def("run_graph_commands", "Run ontology build and validation", "boolean", False, False, description="Allows the final QA worker to use shell commands when standard Knowledge Base tools exist."),
            ],
        ),
        RecipeDefinition(
            id="setup",
            name="Setup Crew",
            kind="setup",
            description="Interpret an ambiguous requirement and initialize the workspace/handoff contract for another crew.",
            inputs=[
                input_def("requirement", "Ambiguous requirement", "textarea", True),
                input_def("workspace", "Workspace root", "folder", True),
                input_def("target_folder", "Downstream target folder", "text", False),
            ],
        ),
        RecipeDefinition(
            id="coding",
            name="Coding Crew",
            kind="coding",
            description="Survey, plan, implement, verify, and review a coding objective in a target workspace.",
            inputs=[
                input_def("coding_objective", "Coding objective", "textarea", True),
                input_def("target_folder", "Target folder", "folder", False),
                input_def("test_command", "Test command", "text", False),
                input_def("include_setup", "Use Setup Crew first", "boolean", False, False),
            ],
        ),
    ]


def _read_manifest(path: Path) -> RecipeDefinition | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    kind = str(data.get("kind") or data.get("recipe") or "").strip().lower()
    if kind not in {"story", "setup", "coding", "worldbuilding"}:
        return None
    recipe_id = str(data.get("id") or kind).strip() or kind
    inputs = []
    for item in data.get("inputs", []) if isinstance(data.get("inputs"), list) else []:
        if isinstance(item, dict) and item.get("key"):
            inputs.append(
                RecipeInputDefinition(
                    key=str(item.get("key")),
                    label=str(item.get("label") or item.get("key")),
                    type=str(item.get("type") or "text"),
                    required=bool(item.get("required", False)),
                    default=item.get("default", ""),
                    description=str(item.get("description") or ""),
                    options=[str(x) for x in item.get("options", [])] if isinstance(item.get("options"), list) else [],
                )
            )
    return RecipeDefinition(
        id=recipe_id,
        name=str(data.get("name") or recipe_id.replace("-", " ").title()),
        kind=kind,
        description=str(data.get("description") or "Imported workspace crew recipe."),
        source="workspace",
        path=str(path),
        inputs=inputs,
        config=data,
    )


def discover_workspace_recipes(workspace: str | Path) -> list[RecipeDefinition]:
    """Discover recipe manifests such as `Story Crew/crew.json` below a workspace."""
    root = Path(workspace)
    if not root.exists() or not root.is_dir():
        return []
    candidates = []
    for pattern in ("crew.json", "*/crew.json", "*/*/crew.json"):
        candidates.extend(root.glob(pattern))
    found = []
    seen = set()
    for path in sorted(set(candidates)):
        if any(part in {".git", ".hg", ".svn", "node_modules"} for part in path.parts):
            continue
        definition = _read_manifest(path)
        if definition and definition.id not in seen:
            seen.add(definition.id)
            found.append(definition)
    return found


def recipe_definitions(workspace: str | Path | None = None) -> list[RecipeDefinition]:
    definitions = builtin_recipes()
    if workspace:
        existing = {item.id for item in definitions}
        for item in discover_workspace_recipes(workspace):
            if item.id in existing:
                # Workspace configuration customizes the built-in while the
                # built-in keeps its canonical input form when the manifest
                # only supplies orchestration config.
                merged_definitions = []
                for definition in definitions:
                    if definition.id == item.id:
                        data = item.model_dump()
                        if not data.get("inputs"):
                            data["inputs"] = definition.inputs
                        merged_definitions.append(RecipeDefinition(**data))
                    else:
                        merged_definitions.append(definition)
                definitions = merged_definitions
            else:
                definitions.append(item)
    return definitions


def manifest_for(workspace: str | Path, recipe: str) -> dict[str, Any]:
    for definition in discover_workspace_recipes(workspace):
        if definition.id == recipe or definition.kind == recipe:
            return definition.config
    return {}


def split_target_folder(spec: RecipeCreateSpec) -> tuple[str, str, str]:
    """Return (relative target, parent project, final work folder)."""
    if spec.target_folder.strip():
        raw_target = spec.target_folder.strip()
        target_path = Path(raw_target)
        if target_path.is_absolute():
            try:
                raw_target = str(target_path.resolve().relative_to(Path(spec.workspace).resolve()))
            except ValueError as e:
                raise ValueError("target folder must stay inside the selected workspace") from e
        rel = clean_relative_folder(raw_target, "Story of Cycles/Untitled Work")
    else:
        title = spec.work_title or "Untitled Work"
        rel = f"{clean_relative_folder(spec.project, 'Story of Cycles')}/{safe_part(title)}"
    parts = [part for part in rel.replace("\\", "/").split("/") if part]
    work = parts[-1] if parts else "Untitled Work"
    project = "/".join(parts[:-1]) or "Story of Cycles"
    return rel, project, work


def make_recipe_worker(
    name: str,
    task: str,
    model: str,
    deliverables: list[Deliverable],
    max_iterations: int,
    temperature: float,
    reference_root: str,
    workspace: str = "",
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


def setup_kind_for(spec: RecipeCreateSpec, default: str) -> str:
    value = str(spec.inputs.get("setup_kind") or default).lower()
    return "coding" if value == "coding" else "story"


def build_setup_stage(
    spec: RecipeCreateSpec,
    kind: str,
    initialize_framework: bool,
) -> tuple[list[CrewStep], dict[str, WorkerConfig], str, list[str]]:
    """Build setup workers. Returned protected paths are relative to workspace root."""
    root = str(Path(spec.workspace).resolve())
    target = spec.target_folder.strip() or "(workspace root)"
    requirement = (spec.requirement or spec.story_thread or spec.coding_objective or spec.theme).strip()
    model = (spec.model or spec.architect_model).strip()
    workers: dict[str, WorkerConfig] = {}
    steps: list[CrewStep] = []
    protected = [
        "CrewSetup/Interpreted Requirement.md",
        "CrewSetup/Workspace Plan.md",
        "CrewSetup/Recipe Config.json",
        "CrewSetup/Handoff.md",
    ]

    interpreter_task = f"""
You are the Requirement Interpreter for a Setup Crew.

USER REQUIREMENT
{requirement}

TARGET WORKSPACE MODE: {kind}
Downstream target folder: {target}
Theme/context: {spec.theme or 'not specified'}

Write these files inside the workspace root:
1. `CrewSetup/Interpreted Requirement.md` with exactly these sections: `## Goal`, `## Known constraints`, `## Assumptions`, `## Open questions`, `## Acceptance signals`.
2. `CrewSetup/Workspace Plan.md` with exactly these sections: `## Folder structure`, `## Operating instructions`, `## Crew handoff`, `## Risks`.

Turn ambiguity into explicit, testable assumptions. Do not ask questions unless a requirement is impossible; choose sensible defaults and record them. Verify both files before finishing.
""".strip()
    workers["setup_interpreter"] = make_recipe_worker(
        "Requirement Interpreter",
        interpreter_task,
        model,
        [
            deliverable("CrewSetup/Interpreted Requirement.md", 450, ["## Goal", "## Assumptions"]),
            deliverable("CrewSetup/Workspace Plan.md", 450, ["## Folder structure", "## Crew handoff"]),
        ],
        35,
        0.35,
        root,
        workspace=root,
    )
    steps.append(CrewStep(key="setup_interpreter", name="Interpret requirement"))

    framework_dependencies = ["setup_interpreter"]
    if initialize_framework:
        if kind == "story":
            framework_files = [
                ("Structure.md", "repository/folder conventions for story work"),
                ("Story Bible.md", "theme-appropriate cosmology and canon constraints"),
                ("Story Toolkit.md", "story design engine and craft framework"),
                ("Xianxia Story Council.md", "Council constitution, scoring rules, review sequence and quality gates"),
                ("Story Council/Templates/Council Packet.md", "blank Council Packet template"),
            ]
        else:
            framework_files = [
                ("Structure.md", "repository/folder conventions for coding work"),
                ("Project Bible.md", "project purpose, architecture constraints and product intent"),
                ("Engineering Handbook.md", "implementation, testing, review and verification workflow"),
                ("Coding Standards.md", "style, security, testing and maintainability rules"),
            ]
        protected.extend(path for path, _ in framework_files)
        file_lines = "\n".join(f"- `{path}` — {purpose}" for path, purpose in framework_files)
        framework_task = f"""
You are the Framework Writer for a Setup Crew.

Read `CrewSetup/Interpreted Requirement.md` and `CrewSetup/Workspace Plan.md`, then initialize a concise reusable operating framework for this workspace.

Write these files:
{file_lines}

The files must be specific to the user's requirement and theme rather than empty boilerplate. Keep them compact enough for future local-model workers to read: prefer operational rules, gates, conventions, quality bars and examples over essays. Do not write downstream story chapters or production code yourself. Verify the files before finishing.
""".strip()
        workers["setup_framework"] = make_recipe_worker(
            "Framework Writer",
            framework_task,
            model,
            [deliverable(path, 350) for path, _ in framework_files],
            65,
            0.4,
            root,
            workspace=root,
            required_reads=["CrewSetup/Interpreted Requirement.md", "CrewSetup/Workspace Plan.md"],
        )
        steps.append(CrewStep(key="setup_framework", name="Write workspace framework", depends_on=framework_dependencies))
        framework_dependencies = ["setup_framework"]

    council_dependency = framework_dependencies[-1]
    if initialize_framework and kind == "story":
        persona_files = [member["path"] for member in COUNCIL_MEMBER_DEFS]
        protected.extend(["Story Council/Index.md", *persona_files])
        persona_lines = "\n".join(
            f"- `{member['path']}` — {member['display']}: {member['focus']}"
            for member in COUNCIL_MEMBER_DEFS
        )
        council_task = f"""
You are the Council Builder for a Story Crew workspace.

Read `Structure.md`, `Xianxia Story Council.md`, and `Story Council/Templates/Council Packet.md`. Create a concise but functional Story Council for this workspace.

Write `Story Council/Index.md` explaining how the Council convenes, then write these persona files:
{persona_lines}

Each persona file must define the member's lens, evidence standards, scoring habits, directive style, and what it must never excuse. Keep each compact enough for local-model workers. These are operational review personas, not fictional characters in the story. Verify the files before finishing.
""".strip()
        workers["setup_council"] = make_recipe_worker(
            "Council Builder",
            council_task,
            model,
            [deliverable("Story Council/Index.md", 350)]
            + [deliverable(path, 250) for path in persona_files],
            85,
            0.4,
            root,
            workspace=root,
            required_reads=["Structure.md", "Xianxia Story Council.md", "Story Council/Templates/Council Packet.md"],
        )
        steps.append(CrewStep(key="setup_council", name="Create Story Council", depends_on=[council_dependency]))
        council_dependency = "setup_council"

    recipe_path = "Story Crew/crew.json" if kind == "story" else "Coding Crew/crew.json"
    recipe_exists = (Path(root) / recipe_path).exists()
    if not recipe_exists:
        protected.append(recipe_path)
    if recipe_exists:
        recipe_instruction = f"1. `{recipe_path}` already exists as an imported recipe manifest. Read it if useful, but do not overwrite it."
        file_count = "both"
    else:
        recipe_instruction = (
            f"1. `{recipe_path}` — valid JSON. The top-level `schema` value must be exactly `worker-studio-crew/v1`; "
            f"the top-level `kind` value must be exactly `{kind}`; `inputs` must be an array of input-definition objects, not an object; "
            "and `config` must contain `council_mode`, `council_members`, and `pipeline`. Use pipeline stage names exactly: "
            "architect, writers, council, editors, final_council, continuity. Do not invent stage or Council-mode names."
        )
        file_count = "all three"
    config_task = f"""
You are the Recipe Configurator and Handoff Validator for a Setup Crew.

Read the files in `CrewSetup/` and any framework files created by earlier setup workers. Write:
{recipe_instruction}
2. `CrewSetup/Recipe Config.json` — valid JSON containing the exact downstream inputs needed by the next crew.
3. `CrewSetup/Handoff.md` — concise handoff with sections `## Ready`, `## Downstream inputs`, `## Required reading`, `## Risks`.

The handoff is the contract consumed by the downstream crew. Validate mentally that paths are inside the workspace and that required instructions exist. Verify {file_count} files before finishing.
""".strip()
    handoff_deliverables = []
    if not recipe_exists:
        handoff_deliverables.append(
            deliverable(
                recipe_path,
                220,
                ["\"schema\"", "\"kind\"", "\"pipeline\"", "worker-studio-crew/v1"],
                {"schema": "worker-studio-crew/v1", "kind": kind},
            )
        )
    handoff_deliverables.extend(
        [
            deliverable("CrewSetup/Recipe Config.json", 180, ["{"]),
            deliverable("CrewSetup/Handoff.md", 350, ["## Ready", "## Downstream inputs"]),
        ]
    )
    workers["setup_handoff"] = make_recipe_worker(
        "Recipe Configurator",
        config_task,
        model,
        handoff_deliverables,
        45,
        0.25,
        root,
        workspace=root,
        required_reads=["CrewSetup/Interpreted Requirement.md", "CrewSetup/Workspace Plan.md"],
    )
    steps.append(CrewStep(key="setup_handoff", name="Write crew handoff", depends_on=[council_dependency]))
    return steps, workers, "setup_handoff", protected


STORY_PIPELINE_STAGES = ["architect", "writers", "council", "editors", "final_council", "continuity"]
STORY_STAGE_ALIASES = {
    "architect": "architect",
    "writer": "writers",
    "writers": "writers",
    "council": "council",
    "councils": "council",
    "council_workers": "council",
    "council workers": "council",
    "editor": "editors",
    "editors": "editors",
    "final_council": "final_council",
    "final-council": "final_council",
    "final judges": "final_council",
    "final_judges": "final_council",
    "continuity": "continuity",
    "continuity_keeper": "continuity",
}


def story_stage_for_key(key: str) -> str:
    if key == "architect":
        return "architect"
    if key.startswith("writer_"):
        return "writers"
    if key.startswith("final_council_"):
        return "final_council"
    if key.startswith("council_"):
        return "council"
    if key.startswith("editor_"):
        return "editors"
    if key == "continuity":
        return "continuity"
    return ""


def normalize_story_pipeline(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = [part.strip() for part in value.replace(",", "\n").splitlines() if part.strip()]
    elif isinstance(value, list):
        raw = [str(part).strip() for part in value if str(part).strip()]
    else:
        return []
    stages = []
    for item in raw:
        stage = STORY_STAGE_ALIASES.get(item.lower())
        if not stage:
            raise ValueError(f"unknown story pipeline stage: {item}")
        if stage not in stages:
            stages.append(stage)
    return stages


def apply_story_pipeline(crew: CrewConfig, workers: dict[str, WorkerConfig], pipeline: list[str]) -> None:
    """Apply an imported stage list while preserving valid dependency wiring."""
    if not pipeline:
        return
    missing = [stage for stage in ("architect", "writers") if stage not in pipeline]
    if missing:
        raise ValueError("story pipeline must include architect and writers")
    if "editors" in pipeline and "council" not in pipeline:
        raise ValueError("story pipeline cannot include editors without council reviews")
    if "final_council" in pipeline and "editors" not in pipeline:
        raise ValueError("story pipeline cannot include final_council without editors")

    wanted = set(pipeline)
    original_steps = list(crew.steps)
    original_deps = {step.key: list(step.depends_on) for step in original_steps}
    keep = {
        step.key
        for step in original_steps
        if story_stage_for_key(step.key) in wanted
    }
    memo: dict[str, list[str]] = {}

    def inherited_dependencies(key: str, seen: set[str] | None = None) -> list[str]:
        if key in memo:
            return list(memo[key])
        seen = set(seen or set())
        if key in seen:
            return []
        seen.add(key)
        inherited: list[str] = []
        for dep in original_deps.get(key, []):
            if dep in keep:
                inherited.append(dep)
            else:
                inherited.extend(inherited_dependencies(dep, seen))
        deduped = list(dict.fromkeys(inherited))
        memo[key] = deduped
        return list(deduped)

    new_steps = []
    for step in original_steps:
        if step.key not in keep:
            workers.pop(step.key, None)
            continue
        step.depends_on = [dep for dep in inherited_dependencies(step.key) if dep != step.key and dep in keep]
        new_steps.append(step)
    crew.steps = new_steps
    crew.metadata["pipeline"] = pipeline


def story_premise(spec: RecipeCreateSpec) -> str:
    parts = [spec.story_thread.strip() or spec.requirement.strip()]
    if spec.theme.strip():
        parts.append(f"Theme and tone requirements: {spec.theme.strip()}")
    extra = spec.inputs.get("premise")
    if isinstance(extra, str) and extra.strip():
        parts.append(extra.strip())
    return "\n\n".join(part for part in parts if part)


def build_story_recipe(spec: RecipeCreateSpec) -> tuple[CrewConfig, dict[str, WorkerConfig], list[str]]:
    root = Path(spec.workspace).resolve()
    target_rel, project, work = split_target_folder(spec)
    premise = story_premise(spec)
    if not premise:
        raise ValueError("story thread is required")

    members = spec.inputs.get("council_members")
    if isinstance(members, str):
        members = [line.strip() for line in members.splitlines() if line.strip()]
    if not isinstance(members, list):
        members = []
    council_mode = spec.inputs.get("council_mode") or spec.council_mode
    if council_mode not in {"panel", "compact", "full"}:
        council_mode = spec.council_mode

    novel_spec = NovelCrewSpec(
        workspace=str(root),
        project=project,
        work_title=work,
        entry_title=spec.entry_title,
        form=spec.form,
        entry_number=spec.entry_number,
        chapter_count=spec.chapter_count,
        premise=premise,
        default_model=spec.model,
        architect_model=spec.architect_model or spec.model,
        writer_model=spec.writer_model or spec.model,
        council_model=spec.council_model or spec.model,
        editor_model=spec.editor_model or spec.model,
        continuity_model=spec.continuity_model or spec.model,
        draft_min_chars=spec.draft_min_chars,
        target_score=spec.target_score,
        max_parallel=spec.max_parallel,
        council_mode=council_mode,
        council_members=[str(item) for item in members],
        thinking=spec.thinking,
        overwrite=spec.overwrite,
    )
    crew, workers, protected = build_novel_crew(novel_spec)
    pipeline = normalize_story_pipeline(spec.inputs.get("pipeline"))
    apply_story_pipeline(crew, workers, pipeline)

    needs_framework = not (
        (root / "Structure.md").exists()
        and (root / "Story Bible.md").exists()
        and (root / "Story Toolkit.md").exists()
        and (root / "Xianxia Story Council.md").exists()
        and (root / "Story Council").exists()
    )
    include_setup = spec.include_setup or needs_framework
    all_protected = list(protected)
    if include_setup:
        setup_steps, setup_workers, handoff_key, setup_protected = build_setup_stage(
            spec, "story", initialize_framework=True
        )
        workers = {**setup_workers, **workers}
        architect = next(step for step in crew.steps if step.key == "architect")
        architect.depends_on = [handoff_key]
        architect_cfg = workers["architect"]
        for required in ("CrewSetup/Handoff.md", "CrewSetup/Recipe Config.json"):
            if required not in architect_cfg.required_reads:
                architect_cfg.required_reads.append(required)
        crew.steps = setup_steps + crew.steps
        all_protected = setup_protected + all_protected
        crew.metadata["setup_included"] = True
    else:
        crew.metadata["setup_included"] = False

    crew.metadata.update(
        {
            "recipe": "story",
            "template": "story_recipe",
            "theme": spec.theme,
            "target_folder": target_rel,
            "preserve_worker_workspaces": True,
        }
    )
    return crew, workers, all_protected


def boolish(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def build_worldbuilding_recipe(spec: RecipeCreateSpec) -> tuple[CrewConfig, dict[str, WorkerConfig], list[str]]:
    objective = (spec.worldbuilding_objective or spec.requirement or spec.story_thread).strip()
    if not objective:
        raise ValueError("worldbuilding objective is required")
    world_spec = WorldbuildingCrewSpec(
        workspace=str(Path(spec.workspace).resolve()),
        target_folder=spec.target_folder,
        world_title=spec.work_title,
        objective=objective,
        theme=spec.theme,
        default_model=spec.model,
        architect_model=spec.architect_model or spec.model,
        specialist_model=spec.writer_model or spec.model,
        council_model=spec.council_model or spec.model,
        editor_model=spec.editor_model or spec.model,
        graph_model=spec.continuity_model or spec.model,
        max_parallel=spec.max_parallel,
        run_graph_commands=spec.run_graph_commands or boolish(spec.inputs.get("run_graph_commands")),
    )
    return build_worldbuilding_crew(world_spec)


def build_setup_recipe(spec: RecipeCreateSpec) -> tuple[CrewConfig, dict[str, WorkerConfig], list[str]]:
    root = Path(spec.workspace).resolve()
    if not (spec.requirement or spec.story_thread or spec.coding_objective).strip():
        raise ValueError("requirement is required")
    kind = setup_kind_for(spec, str(spec.inputs.get("kind") or "story"))
    steps, workers, _handoff, protected = build_setup_stage(spec, kind, initialize_framework=True)
    crew = CrewConfig(
        name=f"Setup — {safe_part((spec.requirement or spec.theme or kind)[:48], 'Workspace')}",
        workspace=str(root),
        steps=steps,
        max_concurrency=spec.max_parallel,
        metadata={
            "recipe": "setup",
            "setup_kind": kind,
            "target_folder": spec.target_folder,
            "preserve_worker_workspaces": True,
        },
    )
    return crew, workers, protected


def coding_task_intro(spec: RecipeCreateSpec, target_rel: str) -> str:
    objective = (spec.coding_objective or spec.requirement).strip()
    setup_note = (
        "Read `CrewSetup/Handoff.md` through the read-only workspace root if it is available, but write only inside the target folder."
        if spec.include_setup
        else "There is no setup handoff; infer missing conventions conservatively and record assumptions."
    )
    return f"""
CODING CREW CONTEXT
- Target folder: `{target_rel or '.'}` within workspace `{spec.workspace}`.
- Your writable workspace is the target folder. You may read the enclosing workspace read-only, but write only inside the target folder.
- Objective: {objective}
- {setup_note}
- Write coordination artifacts under `Crew/Coding/`; implementation files may be written where the plan requires inside the target folder.
""".strip()


def build_coding_recipe(spec: RecipeCreateSpec) -> tuple[CrewConfig, dict[str, WorkerConfig], list[str]]:
    root = Path(spec.workspace).resolve()
    objective = (spec.coding_objective or spec.requirement).strip()
    if not objective:
        raise ValueError("coding objective is required")
    if spec.target_folder.strip():
        raw_target = spec.target_folder.strip()
        target_path = Path(raw_target)
        if target_path.is_absolute():
            try:
                raw_target = str(target_path.resolve().relative_to(root))
            except ValueError as e:
                raise ValueError("target folder must stay inside the selected workspace") from e
        target_rel = clean_relative_folder(raw_target, "")
    else:
        target_rel = ""
    target_abs = str((root / target_rel).resolve()) if target_rel else str(root)
    reference_root = str(root)
    model = (spec.model or spec.architect_model).strip()
    workers: dict[str, WorkerConfig] = {}
    steps: list[CrewStep] = []
    dependencies: list[str] = []
    protected: list[str] = []

    if spec.include_setup:
        setup_steps, setup_workers, handoff_key, setup_protected = build_setup_stage(spec, "coding", initialize_framework=True)
        steps.extend(setup_steps)
        workers.update(setup_workers)
        dependencies = [handoff_key]
        protected.extend(setup_protected)

    artifact_prefix = "Crew/Coding"
    def rel_artifact(path: str) -> str:
        return f"{target_rel}/{path}" if target_rel else path

    context = coding_task_intro(spec, target_rel)
    survey = f"""
{context}

You are the Codebase Archaeologist. Survey the target folder before changing anything. Use list_folder and read_file to identify structure, languages, frameworks, existing tests, entry points, risks and relevant files. Write `Crew/Coding/01 - Codebase Survey.md` with sections `## Inventory`, `## Relevant files`, `## Constraints`, `## Unknowns`, and `## Recommended next step`. Do not modify production files.
""".strip()
    survey_reads = ["CrewSetup/Handoff.md"] if spec.include_setup else []
    workers["survey"] = make_recipe_worker(
        "Codebase Archaeologist",
        survey,
        model,
        [deliverable(f"{artifact_prefix}/01 - Codebase Survey.md", 500, ["## Inventory", "## Relevant files"])],
        40,
        0.25,
        reference_root,
        required_reads=survey_reads,
    )
    steps.append(CrewStep(key="survey", name="Survey codebase", depends_on=dependencies))

    plan = f"""
{context}

You are the Implementation Planner. Read `Crew/Coding/01 - Codebase Survey.md` and produce `Crew/Coding/02 - Implementation Plan.md` with sections `## Objective restatement`, `## Files to change`, `## Stepwise plan`, `## Verification plan`, `## Risks`. Keep the plan small, concrete and reversible. Do not implement yet.
""".strip()
    workers["plan"] = make_recipe_worker(
        "Implementation Planner",
        plan,
        model,
        [deliverable(f"{artifact_prefix}/02 - Implementation Plan.md", 450, ["## Files to change", "## Verification plan"])],
        35,
        0.3,
        reference_root,
        required_reads=[f"{artifact_prefix}/01 - Codebase Survey.md"],
    )
    steps.append(CrewStep(key="plan", name="Plan implementation", depends_on=["survey"]))

    implement = f"""
{context}

You are the Implementer. Read the survey and implementation plan, then make the planned code changes inside the target folder. Also write `Crew/Coding/03 - Implementation Notes.md` with sections `## Changes made`, `## Files touched`, `## Deviations`, and `## Follow-up risks`. If the plan is impossible, make the smallest safe diagnostic change and explain why. Do not write outside the target folder.
""".strip()
    workers["implement"] = make_recipe_worker(
        "Implementer",
        implement,
        model,
        [deliverable(f"{artifact_prefix}/03 - Implementation Notes.md", 400, ["## Changes made", "## Files touched"])],
        65,
        0.45,
        reference_root,
        required_reads=[f"{artifact_prefix}/01 - Codebase Survey.md", f"{artifact_prefix}/02 - Implementation Plan.md"],
    )
    steps.append(CrewStep(key="implement", name="Implement changes", depends_on=["plan"]))

    test_instruction = (
        f"Run this verification command with the shell tool exactly once if possible: `{spec.test_command}`. Record its output and exit status."
        if spec.test_command.strip()
        else "No test command was supplied. Verify by reading the changed files and checking the plan's acceptance criteria."
    )
    verify = f"""
{context}

You are the Verification Runner. Read the implementation notes and inspect or execute the result. {test_instruction} Write `Crew/Coding/04 - Verification Report.md` with sections `## Commands or checks`, `## Evidence`, `## Failures`, and `## Verdict`. Use exact evidence, not assumptions.
""".strip()
    workers["verify"] = make_recipe_worker(
        "Verification Runner",
        verify,
        model,
        [deliverable(f"{artifact_prefix}/04 - Verification Report.md", 400, ["## Evidence", "## Verdict"])],
        45,
        0.2,
        reference_root,
        required_reads=[f"{artifact_prefix}/03 - Implementation Notes.md"],
        allow_shell=bool(spec.test_command.strip()),
    )
    steps.append(CrewStep(key="verify", name="Verify changes", depends_on=["implement"]))

    review = f"""
{context}

You are the Coding Reviewer. Read the survey, plan, implementation notes and verification report. Write `Crew/Coding/05 - Final Review.md` with sections `## Verdict`, `## Correctness`, `## Security and safety`, `## Maintainability`, `## Required fixes`, and `## Handoff`. Be strict; do not approve unverified claims.
""".strip()
    workers["review"] = make_recipe_worker(
        "Coding Reviewer",
        review,
        model,
        [deliverable(f"{artifact_prefix}/05 - Final Review.md", 450, ["## Verdict", "## Required fixes"])],
        40,
        0.25,
        reference_root,
        required_reads=[
            f"{artifact_prefix}/01 - Codebase Survey.md",
            f"{artifact_prefix}/02 - Implementation Plan.md",
            f"{artifact_prefix}/03 - Implementation Notes.md",
            f"{artifact_prefix}/04 - Verification Report.md",
        ],
    )
    steps.append(CrewStep(key="review", name="Review implementation", depends_on=["verify"]))

    for artifact in [
        f"{artifact_prefix}/01 - Codebase Survey.md",
        f"{artifact_prefix}/02 - Implementation Plan.md",
        f"{artifact_prefix}/03 - Implementation Notes.md",
        f"{artifact_prefix}/04 - Verification Report.md",
        f"{artifact_prefix}/05 - Final Review.md",
    ]:
        protected.append(rel_artifact(artifact))

    crew = CrewConfig(
        name=f"Coding — {safe_part(objective[:48], 'Objective')}",
        workspace=target_abs,
        steps=steps,
        max_concurrency=spec.max_parallel,
        metadata={
            "recipe": "coding",
            "target_folder": target_rel,
            "test_command": spec.test_command,
            "setup_included": spec.include_setup,
            "preserve_worker_workspaces": True,
        },
    )
    return crew, workers, protected


def apply_manifest_defaults(spec: RecipeCreateSpec) -> RecipeCreateSpec:
    manifest = manifest_for(spec.workspace, spec.recipe)
    if not manifest:
        return spec
    config = manifest.get("config") if isinstance(manifest.get("config"), dict) else manifest
    merged = dict(spec.inputs)
    merged.setdefault("kind", manifest.get("kind") or spec.recipe)
    for key in ("council_mode", "council_members", "pipeline", "run_graph_commands"):
        if key in config and key not in merged:
            merged[key] = config[key]
    data = spec.model_dump()
    data["inputs"] = merged
    if isinstance(config.get("council_mode"), str) and not spec.inputs.get("council_mode_explicit"):
        data["council_mode"] = config["council_mode"]
    return RecipeCreateSpec(**data)


def build_recipe(spec: RecipeCreateSpec) -> tuple[CrewConfig, dict[str, WorkerConfig], list[str]]:
    spec = apply_manifest_defaults(spec)
    kind = str(spec.inputs.get("kind") or spec.recipe).lower()
    if kind == "story" or spec.recipe == "story":
        crew, workers, protected = build_story_recipe(spec)
    elif kind == "setup" or spec.recipe == "setup":
        crew, workers, protected = build_setup_recipe(spec)
    elif kind == "coding" or spec.recipe == "coding":
        crew, workers, protected = build_coding_recipe(spec)
    elif kind == "worldbuilding" or spec.recipe == "worldbuilding":
        crew, workers, protected = build_worldbuilding_recipe(spec)
    else:
        raise ValueError(f"unknown crew recipe: {spec.recipe}")
    if spec.thinking:
        for worker in workers.values():
            worker.thinking = True
    if spec.thinking_level.strip():
        for worker in workers.values():
            worker.thinking_level = spec.thinking_level.strip().lower()
    crew.metadata["thinking"] = spec.thinking
    if spec.thinking_level.strip():
        crew.metadata["thinking_level"] = spec.thinking_level.strip().lower()
    return crew, workers, protected
