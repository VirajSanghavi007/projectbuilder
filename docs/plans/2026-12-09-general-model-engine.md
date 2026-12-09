# General Model Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the per-drawing model types (`walls_roofs` = Maitri, `skylight` = Yugee) with one General engine
that models every common shape from any drawing, plus small Specialised modules that only add what General cannot
draw. A new drawing runs through General first; only what General leaves over goes to a Specialised module, existing
or newly written.

**Architecture:**

```
drawing.dxf -> General: read -> roles -> heights -> elements -> leftovers
                                                       |            |
                                                       |            v
                                                       |   Specialised modules that claim them
                                                       |   (dome_glazing today; the fix agent writes new ones)
                                                       v            |
                                           model.json (one schema) <+
                                                       |
                                  export3d (glb, obj, dae)  +  general_revit.py (native walls, slabs, roofs;
                                                                 DirectShape for everything else)
```

- **General** (`projectbuilder/general/`) knows walls, glass, stone, slabs, pitched roofs and plain solids
  (any closed outline pushed up from a base to a top). Maitri is entirely General: its constants become defaults and
  project params, not code paths. Yugee's curb ring and vertical glass band are General too.
- **Specialised** (`projectbuilder/special/`) modules each say which leftovers they claim and turn them into
  elements. The only one today is `dome_glazing` (panes lifted onto a domed surface from a section profile), ported
  from skylight.
- **Auto routing:** after General runs, every outline on a solid layer that no element used is a leftover. Each
  Specialised module's `claims()` is tried on the leftovers; unclaimed leftovers show at the step 1 gate, and
  "Write a special module" hands them to the existing fix agent (`code_edit.py`), which writes a new module from
  `special/_template.py` plus a test, kept only if the whole suite passes (the existing rule).
- **Promotion:** every project records which Specialised modules it used (`drawing/specials.json`). A module used by
  2 or more projects is shown as a "promote to General" candidate in the gate notes. Promoting is a person's call
  and a normal code change; nothing moves by itself.

**Tech Stack:** Python 3.11, ezdxf, shapely, trimesh, pyRevit (Revit 2027), pytest + pytest-xdist.

**Spec:** this file (chat of 2026-12-09: "General -> Specialised, new drawings go to General when general, to a
Specialised module when not"). Background: `docs/specs/2026-12-08-projectbuilder-design.md`.

## Global Constraints

- One model.json schema for every project: today's walls_roofs keys (`units, origin_in_drawing, levels, walls,
  roofs, floors, slab_labels`) unchanged, plus `solids: [...]`, `special: {module name: {...}}`, `leftovers: [...]`.
  bipv, costing, sun, export3d and the Revit scripts keep reading the keys they read today.
- **Parity:** General on the Maitri drawing must give the same model as `walls_roofs` today (same wall count and
  kinds, roof ids and pitches, floor tops; wall and roof areas within 1%). General + `dome_glazing` on the Yugee
  drawing must give the same as `skylight` today (pane count, glass m2 within 1%, spring and crown within 10 mm).
  Both are checked by tests before the old modules are deleted.
- Existing projects keep opening: old params `model_type, layer_map, roof_layers, sky_levels, glass_layers` are
  translated on load (Task 6); nothing is lost.
- Constants: `DEFAULT_HEIGHT_MM = 3000.0`, `NOT_SOLID_WORDS = ("dim", "text", "anno", "grid", "title", "border",
  "frame", "defpoints", "viewport")`, `PROMOTE_AT = 2` projects.
- No em dashes anywhere (global rule). Tests: unit, smoke, integration gated by `accoreconsole_available` /
  `revit_available`; run with `-n 20`; mutation-check new modules with `~/.claude/scripts/mutate.py`.

## Review Focus

1. **A drawing with no LEVEL labels and no sections:** General still builds with 3000 mm defaults and lists every
   guessed layer at the gate. (Task 2 `test_heights_default_when_no_labels`.)
2. **Hatched walls with islands:** one ring with holes, never a filled block. (Task 1 `test_hatch_islands_become_holes`.)
3. **A layer that General and a Specialised module both want** (Yugee's glass): the special module's claim removes
   those outlines from General's glass so nothing is modelled twice. (Task 4 `test_claimed_outlines_leave_general`.)
4. **An old project folder** with `model_type: "skylight"` and `layer_map`: opens, translates, rebuilds the same model.
   (Task 6 `test_old_params_translate`.)
5. **A Specialised module that raises:** its claim is dropped with a gate note; General's model still saves.
   (Task 4 `test_broken_special_does_not_stop_the_build`.)

---

### Task 1: General reader and layer roles

**Files:**
- Create: `projectbuilder/general/__init__.py`, `projectbuilder/general/read.py`, `projectbuilder/general/roles.py`
- Create: `tests/projectbuilder/general_helpers.py` (synthetic DXF), `tests/projectbuilder/test_general_read.py`

**Interfaces:**
- `read.read_drawing(dxf: Path) -> Raw`, `Raw` a dict: `{"outlines": [{"id": "O1", "layer", "poly": Polygon,
  "from": "hatch"|"polyline"}], "circles": [{"layer", "c", "r"}], "texts": [{"text", "x", "y"}], "levels":
  [[value, x, y]], "pitches": [[deg, x, y]], "dimensions": [[measured, text]], "views": [{"box", "ids"}]}`.
  Closed LWPOLYLINE/POLYLINE, every HATCH boundary, inside blocks too (`arch_model._walk(..., "*")`); an outline
  inside a bigger one on the same layer becomes its hole; duplicates dropped (`arch_model.dedupe`); views from the
  shared `clusters()` (move `clusters, bounds, box_gap, level_fit, LEVEL_RE` out of skylight into `general/read.py`).
- `PITCH_RE = re.compile(r"(?:PITCH|ROOF\s*ANGLE|SLOPE)\D{0,6}(\d+(?:\.\d+)?)\s*(?:°|%%d|DEG)", re.I)`
- `roles.layer_roles(raw: Raw, params: dict) -> {layer: role}`, role in `wall, glass, stone, slab, roof, solid,
  ignore`. `params["layer_roles"]` wins; else words: `wall/brick/masonry` -> wall, `glass/glaz` -> glass (not
  `base/sealant/hatch`), `stone` -> stone, `slab/floor` -> slab, `roof` -> roof, `NOT_SOLID_WORDS` -> ignore, any
  other layer with outlines -> solid.
- `general_helpers.make_doc(labels=True, section=True, pitch_note=True, annotation=True)`: plan at the origin with
  `WALLS` hatch (outer 10000 x 8000, island 9600 x 7600), `SLAB` closed 10000 x 8000, `ROOF` closed 10600 x 8600
  centred with text `PITCH 20°` inside, `PLANTER` closed 2000 x 1000; a section at x 20000 with `WALLS` y 100..3100
  and `ROOF` y 3100..4900; labels `LEVEL 0.00MM` at y 100 and `LEVEL +3000MM` at y 3100; `TITLE-BORDER` around all.

- [ ] **Step 1:** Tests: `test_read_finds_hatches_polylines_texts`, `test_hatch_islands_become_holes` (WALLS area ==
  10000*8000 - 9600*7600, 1 interior), `test_pitch_re` (parametrized: "PITCH 20°" 20, "ROOF ANGLE 15%%d" 15,
  "PITCH 7.5 DEG" 7.5, "SLOPE 1:12" no match), `test_roles_from_words`, `test_roles_param_wins`,
  `test_annotation_layers_are_ignored`, `test_roles_on_maitri_layers` (rows from `data/` via
  `accoreconsole_available`: `A-wall-full` wall, `A-Glass` glass, `A-Stone` stone).
- [ ] **Step 2:** Run `uv run --no-sync pytest tests/projectbuilder/test_general_read.py -n 20`; fail.
- [ ] **Step 3:** Implement; skylight imports the moved helpers from `general.read` for now.
- [ ] **Step 4:** Run it and `-k skylight`; pass.
- [ ] **Step 5:** Commit `feat(projectbuilder): general drawing reader and layer roles`.

### Task 2: General heights

**Files:** Create `projectbuilder/general/heights.py`; test `tests/projectbuilder/test_general_heights.py`

**Interfaces:**
- `heights(raw: Raw, roles: dict, params: dict) -> {"levels": {name: mm}, "layers": {layer: {"base", "top",
  "source"}}}`. Per layer, first that applies: `params["layer_heights"][layer]` ("param"); the layer's min..max y in
  a non-plan view minus `level_fit(raw["levels"])["y0"]` ("section"); role defaults from `params["levels"]` keyed
  like walls_roofs' `LEVEL_KEYS` (wall 0..`Roof eave`, glass `GLASS_BASE_MM`..`Lintel`, stone 0..`STONE_TOP_MM`,
  slab top `Slab top`) ("levels"); lowest two LEVEL labels ("labels"); 0..`DEFAULT_HEIGHT_MM` ("default").
  Plan = the view with the most outlines, or `params["plan_box"]`.

- [ ] **Step 1:** Tests on `make_doc()`: `test_heights_from_section` (WALLS 0..3000, ROOF 3000..4800),
  `test_heights_param_wins`, `test_heights_from_labels_without_section`, `test_heights_default_when_no_labels`,
  `test_section_extent_is_per_layer` (PLANTER, not in the section, does not take WALLS' extent).
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Run; pass.
- [ ] **Step 5:** Commit `feat(projectbuilder): general heights from params, sections, labels`.

### Task 3: General elements and Maitri parity

**Files:**
- Create: `projectbuilder/general/elements.py`, `tests/projectbuilder/test_general_elements.py`,
  `tests/projectbuilder/test_general_parity.py`

**Interfaces:**
- `build(raw: Raw, params: dict, claimed: set[str] = frozenset()) -> tuple[model, contents]`. Outlines whose id is in
  `claimed` are skipped. Walls, glass and stone go through `arch_model.wall_pieces / glass_pieces / drop_covered`;
  roofs through `clean_roof` + `arch_model.place_roofs` (pitch from notes, `slope_down` param, `roof_offset`
  param); slabs and floor labels through `arch_model.build_model`'s slab rules. Role `solid` -> `model["solids"]`:
  `{"id", "layer", "outline", "holes", "base", "top"}`. Every outline used by an element is recorded;
  the rest of the non-ignored outlines go to `model["leftovers"]` as ids with layer and area.
- `contents`: walls_roofs' keys plus `solids`, `leftovers`, `guessed` (layers with source "default").
- Maitri constants in `arch_model` (`GROUND_BOX`, layer names, `SLOPE_DOWN`, `LEVELS`) stop being read by General;
  the parity test passes them as params, which is what a project's saved params already hold.

- [ ] **Step 1:** Tests: `test_build_on_sample` (walls from the WALLS ring, ROOF pitched 20 with `slope_down`,
  PLANTER a solid 0..3000, nothing left over), `test_claimed_outlines_are_skipped`, `test_unknown_shape_is_leftover`
  (an outline on a `solid` layer inside an ignored view box is not a leftover; one General cannot place is);
  `test_maitri_parity` (`accoreconsole_available`: walls_roofs `build` vs General `build` with the Maitri project
  params; counts equal, areas within 1%).
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Run; pass.
- [ ] **Step 5:** Commit `feat(projectbuilder): general elements with Maitri parity`.

### Task 4: Specialised modules and dome_glazing

**Files:**
- Create: `projectbuilder/special/__init__.py`, `projectbuilder/special/_template.py`,
  `projectbuilder/special/dome_glazing.py`, `tests/projectbuilder/test_special.py`
- Test data: reuse `tests/projectbuilder/skylight_helpers.make_doc`

**Interfaces:**
- `@dataclass(frozen=True) class Special: name, title, params: dict, check_param, claims: Callable[[Raw, model],
  Claim | None], build: Callable[[Raw, model, Claim, params], dict], scene: Callable[[dict], list[trimesh.Trimesh]]`.
  `Claim = {"ids": set[str], "why": str}`.
- `special.specials() -> {name: Special}` (every public module in the folder, like `modeltypes.load_types` today).
- `special.apply(raw, params, general_build) -> (model, contents)`: run `claims` of each module (or only
  `params["specials"]` when set) on General's first model; rebuild General with all claimed ids; put each module's
  `build` output in `model["special"][name]`; a module that raises is dropped with a `contents["notes"]` line.
- `dome_glazing`: claims glass outlines in the plan view when a same-width second view on glass layers exists and
  there are >= 20 panes (skylight's detect rule); its `build` is skylight's `make_model` glazing, surface and oculus
  part; the curb ring and vertical band are not its job (General makes them as `wall`/`glass` solids from the
  frame outline and `sky_levels` become `layer_heights`).
- `_template.py`: a commented minimal module (not loaded: leading underscore) the fix agent copies.

- [ ] **Step 1:** Tests: `test_specials_registry`, `test_claimed_outlines_leave_general`,
  `test_broken_special_does_not_stop_the_build`, `test_specials_param_limits_the_run`,
  `test_yugee_parity` (synthetic dome: 20 panes, spring 2000, crown 3000 as in `skylight_helpers`; and the real
  Yugee drawing under `accoreconsole_available`: pane count and glass m2 equal to skylight's within 1%).
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Run; pass.
- [ ] **Step 5:** Commit `feat(projectbuilder): specialised modules; dome_glazing from skylight`.

### Task 5: One scene, one Revit build

**Files:**
- Modify: `projectbuilder/export3d.py` (`_prism(..., holes=())`; `model_scene` adds `solids` and each
  `special[name]` via that module's `scene`; `export_all` no longer asks a type)
- Rename: `dynamo/maitri_revit.py` -> `dynamo/general_revit.py`, `dynamo/maitri_readback.py` ->
  `dynamo/general_readback.py`; add a `solids()` step (DirectShape per solid) and `special()` step (DirectShape from
  the same meshes, passed in as a `MESHES` json of triangles written by step 2)
- Test: `tests/projectbuilder/test_export3d.py`, `tests/test_dynamo.py`

- [ ] **Step 1:** Tests: `test_prism_with_hole_volume`, `test_scene_has_solids_and_special_nodes`,
  `test_meshes_json_matches_scene` (triangle count), and the existing Revit integration test renamed, under
  `revit_available`, asserting DirectShapes == solids + special meshes.
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Run; pass.
- [ ] **Step 5:** Commit `feat(projectbuilder): one scene and one Revit build for General and specials`.

### Task 6: Wire the steps, remove model types

**Files:**
- Modify: `projectbuilder/steps/drawing.py`, `projectbuilder/steps/model.py`, `projectbuilder/bipv/__init__.py`,
  `projectbuilder/project.py` (param translation on load), `projectbuilder/prompts/drawing.md`,
  `projectbuilder/prompts/system.md`, `projectbuilder/README.md`
- Delete: `projectbuilder/modeltypes/`, `tests/projectbuilder/test_modeltypes.py`,
  `tests/projectbuilder/test_modeltype_dispatch.py` (after Tasks 3 and 4 parity pass; their still-relevant cases move
  to `test_general_*` and `test_special.py`)

**Interfaces:**
- Step 1 tools: `build_model` = `special.apply(read_drawing(dxf), params, general.elements.build)`;
  `detect_model_type` is replaced by `list_specials` (what each module would claim, with why).
- `project.translate_params(params: dict) -> dict`: `layer_map` -> `layer_roles`; `roof_layers` -> roof roles;
  `sky_levels` -> `layer_heights` of the curb layers; `model_type: "skylight"` -> `specials: ["dome_glazing"]`;
  `model_type: "walls_roofs"` dropped.
- Step 1 gate: leftovers table (id, layer, area m2) and the "promote to General" line for any module in
  `specials.json` of `PROMOTE_AT` or more projects.

- [ ] **Step 1:** Tests: `test_old_params_translate` (a copied old skylight project and a Maitri project rebuild to
  the parity models), `test_gate_lists_leftovers`, `test_promote_candidate_note`, and the existing
  `test_e2e.py` / `test_step_model.py` updated to the new tool names.
- [ ] **Step 2:** Run the full suite `uv run --no-sync pytest tests -n 20`; fix until green.
- [ ] **Step 3:** Commit `refactor(projectbuilder): steps run General then specials; model types removed`.

### Task 7: Auto routing to a new Specialised module

**Files:**
- Modify: `projectbuilder/prompts/fix.md` (a "new special module" section), `projectbuilder/server.py` and
  `projectbuilder/static/app.js` (a "Write a special module" button on the leftovers table that opens a fix with the
  leftover ids), `projectbuilder/runner.py` (fix request carries the ids)
- Test: `tests/projectbuilder/test_special_fix.py`

**Interfaces:**
- The fix agent gets: leftover ids with layer, area and a crop of `read.png`; instructions to copy `_template.py` to
  `special/<name>.py`, add `tests/projectbuilder/test_special_<name>.py` built from a synthetic DXF of the leftover
  shape, and re-run `build_model`. `code_edit.finish()` keeps it only if the full suite passes (unchanged rule).

- [ ] **Step 1:** Tests with the fake LLM (`tests/projectbuilder/fakes.py`): `test_leftovers_open_a_fix_with_ids`,
  `test_new_special_is_picked_up_without_registration` (a module written into a tmp special folder claims the
  leftover on the next build), `test_failed_special_fix_reverts`.
- [ ] **Step 2:** Run; fail. **Step 3:** Implement. **Step 4:** Run full suite; pass.
- [ ] **Step 5:** Smoke: `uv run --no-sync python -m projectbuilder`, open the synthetic project, see the leftovers
  table and the button. Mutation-check `general/` and `special/__init__.py`; add tests for survivors.
- [ ] **Step 6:** Commit `feat(projectbuilder): leftovers route to new specialised modules`.

## Later (not in this plan)

- Heights per element instead of per layer (two roofs on one layer at different heights).
- Swept profiles (vaults, curved roofs) as the likely first promotion from Specialised to General.
