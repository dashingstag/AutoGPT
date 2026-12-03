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
  Start button. A built-in novel-writing crew follows the `Structure.md` convention
  of a Novel workspace: architect → writer → parallel Council reviewers → editor →
  continuity keeper, handing off through markdown files.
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

### Guidance on model choice

- `qwen3`-family models (incl. fine-tunes that advertise `tools`) use native tool
  calling — most reliable.
- Models without `tools` capability fall back to a JSON-in-text protocol. It works,
  but smaller/weaker models may struggle; if a worker stalls with "model is not
  using tools", pick another model or rephrase the task.
- Thinking mode is off by default (faster, less noise in loops); enable per worker
  for harder reasoning tasks.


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
python e2e_check.py qwen3:8b     # end-to-end: real worker, real model (server must be running)
python e2e_ask.py qwen3:8b       # end-to-end: ask_user interactive flow
python e2e_workspace.py qwen3:8b # end-to-end: worker on a user-opened workspace folder
python e2e_crew.py qwen3:8b      # end-to-end: one-click coordinated worker crew
```

Layout:

```
worker_ui/
  run.py                 launcher
  worker_ui/             python package
    server.py            FastAPI REST + websocket + static hosting
    worker.py            the agent loop
    manager.py           worker lifecycle + event bus
    ollama.py            async Ollama client (streaming, tools, thinking)
    permissions.py       workspace jail
    store.py             JSON persistence, no database
    tools/               file / shell / web / interactive tools
    static/              the SPA (vanilla JS, no build step)
  tests/                 pytest suite
  data/                  runtime: worker configs + event logs (gitignored)
  workspaces/            runtime: worker workspaces (gitignored)
```
