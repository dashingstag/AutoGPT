# Worker Studio — agent reference

Local-machine facts and verified findings for agents working in this project.
Established 2026-12-03; re-verify anything time-sensitive (model availability,
Ollama behavior) before relying on it.

## Host machine constraints

- **GPU**: NVIDIA RTX 5060 Ti, 16 GB VRAM (~448 GB/s bandwidth — decode speed is bandwidth-bound)
- **RAM**: 32 GB, often nearly full (browser/game/Devin); CPU-offload-style models are impractical
- **OS**: Windows 11; **Ollama**: 0.40.18+ at `C:\Users\dashi\AppData\Local\Programs\Ollama`
- **VRAM coexistence**: two ~7-10 GB models cannot stay resident together. A model
  switch costs a ~45 s cold reload. Prefer few distinct models per crew; sequential
  steps on the same model avoid swaps.
- The user's xianxia game loads `ia-storyteller` (9.6 GB at 12K ctx) on demand and
  competes for VRAM — expect eviction swapping if crews run while the game is active.

## Installed models — measured on this machine

| model | size | measured speed | notes |
|---|---|---|---|
| `mimo-v2.6:9b` | 6.6 GB | **~70 tok/s** | best worker/coding model; agentic fine-tune of Qwen3.5-9B |
| `gemma4:12b-it-qat` | 7.2 GB (10 GB resident @4K ctx) | **~51 tok/s** | best prose/general; has audio+vision+tools+thinking |
| `bonsai-2:27b` | 8.3 GB | **~42.5 tok/s** | strongest reasoning that fits; ternary Qwen3.8-27B, Q2_0 |
| `qwen3:8b`, `gemma3:12b` | 5.2/8.2 GB | — | legacy; gemma3 has NO native tools (text fallback) |
| `ia-*` (minor/npc/arbiter/god/storyteller) | — | — | user's game models; do NOT rebase or modify without asking — the live game depends on them |

All three new models: native `tools` + `thinking` + `vision`, 100% GPU-resident,
verified end-to-end through Worker Studio (`e2e_check.py` PASS, ~4 iterations).

**Bonsai-2 test results** (2026-12-03): native tool calling correct; multi-turn
tool loop correct (read→transform→write); strict JSON 3/3 schema-valid; xianxia
prose coherent at ~700 tokens. **Untested**: long-form degradation — independent
reviews report compression artifacts in fixed-format reliability, multilingual,
and creative writing at length. Treat as unproven for novel-length output until a
real crew run proves it.

## Ollama behavior — established by experiment, not guesswork

1. **A request-level system message fully overrides a Modelfile's baked SYSTEM**
   (tested: BANANA-persona model answered normally when a system message was sent).
   Worker Studio's agent loop ALWAYS sends its own system prompt. To keep the
   personas useful, the manager fetches each model's baked SYSTEM via `/api/show`
   (cached 60 s) and merges it into the harness system prompt as a `MODEL
   PERSONA` section (harness rules still win for tools/files). So personas DO
   reach the model inside Worker Studio today; in direct use (`ollama run`, API
   calls without a system message — e.g. the user's game) they apply natively.
2. **Sampling parameters**: the harness always sends `temperature` and
   `num_ctx`, so Modelfile temperature/num_ctx are overridden. Other PARAMETERs
   (`repeat_penalty`, `top_p`, `top_k`, `min_p`, `presence_penalty`, `seed`) are
   sent only when explicitly set on the worker config (`WorkerConfig.top_p`
   etc.) — unset fields stay absent, so Modelfile values apply. The worker
   modal exposes them under "Sampling overrides" (blank = model default).
3. **gemma4/bonsai/mimo use compiled-in renderers/parsers** (`RENDERER gemma4`,
   `PARSER gemma4`), not editable Go templates. Template-based prompt injection is
   impossible without breaking native tool calling — don't attempt it.
4. Custom models created `FROM` a base **inherit capabilities** (tools/thinking/
   vision) and share weight blobs — zero extra disk cost.
5. Ollama does expose MoE expert CPU offload (`num_cpu_moe`, merged mid-2026) but
   it's irrelevant here — nothing worth offloading fits in the RAM budget anyway.

## Consequences for role specialization in Worker Studio

- Modelfile personas reach the model inside crews through the manager's
  `/api/show` merge (see item 1 above). `WorkerConfig.system_prompt_extra` is
  still appended after the persona and can deepen or override it per worker.
  The crew builders in `novel_crew.py` rely on task prompts plus this persona
  chain rather than `system_prompt_extra`.
- Crew role specialization prompts live in `novel_crew.py` / `worldbuilding_crew.py`
  task prompts — edit those to change behavior, not the Modelfiles.

## Custom story-* model suite

`modelfiles/` — five role models (recreate with `python modelfiles/create_models.py`):

- `story-architect`, `story-council`, `story-editor`, `story-continuity` — FROM `bonsai-2:27b`
- `story-writer` — FROM `gemma4:12b-it-qat` (+ `repeat_penalty 1.05`)
- `story-editor` also carries `repeat_penalty 1.05` (long-prose roles)

Rationale: architect/council/editor/continuity are reasoning/precision roles
(bonsai); writer is the pure-prose role (gemma4). Keeping 4 of 5 roles on one base
minimizes VRAM swap reloads across sequential crew steps.

## Where model wiring lives in the app

- Model pickers populate dynamically from `/api/models` (Ollama `/api/tags`) — new
  pulled models appear automatically; no code change needed for visibility.
- Crew role **defaults**: `static/app.js` `fillCrewModelSelects()` — per-role
  preference chains through `pickModel([...])` (exact match on `name`/`name:latest`,
  else substring match). Order: story-* role model → bonsai-2 → mimo → ia-* → qwen3.
- New-worker preselect: `openWorkerModal()` prefers `mimo-v2.6`.
- `worker.py` `build_system_prompt()` constructs the harness system prompt;
  `resolve_tool_mode()` picks NATIVE vs TEXT by the model's `tools` capability.
- e2e scripts (`e2e_check.py`, `e2e_ask.py`, `e2e_crew.py`, `e2e_workspace.py`)
  default to `mimo-v2.6:9b` and take a model as first CLI arg. Server must be running.
- Unit/API tests: `python -m pytest tests/` — no Ollama needed.

## Verification workflow that works

```bash
python run.py                       # server on :8788 (or use the taskbar shortcut)
python e2e_check.py <model>         # multi-step file task through real harness
python -m pytest tests/ -x -q       # 91 passed 1 skipped as of 2026-12-03
node --check worker_ui/static/app.js  # after editing frontend JS (no build step)
```

## Series autopilot (added 2026-12-07)

`worker_ui/series.py` + manager driver + `/api/series` endpoints + sidebar UI.
Continuous loop: arc genesis/overhaul every `arc_every` chapters, write batches,
interleaved never-capped refinement of below-target chapters. Verified facts:

- Entry discovery is RECURSIVE (`continuation.final_entries` uses rglob) because
  real works organize manuscripts in volume subfolders (`Chapters/Book One/`).
  Refinement resolves each manuscript's real path and edits in place — never
  assume flat `Chapters/` layout.
- Chapter 0 (prologue) is a valid number: `NovelCrewSpec.entry_number` and
  `ContinueCrewBody.chapter` are `ge=0`. Beware `body.chapter or fallback`
  falsy-zero bugs — use explicit `is not None` checks.
- The harness requires `Plan/00 - Series Arc.md` and `Plan/Council Packet -
  Series.md` as unconditional reads in write crews; workers are MECHANICALLY
  blocked from writing until required reads complete, so a missing series arc
  permanently stalls writing. Series genesis therefore always runs first.
- Store converts status running→interrupted on boot; the driver resumes and
  restarts interrupted crews with deliverable reuse.

- Knowledge graph: story write/refine crews append a `graph_curator` step
  when the workspace has a complete standard KB (detected at build time —
  workspaces without one skip silently). The curator is jailed in
  `Knowledge Base/Ontology` with read-only root access; NO worker ever gets
  shell for graph work. The manager runs build/validate scripts itself after
  the crew completes (`kb_rebuild_root` crew metadata). Curation reports land
  in `crew-reports/` inside the ontology, matching the worldbuilding pattern.

## Open caveats

- Thinking effort levels are exposed: worker and crew modals offer
  off/on/low/medium/xhigh, and `WorkerConfig.thinking_level` propagates through
  recipes. Resolution (`worker.py resolve_think_param`): levels pass through
  only when the model's `/api/show` thinking descriptor advertises them —
  qwen3.5-family (bonsai-2, story-* except writer) advertises
  `[false, low, medium, xhigh]` (no `high`, verified 2026-12-04); boolean
  models (mimo `[false, true]`) degrade an unsupported level to plain `true`.
  `think=true` is accepted by qwen3.5 and coerced to its default (`medium`).
- Cold-load measurements are misleading (first-token timings include weight
  loading); always measure tok/s warm.
- Ollama was 0.40.18 at time of writing, one patch behind 0.40.19 — update before
  blaming the runtime for new-model incompatibilities.
