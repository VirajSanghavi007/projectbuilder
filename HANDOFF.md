# Hand-off: Maitri house, AutoCAD to Revit 3D model

Date: 2026-12-06. Status: **built in Revit 2027.** Clean run: 137 walls (47 with 20 mm stone cladding),
4 slabs, 4 roofs at 8 degrees, 63 walls attached to roofs, DWG linked, 3D SE / NW and EGL PNGs in
`revit/checks`, saved to `revit/Maitri.rvt`. Cladding: 20 mm confirmed by Viraj on 2026-12-06.
`revit/Maitri.0001.rvt` is Revit's backup of the first, partly failed run (safe to delete).

## Goal

Build the Maitri house as a real 3D Revit model from `data/261017_Maitri_Architectural Drawings.dwg`:
walls, floor slabs, and thin roofs where the whole roof plane sits at 8 degrees (not thick green slabs
with sloped edges, which was the first wrong attempt). Link the DWG, run it through Dynamo, review it
in a 3D view. No solar tiles for now.

## Cladding (employer says the building is clad)

The DWG does not show it: no cladding layer, hatch or note in the plans or in sections A, B and H
(walls are drawn solid; A-Brick and A-Stone are wall materials; the stone rubble is only at the plinths).
Built as 20 mm "stone cladding" (thickness confirmed by Viraj 2026-12-06) as an exterior Finish 1 layer
on masonry walls marked as outside walls. Change `CLAD` in `dynamo/maitri_revit.py`.

Outside walls: `tools/arch_model.py` now writes `"outside": "left" | "right" | null` per wall
(`footprint()` = wall pieces + floor slabs, gaps up to 1.2 m closed, rooms filled;
`outside_side()` probes half the thickness + 200 mm each side). 47 of 96 masonry walls are outside.
Check plan: `revit/checks/maitri outside walls (cladding).png`. Known misses: west wall of the left
block, some walls of the unroofed RW block.

## What exists and works

| File | What it does | State |
|---|---|---|
| `tools/arch_model.py` | Reads the architectural DXF (walls from `A-wall-full` hatches, glass, stone) and `data/clean/roofs.json`, writes a model JSON in model millimetres | Done, 30 tests pass; mutation 17/17 killed before, new code 13/16 killed, 3 equivalent (empty-input guards) |
| `data/clean/maitri_model.json` | Its output: 96 walls, 41 glass, 0 stone (all 4 stone pieces were drawn over wall hatches, dropped as duplicates), roofs R1 R2 R3 R5, 4 floor slabs, `outside` per wall | Done (regenerated 2026-12-06, rest unchanged) |
| `tests/test_arch_model.py` | Unit, smoke (CLI on a tiny DXF) and integration (real DWG, needs accoreconsole) tests | Pass |
| `tools/verify_maitri.py`, `dynamo/maitri_readback.py` | Measurement check: DWG dimensions and labels against the model, and `Maitri.rvt` (read back through pyRevit) against the model | Done 2026-12-06, 0 problems both ways; 47 tests, mutation 29/29 killed |
| `dynamo/maitri_revit.py` | Revit build script (run headless with `pyrevit run dynamo\maitri_pyrevit.py`, or from a Dynamo Python node): new project, levels, materials, types, walls, slabs, sloped roofs, wall-to-roof attach, DWG link, 3D views, PNG export, save to `revit/Maitri.rvt` | Fixed and run in Revit 2027 (clean, see `dynamo/README.md`) |

Run the model step:

```
python tools/arch_model.py <maitri.dxf> data/clean/roofs.json data/clean/maitri_model.json
```

(The DXF comes from the DWG via `clean_roof.dwg_to_dxf`, which uses accoreconsole.)

Key numbers used: EGL 0, slab top 275, lintel 2825, roof eave 3900, pitch 8 degrees, roof 150 thick.
Walls outside a roof stop at 3100; walls under a roof stop at the roof underside. Model origin is
drawing point (-140000, 205000).

## Last Revit run (in Viraj's open Revit, through Dynamo, runner graph in the scratchpad)

Step log (`result.json`):

- **setup: ERROR.** `SetCompoundStructure` on the roof type failed (Revit complains about an
  EndCap condition for that type). Because setup stopped, `floor_type` was never made.
- **walls: 0 made, 141 failed.** First wall type's `SetCompoundStructure` said the structure is not
  valid; every later one then failed on "name already in use" because the failed duplicate stayed.
- **floors: ERROR** (`KeyError: floor_type`, a knock-on from setup).
- **roofs: ERROR** in `NewFootPrintRoof` (roof type was never set up properly).
- attach: nothing to attach. Link, views, export and save did not report before the stop.

### Fix applied 2026-12-06 in `dynamo/maitri_revit.py` (run clean the same day; three more fixes in `dynamo/README.md`)

1. Build the single layer with `CompoundStructure.CreateSimpleCompoundStructure([CompoundStructureLayer(width, function, material)])`
   (or take the source type's structure, `GetCompoundStructure()`, change the layer widths and
   materials with `SetLayerWidth` / `SetMaterialId`, keep its end-cap settings), and check `IsValid`
   before setting it. Duplicate only a basic wall / basic roof / non-foundation floor type.
2. Reuse a type when its name already exists instead of duplicating again.
Done: `find_type`, `single_layer_source`, `set_layers` (own structure first, then `SetLayers`),
`make_type` deletes a rejected duplicate. Clad wall types: [Finish1 cladding, Structure core].
3. Done 2026-12-06: 141 walls, 4 slabs, 4 roofs, 63 walls attached, no failures.
4. Rebuilt 2026-12-06 17:55 after the level and duplicate fixes: 137 walls (47 clad), 4 slabs (F-R5 at +450), 4 roofs, 63 attached, 0 failures.

### How to run it

Headless with pyRevit (2026-12-06, no clicking): see "Run it headless with pyRevit" in `dynamo/README.md`.
In short: `pyrevit configs cpyversion 3123` once, copy `revit\Maitri.rvt` to `%TEMP%\seed.rvt`, then
`pyrevit run <full path to>\dynamo\maitri_pyrevit.py %TEMP%\seed.rvt --revit=2027`. Never use `Maitri.rvt` itself as the
seed. The pyRevit rebuild on 2026-12-06 gave the same counts (141 walls, 47 clad, 4 slabs, 4 roofs, 63 attached).

Or through Dynamo: Revit 2027 > Manage > Dynamo > a graph with one Python node that execs
`dynamo/maitri_revit.py` with MODEL, RTE and RESULT set (remake it with `tools/make_dyn.py`'s `build()`) > Run.
`dynamo/maitri_revit.py` closes its new document without saving if a step fails before `save`.

### Measurements checked (2026-12-06)

`tools/verify_maitri.py` (commands in `dynamo/README.md`): the DWG's 367 dimensions all show their drawn
length; slab top +275, roof base +3900 and 8 degrees match the drawing's labels; the model covers 98% of the
hatched wall area (missed bits are under 300 mm) and all the stone; the Revit file matches the model for every
wall width, base and top, every slab and roof outline (100%), roof slope, base and thickness. Not modelled:
floor finishes (FFL) and the levels listed below.
Floor levels come from the plan's "SLAB LVL" labels inside each slab (majority label; ties go to +275): F-R1, F-R2, F-R3 at +275, F-R5 at +450. Sunken pockets (-25 toilets, +145, +1150, open +450 terraces) have no room outline to cut, so the check only lists them. The basement (TOC -2175 / -2475 in the sections) is out of scope: Viraj confirmed 2026-12-06 that no basement plan exists (the DWG has only a leftover title).
Fixed 2026-12-06: every A-Stone outline (4 pieces) sits on an A-wall-full hatch, so each was built twice; `drop_covered` now drops stone that is 90% or more under a wall. Revit readback after the rebuild: 0 problems, 137 walls, 79 wall ends moved by joins (normal).

## Open questions for Viraj

- **Sunken pockets:** cut the -25 toilets and +145 / +1150 / +450 terraces as separate slabs? Needs room outlines.
- Roof drain directions taken from the sections: R1 south, R2 east, R3 north, R5 south. R2 and R3
  differ from the tile-fitting default (south). The tile fitting in `tools/` was not changed.
- Approximations: the RW block has no roof except R5; the basement and terrace levels of RW and the
  staff quarters roof are left out; R4 is skipped (no pitch found).

## Not done yet

- Full suite 2026-12-06 (after the pyRevit rebuild and the measurement check): 336 passed, 1 skipped (`pytest -n 20`), after the level and duplicate fixes; mutation 24/24 killed on the new code.
