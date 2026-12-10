# ProjectBuilder

A small local program: give it **one drawing (DWG or DXF) and one prompt**, and it runs the drawing to BIPV chain
on its own, stopping after every step so you can check the result. Everything runs on this laptop; the only
outside calls are the language model API and PVGIS (sun data and the site's typical-year weather).

## Start

1. Set the API key as a Windows user environment variable (never in a file in this folder):
   - OpenAI (the default): `OPENAI_API_KEY`. Steps run on `gpt-6.2-sol`, fixes on `gpt-6.2-astra`.
   - Anthropic: `ANTHROPIC_API_KEY` (or `ant auth login`). Steps and fixes on `claude-opus-5-5`.
   - Gemini: `GEMINI_API_KEY`. Steps on `gemini-4-neon`, fixes on `gemini-4-carbon` (the Gemini 4 models need a
     paid Gemini plan; a free-tier key can still use e.g. `gemini-3.5-flash-lite`).
   - Set any or all three. The header's model button picks the provider and the step and fix models (defaults
     are marked, "Other model id..." takes any id), either for the open project or as the default for new ones.
     `PB_PROVIDER=openai|claude|gemini` sets the starting default.
2. From the `workflow` folder: `python -m projectbuilder` (add `--port 8765` or `--no-browser` if needed).
3. The page opens at `http://127.0.0.1:8765`. A yellow banner says what is missing (API key, AutoCAD, pyRevit).

Projects live in `projects/<name>/`; closing the tab or the program is safe, and opening the project again
resumes at the step it was on (a step that was running is shown as failed with "interrupted, press Re-run").

## The five steps

| Step | What it does | What the gate shows |
|---|---|---|
| 1. Read + clean drawing | DWG to DXF (AutoCAD), layers and labels, roofs cleaned, walls, slabs, levels, measurement check | **What was read** (roofs with id, pitch and drain arrow, walls, glass, floors), the drawing itself, levels and roofs tables, problems |
| 2. 3D model | Builds the model for the drawing's type (see below): Revit `.rvt` when Revit is installed, always `.glb` (viewer, Blender), `.obj` and `.dae` (SketchUp) | 3D view, Revit readback counts and PNGs |
| 3. BIPV components | **Imports** the partner's placed components from `input/*.json` onto the model; never lays out panels itself | Panels and kWp per surface and kind, every rejected component with its reason |
| 4. Sun path + generation | Sun path from the site (pvlib); shaded yearly kWh per panel from the Honeybee-Radiance annual-irradiance recipe on the whole model, then pvlib (unshaded PVGIS when Radiance is missing, clear-sky estimate when offline) | Sun dome over the model with N/E/S/W, a day and time slider that moves the sun and the shadows, colour by kWh per kWp, monthly kWh chart and table |
| 5. Costing | `costing.xlsx`: count, area, kWp and kWh per kind and surface; rate and amount columns | Quantities table, link to the sheet |

Generation is shaded when Ladybug Tools + Radiance are installed (`workflow\.venv-lbt` and
`~\ladybug_toolsadiance`, see the workflow CLAUDE.md; check with `python -m projectbuilder.radiance`):
neighbouring blocks, fins, overhangs and the panels themselves cast shade. Otherwise it is unshaded PVGIS and
the gate says so.

## Drawing types: General, then Specialised

Every drawing goes through one **General engine** (`projectbuilder/general/`): it reads every outline per layer,
gives each layer a role (`layer_roles`, else known layer names; a name only suggests a role), and models walls,
glass and stone (wall pieces, as for Maitri), pitched roofs, slabs and **solids** (any closed outline pushed up from
a base to a top, holes kept; heights from `layer_heights`, a section beside the plan, the LEVEL labels, or 3000 mm).

What General cannot draw goes to a **Specialised module** (`projectbuilder/special/`, one file each defining
`SPECIAL = Special(...)`). A module *claims* outlines in the raw drawing; General leaves them out and the module
adds its part to the same `model.json` (`model["special"][name]`). Today there is one, `dome_glazing` (the Yugee
dome: glass on a curved surface; its curb is plain walls). Step 2 builds walls, slabs and roofs as Revit
elements and every solid and special part as a DirectShape, and exports everything as glb, obj and dae.

New drawings: layers nobody gave a role show at the step 1 gate as **leftovers**. If they are a common shape,
give them a role. If General cannot draw them, a new Specialised module is written from `special/_template.py`
(the fix agent can do it; it stays only if the whole test suite passes). A module used by 2 or more projects is
shown at the gate as a candidate to move into General.

## Batches: several drawings at once

Under **Batch: several drawings** pick several `.dwg`/`.dxf` files. Each gets a row with its project name (from
the file name) and its own prompt; an empty prompt takes the "prompt for all". **Create and start all** makes one
project per drawing and starts them all at the same time. They never collide: each has its own folder, worker and
models, a taken name becomes `name (2)`, Revit runs one job at a time across projects, and a fix that wants to
edit the scripts while another project's fix holds them waits its turn. The project list shows every project's
status, models and "batch 2 of 3"; click one to review it. (API: `POST /api/batch`.)

## Review gates, fixes and lessons

- **Cancel** stops a running step at its next model or tool call (a Revit or AutoCAD call already running ends
  first) or drops a waiting question; a cancelled fix has its script edits undone. The step shows "Cancelled";
  **Re-run** starts it again, or request a fix. Cancel is in the action bar and on the step's row.

- **Approve** locks the step and starts the next one. The page moves to the next step.
- **Re-run** runs the step again from scratch; later steps are marked stale.
- **Fix prompt**: write what is wrong ("roof R2 drains to the north"). The fix agent changes parameters or data
  with the step's tools, re-runs what is affected, and the gate shows again.
- The fix agent may also **edit scripts** in `tools/`, `dynamo/` and `projectbuilder/`. It must add a new test and
  may never change existing tests. Then the full test suite runs:
  - **pass**: the edit is committed (the gate shows the commit and the diff), the changed tool code is loaded and
    the agent re-runs the step's tools with it. A change to `projectbuilder/` itself needs a restart; the gate
    says so.
  - **fail**: the files go back to the last commit. After 3 failed attempts the gate says plainly that the request
    is not possible, with the failing tests, and the attempt is saved so later fixes do not repeat it.
- After a fix, a **Save lesson** card proposes a one-line rule. Pick where it applies (this surface, this project,
  all projects), edit it if needed, and save. Saved lessons are added to later prompts (most specific scope wins,
  newest first). The **Lessons** tab lists them; edit or retire them there.

## For the partner: the BIPV components file

The partner places the components in 2D. Until their own format is known, ProjectBuilder reads the small JSON
format in [`docs/formats/bipv-components.md`](../docs/formats/bipv-components.md): type (roof tiles, spandrel,
facade, railing, floor, fins, louvers), host, outline or line plus heights, and the panel spec (watts, size,
thickness). Upload it with **BIPV components file** in the left column (it goes to `projects/<name>/input/`),
then run or re-run step 3. Only `projectbuilder/bipv/importer.py` knows this format, so the partner's real
format later changes that one module.

## Rates for costing

Rates come from `rates/rates.json` in the format of [`docs/formats/rates.md`](../docs/formats/rates.md). The file
shipped now is a marked placeholder with no prices, so the Rate and Amount columns stay empty and the sheet says
"placeholder". Replace it with the rates from Viraj's costing sheets and re-run step 5.

## Tests

`python -m pytest -n 20 -q` from the `workflow` folder. Live tests are skipped unless asked for:
`PB_LIVE=1` (language model and PVGIS, costs a little), `PB_REVIT=1` (real Revit runs, minutes each).
