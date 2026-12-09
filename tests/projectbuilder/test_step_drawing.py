"""Step 1 (read and clean the drawing): tools, params, check and gate, on tiny DXFs built here."""
import json
from pathlib import Path

import ezdxf
import pytest
from shapely.geometry import box

from projectbuilder.project import Project
from projectbuilder.steps import SPECS, StepContext
from projectbuilder.steps import drawing as dr

ROOT = Path(__file__).resolve().parents[2]
ARCH_DWG = ROOT / "data" / "261017_Maitri_Architectural Drawings.dwg"


def _ring(x0=0, y0=0, w=6000, h=4000, t=230):
    return [box(x0, y0, x0 + w, y0 + t), box(x0, y0 + h - t, x0 + w, y0 + h), box(x0, y0, x0 + t, y0 + h),
            box(x0 + w - t, y0, x0 + w, y0 + h)]


def _dxf(path: Path, walls=True, texts=()):
    doc = ezdxf.new()
    msp = doc.modelspace()
    if walls:
        for p in _ring():
            h = msp.add_hatch(dxfattribs={"layer": "W"})
            h.paths.add_polyline_path(list(p.exterior.coords)[:-1], is_closed=True)
    for t, at in texts:
        msp.add_text(t, dxfattribs={"insert": at, "layer": "TXT"})
    doc.saveas(path)
    return path


def _ctx(tmp_path, **kw) -> StepContext:
    src = _dxf(tmp_path / "plan.dxf", **kw)
    p = Project.create(tmp_path / "projects", "t1", src, "a small test house in Pune")
    return StepContext(project=p)


def _tools(ctx):
    return {t.name: t for t in SPECS["drawing"].tools(ctx)}


LM = {"layer_map": {"wall": ["W"], "glass": [], "stone": []}}


def test_spec_registered_with_all_tools(tmp_path):
    ctx = _ctx(tmp_path)
    assert SPECS["drawing"].name == "drawing" and SPECS["drawing"].title
    assert set(_tools(ctx)) == {"dwg_to_dxf", "list_layers", "list_specials", "read_labels", "set_params",
                                "clean_roofs", "roof_offset_fit", "build_model", "verify_drawing",
                                "render_plan"}


def test_set_params_rejects_unknown_and_bad_types(tmp_path):
    ctx = _ctx(tmp_path)
    t = _tools(ctx)["set_params"]
    out = t.fn({"params_json": json.dumps({
        "north_deg": 12.5, "levels": {"Slab top": 300, "Roof eave": 3600},
        "slope_down": {"R1": "S"}, "roof_offset": [100, -200], "ground_box": None,
        "clad": {"name": "ACP", "thickness": 20}, "site": {"lat": 18.5, "lon": 73.9, "tz": "Asia/Kolkata"},
        "components": ["roof_tiles", "spandrel"], "roof_layers": ["Roof"],
        "layer_map": {"wall": ["W"], "glass": ["G"], "stone": [], "wall_from": "both"},
        "colour": "red"})})
    assert out["rejected"] == {"colour": "unknown key"}
    p = ctx.project.params
    assert p["north_deg"] == 12.5 and p["levels"] == {"Slab top": 300, "Roof eave": 3600}
    assert p["site"]["tz"] == "Asia/Kolkata" and p["roof_offset"] == [100, -200]
    assert json.loads((ctx.project.root / "state.json").read_text())["params"]["north_deg"] == 12.5
    bad = t.fn({"params_json": json.dumps({
        "north_deg": "north", "levels": {"Floor 2": 3000}, "slope_down": {"R1": "up"},
        "roof_offset": [1], "ground_box": [0, 0, 1], "clad": {"name": "x"}, "site": {"lat": 99, "lon": 0, "tz": "x"},
        "components": ["rocket"], "roof_layers": "Roof", "layer_map": {"wall": "W"}})})
    assert set(bad["rejected"]) == {"north_deg", "levels", "slope_down", "roof_offset", "ground_box", "clad",
                                    "site", "components", "roof_layers", "layer_map"}
    assert ctx.project.params["north_deg"] == 12.5          # bad values never merge
    assert "params_json" in t.fn({"params_json": "{not json"})["rejected"]
    assert t.fn({"params_json": "[1]"})["rejected"] == {"params_json": "must be a JSON object"}


def test_validate_params_merges_levels_and_slope():
    good, bad = dr.validate_params({"levels": {"EGL": 0}, "slope_down": {"R2": "NE"}, "north_deg": 0})
    assert not bad and good == {"levels": {"EGL": 0}, "slope_down": {"R2": "NE"}, "north_deg": 0}
    _, bad = dr.validate_params({"north_deg": True, "levels": {"EGL": "0"}, "roof_offset": ["a", 1]})
    assert set(bad) == {"north_deg", "levels", "roof_offset"}
    good, bad = dr.validate_params({"roof_offset": None, "clad": None, "ground_box": [0, 0, 10, 10]})
    assert not bad and good["ground_box"] == [0, 0, 10, 10]
    _, bad = dr.validate_params({"ground_box": [10, 0, 0, 10]})
    assert "ground_box" in bad
    _, bad = dr.validate_params({"layer_map": {"wall": ["W"], "wall_from": "paint"}})
    assert "layer_map" in bad


def test_build_model_tool_writes_model_and_reports_has(tmp_path):
    ctx = _ctx(tmp_path)
    t = _tools(ctx)
    t["set_params"].fn({"params_json": json.dumps(LM)})
    assert Path(t["dwg_to_dxf"].fn({})["dxf"]).is_file()
    out = t["build_model"].fn({})
    assert out["has"] == {"roofs": False, "walls": True, "solids": False} and out["walls"] == 4
    m = json.loads((ctx.project.step_dir("drawing") / "model.json").read_text())
    assert len(m["walls"]) == 4 and m["roofs"] == [] and len(m["floors"]) == 1
    assert m["origin_in_drawing"] == [0.0, 0.0]
    assert json.loads((ctx.project.step_dir("drawing") / "contents.json").read_text())["walls"] == 4


def test_build_model_with_roofs_reports_roofs_without_drain(tmp_path):
    ctx = _ctx(tmp_path)
    t = _tools(ctx)
    t["set_params"].fn({"params_json": json.dumps({**LM, "slope_down": {"R1": "S"}})})
    t["dwg_to_dxf"].fn({})
    roof = {"id": "R1", "pitch_deg": 8.0, "outline_mm": [[-300, -300], [6300, -300], [6300, 4300], [-300, 4300]]}
    r2 = {"id": "R2", "pitch_deg": 8.0, "outline_mm": [[0, 9000], [1000, 9000], [1000, 9900]]}
    (ctx.project.step_dir("drawing") / "roofs.json").write_text(json.dumps({"roofs": [roof, r2]}))
    out = t["build_model"].fn({})
    assert out["has"] == {"roofs": True, "walls": True, "solids": False} and out["roofs_modelled"] == ["R1"]
    assert out["roofs_without_drain"] == ["R2"]
    fits = t["roof_offset_fit"].fn({})
    assert fits[0]["offset"] == [0, 0] and fits[0]["cover"] > 0.9


def test_roof_offset_fit_refines_past_the_box_candidates(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    t = _tools(ctx)
    t["set_params"].fn({"params_json": json.dumps(LM)})
    t["dwg_to_dxf"].fn({})
    stray = [box(-9000, -5000, -8800, -4800), box(13000, 9000, 13200, 9200)]   # box-centre candidate is 900 mm off
    import arch_model as am
    from projectbuilder.general import elements
    real = elements.arch_layers
    monkeypatch.setattr(elements, "arch_layers", lambda *a, **k: ({**real(*a, **k)[0], am.STONE_LAYER: stray}, []))
    roof = {"id": "R1", "pitch_deg": 8.0, "outline_mm": [[50000, 0], [56000, 0], [56000, 4000], [50000, 4000]]}
    (ctx.project.step_dir("drawing") / "roofs.json").write_text(json.dumps({"roofs": [roof]}))
    fits = t["roof_offset_fit"].fn({})
    # cover is flat while the roof stays inside the footprint grown by FLOOR_INSET_MM
    assert abs(fits[0]["offset"][0] + 50000) <= am.FLOOR_INSET_MM and abs(fits[0]["offset"][1]) <= am.FLOOR_INSET_MM
    assert fits[0]["cover"] == 1.0 and len(fits) == 5
    assert [f["cover"] for f in fits] == sorted((f["cover"] for f in fits), reverse=True)


def test_check_flags_empty_drawing(tmp_path):
    ctx = _ctx(tmp_path, walls=False)
    spec = SPECS["drawing"]
    assert any("model.json" in p for p in spec.check(ctx))
    t = _tools(ctx)
    t["dwg_to_dxf"].fn({})
    t["build_model"].fn({})
    probs = spec.check(ctx)
    assert any("the drawing gave nothing to model" in p for p in probs)
    assert any("verify_drawing" in p for p in probs)


def test_check_returns_verify_problems_and_ok_when_clean(tmp_path):
    ctx = _ctx(tmp_path, texts=[("TOC +275mm", (500, 500))])
    t = _tools(ctx)
    t["set_params"].fn({"params_json": json.dumps(LM)})
    t["dwg_to_dxf"].fn({})
    t["build_model"].fn({})
    rep = t["verify_drawing"].fn({})
    assert rep["problems"] == [] and rep["walls"]["overlap_pct"] > 95
    assert SPECS["drawing"].check(ctx) == []
    t["set_params"].fn({"params_json": json.dumps({"levels": {"Slab top": 400}})})
    t["build_model"].fn({})
    rep = t["verify_drawing"].fn({})
    assert any("TOC +275" in p for p in rep["problems"])
    assert SPECS["drawing"].check(ctx) == rep["problems"]


def test_gate_shows_counts_and_plan_png(tmp_path):
    ctx = _ctx(tmp_path)
    t = _tools(ctx)
    t["set_params"].fn({"params_json": json.dumps(LM)})
    t["dwg_to_dxf"].fn({})
    t["build_model"].fn({})
    t["verify_drawing"].fn({})
    assert t["render_plan"].fn({})["png"].endswith("plan.png")
    ctx.project.step("drawing")["summary"] = "4 walls, no roofs"
    g = SPECS["drawing"].gate(ctx)
    assert set(g) == {"summary", "metrics", "images", "glb", "tables", "charts", "notes"}
    assert g["summary"] == "4 walls, no roofs" and g["glb"] is None
    assert g["metrics"]["walls"] == 4 and g["metrics"]["roofs"] == 0 and g["metrics"]["has"]["walls"] is True
    assert g["images"] == ["drawing/read.png", "drawing/plan.png"]
    assert (ctx.project.root / "drawing" / "plan.png").stat().st_size > 1000
    assert [tb["title"] for tb in g["tables"]] == ["Levels (mm)", "Roofs"]
    assert g["tables"][0]["rows"][1] == ["Slab top", 275.0]


def test_gate_before_any_output_is_empty_but_valid(tmp_path):
    g = SPECS["drawing"].gate(_ctx(tmp_path))
    assert g["images"] == [] and g["metrics"] == {} and g["tables"] == []


def test_list_layers_and_read_labels(tmp_path):
    ctx = _ctx(tmp_path, texts=[("TOC +275mm", (500, 500)), ("SLAB LVL +450", (1000, 1000)),
                                ("Roof angle 8 degrees", (2000, 2000)), ("+3900 B.O. SLAB", (0, 0))])
    t = _tools(ctx)
    t["dwg_to_dxf"].fn({})
    layers = {r["layer"]: r for r in t["list_layers"].fn({})}
    assert layers["W"]["entities"] == 4 and layers["W"]["hatches"] == 4 and layers["W"]["closed_polylines"] == 0
    assert len(layers["TXT"]["sample_texts"]) == 3
    lab = t["read_labels"].fn({})
    assert lab["levels"]["toc"] == {275: 1} and lab["levels"]["roof_angle"] == {8.0: 1}
    assert lab["slab_labels"] == [[1000.0, 1000.0, 450]]
    assert any("Roof angle 8" in n["text"] for n in lab["roof_notes"])


def test_tools_need_dxf_first(tmp_path):
    ctx = _ctx(tmp_path)
    with pytest.raises(FileNotFoundError, match="dwg_to_dxf"):
        _tools(ctx)["build_model"].fn({})


def test_brief_mentions_ask_for_drain_direction_and_never_invent():
    b = SPECS["drawing"].brief()
    low = b.lower()
    for want in ("never invent", "drain", "ask_human", "list_layers", "read_labels", "cladding",
                 "site location", "toc", "slab lvl", "partner"):
        assert want in low, want
    assert "—" not in b


# ---------- integration: the Maitri drawing, no LLM ----------

MAITRI = {"layer_map": {"wall": ["A-wall-full"], "glass": ["A-Glass"], "stone": ["A-Stone"]},
          "ground_box": [-160000.0, 186000.0, -105000.0, 222000.0], "roof_layers": ["A Roof", "A Elevation 03"],
          "north_deg": 0.0, "slope_down": {"R1": "S", "R2": "E", "R3": "N", "R5": "S"},
          "levels": {"EGL": 0, "Slab top": 275, "Lintel": 2825, "Roof eave": 3900}}


def test_drawing_tools_on_maitri_dwg(accoreconsole_available, tmp_path):
    if not ARCH_DWG.exists():
        pytest.skip("Maitri DWG missing")
    p = Project.create(tmp_path / "projects", "maitri", ARCH_DWG, "Maitri house")
    ctx = StepContext(project=p)
    t = _tools(ctx)
    t["dwg_to_dxf"].fn({})
    assert t["set_params"].fn({"params_json": json.dumps(MAITRI)})["rejected"] == {}
    assert len(t["clean_roofs"].fn({})["roofs"]) >= 4
    fits = t["roof_offset_fit"].fn({})
    import arch_model as am
    assert abs(fits[0]["offset"][0] - am.ROOFPLAN_TO_GROUND[0]) < 300 and abs(fits[0]["offset"][1]) < 300
    t["set_params"].fn({"params_json": json.dumps({"roof_offset": fits[0]["offset"]})})
    out = t["build_model"].fn({})
    assert out["roofs"] >= 4 and len(out["roofs_modelled"]) == 4 and out["walls_modelled"] == 96
    assert out["has"] == {"roofs": True, "walls": True, "solids": False}
    rep = t["verify_drawing"].fn({})
    assert rep["walls"]["overlap_pct"] > 95


# ---------- edges the mutation check found unpinned ----------

def test_validate_params_more_bad_values():
    for bad in ({"roof_layers": []}, {"layer_map": {"walls": ["W"]}}, {"north_deg": 400},
                {"clad": {"name": "ACP", "thickness": 0}}, {"clad": {"name": "ACP", "thickness": "20"}}):
        assert set(dr.validate_params(bad)[1]) == set(bad), bad


def test_levels_and_slope_add_up_across_calls(tmp_path):
    ctx = _ctx(tmp_path)
    t = _tools(ctx)["set_params"]
    t.fn({"params_json": json.dumps({"levels": {"Slab top": 300}, "slope_down": {"R1": "S"}, "roof_layers": ["A"]})})
    t.fn({"params_json": json.dumps({"levels": {"Lintel": 2700}, "slope_down": {"R2": "N"}, "roof_layers": ["B"]})})
    p = ctx.project.params
    assert p["levels"] == {"Slab top": 300, "Lintel": 2700} and p["slope_down"] == {"R1": "S", "R2": "N"}
    assert p["layer_roles"] == {"B": "roof"} and "roof_layers" not in p


def _with_glass_and_open_line(path: Path):
    doc = ezdxf.readfile(str(path))
    msp = doc.modelspace()
    msp.add_lwpolyline([(1000, -40), (3000, -40), (3000, 40), (1000, 40)], close=True, dxfattribs={"layer": "G"})
    msp.add_lwpolyline([(0, 0), (500, 500), (900, 0)], close=False, dxfattribs={"layer": "G"})
    doc.saveas(path)


def test_ground_box_counts_and_open_polylines(tmp_path):
    ctx = _ctx(tmp_path)
    t = _tools(ctx)
    t["dwg_to_dxf"].fn({})
    _with_glass_and_open_line(ctx.project.step_dir("drawing") / "drawing.dxf")
    g = {r["layer"]: r for r in t["list_layers"].fn({})}["G"]
    assert g["entities"] == 2 and g["closed_polylines"] == 1
    lm = {"layer_map": {"wall": ["W"], "glass": ["G"], "stone": []}}
    t["set_params"].fn({"params_json": json.dumps(lm)})
    out = t["build_model"].fn({})
    assert out["walls_modelled"] == 4 and out["glass_modelled"] == 1
    t["set_params"].fn({"params_json": json.dumps({"ground_box": [50000, 50000, 60000, 60000]})})
    assert t["build_model"].fn({})["walls"] == 0


def test_north_and_roof_offset_params_reach_the_model(tmp_path):
    ctx = _ctx(tmp_path)
    t = _tools(ctx)
    t["dwg_to_dxf"].fn({})
    roof = {"id": "R1", "pitch_deg": 8.0, "outline_mm": [[-300, -300], [6300, -300], [6300, 4300], [-300, 4300]],
            "north_deg_from_drawing_up": 0.0}
    (ctx.project.step_dir("drawing") / "roofs.json").write_text(
        json.dumps({"north_deg_from_drawing_up": 0.0, "roofs": [roof]}))
    t["set_params"].fn({"params_json": json.dumps({**LM, "slope_down": {"R1": "S"}, "north_deg": 180,
                                                   "roof_offset": [1000, 0]})})
    t["build_model"].fn({})
    m = json.loads((ctx.project.step_dir("drawing") / "model.json").read_text())
    r = m["roofs"][0]
    a, b = r["outline"][r["eave_edge"]], r["outline"][(r["eave_edge"] + 1) % 4]
    ox, oy = m["origin_in_drawing"]
    assert (ox, oy) == (0.0, -1000.0)                 # lower left of walls and shifted roofs
    assert a[1] == b[1] == 4300 - oy                  # north is drawing-down, so "S" drains to the top edge
    assert min(p[0] for p in r["outline"]) == 700     # shifted by the roof_offset


def test_render_plan_uses_ground_box_as_view(tmp_path, monkeypatch):
    import render_preview
    seen = {}
    monkeypatch.setattr(render_preview, "render", lambda dxf, png, view=None, **k: seen.setdefault("view", view) or png)
    ctx = _ctx(tmp_path)
    t = _tools(ctx)
    t["dwg_to_dxf"].fn({})
    t["set_params"].fn({"params_json": json.dumps({"ground_box": [1, 2, 3, 4]})})
    t["render_plan"].fn({})
    assert seen["view"] == (1, 3, 2, 4)


def test_check_flags_stale_verify_and_gate_lists_problems(tmp_path):
    import os
    ctx = _ctx(tmp_path, texts=[("TOC +275mm", (500, 500))])
    t = _tools(ctx)
    t["set_params"].fn({"params_json": json.dumps({**LM, "levels": {"Slab top": 400}})})
    t["dwg_to_dxf"].fn({})
    t["build_model"].fn({})
    rep = t["verify_drawing"].fn({})
    g = SPECS["drawing"].gate(ctx)
    assert g["images"] == ["drawing/read.png"]        # no plan.png yet, the read plan is there
    assert [f"problem: {p}" for p in rep["problems"]] == g["notes"][:len(rep["problems"])] and rep["problems"]
    d = ctx.project.step_dir("drawing")
    old = (d / "model.json").stat().st_mtime - 10
    os.utime(d / "verify.json", (old, old))
    assert any("older than model.json" in p for p in SPECS["drawing"].check(ctx))



def test_build_model_writes_the_read_plan_and_the_gate_shows_it_first(tmp_path):
    """Audit fix A4: the reviewer sees what was read (read.png) in the centre, the drawing (plan.png) below."""
    ctx = _ctx(tmp_path)
    t = _tools(ctx)
    t["set_params"].fn({"params_json": json.dumps(LM)})
    t["dwg_to_dxf"].fn({})
    rep = t["build_model"].fn({})
    d = ctx.project.root / "drawing"
    assert rep["read_plans"] == ["drawing/read.png"] and (d / "read.png").stat().st_size > 5000
    assert SPECS["drawing"].gate(ctx)["images"] == ["drawing/read.png"]
    t["render_plan"].fn({})
    assert SPECS["drawing"].gate(ctx)["images"] == ["drawing/read.png", "drawing/plan.png"]
