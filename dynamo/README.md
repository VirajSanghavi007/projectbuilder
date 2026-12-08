# BIPV Revit build (Dynamo)

**Status: written but not yet run in Revit.** Revit 2027 is not installed on the machine
where this was built. The plain-Python logic is unit-tested, but the Revit API calls in
`RevitApi` (inside `bipv_revit.py`) will need checking on the first run. Run it first on a
copy of a project.

## Where this sits in the pipeline

| Stage | Who | Tool | Output |
|---|---|---|---|
| 1. Clean the DWG | AI, plus a human answering its questions (north, slope direction) | `tools/clean_roof.py` | clean DWG (mm), `roofs.json` |
| 2. Fit tiles | script, no AI | `tools/fit_tiles.py` | `<roof> tiles.json` (summary + layout) |
| 3. Build in Revit | script, no AI | `BIPV_Build.dyn` (this folder) | linked DWG, roofs, tiles, `revit_build_log.json` |
| 4. Review | AI checks the log and model against the rules, then a human reviews and fixes in Revit | | sign-off |

## Run it

1. Open the Revit project (or a template) with a level for the roof and a plan view for that level.
2. In Dynamo Player or Dynamo, open `BIPV_Build.dyn`.
3. Set the inputs:
   - **Scripts folder**: this folder.
   - **Tile JSON files**: one or more `fit_tiles.py --json` outputs, separated by `;`.
   - **Clean DWG**: the cleaned drawing to link (in mm, placed origin to origin).
   - **Roof level name**: leave empty to use the top level. **Roof offset mm** sets the roof base above that level.
   - **Roof type name**: leave empty to use the first roof type.
   - **Tile family : type**: a face-based family. Leave empty to place thin DirectShape boxes (Generic Models) instead.
   - **Switches**: Link DWG, Make roofs, Place tiles, Replace previous run.
4. Run. The Watch node shows the report, and `revit_build_log.json` is written next to the
   first tile JSON.

Reruns are safe. Everything the script creates gets a Comments value starting with `BIPV-AUTO`,
and with "Replace previous run" on, those elements are deleted before the rebuild. The DWG is
only linked once.

## What it builds

- **One footprint roof per JSON.** Only the eave edge defines slope, at the drawing's pitch
  (8° gives a slope of 0.1405), so each roof is a single slope rising up from the eave.
- **One tile per layout entry**, placed on the roof's top face and aligned to the eave. With a
  face-based family, its `BIPV_Watt` parameter is set if the family has one.
- **Tiles stepped like the section drawing** (`data/RT Sectioal with Dimensions.pdf`). Each
  DirectShape tile is `tile_thickness_mm` thick (9). Its lower, eave-side edge sits
  `tile_lift_mm` (11.6) above the roof on its clip, and its upper edge rests on the roof. Each row
  laps 10 mm over the row below, with about 2.6 mm clear between them. Both values come from
  the tiles JSON (the corrections sheet). A family is placed flat on the face, and the log then
  warns that the lift was not used.

## Things to check on the first run

What the first real run (Revit 2027.4, Dynamo 4.2.2, 5 Dec 2026) actually needed:

- **Python engine: nothing to do.** Dynamo 4.2 ships the `PythonNet3` engine as a built-in
  package, so the graph runs as generated. Only if your Dynamo shows CPython3 instead, pick it
  from the node's engine menu or run `python tools/make_dyn.py --engine CPython3`.
- **Out parameters: worked as written.** `Document.Link` and `NewFootPrintRoof` both returned
  through `RevitApi._out` under PythonNet3; all 4 roofs built at 8 degrees and the DWG linked.
- **The graph opens in Manual run mode.** Press Run (bottom left). Nothing happens until then.
- **Running it from a Revit journal (automation): set `dynAutomation` to `false`.** With
  `true`, Dynamo runs the graph outside Revit's API context and every transaction fails with
  "Starting a transaction from an external application running outside of API context is not
  allowed". `dynPathExecute` does not press Run either; the graph still waits in Manual mode.
- **Do not open a template straight from `C:\ProgramData`.** Revit reports it as open by
  another user; copy the `.rte` first, or start from `revit/BIPV sample.rvt`.
- **Roof type.** No roof type is named, so the first one in the template is used
  (`Generic - 400mm` in the metric template). Name a thinner type in `roof_type_name` if wanted.
- **Tiles not yet checked in Revit.** The first run was roofs and DWG link only
  (`place_tiles` off). The DirectShape tile path now passes .NET `List` objects to
  `CreateExtrusionGeometry` and `SetShape`, but has not run in Revit yet.
- **True north is not set by the script.** Set it in Manage > Location during review. The
  geometry uses drawing coordinates, and the tile layout already used north from `roofs.json`.
- **Real tile family.** Load the manufacturer's (or our own) face-based 1200 x 420 family so
  the schedules can count tiles and sum wattage.

### Maitri build (`dynamo/maitri_revit.py`)

- **Run it headless with pyRevit (preferred, no clicking).** One-time setup: `winget install pyRevit.pyRevit`,
  then `pyrevit configs cpyversion 3123` (without it `pyrevit run` fails with "Can not find engine ... version 0").
  `pyrevit.exe` is in `C:\Program Files\pyRevit-Master\bin` (not on the Git Bash PATH; use PowerShell).

  ```powershell
  Copy-Item revit\Maitri.rvt $env:TEMP\seed.rvt
  & "C:\Program Files\pyRevit-Master\bin\pyrevit.exe" run "$PWD\dynamo\maitri_pyrevit.py" $env:TEMP\seed.rvt --revit=2027
  ```

  Give the script as a full path (`$PWD\...` above): pyRevit runs from its own temp folder, so a
  relative `dynamo\...` path is not found and the run "succeeds" in about 70 s without doing anything.
  `pyrevit run` starts its own Revit, needs a model argument and does not open it for CPython scripts;
  `maitri_pyrevit.py` makes a new project and saves `revit/Maitri.rvt` itself. Never pass `revit\Maitri.rvt`
  itself as the seed (the save would collide), and close `Maitri.rvt` in any open Revit first. A run takes
  about 2 to 5 minutes. If it hangs, the journal and `PyRevitRunner_*.log` are in the newest `%TEMP%\<guid>\`.
- **Or from a Dynamo graph with one Python node** that sets `MODEL`, `RTE`, `RESULT` and then
  `exec`s `dynamo/maitri_revit.py`. The step log (`RESULT`) says what each step made or why it failed.
- **Wall, roof and floor types.** The first run failed because a brand-new single-layer structure
  was rejected (the roof's end-cap settings) and the failed duplicate kept its name, so every later
  wall hit "name already in use". The script now duplicates a type that already has one layer,
  edits that type's own structure (`SetLayerWidth` / `SetMaterialId`), falls back to `SetLayers`,
  reuses a type whose name exists, and deletes a duplicate that Revit would not take.
- **Cladding is an assumption.** The drawing does not show cladding (no layer, hatch or note in the
  plans or sections A, B, H). `CLAD` defaults to 20 mm "stone cladding" as an exterior Finish 1
  layer on masonry walls that `tools/arch_model.py` marks as outside walls. Change `CLAD` (name,
  thickness) or set it to `None` once the real cladding is known.
- **Outside walls are found by a heuristic** (footprint = walls + floor slabs, 1.2 m gaps closed).
  Check `revit/checks/maitri outside walls (cladding).png`: red walls get cladding on the arrow side.
  It misses the west wall of the left block and some walls of the unroofed RW block. Edit
  `"outside"` in `data/clean/maitri_model.json` to fix single walls.
- **Clad walls keep the drawn line on the core centre line** (`WALL_KEY_REF_PARAM` = 1) and are
  flipped so the finish faces outside.
- **Second run (6 Dec 2026) needed three more fixes:**
  - `Wall.Orientation` throws "Can not get face" on a wall made in the same transaction, so
    `face_outside` calls `doc.Regenerate()` first. A wall that still fails is deleted, not left half set up.
  - Revit pins a new DWG link, so `MoveElement` failed; `link()` unpins, moves, then pins it again.
  - Join and "element is reversed" errors used to pop modal dialogs mid-run. Every transaction now has
    a failures preprocessor (warnings dropped, errors take Revit's default fix); the count lands in
    the `revit_fixes` step of the log.
- **Dynamo only reruns a node whose input changed.** To run the script again after editing it, change
  an input (for example the `RESULT` path) or reopen the graph.
- **Result of the clean run:** 137 walls (47 clad), 4 slabs, 4 roofs, 63 walls attached, DWG linked,
  PNGs in `revit/checks`, saved to `revit/Maitri.rvt`. The exported `EGL` plan PNG fits the whole
  DWG sheet, so the building is small in it; crop the view if a plan check is needed.
- **Measurement check (DWG against model against Revit).** `tools/verify_maitri.py`:

  ```powershell
  python tools/verify_maitri.py dwg <maitri.dxf> data/clean/maitri_model.json revit/checks/maitri_verify_dwg.json
  & "C:\Program Files\pyRevit-Master\bin\pyrevit.exe" run "$PWD\dynamo\maitri_readback.py" $env:TEMP\seed.rvt --revit=2027
  python tools/verify_maitri.py revit data/clean/maitri_model.json revit/checks/maitri_readback.json revit/checks/maitri_verify_revit.json
  ```

  `dwg` checks that no DWG dimension has typed-over text, that the model covers the hatched walls and
  stone, and that slab top, roof base and pitch match the drawing's "TOC", "B.O. SLAB" and "Roof angle"
  labels. `maitri_readback.py` reads a temp copy of `Maitri.rvt` (never saves) and `revit` compares every
  wall, slab and roof with the model JSON. Result 2026-12-06: 0 problems both ways. Expected notes: 79 wall
  ends moved by Revit wall joins (at most half the other wall's thickness; faces still match), clad walls
  20 mm wider, section TOC levels with no plan to model them from (no basement plan exists; Viraj
  confirmed 2026-12-06), and plan "SLAB LVL" labels not modelled (sunken toilets, terraces). Slab tops come from those
  labels (F-R5 +450, the rest +275); stone drawn over a wall hatch is dropped as a duplicate.

## Rebuild the graph

`python tools/make_dyn.py` writes `BIPV_Build.dyn` again, with default paths for this project.
