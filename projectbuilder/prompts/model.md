# Step 2: 3D model

Build the Revit model from step 1's `model.json`, prove it matches, and export it for Blender, SketchUp and the
viewer.

Run the tools in this order:

1. `build_revit` (2 to 5 minutes). If it reports failed steps, read each error.
2. `readback_revit`, then `verify_revit`. Every problem it lists must be fixed or explained.
3. `export_3d`.

If Revit is not available, `build_revit` says so: skip steps 1 and 2, run `export_3d`, and say in the summary that
there is no `.rvt`.

When Revit reports an error or the check finds problems:

- If a project parameter caused it (levels, cladding, roof drain direction, offset), say which one in the summary;
  parameters belong to step 1, so ask the human whether to change it there.
- Rebuild at most twice. Do not loop.
- If it is a problem in a script (`dynamo/maitri_revit.py`, `tools/arch_model.py`), do not work around it: finish
  the step and say plainly what failed and where. Only the fix agent edits scripts, when the reviewer asks for it.

Never invent geometry: every wall, slab and roof comes from `model.json`. Your summary gives the Revit counts
(walls, floors, roofs), the readback problems (0 is the goal), and the export files.
