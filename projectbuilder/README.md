# ProjectBuilder

A small local program: give it **one drawing (DWG or DXF) and one prompt**, and it runs the drawing to BIPV chain
on its own, stopping after every step so you can check the result. Everything runs on this laptop; the only
outside calls are the language model API and PVGIS (sun data).

## Start

1. Set the API key as a Windows user environment variable (never in a file in this folder):
   - OpenAI (the default): `OPENAI_API_KEY`. Steps run on `gpt-6.2-sol`, fixes on `gpt-6.2-astra`.
   - Claude instead: `ANTHROPIC_API_KEY` (or `ant auth login`), and `PB_PROVIDER=claude` if both keys are set.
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
| 4. Sun path + generation | Sun path from the site (pvlib), yearly kWh per surface from PVGIS (clear-sky estimate when offline) | Sun dome over the model with N/E/S/W, a day and time slider that moves the sun and the shadows, colour by kWh per kWp, monthly kWh chart and table |
| 5. Costing | `costing.xlsx`: count, area, kWp and kWh per kind and surface; rate and amount columns | Quantities table, link to the sheet |

Generation is unshaded in this version; the gate says so.

## Drawing types

Step 1 picks a **model type** for the drawing (the `model_type` parameter if set, else the best `detect` score
on the drawing's layers, else `walls_roofs`) and writes it into `model.json`; step 2 builds Revit and the glb,
obj and dae through the same type. Each type is one module in `projectbuilder/modeltypes/` that defines
`TYPE = ModelType(...)`: a `detect` function (how well the drawing looks like this type), its parameters and
their checks, the step 1 builder, verify and gate view, the 3D scene, and the Revit build, readback and verify.

Today there is one type, `walls_roofs` (houses like Maitri: walls, glass, stone, slabs and pitched roofs). A
new kind of drawing means adding one module to that folder: nothing else lists the types.

## Review gates, fixes and lessons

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
