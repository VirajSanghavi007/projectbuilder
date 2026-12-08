# ProjectBuilder Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local browser app that takes one DWG and one prompt and runs drawing, 3D model (Revit, plus .glb/.obj/.dae), BIPV
components, sun path and generation, and costing. A Claude API agent drives the existing tools at each step, and a human
review gate follows every step, where the reviewer can approve or send a fix prompt. Fixes are saved as lessons.

**Architecture:** A Python package `projectbuilder/` with a FastAPI server bound to 127.0.0.1 and one static page
(three.js viewer). Each pipeline step is a module with its own brief, tools, checks and gate view. One agent loop
(Messages API, manual tool-use loop) runs a step with that step's tools. Project state lives in `projects/<name>/state.json`.
Lessons live in `lessons/lessons.json`. The fix agent can also edit scripts, but only through a git-backed `CodeEdit`
session, which keeps an edit only if the full test suite passes.

**Tech Stack:** Python 3.11 (global uv venv), FastAPI + uvicorn, `anthropic` SDK (model `claude-opus-5-5`), ezdxf + shapely
(existing), pvlib + httpx (PVGIS), trimesh + pycollada (exports), openpyxl (costing), three.js from a pinned CDN import
map, pytest + pytest-xdist.

**Spec:** `docs/specs/2026-12-08-projectbuilder-design.md`

## Global Constraints

- Install with `uv pip install --python C:\Users\Viraj\venv\Scripts\python.exe <pkg>` and add each package to `C:\Users\Viraj\venv-requirements\requirements.in`. Never use plain pip.
- Server listens on `127.0.0.1` only. No login and no cloud. The only outbound calls are the Claude API and PVGIS.
- LLM: `anthropic.Anthropic()` (credentials from `ant auth login` or `ANTHROPIC_API_KEY`, never written to any file), model `claude-opus-5-5`, `thinking={"type": "adaptive"}`, `output_config={"effort": "high"}`, streaming with `.get_final_message()`, `max_tokens=64000`, top-level `cache_control={"type": "ephemeral"}`, `betas=["server-side-fallback-2026-07-01"]`, `fallbacks="default"`. No forced `tool_choice` (it returns 400 on this model). Use `auto`, and set `strict: true` on every tool.
- The LLM never produces geometry: coordinates, areas, layouts and levels come only from tools that read the DWG. Numbers the agent proposes go through validated setter tools.
- Every step checks its own output before its gate (counts > 0, files exist, readback matches).
- pyRevit: `C:\Program Files\pyRevit-Master\bin\pyrevit.exe`, Revit `2027`, an absolute script path, a temp seed copy (never the project's own `.rvt`), and one Revit job at a time.
- Seed lessons and step briefs say "never invent geometry"; existing tests stay green (`python -m pytest -n 20` from the repo root).
- Fix agent: may write in `tools/`, `dynamo/`, `projectbuilder/`, and new files under `tests/`. It may never write an existing file under `tests/`, or anything under `data/`, `revit/`, `projects/`, `lessons/` or `corrections/`. Each fix prompt gets at most 3 attempts.
- Output text never contains em dashes (U+2014).
- Every new module gets unit, smoke and integration tests (integration tests are gated by the `anthropic_available`, `accoreconsole_available` and `revit_available` fixtures), followed by a mutation check with `~/.claude/scripts/mutate.py`.

## Review Focus

1. **Drawing with only roofs, or only walls.** Step 1 reports `has = {"roofs": bool, "walls": bool}`. Step 2 builds only what exists. Step 3 imports only components whose hosts exist and rejects the rest with a reason. Pinned in Tasks 5 and 9.
2. **No API credentials or no network.** `/api/health` reports it, and a step goes to `failed` with a readable message instead of a crash. Pinned in Tasks 3 and 12.
3. **pyRevit run that silently does nothing** (no result JSON, or no `"done": true`). This raises `RevitRunError`, the step fails, and the log path is shown. Pinned in Task 7.
4. **Fix agent writing an existing test or a file outside the editable folders.** The tool returns an error and nothing is written. Pinned in Task 4.
5. **App closed mid-step.** On open, a step still marked `running` becomes `failed` with "interrupted, press Re-run", never stuck. Pinned in Tasks 1 and 12.
6. **PVGIS unreachable.** The clear-sky estimate is used, and every row says `source: "clear-sky estimate"`. Pinned in Task 10.

---

### Task 0: Repo, dependencies, package skeleton

**Files:**
- Create: `.gitignore`, `projectbuilder/__init__.py`, `tests/projectbuilder/__init__.py`, `tests/projectbuilder/conftest.py`
- Modify: `tests/conftest.py` (add `revit_available`, `anthropic_available` fixtures)

- [ ] **Step 1:** Run `git init` in `C:\Storage\Projects\Internship\workflow`. The `.gitignore` lists `/projects/`, `/lessons/`, `/data/`, `/revit/`, `/corrections/`, `*.rvt`, `*.dwg`, `__pycache__/`, `.pytest_cache/`. Lessons and corrections are data: a code revert must never touch them.
- [ ] **Step 2:** Install `fastapi uvicorn anthropic pvlib httpx trimesh pycollada python-multipart win11toast` with uv and add them to `requirements.in`.
- [ ] **Step 3:** Add the fixtures. `revit_available` skips unless `pyrevit.exe` exists. `anthropic_available` skips unless `ant auth status` shows an active credential or `ANTHROPIC_API_KEY` is set. Integration tests that call the API also need `PB_LIVE=1`, because they cost money.
- [ ] **Step 4:** Run `python -m pytest -n 20 -q`. Expected: 336 passed, 1 skipped (baseline unchanged).
- [ ] **Step 5:** Commit "chore: git repo and ProjectBuilder skeleton".

### Task 1: Project folder and state

**Files:** Create `projectbuilder/project.py`. Test: `tests/projectbuilder/test_project.py`

**Interfaces:**
- Produces: `STEPS = ("drawing", "model", "bipv", "sun", "costing")`. The statuses are `"pending" | "running" | "waiting_human" | "at_gate" | "approved" | "stale" | "failed"`.
- `class Project` with:
  - `create(projects_dir: Path, name: str, dwg: Path, prompt: str) -> Project`, which copies the DWG to `input/` and writes `input/prompt.md`
  - `open(root: Path) -> Project`
  - `.root`, `.name`, `.state: dict`, `.save()` (atomic: temp file plus `os.replace`)
  - `.step_dir(step) -> Path`
  - `.set_status(step, status, **info)`
  - `.mark_stale_after(step)`
  - `.current_step() -> str | None` (the first step that is not approved)
  - `.log_event(step, kind: str, data: dict)` (appends to `log/<step>.jsonl`)
  - `.params: dict` (alias of `state["params"]`)
- `state.json` holds keys `name`, `created`, `dwg`, `prompt`, `params`, and `steps` (per step: `status`, `summary`, `problems`, `gate`, `question`, `lessons_used`, `proposed_lesson`, `runs`).

- [ ] **Step 1: Failing tests.**
  - `test_create_copies_input_and_writes_pending_steps`: all five steps are `pending`, and `input/prompt.md` equals the prompt.
  - `test_state_round_trips_after_open`.
  - `test_current_step_is_first_not_approved`.
  - `test_mark_stale_after_model_marks_bipv_sun_costing_only`: approved `drawing` stays approved, and the later steps become `stale`.
  - `test_open_turns_running_into_failed_interrupted`: the problems list contains `"interrupted, press Re-run"`.
  - `test_name_with_path_chars_rejected`: `"../x"` raises `ValueError`.
- [ ] **Step 2:** Run `python -m pytest tests/projectbuilder/test_project.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit.

### Task 2: Lessons store, seed lessons, corrections link

**Files:** Create `projectbuilder/lessons.py` and `projectbuilder/prompts/seed_lessons.json`. Modify `tools/corrections.py` (add `add_correction`). Test: `tests/projectbuilder/test_lessons.py`, plus `tests/test_corrections.py` for the new function.

**Interfaces:**
- `@dataclass Lesson` with fields `id`, `rule`, `step`, `scope` (`"surface" | "project" | "all"`), `project | None`, `surface | None`, `created` (ISO), `source`, `kind` (`"lesson" | "failed_attempt"`), `setting: dict | None` (`{"key", "value", "roof"}`), `used: int`, `retired: bool`.
- `class LessonStore(path: Path)` with:
  - `add(rule, step, scope, project=None, surface=None, source="", setting=None, kind="lesson") -> Lesson`
  - `match(step, project) -> list[Lesson]`: unretired lessons of this step or of step `"*"`, whose scope is `all`, or whose project equals `project`. Ordered by scope rank (surface 3, project 2, all 1) and then by newest first.
  - `conflicts(lessons) -> list[tuple[Lesson, Lesson]]`: pairs with the same `setting.key` and the same roof but different values.
  - `prompt_block(step, project, budget_tokens=4000) -> tuple[str, list[str]]`: newest first until `len(text) / 4` reaches the budget. Failed attempts are listed under the heading "Tried before and failed". Bumps `used` for each lesson it includes.
  - `record_failure(step, project, fix_prompt, diff, test_output) -> Lesson`
  - `update(id, **fields)`
  - `retire(id)`
  - `ensure_seeded(seed_path)`, which adds the seed lessons only once (by seed id).
- `corrections.add_correction(path, project, roof, setting, value, applies_to, reason, reviewer="ProjectBuilder", when=None) -> None` writes one reviewer row. It is called by `LessonStore.add` when `setting` is given and `setting["key"] in corrections.SETTINGS`.

The seed lessons come from `HANDOFF.md` and `dynamo/README.md`, one rule each, scope `all`:
- roofs are thin planes at the full pitch, not thick slabs
- the pyRevit script path must be absolute
- never use the project's own `.rvt` as the seed
- duplicate only basic one-layer types, and reuse a type whose name already exists
- delete a rejected duplicate type
- unpin the DWG link before moving it
- call `Regenerate` before reading `Wall.Orientation`
- every transaction gets a failures preprocessor
- stone drawn over wall hatches is a duplicate
- drain direction comes from the sections; ask if they are missing
- cladding is not in the DWG; ask its thickness
- never invent geometry
- walls outside a roof stop at the wall-top level, and walls under a roof stop at the roof underside
- R4-style roofs with no pitch are skipped and reported
- exported plan PNGs fit the whole sheet, so crop to the building

- [ ] **Step 1: Failing tests.**
  - `test_match_orders_surface_project_all_then_newest`
  - `test_match_excludes_other_projects_and_retired`
  - `test_prompt_block_respects_budget_and_lists_failed_attempts_separately`
  - `test_conflict_same_setting_key_different_value`
  - `test_setting_lesson_writes_corrections_row` (on a temp workbook, the row's `Correct value` is 15 and `Applies to` is `this project`)
  - `test_ensure_seeded_is_idempotent`
  - `test_seed_lessons_contain_no_em_dash`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run, plus `tests/test_corrections.py`. Expected: PASS.
- [ ] **Step 5:** Commit.

### Task 3: Agent loop

**Files:** Create `projectbuilder/agent.py` and `projectbuilder/prompts/system.md`. Test: `tests/projectbuilder/test_agent.py` (contains `FakeClient`).

**Interfaces:**
- `@dataclass Tool` with fields `name`, `description`, `input_schema: dict`, `fn: Callable[[dict], dict | str]`. On construction, `__post_init__` checks that the schema has `additionalProperties: false` and that every property is in `required`, then raises `ValueError` if not (strict mode needs both).
- `@dataclass AgentResult` with fields `status: "finished" | "asked" | "failed"`, `summary: str`, `question: str | None`, `messages: list`.
- `run_agent(client, system: str, messages: list, tools: list[Tool], on_event: Callable[[str, dict], None], model: str = MODEL, max_turns: int = 40) -> AgentResult`
- `resume_agent(client, system, messages, tools, answer: str, on_event, ...) -> AgentResult`, which answers the pending `ask_human` call with a `tool_result`.
- The agent always gets two built-in tools besides the step's own. `finish_step {summary}` ends the run with `finished`. `ask_human {question}` ends it with `asked` and leaves the `tool_use` pending in `messages`.
- The request goes through `client.beta.messages.stream(**kwargs).get_final_message()` with the kwargs from Global Constraints. The system prompt is sent as `[{"type": "text", "text": system}]`.
- Loop rules:
  - Several `tool_use` blocks in one turn are all executed, and all their results go back in one user message.
  - An exception from a tool becomes `{"type": "tool_result", "is_error": true, "content": str(e)}`.
  - `stop_reason == "refusal"` or `"max_tokens"` returns `failed` with the reason.
  - `end_turn` without `finish_step` gets one reminder message ("Call finish_step when done, or ask_human"). A second one fails.
  - `anthropic.APIConnectionError` and `anthropic.AuthenticationError` return `failed` with "Claude API not reachable" or "no Claude API credentials".
  - `on_event("tool", {...})` fires before every tool call, and `on_event("text", ...)` fires for assistant text.

`prompts/system.md` (fixed, so it caches) states:
- the agent's role
- that the tools are the only source of numbers
- to ask the human for judgment calls (north, drain direction, cladding, unclear layers) instead of guessing
- to keep tool outputs short
- to call `finish_step` with a summary a reviewer can check
- that a step's brief and the lessons follow

- [ ] **Step 1: Failing tests,** using a `FakeClient` that serves scripted `Message`-like objects through `.beta.messages.stream(...)`.
  - `test_runs_tools_and_finishes`
  - `test_parallel_tool_results_in_one_user_message`
  - `test_tool_exception_becomes_is_error_result`
  - `test_ask_human_pauses_then_resume_answers_pending_call`
  - `test_refusal_returns_failed`
  - `test_end_turn_without_finish_gets_one_reminder_then_fails`
  - `test_auth_error_returns_readable_failure`
  - `test_request_kwargs_have_model_cache_fallback_no_forced_tool_choice`
  - `test_tool_schema_without_additional_properties_false_rejected`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Add integration test `test_live_agent_calls_echo_tool_and_finishes`. It is gated by `anthropic_available` and `PB_LIVE`, and uses a single echo tool.
- [ ] **Step 6:** Commit.

### Task 4: Code edit session (script fixes with revert)

**Files:** Create `projectbuilder/code_edit.py`. Test: `tests/projectbuilder/test_code_edit.py` (uses a temp git repo).

**Interfaces:**
- `EDITABLE = ("tools", "dynamo", "projectbuilder", "tests")`
- `@dataclass TestRun` with fields `passed: bool`, `output: str` (last 4000 characters)
- `run_full_suite(root: Path, timeout=1200) -> TestRun` runs `python -m pytest -n 20 -q -p no:cacheprovider` in `root`.
- `@dataclass EditOutcome` with fields `kept: bool`, `diff: str`, `test_output: str`, `commit: str | None`
- `class CodeEdit(root: Path, run_tests: Callable[[Path], TestRun] = run_full_suite)` with:
  - `start()`, which raises `RuntimeError("uncommitted changes in editable folders")` if `git status --porcelain -- EDITABLE` is not empty
  - `tools() -> list[Tool]`: `read_file {path}`, `list_files {folder}`, `write_file {path, content}`, `replace_in_file {path, old, new}` (old must occur once), `run_tests {selector}` (runs only that selector, for quick feedback)
  - `changed() -> bool`
  - `finish(message: str) -> EditOutcome`: runs the full suite. If it passes, it commits the editable folders with `git add` and `git commit -m message` and returns the commit hash. If it fails, it runs `git checkout -- <editable>` plus `git clean -fd -- <editable>`.
- Path rules, all relative to the root, with resolved paths checked to stay inside the root: the first part must be in `EDITABLE`, and any `tests/` path that already exists in HEAD is refused ("existing tests are read-only; add a new test file").

- [ ] **Step 1: Failing tests.**
  - `test_write_outside_editable_refused` (`data/x.json`, `../x.py`)
  - `test_overwrite_existing_test_refused_new_test_allowed`
  - `test_passing_suite_commits_and_reports_diff`
  - `test_failing_suite_restores_files_and_removes_new_files`
  - `test_start_refuses_dirty_tree`
  - `test_replace_in_file_requires_unique_old_text`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement with `subprocess.run(["git", ...], cwd=root)`.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit.

### Task 5: Make the drawing tools work for any project

**Files:** Modify `tools/arch_model.py`. Test: new file `tests/test_arch_params.py` (existing tests stay unchanged).

**Interfaces (defaults keep today's Maitri behaviour exactly):**
- `read_layers(dxf_path, box_=GROUND_BOX, layer_map: dict | None = None)`, where `box_=None` means the whole drawing. `layer_map` has keys `wall`, `glass` and `stone`, each a list of layer names. The default maps to `[WALL_LAYER]`, `[GLASS_LAYER]` and `[STONE_LAYER]`. The output keys stay `WALL_LAYER`, `GLASS_LAYER` and `STONE_LAYER`, so `build_model` doesn't change how it reads them.
- `place_roofs(roofs, slope_down=SLOPE_DOWN, eave=EAVE_MM, north_deg=0.0, offset=None)`, where `offset=None` uses today's Maitri shift and `(0, 0)` means the roofs are already in plan position.
- `build_model(layers, roofs_json, origin=ORIGIN, labels=None, params: dict | None = None)`. `params` may override `levels`, `eave`, `roof_thick`, `wall_top`, `slope_down`, `roof_offset` and `origin`. With no params the output is byte-identical to today's.
- `drawing_contents(layers: dict, roofs_json: dict) -> dict` returns `{"roofs": n, "walls": n, "glass": n, "stone": n, "has": {"roofs": bool, "walls": bool}}`.
- `roof_offset_fit(roofs_json, layers, candidates: list[tuple]) -> list[dict]`: for each candidate offset, the share of roof outline area that covers wall pieces. The agent uses it to pick an offset or ask.

- [ ] **Step 1: Failing tests.**
  - `test_defaults_reproduce_maitri_model` (rebuild from the committed inputs and compare to `data/clean/maitri_model.json`; skipped if the DXF is missing)
  - `test_roofs_only_model_has_roofs_no_walls`
  - `test_walls_only_model_has_walls_no_roofs_and_walls_stop_at_wall_top`
  - `test_box_none_reads_whole_drawing`
  - `test_layer_map_reads_custom_layer_names`
  - `test_params_override_eave_and_slope`
  - `test_roof_offset_fit_prefers_overlapping_candidate`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the full suite with `-n 20`. Expected: all pass, the old 336 included.
- [ ] **Step 5:** Commit.

### Task 6: Step 1, read and clean the drawing

**Files:** Create `projectbuilder/steps/__init__.py` (`StepContext`, `StepSpec` registry), `projectbuilder/steps/drawing.py` and `projectbuilder/prompts/drawing.md`. Test: `tests/projectbuilder/test_step_drawing.py`.

**Interfaces:**
- `@dataclass StepContext` with fields `project: Project`, `revit: RevitRunner | None`, `on_event`.
- `StepSpec` is a module-level object per step with:
  - `name` and `title`
  - `brief() -> str` (reads `prompts/<name>.md`)
  - `tools(ctx) -> list[Tool]`
  - `check(ctx) -> list[str]` (problems; an empty list means OK)
  - `gate(ctx) -> dict` (`{"summary", "metrics": dict, "images": [rel paths], "glb": rel path | None, "tables": [{"title", "columns", "rows"}], "notes": [str]}`)
- `SPECS: dict[str, StepSpec]` lives in `steps/__init__.py`.
- Drawing tools (outputs go in `step_dir("drawing")`):
  - `dwg_to_dxf {}`
  - `list_layers {}` (layer name, entity count, closed-polyline count, hatch count, three sample texts)
  - `read_labels {}` (level labels via `verify_maitri.level_labels`, slab labels, and the roof notes)
  - `set_params {params_json}` validates keys and types against `PARAM_SCHEMA`: `layer_map`, `roof_layers`, `levels{EGL, Slab top, Lintel, Roof eave}`, `north_deg`, `slope_down{roof_id: compass}`, `roof_offset[2] | null`, `ground_box[4] | null`, `clad{name, thickness} | null`, `site{lat, lon, tz}`, `components[list of kinds]`. It merges them into `project.params` and returns the rejected keys.
  - `clean_roofs {}`, which calls `clean_roof.run` with `north_deg` and `roof_layers`
  - `roof_offset_fit {}`
  - `build_model {}`, which calls the arch_model functions with params and writes `model.json`
  - `verify_drawing {}`, which runs `verify_maitri.check_dwg`
  - `render_plan {}`, which writes `plan.png` via `render_preview.render`
- `check`: `model.json` exists, at least one roof or wall exists, and the verify report has no "problems" entries the agent did not explain in its summary. In practice it returns `verify.problems`, and the gate shows them.
- The `drawing.md` brief says:
  - list layers and labels first
  - propose a layer map, then ask the human if any layer is unclear
  - read levels from the labels (TOC, B.O. SLAB, Roof angle, SLAB LVL), and use the defaults only when labels are missing, then say so
  - ask the north and drain direction per roof when the sections or notes don't give them
  - ask the cladding thickness only when walls exist
  - ask the site location if the prompt has none
  - report what the drawing contains

- [ ] **Step 1: Failing tests.** All use the tiny DXFs built in the tests, as `test_arch_model.py` does.
  - `test_set_params_rejects_unknown_and_bad_types`
  - `test_build_model_tool_writes_model_and_reports_has`
  - `test_check_flags_empty_drawing`
  - `test_gate_shows_counts_and_plan_png`
  - `test_brief_mentions_ask_for_drain_direction_and_never_invent`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Add integration test `test_drawing_tools_on_maitri_dwg` (needs `accoreconsole_available`). It runs the tools in sequence without the LLM using the Maitri params, and gets 4 roofs and 96 walls.
- [ ] **Step 6:** Commit.

### Task 7: Revit runner, step 2 (3D model) and exports

**Files:** Create `projectbuilder/revit_job.py`, `projectbuilder/export3d.py`, `projectbuilder/steps/model.py` and `projectbuilder/prompts/model.md`. Modify `dynamo/maitri_readback.py` (read `RVT` and `OUT` from globals when set, as well as the env vars). Test: `tests/projectbuilder/test_revit_job.py`, `test_export3d.py` and `test_step_model.py`.

**Interfaces:**
- `class RevitRunError(Exception)`
- `class RevitRunner(root: Path, pyrevit: Path = PYREVIT, revit: str = "2027", runner=subprocess.run)` has `run(script: Path, globals_: dict, result_json: Path, timeout=1200) -> dict`. It:
  - writes `entry_<uuid>.py` in the step dir (sets each global, then `exec`s the absolute script)
  - copies `revit/BIPV sample.rvt` to `%TEMP%\pb_seed_<uuid>.rvt`
  - runs `[pyrevit, "run", entry, seed, f"--revit={revit}"]` under a module-level `threading.Lock`
  - raises `RevitRunError` with the newest `PyRevitRunner_*.log` path when `result_json` is missing, older than the start, or lacks `"done": true`
- `export3d.model_scene(model: dict, panels: list[dict] = ()) -> trimesh.Scene`:
  - walls are oriented boxes along the centreline (thickness, length, top minus base)
  - slabs are extruded outlines 150 thick under the slab top
  - roofs are their outline lifted onto the roof plane via `arch_model.roof_underside` plus the thickness
  - glass is a thin box, and panels are boxes from `corners` plus `thickness`
  - everything is scaled mm to m and rotated Z-up to Y-up, with node names `wall_<i>`, `roof_<id>`, `panel_<id>` and materials by kind
- `export3d.export_all(model, panels, out_dir) -> dict[str, Path]` writes `model.glb`, `model.obj` and `model.dae`.
- Model step tools:
  - `build_revit {}`: `maitri_revit.py` with `MODEL`, `DWG`, `RTE`, `RVT=step_dir/model.rvt`, `RESULT=step_dir/build.json` and `CLAD`
  - `readback_revit {}`
  - `verify_revit {}`: `verify_maitri.check_revit`
  - `export_3d {}`
- `check`: `model.rvt` and `model.glb` exist, the build log has no failed steps, and the readback has 0 problems.
- The `model.md` brief says: run in that order; on a Revit error read the step log, change params and rebuild at most twice; when it is a code problem, finish and say so (only the fix agent edits scripts).

- [ ] **Step 1: Failing tests.**
  - `test_runner_writes_entry_with_absolute_script_and_globals` (fake `runner`)
  - `test_missing_result_raises_with_log_path`
  - `test_result_without_done_raises`
  - `test_never_uses_project_rvt_as_seed`
  - `test_scene_has_node_per_wall_roof_panel`
  - `test_roof_top_follows_pitch` (the z difference between the eave and the ridge equals `tan(8°) * depth`, within 1 mm)
  - `test_export_all_writes_three_files`
  - `test_model_check_fails_on_readback_problems`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Add integration test `test_build_and_readback_maitri_in_revit` (`revit_available`, run in the background, about 5 minutes). It gets 137 walls, 4 roofs and 0 readback problems.
- [ ] **Step 6:** Commit.

### Task 8: DROPPED (placement is done by Viraj's partner)

Viraj, 2026-12-08: his partner places the BIPV panels in the 2D preprocessing step, before the 3D model. So
ProjectBuilder has no placers, no `grid`, and no component catalog. Only `surfaces_from_model` survives; it moved
to Task 9, because the importer and the sun step (Task 10) need it.

### Task 9: Step 3, BIPV import onto the model, into Revit and the viewer

**Files:** Create `projectbuilder/bipv/__init__.py`, `projectbuilder/bipv/surfaces.py`, `projectbuilder/bipv/importer.py`,
`dynamo/components_core.py` (plain Python), `dynamo/components_revit.py` (pyRevit), `projectbuilder/steps/bipv.py` and
`projectbuilder/prompts/bipv.md`. The import format is documented in `docs/formats/bipv-components.md`. Test:
`tests/projectbuilder/test_surfaces.py`, `test_importer.py`, `test_components_core.py` and `test_step_bipv.py`.

**Interfaces:**
- `@dataclass Surface` with fields `id` (`roof:R1`, `wall:12`, `floor:F-R1`), `kind` (`"roof" | "wall" | "slab"`),
  `host_id`, `origin: (x, y, z)`, `u` and `v` (unit 3-vectors: `u` along the eave or the wall, `v` up the slope or the
  wall, or across the slab), `outline_uv`, `openings_uv`, `tilt_deg`, `azimuth_deg` (outward normal, 0 = N,
  clockwise, using `north_deg`), `area_m2` and `meta: dict` (wall base and top, slab level).
- `surfaces_from_model(model: dict, north_deg=0.0) -> list[Surface]`:
  - roofs use the roof's top plane
  - walls are outside walls only (`kind == "wall"` with an `outside` side), with the outward side from `"outside"`
    and openings from glass pieces lying on the wall line within the wall thickness
  - slabs are every floor (open terraces and floors under roofs alike; the importer decides what is hosted)
- `KINDS = ("roof_tiles", "spandrel", "facade", "railing", "floor", "fins", "louvers")` (the same names as step 1's
  `components` param). `HOST_KIND` maps `roof_tiles` to roof, `spandrel`, `facade`, `fins` and `louvers` to wall,
  `railing` and `floor` to slab.
- `importer.FORMAT = "projectbuilder-bipv/1"`. `importer.load(path, model, kinds=None, north_deg=0.0) -> ImportResult`
  with `panels: list[Panel]`, `rejected: list[{"id", "type", "reason"}]` and `notes: list[str]`. This is the **only**
  code that knows the file layout (Ruling, so the partner's real format replaces one module).
- `Panel` is a plain dict: `{"id", "kind", "host", "surface", "corners": [[x, y, z] x4], "thickness", "watt",
  "area_m2", "tilt_deg", "azimuth_deg", "name", "price_key", "placeholder", "orientation"}`, in model mm. Corners
  run counter-clockwise seen from the panel's active side, so the right-hand normal is the face that collects sun.
- `components_core.panel_profile(panel) -> tuple[list[(x, y, z)], (nx, ny, nz), float]` returns the base loop, the
  unit normal and the thickness, in feet (`/304.8`).
- `components_revit.py` uses the globals `RVT_IN`, `RVT_OUT`, `PANELS` (JSON path) and `RESULT`. It:
  - opens a temp copy of `RVT_IN`
  - deletes the elements whose Comments start with `BIPV-AUTO`
  - makes one DirectShape (Generic Models) per panel with `GeometryCreationUtilities.CreateExtrusionGeometry` (inputs
    as .NET `List`), with Comments `BIPV-AUTO <kind> <watt>W <surface>`
  - uses the same failures preprocessor pattern as `maitri_revit.py`
  - saves to `RVT_OUT` and writes `RESULT` with counts and `"done": true`
- BIPV step tools:
  - `list_surfaces {}` (count, area, tilt and azimuth per kind)
  - `list_inputs {}` (the `.json` files in `input/`)
  - `import_components {file}` (a file in `input/`; writes `panels.json` and `import.json` with rejected and notes)
  - `set_components {kinds}` (checked against `KINDS`; a kind whose host kind is not in the model is rejected)
  - `apply_revit {}` (step 2's `model.rvt` goes in, and `bipv.rvt` comes out)
  - `export_3d {}` (the glb with panels)
- `check`: at least one panel; every rejected component is a problem until the reviewer accepts the gate; with
  Revit available, `bipv.rvt` exists and the Revit count equals the panel count (without Revit, a note says so).
- `gate`: a table per kind and surface (count, area, kWp, placeholder flag), the rejected table, plus the glb.
- The `bipv.md` brief says: the partner placed the components, the step only imports them; never move, add or
  invent a panel; if no components file is in `input/`, ask the human to add one; use the kinds in the prompt
  (default: every kind in the file); report every rejected component with its reason.

- [ ] **Step 1: Failing tests.**
  - `test_roof_surface_tilt_and_azimuth_from_model`
  - `test_wall_surface_outward_normal_matches_outside_side`
  - `test_glass_on_wall_becomes_opening`
  - `test_import_roof_tile_lies_on_roof_top_plane` (within 0.5 mm)
  - `test_import_spandrel_on_outside_face_of_nearest_wall`
  - `test_import_fins_vertical_louvers_horizontal_wrong_orientation_rejected`
  - `test_import_unknown_host_and_far_geometry_rejected_with_reason`
  - `test_import_drawing_frame_subtracts_origin_and_applies_shift`
  - `test_import_kinds_filter_skips_with_note`
  - `test_import_walls_only_model_rejects_roof_tiles`
  - `test_profile_is_planar_and_normal_unit`
  - `test_profile_in_feet`
  - `test_set_components_rejects_kind_without_host`
  - `test_check_fails_when_revit_count_differs`
  - `test_gate_table_sums_kwp`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Add integration test `test_roof_tiles_into_maitri_rvt` (`revit_available`). It imports the R1 tiles
  (from `data/clean/R1 tiles.json`, converted to the import format by the test) and reads back as many DirectShapes.
- [ ] **Step 6:** Commit.

### Task 10: Step 4, sun path and generation

**Files:** Create `projectbuilder/sun.py`, `projectbuilder/steps/sun.py` and `projectbuilder/prompts/sun.md`. Test: `tests/projectbuilder/test_sun.py`.

**Interfaces:**
- `sun_path(lat, lon, tz: str, year=2026) -> dict` returns `{"days": {"Mar 21": [...], "Jun 21": [...], "Sep 21": [...], "Dec 21": [...]}, "hours": {"06": [...], ...}}`. Each point is `{"t": ISO, "az": deg from N clockwise, "el": deg}`, with only points where `el > 0`. Built with `pvlib.solarposition.get_solarposition` every 15 min for the days, and on the 21st of each month for the hour curves.
- `pvgis_yield(lat, lon, tilt, azimuth, kwp, loss=14.0, get=httpx.get) -> dict` returns `{"kwh_year", "monthly": [12], "source": "PVGIS"}`. It calls `https://re.jrc.ec.europa.eu/api/v5_3/PVcalc` with `lat`, `lon`, `peakpower=kwp`, `loss`, `angle=tilt`, `aspect=azimuth-180` (PVGIS: 0 = south, -90 = east, 90 = west), and `outputformat=json`, reading `outputs.totals.fixed.E_y` and `outputs.monthly.fixed[].E_m`.
- `clearsky_yield(lat, lon, tilt, azimuth, kwp, pr=0.8) -> dict` uses pvlib clear-sky (Ineichen), transposed with `get_total_irradiance` hourly over the year, times `kwp * pr`, with `"source": "clear-sky estimate"`.
- `yields_per_surface(panels, surfaces, lat, lon, cache_path) -> list[dict]` returns rows `{surface, kind, tilt, azimuth, kwp, kwh_year, kwh_per_kwp, monthly, source}`, one per (surface, kind, panel tilt, panel azimuth), since fins, louvers and railing do not lie in their host's plane. It caches by rounded (lat, lon, tilt, azimuth) in `cache_path` and falls back to clear sky per row on `httpx.HTTPError`.
- Sun step tools:
  - `set_site {lat, lon, tz}` (range-checked)
  - `compute_sun_path {}` (writes `sunpath.json`)
  - `compute_yields {}` (writes `yields.json`)
- `check`: the site is set, and every surface that has panels has a row.
- `gate`: monthly kWh totals, the per-surface table (lowest kWh per kWp first, so weak surfaces stand out), the note "unshaded", and the glb plus `sunpath.json` for the viewer.

- [ ] **Step 1: Failing tests.**
  - `test_june_noon_elevation_near_90_minus_lat_plus_23_4` (±1°, Ahmedabad 23.0 N 72.6 E, `Asia/Kolkata`)
  - `test_only_positive_elevations`
  - `test_pvgis_aspect_conversion_and_parsing` (fake `get`)
  - `test_pvgis_error_falls_back_to_clearsky_with_source_label`
  - `test_south_tilted_beats_north_facade_in_clearsky`
  - `test_yields_cache_avoids_second_call`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Add integration test `test_live_pvgis_one_surface` (skipped without network). It checks a south-facing 8° 1 kWp surface in Ahmedabad gives 1200 to 2000 kWh/yr.
- [ ] **Step 6:** Commit.

### Task 11: Step 5, costing sheet

**Files:** Create `projectbuilder/costing.py`, `projectbuilder/steps/costing.py` and `projectbuilder/prompts/costing.md`. Test: `tests/projectbuilder/test_costing.py`.

**Interfaces:**
- `quantities(panels, yields) -> list[dict]` returns one row per (kind, surface, price key): `{kind, surface, name, count, area_m2, kwp, kwh_year, price_key, placeholder}` (no catalog: the spec comes with each imported panel).
- `write_costing(rows, out: Path, rates: Path | None = None) -> Path` writes these sheets:
  - **Quantities**: the row fields plus `Rate` and `Amount`, where Amount is the formula `=count_cell*rate_cell`, so it fills in when a rate is typed
  - **Summary**: totals per kind, plus the totals for kWp and kWh/yr
  - **Notes**: placeholders listed, plus "Prices: to come from the costing sheets"
  
  `rates` is the rates file documented in `docs/formats/rates.md`: `{placeholder, currency, note, rates: {price_key: {rate, unit}}}`, unit `each | m2 | kWp`, with `<type>:*` as a per-type fallback. The shipped `rates/rates.json` is a clearly marked placeholder (`"placeholder": true`, every rate `null`), so no invented price ever reaches the sheet; Viraj's sheets replace it later. `load_rates(path) -> dict` validates the file and raises `ValueError` with the reason.
- Costing step tools: `build_costing {}`, and `set_rates_file {path}` (a path inside the project folder only).
- `check`: `costing.xlsx` exists, and the row count is greater than 0.

- [ ] **Step 1: Failing tests.**
  - `test_quantities_group_by_kind_and_surface`
  - `test_amount_is_formula_and_rate_blank_without_rates`
  - `test_rates_file_fills_rate`
  - `test_placeholders_listed_in_notes`
  - `test_shipped_rates_file_is_placeholder_without_prices`
  - `test_rate_unit_m2_multiplies_area`
  - `test_load_rates_rejects_bad_unit`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit.

### Task 12: Pipeline runner (gates, fixes, lessons, resume)

**Files:** Create `projectbuilder/runner.py` and `projectbuilder/prompts/fix.md`. Test: `tests/projectbuilder/test_runner.py` (uses `FakeClient` and fake steps).

**Interfaces:**
- `class Pipeline(project: Project, client, lessons: LessonStore, revit: RevitRunner | None, on_event, specs=SPECS, code_edit_factory=CodeEdit)`. Every public method runs its work in one background thread per project and returns at once.
- `build_system(step) -> tuple[str, list[str]]` joins `system.md`, the step brief, the `lessons.prompt_block(...)` text and the project prompt, and returns the lesson ids used.
- `run_step(step)`:
  - sets `running`, runs the agent, and saves its messages to `step_dir/agent.json`
  - `asked` leads to `waiting_human` with the question
  - `finished` leads to `spec.check`, and on problems up to 2 more agent turns, sent as "Checks failed: ..."
  - finally `at_gate` with `spec.gate(...)`, the problems, and `lessons_used`
  - `failed` leads to the status `failed` with the message
- `answer(step, text)` calls `resume_agent` and continues as above.
- `approve(step)`: allowed only from `at_gate`. Sets `approved` and starts the next step.
- `rerun(step)`: calls `mark_stale_after(step)`, then `run_step(step)`.
- `fix(step, text)`:
  - the fix agent's system prompt is `build_system` plus `fix.md`, and its tools are the step tools plus `CodeEdit.tools()`
  - after the agent finishes: if `changed()`, call `finish("fix(<step>): <text>")`. When the result is not kept, send the test output back to the agent (at most 3 attempts in all). After the last failure, call `lessons.record_failure(...)` and set the gate with `fix_result = {"ok": False, "message": "The requested change is not possible or did not work: tests failed. Nothing was changed.", "test_output": ...}`.
  - on success (data only, or the edit kept): run checks, then `at_gate` with `fix_result = {"ok": True, "diff": ...}`, and `proposed_lesson` from one tool-free call ("Write the reusable rule this fix teaches, one line, and its scope: surface, project or all"). If the step had been approved, it also marks the later steps stale.
- `save_lesson(step, rule, scope, surface=None, setting=None)` calls `lessons.add(...)` with `source=<fix text>`.

`fix.md` says:
- prefer data and param changes over script edits
- when editing a script, add a new test file that pins the fix
- never change existing tests
- read before writing
- run the narrow tests with `run_tests` before finishing
- if the request is impossible, say why in `finish_step` instead of forcing it

- [ ] **Step 1: Failing tests.**
  - `test_finished_step_with_clean_check_goes_to_gate_with_lessons_used`
  - `test_failed_check_gets_two_retries_then_gate_shows_problems`
  - `test_ask_then_answer_resumes`
  - `test_approve_only_from_gate_and_starts_next`
  - `test_rerun_marks_later_steps_stale`
  - `test_fix_data_only_goes_to_gate_with_proposed_lesson`
  - `test_fix_code_failing_three_times_reverts_records_failure_and_says_not_possible`
  - `test_fix_code_passing_commits_and_shows_diff`
  - `test_failed_attempt_appears_in_next_fix_prompt`
  - `test_api_unreachable_sets_failed_with_message`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit.

### Task 13: Server

**Files:** Create `projectbuilder/server.py` and `projectbuilder/__main__.py`. Test: `tests/projectbuilder/test_server.py` (FastAPI `TestClient`, with a fake `Pipeline`).

**Interfaces:**
- `create_app(root: Path, client_factory, revit_factory) -> FastAPI`, with these routes:
  - `GET /` serves `static/index.html`. `/static` serves the folder.
  - `GET /api/health` returns `{"claude": bool, "accoreconsole": bool, "pyrevit": bool}`. Claude is true when credentials resolve, checked with `client.models.retrieve("claude-opus-5-5")` once and cached.
  - `GET /api/projects` and `POST /api/projects` (multipart: `name`, `prompt`, `dwg` with a `.dwg` or `.dxf` suffix).
  - `GET /api/projects/{name}` returns the state.
  - `POST /api/projects/{name}/start`.
  - `POST /api/projects/{name}/steps/{step}/approve`, `/fix {text}`, `/answer {text}` and `/rerun`.
  - `POST /api/projects/{name}/steps/{step}/lesson {rule, scope, surface?}`.
  - `GET /api/lessons`, `PATCH /api/lessons/{id}` and `DELETE /api/lessons/{id}` (retires the lesson).
  - `GET /api/projects/{name}/files/{path:path}` serves a file only if its resolved path is inside the project root; otherwise 404.
  - `GET /api/projects/{name}/events` is server-sent events (`text/event-stream`, from a per-project `queue.Queue` fed by `on_event`).
- `notify(title, text)`: Windows toast via `win11toast` (install it in Task 0), no-op if missing; called when a step reaches `waiting_human` or `at_gate`. Test `test_notify_called_on_waiting_human`.
- Every agent response's `usage` is appended to `log/usage.jsonl`; the gate shows tokens and an estimated cost for the step.
- `python -m projectbuilder [--port 8765] [--no-browser]` runs uvicorn on 127.0.0.1 and opens the browser.

- [ ] **Step 1: Failing tests.**
  - `test_health_reports_three_flags`
  - `test_create_project_rejects_non_drawing_upload`
  - `test_file_route_blocks_path_escape`
  - `test_fix_route_calls_pipeline_fix`
  - `test_events_stream_yields_queued_event`
  - `test_binds_localhost_only` (`__main__` passes host `127.0.0.1`)
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Smoke test `test_server_starts_and_serves_index`: start uvicorn in a subprocess on a free port, `GET /` returns 200, then stop it.
- [ ] **Step 6:** Commit.

### Task 14: Web page and 3D viewer

**Files:** Create `projectbuilder/static/index.html`, `app.js`, `viewer.js` and `style.css`. Test: `tests/projectbuilder/test_static.py`, plus a browser check.

The layout follows the sketch agreed in the conversation:
- **Left:** the project list, and a New project form (name, DWG file, prompt text area).
- **Centre:** the viewer, or the plan PNG for step 1.
- **Right:** the five steps with status chips, and the gate panel for the current step: summary, metrics, problems, tables, lessons used (collapsible), the fix result (diff, or the "not possible" message with test output), the Approve button, the Fix prompt box with Apply fix, and the question box when `waiting_human`. After a fix, a "Save lesson" card shows the proposed rule with a scope select (this surface, this project, all projects) and Edit, Save and Skip.
- **Tab Lessons:** a table with edit and retire.
- A health banner appears when Claude, AutoCAD or pyRevit is missing.

`viewer.js`:
- three.js `0.170.0` via an import map from `https://unpkg.com/three@0.170.0/` (`GLTFLoader`, `OrbitControls`)
- loads the step's glb
- colours panels by kind, or by kWh per kWp from `yields.json` (toggle)
- draws the sun path from `sunpath.json` as lines on a dome of radius 1.5 times the model size
- a date and time slider moves a `DirectionalLight` with shadows on
- a legend

Updates arrive live from the events stream, and state is re-fetched on every event.

- [ ] **Step 1: Failing tests.**
  - `test_index_has_import_map_pinned_three_0_170_0`
  - `test_index_has_gate_controls` (ids `approve`, `fix-text`, `apply-fix`, `answer-text`, `lesson-card`)
  - `test_no_em_dash_in_static_files`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5: Browser check.** Run `python -m projectbuilder --no-browser`, then open `http://127.0.0.1:8765` in the built-in browser. With a project made from the Maitri test outputs (a fixture project with all five steps' files copied in), check that:
  - the model and tiles render
  - the sun slider moves the shadows
  - the gate buttons call the API
  - the console has no errors

  Take screenshots.
- [ ] **Step 6:** Commit.

### Task 15: End-to-end run, mutation check, README

**Files:** Create `projectbuilder/README.md`. Test: `tests/projectbuilder/test_e2e.py`.

- [ ] **Step 1:** Add `test_e2e_fake_llm_runs_all_steps_on_sample_roof` (`accoreconsole_available`). A scripted `FakeClient` drives the real step tools for `data/Sample roof.dwg` (a roofs-only drawing) through all five gates, skipping Revit when it isn't available. The roof tiles come from an import file the test writes from `fit_tiles.fit` on the cleaned roofs (standing in for the partner). It asserts that `costing.xlsx` exists and that the imported tile count equals the file's.
- [ ] **Step 2:** Add live run `test_e2e_live_maitri` (gated by `anthropic_available`, `revit_available` and `PB_LIVE`). It runs the real agent on the Maitri DWG with the prompt "Maitri house, Ahmedabad, roof tiles only" and auto-answers questions from a fixture. It approves each gate when the checks pass, and expects 4 roofs, 137 walls and, from an R1 import file, 120 tiles.
- [ ] **Step 3:** Run `python -m pytest -n 20 -q`. Expected: all pass (live tests skipped unless `PB_LIVE=1`).
- [ ] **Step 4:** Run the mutation check with `~/.claude/scripts/mutate.py` on `lessons.py`, `code_edit.py`, `agent.py`, `runner.py`, `importer.py`, `surfaces.py`, `sun.py` and `costing.py`. Add a test for every survivor, or note why it is equivalent.
- [ ] **Step 5:** Write the README covering:
  - start (`ant auth login` or set `ANTHROPIC_API_KEY`, then `python -m projectbuilder`)
  - what each step does
  - how fixes, lessons and failed attempts work
  - the BIPV import format for the partner (`docs/formats/bipv-components.md`) and where the file goes
  - where rates go later (`docs/formats/rates.md`)
- [ ] **Step 6:** Commit.
