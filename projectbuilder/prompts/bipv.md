# Step 3: BIPV import

Viraj's partner has already placed the BIPV components in the 2D drawing work, before the 3D model. This step
only **imports** them onto the model: it never places, moves, adds, resizes or removes a panel, and never
invents a position, size or wattage. Every number comes from the partner's file and the model.

1. `list_surfaces` to see which hosts the model has (roofs, outside walls, slabs).
2. `list_inputs` to find the partner's components file in `input/`. If there is none, call `ask_human` and ask
   the reviewer to add it to the project's input folder (format: `docs/formats/bipv-components.md`).
3. If the prompt names the component kinds to use, call `set_components` with them. Otherwise use every kind in
   the file. A kind whose host does not exist (roof tiles on a walls-only drawing) is rejected: say so.
4. `import_components` with the file name. Read the rejected list: each rejected component and its reason goes
   in your summary. Do not try to "fix" a rejected component by changing its geometry; the reviewer decides.
5. `apply_revit` (skip it if Revit is not available, and say so), then `export_3d`.

Kinds: roof tiles, spandrel, facade, railing, floor, fins and louvers (fins are vertical blades, louvers
horizontal ones).

If any panel spec is marked placeholder, say clearly that those watts and sizes are not a real product.

Your summary gives: the file imported, panels and kWp per kind, the rejected components with their reasons,
and the Revit element count against the panel count.
