# ProjectBuilder: design

Date: 2026-12-08. Owner: Viraj. Status: draft for approval (builder check done).

## Intent

Today the DWG to 3D to BIPV workflow runs through Claude Code by hand: Claude reads the drawing, makes the
judgment calls (north, slope direction, cladding, which layers are walls, duplicate stone, roofs to skip),
runs the tools in `tools/` and `dynamo/`, and fixes Revit errors as they come. ProjectBuilder turns that into a
small local program. The user gives it **one DWG and one prompt**; it runs the whole chain on its own, stopping
after each step for a human review. The human either approves, or writes a fix prompt; an LLM API call applies
the fix, and the fix is **saved as a lesson** so later projects start knowing it.

Pipeline (each numbered step is a review gate):

```
DWG + prompt
 1. Read + clean drawing     (2D: roofs, walls, levels, notes)
 2. 3D model                 (Revit main; Blender .glb/.obj and SketchUp .dae exports)
 3. BIPV application         (partner's placed components imported onto the 3D model)
 4. Sun path + generation    (sun path diagram, per-surface and yearly kWh)
 5. Costing sheet            (quantities now; prices from Viraj's sheets later)
```

## Goals

- Local, single-user program on Viraj's laptop. Opens as a page at `http://localhost:<port>` (browser tab).
- Input: a DWG (or DXF) plus a free-text prompt (project name, site location, which components, any known facts).
- Runs every step automatically, then pauses at each gate with a result the reviewer can see and judge.
- Built-in 3D viewer (three.js): building, BIPV components, sun path dome, per-surface yield colouring.
- Each gate: **Approve** (go to next step) or **Fix prompt** (LLM applies the fix, step re-runs, gate shows again).
- Every fix is saved to a lessons store with a scope, and matching lessons are put into later prompts.
- Revit model (`.rvt`) is the main 3D deliverable, built headless via pyRevit as today.
- Re-opening the program resumes a project at the step it was left at.

## Non-goals

- No cloud, no hosting, no multi-user, no login. Nothing runs off the laptop except the LLM API call and PVGIS.
- No AutoCAD or Revit in the browser. They run locally in the background (accoreconsole, `pyrevit run`).
- Not a general CAD editor: the reviewer does not drag walls in the viewer. Geometry changes happen through fix
  prompts (or by editing in Revit and re-reading, later).
- No price database in this version: costing lists quantities; price columns stay empty until Viraj provides
  the costing sheets.
- No basement / sunken pocket modelling beyond what the tools do today.

## Anti-goals (would be a failure even if it "works")

- **The LLM inventing geometry.** Coordinates, areas, tile layouts and levels must come from the tested tools
  reading the DWG, never from model output. The LLM chooses tools, sets parameters, answers judgment questions
  and writes fixes as parameter / data edits. Anything numeric the LLM proposes is applied through a tool that
  validates it.
- A step that silently "succeeds" while doing nothing (the 70 s pyRevit no-op from the handoff). Every step must
  check its own output (counts > 0, files exist, readback matches) before it reaches a gate.
- Lessons that are never applied, or applied to the wrong project. Each lesson must show where it came from and
  where it applies, and the reviewer sees which lessons were used in each step.
- Breaking the existing tools or their 336 tests. A script edit that fails the tests is never kept.
- The agent making tests pass by weakening them: it may add tests, never edit or delete existing ones.

## Constraints

- Windows 11, Python via the global uv venv (`C:\Users\Viraj\venv`), installs with
  `uv pip install --python C:\Users\Viraj\venv\Scripts\python.exe` and added to `venv-requirements\requirements.in`.
- Existing tools stay the engine: `tools/clean_roof.py`, `arch_model.py`, `fit_tiles.py`, `fit_all.py`,
  `corrections.py`, `verify_maitri.py`, `dynamo/maitri_revit.py`, `maitri_readback.py`, `bipv_revit.py`.
  ProjectBuilder imports and calls them; changes to them are allowed but must keep their tests passing.
- AutoCAD 2027 accoreconsole (DWG to DXF), Revit 2027 + pyRevit (`C:\Program Files\pyRevit-Master\bin\pyrevit.exe`,
  full script path, temp seed copy, never `Maitri.rvt` as the seed). Revit runs take 2 to 5 minutes: run them
  as background jobs with progress shown and the pyRevit log captured.
- Blender and SketchUp are not installed: produce files they import (glTF/OBJ, Collada).
- LLM: Claude API (`anthropic` SDK, credentials from `ant auth login` or `ANTHROPIC_API_KEY`, never stored in project files), model
  `claude-opus-5-5`, manual tool-use loop on the Messages API (tools run locally on Revit and AutoCAD, so not a
  hosted agent), prompt caching. Cost per step roughly 20 to 100 rupees (estimate; the app logs real usage).
- Tests per the global rules: unit (mocked LLM, mocked Revit), smoke (server starts, a step runs on the sample
  DXF), integration gated by `anthropic_available`, `accoreconsole_available`, `revit_available` fixtures;
  mutation check with `~/.claude/scripts/mutate.py`.

## Approaches considered

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Local browser app: Python server (FastAPI) + one page with three.js | Reuses all Python tools directly; three.js is strong for the model, tiles and sun dome; can later be frozen to one `.exe`. Runs in a browser tab, not its own window. |
| B | Desktop window app (PySide6 + VTK) | Native window, but slower to build the viewer and review screens, heavier install. |
| C | Everything inside Revit (pyRevit add-in) | Revit is the viewer, but Revit must stay open, a chat-style fix box is awkward, and Blender/SketchUp outputs do not fit. |

Viraj picked A on 2026-12-08: "a small software that takes in Prompts + dwg file is enough", cloud is too expensive.

## How it works

### Project folder

Each run lives in `projects/<name>/`:

```
input/        the DWG and the prompt (prompt.md)
step1/ ...    each step's outputs (DXF, roofs.json, model.json, .rvt, tiles, sunpath.json, costing.xlsx)
state.json    current step, status per step, history of runs and fixes, lessons applied
log/          LLM transcripts (requests, tool calls, results) and tool / pyRevit logs
```

State is written after every tool call so a crash or closed tab resumes where it stopped.

### Agent per step

One LLM conversation per step (Claude API, tool use). Its system prompt is built from:

1. A fixed step brief: what the step must produce, its checks, what never to do.
2. **Seed lessons** written from the Maitri history (see below).
3. Saved lessons that match this project / step.
4. The user's original prompt and the outputs of earlier steps (summaries, not whole files).

Its tools are thin wrappers over the existing functions, each validating input and returning a short JSON
summary (never raw geometry dumps). Examples: `dwg_to_dxf`, `list_layers`, `read_labels`, `clean_roofs(north,
slope_dirs)`, `build_model(cladding, outside_overrides)`, `build_revit`, `readback_revit`, `verify`,
`place_component(kind, surfaces, settings)`, `sun_path(lat, lon, tz)`, `yield_per_surface`, `costing_quantities`,
`ask_human(question)`. `ask_human` pauses the step and shows the question in the page (the judgment calls Viraj
answered by hand in the past: north, drain direction per roof, cladding thickness).

The step ends when the agent calls `finish_step(summary)` and the step's own checks pass. Then the gate shows.

### Review gate

The page shows the step's result: 3D view (from step 2 on), a short summary (counts, kWp, warnings, checks),
the lessons used, and two actions:

- **Approve**: step locked, next step starts.
- **Fix prompt**: text box. The same step agent gets the fix, makes it through its tools, re-runs the checks,
  and the gate shows again. Before closing, the program proposes a lesson (the LLM writes a one-line rule from
  the fix) with a scope; the reviewer edits or confirms it: **this project** or **all projects** (plus "this
  roof / surface" where it applies). Approving a later step does not reopen earlier ones; re-running an earlier
  step marks the later ones stale.

### Lessons store

`lessons/lessons.json` (one entry each: id, rule text, step, scope, project, created, source fix prompt, times
used). Lessons that are really settings (tile overlap, lift, margin) also write to `corrections.xlsx` through
`corrections.py`, so the existing "most specific wins" rule keeps working. The page has a Lessons tab to edit
or retire lessons.

Seed lessons (from `HANDOFF.md` and `dynamo/README.md`), for example: roofs are thin planes at the full pitch,
not thick slabs with sloped edges; pyRevit script path must be absolute or the run no-ops; never use
`Maitri.rvt` as the seed; duplicate only basic one-layer types and reuse a type whose name exists; unpin the
DWG link before moving it; regenerate before reading `Wall.Orientation`; stone drawn over wall hatches is a
duplicate; drain direction comes from the sections, not the tile default; cladding is not in the DWG, ask.

### Steps in detail

1. **Read + clean drawing.** DWG to DXF, layers and labels read, roofs cleaned (`clean_roof`), walls / slabs /
   levels (`arch_model`), measurement check (`verify_maitri dwg`). Gate shows a 2D plan with roofs, walls,
   labels and any check problems.
2. **3D model.** Revit build via pyRevit (background job), readback and compare (`verify_maitri revit`). The
   same model JSON is also exported as `.glb` (Blender, and the viewer), `.obj` and `.dae` (SketchUp). Gate shows
   the 3D view and the Revit PNG exports.
3. **BIPV application (import, not placement).** Viraj's partner places the BIPV components himself in the 2D
   preprocessing step, before the 3D model exists (decided by Viraj, 2026-12-08). Step 3 therefore **imports** the
   partner's already-placed components onto the model; ProjectBuilder never lays out panels. Component types:
   roof tiles, spandrel, facade, railing, floor, and fins and louvers (fins and louvers are the same blade, they
   differ by orientation: fins vertical, louvers horizontal). The partner's file format is not known yet, so the
   step reads a small documented JSON import format (`docs/formats/bipv-components.md`: type, host surface or
   element, outline or position, orientation, panel spec). One module (`projectbuilder/bipv/importer.py`) is the
   only code that knows that format, so swapping in the partner's real format later touches only that module.
   The importer lifts each 2D component onto its host (roof plane, wall face, slab top) using the step 2 model
   and rejects components whose host does not exist, with a reason. Panel specs (watts, size, thickness) come
   with each component; nothing is hard-coded. The prompt (or `components` param) says which types to use.
   Components are added to Revit (DirectShape) and the viewer. Gate shows counts and kWp per surface and type,
   and every rejected component.
4. **Sun path + generation.** Site latitude / longitude from the prompt (or asked). Sun path diagram (pvlib
   solar positions, shown as a dome over the 3D model with a date / time slider and shadows), and yearly
   generation per surface from PVGIS (free API) using each surface's tilt and azimuth, with a pvlib clear-sky
   fallback when offline. Gate shows the dome, a monthly kWh chart, and a per-surface table.
5. **Costing sheet.** `costing.xlsx` with quantities per component type and surface (count, area, kWp, kWh/yr).
   Rate and amount columns exist. Rates come from a rates file (`rates/rates.json`, format documented in
   `docs/formats/rates.md`); until Viraj's costing sheets arrive it is a clearly marked placeholder with no
   prices, so the Rate column stays empty and the amounts fill in once real rates replace it.

### Script edits by the fix agent (Viraj, 2026-12-08)

"The AI must be able to fix any problem", so a fix agent may edit the scripts in `tools/`, `dynamo/` and
`projectbuilder/`, not only settings and data. Each edit runs in this order:

1. The `workflow` folder is a git repo (ProjectBuilder sets it up on first run). The agent edits a copy of the
   files and writes or extends a test for what it changed (existing tests are read-only for it).
2. The full suite runs (`pytest -n 20`).
3. **Pass:** the edit is committed (message = the fix prompt and the lesson), the step re-runs, the gate shows
   the diff next to the result.
4. **Fail:** the files go back to the last commit, and the gate tells the reviewer plainly that the request is
   not possible or did not work, with the failing tests. The **failure is saved** to the lessons store as a
   "failed attempt" (fix prompt, diff, test output, date), and later fix agents see it so they don't repeat it.

At most 3 attempts per fix prompt before it reports the failure.

### Varying inputs (Viraj, 2026-12-08)

Drawings differ: some give only roofs, some only walls, some both. Step 1 reports what the drawing has, and
later steps adapt:

- **Roofs only:** roofs are built on their level (from labels, the prompt, or asked), no walls; BIPV is roof
  components only.
- **Walls only:** walls and slabs, no roofs unless the prompt asks for a flat or pitched roof over the
  footprint; BIPV is wall components (spandrel, facade, fins / louvers, railing) and floors.
- **Both:** as Maitri.

More DWGs from Viraj's employer will arrive and become integration test cases as they come.

## Decided by Viraj

- Local, small program; no cloud; Revit and AutoCAD stay local (2026-12-08).
- Input is a prompt plus a DWG; the chain runs on its own with a human review at every step; fixes are made by
  prompt through the API and saved for future use (2026-12-08).
- Revit is the main 3D target; Blender and SketchUp are also wanted (2026-12-08).
- Pipeline order and the six BIPV component types; costing sheets come later from Viraj; his partner maps the
  components (2026-12-08).
- BIPV panels are placed by Viraj's partner in the 2D preprocessing step, before the 3D model. ProjectBuilder
  imports them; it has no placers (2026-12-08). Costing rates come later from Viraj (2026-12-08).
- Approach A, local browser app (2026-12-08).
- Fix agents may edit scripts; a test failure reverts the edit, tells the reviewer, and saves the failure (2026-12-08).
- Drawings may have only roofs, only walls, or both; more DWGs will come (2026-12-08).

## Left to the builder (Claude's calls, correctable)

- FastAPI + uvicorn server, plain HTML / JS page with three.js (no React build step), server-sent events for
  live step progress. Started by `python -m projectbuilder` (opens the browser), later a `.bat` or `.exe`.
- Code in `projectbuilder/` beside `tools/`, tests in `tests/projectbuilder/`.
- Exact tool list and JSON shapes, lesson matching (step + scope, all of them if under a size limit, else by
  keyword), viewer styling, glTF export with `trimesh`.
- The interim BIPV import format (until the partner's real format is known) and how each type is lifted onto
  its host: roof tiles and floor panels are plan outlines laid on the roof plane or slab top; spandrel, facade,
  railing and fins are a plan line plus a height range (vertical); louvers are a plan outline at one height
  (horizontal).

## Builder check answers (Claude's calls, 2026-12-08, correctable)

- **Any project, not only Maitri.** The Maitri constants (levels, pitch, origin, layer names) become parameters.
  The agent fills them from the drawing's labels ("TOC", "B.O. SLAB", "Roof angle", "SLAB LVL"), from a layer map
  it proposes after `list_layers`, or asks. Defaults stay the Maitri values. Tested on Maitri and `Sample roof.dwg`.
- **BIPV in Revit: DirectShape** (the path `bipv_revit.py` already has), marked `BIPV-AUTO`, with type, watts and
  surface in Comments. A real face-based family replaces it once one exists.
- **Step 3 adds to the step 2 `.rvt`**: open a temp copy, delete `BIPV-AUTO` elements, place again, save. A fix in
  step 2 rebuilds from scratch and marks steps 3 to 5 stale.
- **No catalog**: each imported component carries its own panel spec (name, watts, thickness, price key). A spec
  marked `"placeholder": true` is shown as such in the gate and costing.
- **Generation is unshaded in v1** (PVGIS per surface). The viewer shows shadows for the chosen time; a self-shading
  loss (fins, overhangs, other blocks) is a later addition and the gate says "unshaded".
- **Lessons**: most specific scope wins (this roof / surface > this project > all projects), newer wins at the same
  scope, the conflict is shown. All matching lessons go in the prompt up to about 4,000 tokens, newest first.
  Only known setting keys (those in `corrections.py`) also write to `corrections.xlsx`.
- **Revit jobs**: one at a time, queued. `pyrevit run` starts its own Revit; the page warns to close the project's
  `.rvt` in any open Revit first.
- **Exports** (`.glb`, `.obj`, `.dae`) come from the model JSON plus placed components, so they include BIPV; the
  viewer uses the `.glb`. They match the `.rvt` within the tolerance the readback check already allows.
- **`ask_human` waits** until answered; the page and a Windows toast show the pending question.
