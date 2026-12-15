# Worker Studio

A lightweight, **docker-free** web interface for running AutoGPT-style autonomous
workers on your local **Ollama** models. No Docker, no Postgres, no Redis, no cloud
account — one Python process and your browser.

![how it works](https://img.shields.io/badge/stack-python%20%2B%20ollama-blue)

## What it does

- **Create workers for any task** — each worker is an autonomous agent loop with its
  own sandboxed workspace folder, powered by any model in your `ollama list`.
- **Live console** — watch the model think, act, call tools and finish, streamed
  token-by-token over websockets.
- **Workspace files panel** — every file the worker creates, one click to inspect.
- **Multiple workers in parallel** — run as many as your GPU/CPU can handle; each is
  an independent async task in one server process.
- **Coordinated crews** — group workers into a dependency graph and press one
  Start button. Built-in recipes cover story production (architect → writer →
  Council reviewers → editor → continuity), worldbuilding (parallel canon
  specialists → consistency review → world bible → knowledge-graph curation),
  workspace setup, and small coding tasks, handing off through markdown files.
- **Required deliverables** — workers can be given files they must produce; the
  finish tool rejects completion until those files exist and satisfy size/content checks.
- **Models without native tool calling** (e.g. gemma3) are supported through a
  text-protocol fallback automatically.
- **Opt-in capabilities per worker**: shell commands, web access, asking you
  questions mid-task. File access inside the workspace is always on.

## Requirements

- Python 3.11+ (developed on 3.14)
- [Ollama](https://ollama.com) running locally (`ollama serve`) with at least one model
- No Docker. No database. No other services.

## Run

```bash
pip install -r requirements.txt
python run.py
```

Then open http://127.0.0.1:8788 — the browser opens automatically unless `--no-browser`.

Options:

```
python run.py --port 8788 --host 127.0.0.1 --ollama http://localhost:11434
```

## Using it

1. Click **+ New**. Pick a model, describe the task in plain language.
   The model picker shows whether each model supports native tool calling.
2. **Open a workspace to work on** — click *Open folder…* in the worker form to
   browse your machine in a folder picker (drives → folders, with new-folder
   creation), or type a path. Leave it empty for an auto-created sandbox under
   `workspaces/`. Workers on real folders read and write *those* files — point
   them at projects, note collections, datasets, anything.
3. Press **▶ Start**. Watch the console: thinking (dim), assistant messages,
   tool calls (click to expand arguments/results), completion banner.
4. Send guidance mid-run from the input bar. If the worker uses `ask_user`,
   the input bar becomes your answer field.
5. Inspect produced files in the right-hand panel — or press **⇱ Open** there to
   open the workspace folder itself in your OS file manager.

### Worldbuilding crews

Choose **Worldbuilding Crew** in the crew modal and describe the world you want.
The recipe uses parallel canon specialists (cosmology, society, history, and
power/systems), a consistency reviewer, an editor, and then knowledge-graph
curators. Its principal outputs are `World Bible.md`, curated canon files under
`Canon/`, and graph tables or QA reports under `Graph/` inside the target world
folder.

When the workspace already contains a conventional `Knowledge Base/` with an
`Ontology/` layout, the graph stage instead curates the existing entity,
relationship, chronology, and bibliography tables without touching generated
blocks. Enable **Run ontology build/validation when available** only if you want
the final QA worker to run `Knowledge Base/Tools/build_ontology.py` and
`validate_ontology.py`; that intentionally enables shell access for the QA
worker alone.

### Guidance on model choice

Recommended models for a 16 GB GPU (measured on an RTX 5060 Ti, all native
tool-calling, all 100% GPU-resident):

- **`mimo-v2.6:9b`** (~70 tok/s) — best general worker model: fast, agentic,
  reliable multi-step tool use. Default for single workers and coding crews.
- **`bonsai-2:27b`** (~42 tok/s) — strongest reasoning that fits in 16 GB
  (ternary-compressed Qwen3.8-27B). Default for architect/council/editor/
  continuity crew roles. Experimental compression: verify output quality for
  long-form creative work before trusting it there.
- **`gemma4:12b-it-qat`** (~51 tok/s) — best creative/prose quality per GB.
  Default for writer roles.
- Older `qwen3:8b` / `gemma3:12b` still work; the crew modal falls back to them
  (and to custom `ia-*` models) when the newer ones are not installed.

### Story Crew role models

`modelfiles/` contains five role-specialized custom models layered over the
recommended bases (they share weight blobs, so they cost no extra disk):

| model | base | role |
|---|---|---|
| `story-architect` | `bonsai-2:27b` | plotting, outlines, causal structure |
| `story-writer` | `gemma4:12b-it-qat` | scene-level prose drafts (+ repeat penalty) |
| `story-council` | `bonsai-2:27b` | strict evidence-based review personas |
| `story-editor` | `bonsai-2:27b` | directive-driven revision (+ repeat penalty) |
| `story-continuity` | `bonsai-2:27b` | canon consistency auditing |

Create them with:

```bash
python modelfiles/create_models.py
```

The crew modal prefers them automatically per role when present. Two mechanics
worth knowing:

- **Baked SYSTEM personas reach the model inside Worker Studio.** The manager
  fetches each model's Modelfile SYSTEM via `/api/show` (cached 60 s) and merges
  it into the harness system prompt as a `MODEL PERSONA` section — harness
  operational rules still take precedence for tools and files, the persona
  governs voice and craft. (Ollama itself would otherwise discard the baked
  SYSTEM whenever a request carries its own system message, which the agent
  loop always does — verified behavior.)
- **Sampling parameters are a per-worker override surface.** The harness always
  sends `temperature` and `num_ctx`; `top_p`, `top_k`, `min_p`, `repeat_penalty`,
  `presence_penalty` and `seed` are sent only when set on the worker config
  (worker modal → "Sampling overrides"; blank = the Modelfile's tuned value
  applies). The novel crew pins `repeat_penalty: 1.05` on the writer/editor
  roles regardless of base model — repetition is the observed prose failure
  mode — while leaving structured-output roles (council/continuity/architect)
  unpinned, since repetition penalty degrades tables and exact-copy extraction.

Practical notes:

- Only one large model fits in VRAM at a time. Crew steps using different
  models cost a ~45 s reload at each switch — prefer few distinct models per crew.
- Models without `tools` capability fall back to a JSON-in-text protocol. It works,
  but smaller/weaker models may struggle; if a worker stalls with "model is not
  using tools", pick another model or rephrase the task.
- Thinking mode is off by default (faster, less noise in loops); enable per worker
  for harder reasoning tasks. Graded levels `low`/`medium`/`xhigh` are available
  in the worker and crew modals for qwen3.5-family models (bonsai-2, story-*
  except writer); boolean-thinking models (mimo) degrade a level to plain on.


### Series autopilot

The **+ Series** button creates a continuous story-production driver for an
existing work. Given a workspace, project and work title it loops:

1. **Arc genesis/overhaul** — before anything else (if the work has no series
   arc), then again every `arc_every` new chapters: the architect reads the
   manuscripts and consolidates the emerged canon into `Plan/00 - Series Arc.md`
   and the series Council packet, re-planning the road to the target chapter.
2. **Write batches** — chained continuation crews (planner, writer, council,
   editor, final council per chapter) producing `write_batch` chapters at a
   time toward the target.
3. **Interleaved refinement** — never two write batches back-to-back while any
   finished chapter scores at or below the target. The lowest-scoring chapter
   gets a refinement crew (analyst, editor, final council, continuity). There
   is no attempt cap: chapters stay in rotation until they pass or you stop
   the run. Refinement edits manuscripts in place, so chapters living in volume
   subfolders like `Chapters/Book One/` are revised where they are, with the
   prior text archived under `Draft/Revisions/` first.

**Knowledge graph curation** — when the workspace contains the standard
`Knowledge Base/` ontology, every write and refinement crew ends with a graph
curator step (after the continuity keeper): entities, evidence-backed
relationships and chronology rows from the finished manuscripts are curated
into `Knowledge Base/Ontology` following `Knowledge Base/AGENTS.md`. The
curator is jailed inside the ontology folder — it cannot touch manuscripts —
and never gets shell access; instead the harness itself runs
`build_ontology.py` and `validate_ontology.py` after the crew completes and
logs the results into the crew console. The curator reads the previous build's
`extraction-report.md`, so unresolved references get repaired self-healingly
in later passes. Disable per series with the knowledge-graph checkbox in the
creation form; crews in workspaces without a complete KB simply skip the step.

Once the target chapter exists, the loop keeps cycling refinement passes until
every chapter beats the target score, then finishes. Stopping is a first-class
control with two modes: **stop after current crew** (files stay coherent) or
**halt now** (fast, may leave a half-written draft). Series runs survive server
restarts: on boot the driver resumes and interrupted crews continue reusing
their already-validated steps. Three consecutive crew failures pause the run
for investigation instead of burning model time in a crash loop.

Every spawned crew appears in the normal crew list with full process logs; the
series view shows the scheduling decision log, per-chapter Council scores and
progress toward the target.

### Workspace file listings

Both the files panel and the worker's `list_folder` tool prune VCS internals
(`.git`, `.svn`, `.hg`) — opening a git repo as a workspace shows the project
files, not git's object store. Listings are ordered breadth-first so even very
large repos show their full top-level structure within the 1000-entry cap.

## Backends: Ollama vs Devin CLI

Each worker runs on one of two backends, chosen at creation:

**Ollama (default)** — free, private, offline. The harness runs its own agent loop
against your local Ollama models; file access is jailed to the workspace, and
shell/web/ask-user are per-worker opt-in toggles.

**Devin CLI** — uses the Devin CLI installed with Devin Desktop as a cloud-backed
agent (frontier models on your Devin account; metered). The harness spawns
`devin -p` as a subprocess in the worker's workspace and streams output live.
Follow-up messages continue the session via `--continue`.

Devin workers differ in important ways:

- **Not jailed.** Devin brings its own shell/file/web tools and can reach anything
  your user account can. On Windows there is no sandbox. The permission mode is
  the only control knob:
  - `bypass` (default) — fully autonomous, nothing is ever confirmed
  - `smart` — a fast model judges each action
  - `accept-edits` — file edits only; shell commands fail closed
- **Model** — the `swe` short name (default) resolves to the latest SWE-family
  model. Pin a version with any identifier from `devin models list`.
- **Auth required once** — run `devin auth login` in a terminal. The CLI lives at
  `%LOCALAPPDATA%` + `\Programs\Devin
esourcespp\extensions\windsurf\devinin\devin.exe`.
  The health endpoint and the worker form both warn until you are logged in.

## Launching from the taskbar

`install-shortcut.ps1` (already run once) creates **Worker Studio** shortcuts on
your Desktop and in the Start Menu. They launch via `pythonw.exe` — no console
window — starting the server in the background if needed and opening the UI in
your browser. Clicking again while it is running just opens the tab; the server
is singleton-guarded (named mutex + launch lock), so double-clicks never spawn
duplicates. To pin it: right-click the Desktop shortcut then **Pin to taskbar**
(Windows 11: right-click then **Show more options** first).

```
powershell -ExecutionPolicy Bypass -File install-shortcut.ps1   # re-create shortcuts
powershell -ExecutionPolicy Bypass -File stop-worker-studio.ps1 # stop the background server
```

Regenerate the icon with `python tools/make_icon.py`.

## Safety model

- File tools are **jailed** to the worker's workspace directory (symlink escapes
  and `..` traversal rejected) and sensitive names (`.env`, `*.key`, `*.pem`, …)
  are denied. This is verified by tests in `tests/test_jail.py`.
- When you open a **real folder** as a workspace, the jail widens to that whole
  folder — the worker can modify or delete anything inside it. Treat workers on
  real data like junior colleagues: review their work, keep backups or use
  version control.
- **Shell commands are dangerous**: a worker with shell access can run anything
  your user account can run. It is off by default; enable only when the task
  needs it.
- Deleting a worker never deletes its workspace files.

## How it interfaces with AutoGPT

This app is a standalone harness inside the AutoGPT repository. It borrows the
agent-loop concepts of the classic AutoGPT (`classic/`) — workspace sandboxing,
permission patterns, iterative tool-use loops — without resurrecting its
unsupported dependency stack, and without the platform's (`autogpt_platform/`)
Docker-bound infrastructure (Postgres/RabbitMQ/Redis). Workers talk to Ollama's
native API directly.

## Development

```bash
python -m pytest tests/          # unit + API tests (no Ollama needed)
python e2e_check.py            # end-to-end: real worker, real model (server must be running)
python e2e_ask.py              # end-to-end: ask_user interactive flow
python e2e_workspace.py        # end-to-end: worker on a user-opened workspace folder
python e2e_crew.py             # end-to-end: one-click coordinated worker crew
python e2e_worldbuilding.py    # end-to-end: worldbuilding canon + graph outputs
# all e2e scripts default to mimo-v2.6:9b and accept a model override argument
```

Layout:

```
worker_ui/
  run.py                 launcher
  worker_ui/             python package
    server.py            FastAPI REST + websocket + static hosting
    worker.py            the agent loop
    manager.py           worker lifecycle + event bus
    novel_crew.py        novel/story crew template
    worldbuilding_crew.py worldbuilding crew template
    recipes.py           recipe catalog and crew construction
    ollama.py            async Ollama client (streaming, tools, thinking)
    permissions.py       workspace jail
    store.py             JSON persistence, no database
    tools/               file / shell / web / interactive tools
    static/              the SPA (vanilla JS, no build step)
  tests/                 pytest suite
  data/                  runtime: worker configs + event logs (gitignored)
  workspaces/            runtime: worker workspaces (gitignored)
```
