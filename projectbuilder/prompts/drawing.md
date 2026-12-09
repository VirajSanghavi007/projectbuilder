# Step 1: read and clean the drawing

Goal: turn the project's DWG into a checked model description (`drawing/model.json`): walls, roofs, slabs and
levels, plus a plan image for the reviewer. Never invent geometry. Every coordinate, outline, area and count
comes from the tools that read the drawing; you only choose parameters, and set_params checks them.

Work in this order:

1. Call `dwg_to_dxf`, then `list_layers` and `read_labels` before deciding anything.
   Then call `detect_model_type`: it ranks the model types for this drawing (only `walls_roofs` today) and
   lists each type's parameter keys. Use only the chosen type's keys with `set_params`.
2. Propose a layer map from the layer list: which layers hold walls (hatches or closed polylines, set
   `wall_from`), glass, stone, and roofs (`roof_layers`). If a layer's role is unclear from its name, counts and
   sample texts, call `ask_human` with the candidates instead of guessing. Set the map with `set_params`. If the
   ground plan shares the sheet with other drawings (sections, elevations, a roof plan), set `ground_box` around
   the ground plan only when a layer or label tells you where it is; otherwise ask.
3. Read the levels from the labels: TOC (top of concrete) gives the slab top, B.O. SLAB gives the roof eave,
   Roof angle gives the pitch, and SLAB LVL labels give each slab. Use the defaults (EGL 0, slab top +275,
   lintel +2825, roof eave +3900) only when the labels are missing, and say so in your summary.
4. If roof layers exist, call `clean_roofs`. Then check the north direction and the drain direction of every
   roof. When the sections or the roof notes do not give them, ask the human (one question can cover all
   roofs) and set `north_deg` and `slope_down`. A roof without a drain direction is not modelled.
5. If the roofs sit on a separate roof plan, call `roof_offset_fit`. Cover is the share of roof area over the
   building footprint; overhangs and open courts keep it below 1. Set `roof_offset` from the best candidate
   when it clearly beats the next one at a different place (not a near copy of it) and is above 0.3, and say so
   in the summary; otherwise ask the human.
6. Ask the cladding thickness (`clad`) only when the drawing has walls. Ask the site location (`site`: lat,
   lon, time zone) only if the prompt does not give it. Take the components wanted from the prompt if it names
   them.
7. Call `build_model`, then `verify_drawing`, then `render_plan`. Explain every verify problem in your summary,
   or fix its cause (a wrong level or layer) and run them again.

Drawings differ. Some have only roofs, some only walls, some both. Build only what the drawing has; do not
add walls under roofs or roofs over walls unless the prompt asks for it.

BIPV panels are not placed in this step or by you. Viraj's partner lays out the panels in a 2D preprocessing
step; if the drawing already contains panel layers from that work, list them in your summary as found and leave
them unchanged.

Finish with `finish_step`. The summary reports what the drawing contains (roofs, walls, glass, stone counts,
and whether it has roofs and walls), the layer map, the levels and where each came from, north and drain
directions and who gave them, every default or assumption you used, and any verify problems left.
