"""Model type skylight: unit tests on the made-up dome drawing (skylight_helpers) and smoke tests of steps 1 and 2
with model_type skylight. The real Yugee DWG is in test_skylight_integration.py."""

import copy
import json
import math
from pathlib import Path

import pytest

import skylight_helpers as sh
from projectbuilder.modeltypes import skylight as sk
from projectbuilder.modeltypes import walls_roofs
from projectbuilder.project import Project
from projectbuilder.steps import SPECS, StepContext
from projectbuilder.steps import drawing as dr
from projectbuilder.steps import model as mo



@pytest.fixture(scope="module")
def raw(tmp_path_factory):
    return sk.read_drawing(sh.make_dxf(tmp_path_factory.mktemp("sky") / "dome.dxf"))


@pytest.fixture(scope="module")
def built(raw):
    return sk.make_model(raw, {})


def _square(x0, y0, s, layer="GLASS"):
    return {"layer": layer, "pts": [(x0, y0), (x0 + s, y0), (x0 + s, y0 + s), (x0, y0 + s)]}


# ---------- params and detect ----------

@pytest.mark.parametrize("key,value,ok", [
    ("glass_layers", ["GLASS"], True), ("glass_layers", [], False), ("glass_layers", ["GLASS", ""], False),
    ("glass_layers", "GLASS", False),
    ("plan_box", None, True), ("plan_box", [0, 0, 10, 10], True), ("plan_box", [10, 0, 0, 10], False),
    ("plan_box", [0, 10, 10, 0], False), ("plan_box", [5, 0, 5, 10], False), ("plan_box", [0, 5, 10, 5], False), ("plan_box", [0, 0, 10], False), ("section_box", [0, 0, 1, 1], True),
    ("sky_levels", {"base": 17120}, True), ("sky_levels", {"base": 1, "curb_top": 2}, True),
    ("sky_levels", {"spring": 1}, False), ("sky_levels", {"base": "x"}, False), ("sky_levels", [1], False),
    ("glass_thickness", 30, True), ("glass_thickness", 0, False), ("glass_thickness", 1000, True),
    ("glass_thickness", 1001, False), ("curb_width", 190, True), ("curb_width", -1, False),
    ("oculus_radius", 0, True), ("oculus_radius", 50000, True), ("oculus_radius", -1, False),
    ("oculus_radius", 50001, False), ("oculus_radius", "big", False),
])
def test_check_param(key, value, ok):
    assert (sk.check_param(key, value) is None) == ok


def test_check_param_unknown_key():
    assert sk.check_param("levels", {}) == "unknown key"


def test_glass_layer_names():
    assert sk._is_glass_layer("GLASS") and sk._is_glass_layer("-glass") and sk._is_glass_layer("A-GLAZING")
    assert not sk._is_glass_layer("glass base") and not sk._is_glass_layer("GLASS_SEALANT")
    assert not sk._is_glass_layer("glass hatch") and not sk._is_glass_layer("0_STEEL")


YUGEE_ROWS = [
    {"layer": "GLASS", "entities": 300, "closed_polylines": 120, "hatches": 0, "sample_texts": []},
    {"layer": "-glass", "entities": 90, "closed_polylines": 40, "hatches": 0, "sample_texts": []},
    {"layer": "level", "entities": 6, "closed_polylines": 0, "hatches": 0,
     "sample_texts": ["LEVEL +17120MM", "RECTANGULAR DOME SKYLIGHT"]},
    {"layer": "0_STEEL", "entities": 400, "closed_polylines": 30, "hatches": 2, "sample_texts": []},
]


def test_detect_scores_each_sign():
    full = sk.detect(YUGEE_ROWS)
    assert full["score"] == pytest.approx(0.9) and len(full["why"]) == 3
    assert "GLASS" in full["why"][0] and "LEVEL +17120MM" in full["why"][2]
    few = [dict(r, closed_polylines=19) if "glass" in r["layer"].lower() else r for r in YUGEE_ROWS]
    assert sk.detect(few)["score"] == pytest.approx(0.4)
    twenty = [dict(r, closed_polylines=20) if "glass" in r["layer"].lower() else r for r in YUGEE_ROWS]
    assert sk.detect(twenty)["score"] == pytest.approx(0.9)
    named = [{"layer": "DOME", "entities": 1, "closed_polylines": 0, "hatches": 0, "sample_texts": []}]
    assert sk.detect(named)["score"] == pytest.approx(0.25)
    assert sk.detect([]) == {"score": 0.0, "why": ["no glass layers with panes"]}


def test_detect_beats_walls_roofs_on_a_skylight_sheet():
    assert sk.detect(YUGEE_ROWS)["score"] > walls_roofs.TYPE.detect(YUGEE_ROWS)["score"]


# ---------- reading ----------

def test_read_drawing_finds_glass_circles_levels_dimensions(raw):
    layers = {p["layer"] for p in raw["glass_polys"]}
    assert layers == {"GLASS", "-glass"}                                   # 0_STEEL is not glass
    plan = [p for p in raw["glass_polys"] if p["layer"] == "GLASS"]
    assert len(plan) == 12 + 8 + 1                                         # squares, triangles, frame
    assert len([p for p in raw["glass_polys"] if p["layer"] == "-glass"]) == 8
    assert raw["circles"] == [{"layer": "GLASS", "c": [5000.0, 5000.0], "r": 700.0}]
    assert [v for v, _, _ in raw["levels"]] == [0.0, 1000.0, 1500.0]
    assert raw["levels"][1] == [1000.0, 30000.0, 1100.0]
    assert sorted(t for _, t in raw["dimensions"]) == ["", "D90"] or len(raw["dimensions"]) == 2


def test_read_drawing_block_points_are_transformed(tmp_path):
    doc = sh.make_doc()
    doc.modelspace().query("INSERT").first.dxf.insert = (1000, 0)
    doc.saveas(tmp_path / "moved.dxf")
    raw = sk.read_drawing(tmp_path / "moved.dxf")
    xs = [x for p in raw["glass_polys"] if p["layer"] == "-glass" for x, _ in p["pts"]]
    assert min(xs) == pytest.approx(sh.ELEV_CENTRE_X - 2000 + 1000)


def test_read_drawing_named_layers_only(tmp_path):
    raw = sk.read_drawing(sh.make_dxf(tmp_path / "d.dxf"), ["0_STEEL"])
    assert [p["layer"] for p in raw["glass_polys"]] == ["0_STEEL"] and raw["circles"] == []


def test_outline_open():
    assert sk._outline_open([(0, 0), (1, 0), (1, 1)])
    assert sk._outline_open([(0, 0), (1, 0), (1, 1), (0.5, 2)]) is False
    assert sk._outline_open([(0, 0), (1, 0), (1, 1), (0, 0.9)])            # ends within 1 mm
    assert sk._outline_open([(0, 0), (1, 0), (1, 1), (0, 1.0)])            # exactly 1 mm
    assert not sk._outline_open([(0, 0), (1, 0), (1, 1), (0, 1.1)])
    assert not sk._outline_open([(0, 0), (1, 0)])


def test_open_polyline_that_is_not_an_outline_is_skipped(tmp_path):
    import ezdxf
    doc = ezdxf.new()
    doc.layers.add("GLASS")
    doc.modelspace().add_lwpolyline([(0, 0), (900, 0), (900, 900), (0, 800)], dxfattribs={"layer": "GLASS"})
    doc.saveas(tmp_path / "o.dxf")
    assert sk.read_drawing(tmp_path / "o.dxf")["glass_polys"] == []


# ---------- views ----------

def test_gap_and_bounds():
    assert sk._bounds([(1, 5), (3, 2)]) == (1, 2, 3, 5)
    assert sk._gap((0, 0, 1, 1), (3, 0, 4, 1)) == 2
    assert sk._gap((0, 0, 1, 1), (0, 4, 1, 5)) == 3
    assert sk._gap((0, 0, 2, 2), (1, 1, 3, 3)) == 0


def test_clusters_single_link():
    a, b, c = _square(0, 0, 100), _square(1500, 0, 100), _square(3100, 0, 100)
    groups = sk.clusters([a, c, b])                       # b joins a and c, which were apart
    assert len(groups) == 1 and groups[0]["box"] == (0, 0, 3200, 100)
    assert len(sk.clusters([a, c])) == 2
    assert len(sk.clusters([a, b], gap=1399)) == 2 and len(sk.clusters([a, b], gap=1400)) == 1


def test_find_views_plan_and_section(raw):
    v = sk.find_views(raw["glass_polys"])
    assert len(v["plan"]) == 21 and len(v["section"]) == 8 and len(v["views"]) == 2
    assert all(p["layer"] == "-glass" for p in v["section"])


def test_find_views_boxes_override(raw):
    v = sk.find_views(raw["glass_polys"], plan_box=[2900, 2900, 5100, 5100])
    assert len(v["plan"]) == 6                                           # two squares, two diagonal panes (4 triangles)
    v = sk.find_views(raw["glass_polys"], section_box=[19000, 0, 21000, 4000])
    assert len(v["section"]) == 4
    assert sk.find_views(raw["glass_polys"], plan_box=[-9, -9, -1, -1])["plan"] == []
    assert sk.find_views([]) == {"plan": [], "section": [], "views": []}


def test_find_views_section_must_match_width_and_be_flat():
    plan = [_square(i * 1000, j * 1000, 900) for i in range(4) for j in range(4)]
    tall = [_square(10000, k * 1000, 3900) for k in range(1)] + [_square(10000, 4000, 3900)]
    narrow = [_square(20000, 0, 2000)]
    v = sk.find_views(plan + tall + narrow)
    assert v["section"] == []
    flat = [{"layer": "g", "pts": [(30000, 0), (33900, 0), (33900, 500), (30000, 500)]}]
    assert sk.find_views(plan + flat)["section"] == flat
    wide = [{"layer": "g", "pts": [(30000, 0), (34400, 0), (34400, 500), (30000, 500)]}]       # 12.8% wider
    assert sk.find_views(plan + wide)["section"] == []
    vault = [_square(i * 1000, j * 1000, 900) for i in range(4) for j in range(2)]   # flatter than wide
    assert sk.find_views(vault)["section"] == []                          # the plan is never its own section
    touching = [{"layer": "g", "pts": [(0, 3900), (3900, 3900), (3900, 4400), (0, 4400)]}]
    assert sk.find_views(plan + touching)["section"] == []                # merges into the plan cluster


# ---------- levels ----------

def test_level_fit():
    assert sk.level_fit([]) is None
    assert sk.level_fit([[0, 0, 100], [1000, 0, 1100]]) == {"y0": 100.0, "spread": 0.0}
    assert sk.level_fit([[0, 0, 100], [1000, 0, 1180]]) == {"y0": 140.0, "spread": 80.0}


def test_sky_levels_from_labels_and_params():
    labels = [[0, 0, 0], [1500, 0, 0], [1000, 0, 0], [1000, 5, 5]]
    assert sk.sky_levels(labels, {}) == {"base": 1000, "curb_top": 1500}
    assert sk.sky_levels(labels, {"sky_levels": {"curb_top": 1600}}) == {"base": 1000, "curb_top": 1600}
    assert sk.sky_levels([[1000, 0, 0]], {}) == {"base": 1000}
    assert sk.sky_levels([[2000, 0, 0], [1000, 0, 0], [1500, 0, 0]], {}) == {"base": 1000, "curb_top": 1500}
    assert sk.sky_levels([[0, 0, 0]], {}) == {}
    assert sk.sky_levels([], {"sky_levels": None}) == {}


# ---------- plan shapes ----------

def test_pane_polygons_dedupes_drops_slivers_and_frames():
    panes = [_square(i * 1000, 0, 900) for i in range(3)]
    dup = _square(0, 0, 900)
    sliver = _square(5000, 0, 200)                                         # 0.04 m2
    frame = _square(-50, -50, 3000)                                        # holds 3 centres
    out = sk.pane_polygons(panes + [dup, sliver, frame])
    assert len(out) == 3 and all(round(q.area) == 810000 for q in out)
    two = sk.pane_polygons(panes[:2] + [frame])                            # holds only 2: kept
    assert len(two) == 3
    assert len(sk.pane_polygons([_square(0, 0, 224)])) == 1                # 0.0502 m2 is a pane


def test_pane_polygons_repairs_bowtie():
    bow = {"layer": "g", "pts": [(0, 0), (1000, 1000), (1000, 0), (0, 1000)]}
    out = sk.pane_polygons([bow])
    assert len(out) == 1 and out[0].is_valid and out[0].area == pytest.approx(500000)


def test_oculus_from():
    circles = [{"c": [100, 0], "r": 300}, {"c": [0, 50], "r": 500}, {"c": [5000, 0], "r": 900}]
    box = (-2000, -2000, 2000, 2000)
    assert sk.oculus_from(circles, box, [0, 0], None) == {"centre": [0.0, 50.0], "radius": 500}
    assert sk.oculus_from(circles, box, [0, 0], 0) is None
    assert sk.oculus_from(circles, box, [0, 0], 250) == {"centre": [0.0, 0.0], "radius": 250.0}
    assert sk.oculus_from([{"c": [401, 0], "r": 9}], box, [0, 0], None) is None
    assert sk.oculus_from([{"c": [400, 0], "r": 9}], box, [0, 0], None)["radius"] == 9


# ---------- profile and surface ----------

def test_envelope_monotone_from_centre():
    section = [{"layer": "g", "pts": [(-200, 0), (-200, 50), (0, 100), (200, 50), (200, 0), (100, 120)]}]
    prof = sk.envelope(section)
    assert prof == [[0.0, 100.0], [100.0, 100.0], [200.0, 50.0]]           # the 120 bump at r=100 is held to 100
    assert sk.envelope([]) == []


def test_envelope_averages_buckets_by_highest_point(raw):
    v = sk.find_views(raw["glass_polys"])
    prof = sk.envelope(v["section"])
    assert [r for r, _ in prof] == [0.0, 500.0, 1000.0, 1500.0, 2000.0]
    assert [y for _, y in prof] == pytest.approx([sh.profile_top(r) for r, _ in prof])


def test_interp():
    t = [[0, 10], [1, 20], [3, 0]]
    assert sk.interp(t, -1) == 10 and sk.interp(t, 0) == 10
    assert sk.interp(t, 0.5) == 15 and sk.interp(t, 2) == 10 and sk.interp(t, 9) == 0
    assert sk.interp([[0, 1], [0, 5]], 0.0) == 1


def test_surface_z():
    s = {"spring": 2000, "rise": 1000, "half_w": 2000, "half_d": 1000, "profile": [[0, 1], [1, 0]]}
    assert sk.surface_z(s, 0, 0) == 3000
    assert sk.surface_z(s, 2000, 0) == 2000 and sk.surface_z(s, 0, -1000) == 2000
    assert sk.surface_z(s, 1000, 500) == 2250
    assert sk.surface_z(s, -5000, 0) == 2000                               # clamped outside


# ---------- make_model ----------

def test_make_model_on_the_made_up_dome(built):
    model, contents = built
    assert model["type"] == "skylight" and model["units"] == "mm"
    assert model["origin_in_drawing"] == [5000.0, 5000.0]
    assert model["size"] == [3970.0, 3970.0]
    assert model["levels"] == {"base": 1000.0, "curb_top": 1500.0, "spring": 2000.0, "crown": 3000.0}
    s = model["surface"]
    assert (s["spring"], s["rise"], s["half_w"], s["half_d"]) == (2000.0, 1000.0, 1985.0, 1985.0)
    assert s["profile"] == [[0.0, 1.0], [0.25, 0.9375], [0.5, 0.75], [0.75, 0.4375], [1.0, 0.0]]
    assert model["oculus"] == {"centre": [0.0, 0.0], "radius": 700.0}
    assert model["curb_width"] == 45.0                                     # the frame outline's margin
    assert len(model["glazing"]) == 20 and contents["panes"] == 20
    assert {g["thickness"] for g in model["glazing"]} == {30.0}
    assert model["glazing"][0]["id"] == "G001"
    assert len({g["id"] for g in model["glazing"]}) == 20
    whole = 12 * 0.9409 + 8 * 0.9409 / 2
    assert contents["glass_m2"] == pytest.approx(whole - math.pi * 0.7 ** 2 + 4 * 0.03 * 0.7, abs=0.05)
    assert contents["has"] == {"glazing": True, "profile": True} and contents["notes"] == []
    assert contents["rise_mm"] == 1000.0 and contents["oculus_radius"] == 700.0 and contents["views"] == 2
    assert contents["walls_modelled"] == 8 and model["roofs"] == [] and model["floors"] == []


def test_make_model_walls(built):
    model, _ = built
    curb = [w for w in model["walls"] if w["kind"] == "wall"]
    band = [w for w in model["walls"] if w["kind"] == "glass"]
    assert len(curb) == 4 and len(band) == 4
    assert curb[0] == {"kind": "wall", "start": [-2007.5, -2007.5], "end": [2007.5, -2007.5], "thickness": 45.0,
                       "base": 1000.0, "top": 1500.0}
    assert band[0] == {"kind": "glass", "start": [-1985.0, -1985.0], "end": [1985.0, -1985.0], "thickness": 30.0,
                       "base": 1500.0, "top": 2000.0}
    assert [w["end"] for w in curb] == [w["start"] for w in curb[1:] + curb[:1]]


def test_make_model_panes_are_cut_by_the_opening(built):
    from shapely.geometry import Point, Polygon
    model, _ = built
    hole = Point(0, 0).buffer(699)
    assert all(not Polygon(g["outline"]).intersects(hole) for g in model["glazing"])
    assert sum(Polygon(g["outline"]).distance(Point(0, 0)) < 701 for g in model["glazing"]) == 6


def test_make_model_params(raw):
    model, contents = sk.make_model(raw, {"glass_thickness": 12, "curb_width": 190, "oculus_radius": 0,
                                          "sky_levels": {"base": 900}})
    assert {g["thickness"] for g in model["glazing"]} == {12}
    assert model["curb_width"] == 190 and model["oculus"] is None and contents["oculus_radius"] is None
    assert model["levels"]["base"] == 900 and len(model["glazing"]) == 20
    assert contents["glass_m2"] == pytest.approx(12 * 0.9409 + 8 * 0.9409 / 2, abs=0.01)


def test_make_model_without_frame_uses_default_curb(tmp_path):
    raw = sk.read_drawing(sh.make_dxf(tmp_path / "d.dxf", frame=False))
    assert sk.make_model(raw, {})[0]["curb_width"] == sk.CURB_MM


def test_make_model_without_labels_or_section(raw):
    no_labels = dict(raw, levels=[])
    model, contents = sk.make_model(no_labels, {})
    assert model["surface"] is None and contents["rise_mm"] is None
    assert model["levels"] == {"base": 0.0, "curb_top": 780.0, "spring": 1780.0, "crown": None}
    assert contents["notes"] == ["no LEVEL labels: dome heights cannot be tied to levels",
                                 "no base level: the curb starts at 0", "no curb top level: assumed 780 mm"]
    assert sk.contents_problems(contents) == [
        "no dome profile: the drawing has no section as wide as the plan, or no LEVEL labels"]
    no_section = dict(raw, glass_polys=[p for p in raw["glass_polys"] if p["layer"] == "GLASS"])
    model, contents = sk.make_model(no_section, {})
    assert model["surface"] is None and contents["notes"] == [] and contents["has"]["profile"] is False


def test_make_model_curb_top_not_above_base(raw):
    model, contents = sk.make_model(raw, {"sky_levels": {"base": 1500, "curb_top": 1500}})
    assert model["levels"]["curb_top"] == 2280 and "no curb top level: assumed 2280 mm" in contents["notes"]


def test_make_model_without_panes_raises():
    with pytest.raises(ValueError, match="no glass panes"):
        sk.make_model({"glass_polys": [], "circles": [], "levels": [], "dimensions": []}, {})


def test_make_model_splits_a_pane_the_opening_cuts_in_two():
    raw = {"glass_polys": [{"layer": "g", "pts": [(-2000, -100), (2000, -100), (2000, 100), (-2000, 100)]}],
           "circles": [], "levels": [], "dimensions": []}
    model, _ = sk.make_model(raw, {"oculus_radius": 500})
    assert [g["id"] for g in model["glazing"]] == ["G001", "G001-2"]
    assert all(g["area_m2"] == pytest.approx(0.3, abs=0.01) for g in model["glazing"])
    tiny, _ = sk.make_model(raw, {"oculus_radius": 1950})                 # two 50 x 200 mm leftovers: dropped
    assert tiny["glazing"] == []


def test_make_model_glass_band_never_runs_downward(raw):
    model, _ = sk.make_model(raw, {"sky_levels": {"curb_top": 2500}})     # above the 2000 spring line
    band = [w for w in model["walls"] if w["kind"] == "glass"]
    assert {(w["base"], w["top"]) for w in band} == {(2500, 2500)}


# ---------- checks ----------

def test_check_model_passes_on_the_made_up_dome(built, raw):
    rep = sk.check_model(built[0], raw, {})
    assert rep["problems"] == [] and rep["glass_overlap_pct"] == 100.0
    assert rep["dimensions"] == 2 and rep["bad_dimensions"] == []
    assert rep["notes"] == ["round opening of radius 700 mm at the centre is left open (no glass)",
                            "dome surface: the drawn profile along both centre lines, edges held at the spring height"]


def test_check_model_finds_each_problem(built, raw):
    model = copy.deepcopy(built[0])
    model["glazing"] = model["glazing"][:10]
    model["levels"]["base"] = 900
    model["surface"]["rise"] = 0
    model["levels"]["spring"] = 1400
    model["surface"]["profile"][2][1] = 0.95
    bad_raw = dict(raw, dimensions=raw["dimensions"] + [[450.0, "500"]],
                   levels=raw["levels"] + [[2000.0, 0.0, 2200.0]])
    rep = sk.check_model(model, bad_raw, {})
    p = rep["problems"]
    assert p[0].startswith("glass: the model covers only ") and rep["glass_overlap_pct"] < 95
    assert "base level is 900 but the drawing says 1000.0" in p
    assert "the section gives no rise: the crown is not above the spring line" in p
    assert "the dome starts at 1400 mm, below the curb top at 1500.0 mm" in p
    assert "the dome profile rises again towards the edge" in p
    assert "1 dimensions show a number that is not the drawn length" in p
    assert rep["bad_dimensions"] == [{"measured": 450.0, "text": "500", "shows": 500.0}]
    assert any("LEVEL labels disagree by 100 mm" in n for n in rep["notes"])


def test_check_model_level_tolerance(built, raw):
    model = copy.deepcopy(built[0])
    model["levels"]["curb_top"] = 1500.5
    assert sk.check_model(model, raw, {})["problems"] == []
    model["levels"]["curb_top"] = 1500.6
    assert sk.check_model(model, raw, {})["problems"] == ["curb_top level is 1500.6 but the drawing says 1500.0"]
    near = dict(raw, levels=raw["levels"] + [[2000.0, 0.0, 2160.0]])         # spread 60: no note
    assert not any("disagree" in n for n in sk.check_model(built[0], near, {})["notes"])


def test_check_model_without_surface_or_glazing(built, raw):
    model = dict(copy.deepcopy(built[0]), surface=None, glazing=[], oculus=None)
    rep = sk.check_model(model, raw, {})
    assert rep["glass_overlap_pct"] == 0.0
    assert rep["problems"][-1].startswith("no dome height")
    assert rep["notes"] == []


def test_check_model_overlap_threshold(built, raw):
    model = copy.deepcopy(built[0])
    tri = copy.deepcopy(built[0])
    tri["glazing"] = tri["glazing"][1:]                                    # G001 is a corner triangle: 3.5%
    rep = sk.check_model(tri, raw, {})
    assert 96 < rep["glass_overlap_pct"] < 97 and rep["problems"] == []
    sq = copy.deepcopy(built[0])
    sq["glazing"] = [g for g in sq["glazing"] if g["id"] != "G002"]       # a whole square: 6.9%
    rep = sk.check_model(sq, raw, {})
    assert 92 < rep["glass_overlap_pct"] < 94 and rep["problems"][0].startswith("glass: the model covers only")


def test_bad_dimensions_skips_diameter_and_radius_labels():
    dims = [[45.0, "D90"], [45.0, "%%c90"], [45.0, "R90"], [45.0, "Ø90"], [45.0, "90"], [450.0, "450"]]
    assert [b["text"] for b in sk.bad_dimensions(dims)] == ["90"]
    assert sk.bad_dimensions([[45.0, None]]) == []


def test_contents_problems():
    assert sk.contents_problems({"has": {"glazing": True, "profile": True}}) == []
    assert sk.contents_problems({"has": {"glazing": False, "profile": True}}) == [
        "the drawing gave no glass panes: check glass_layers and plan_box"]


def test_gate_view(built):
    model, contents = built
    g = sk.gate_view(None, model, contents)
    assert set(g["metrics"]) == {"panes", "glass_m2", "size_mm", "rise_mm", "oculus_radius", "has", "walls_modelled"}
    assert g["tables"][0]["rows"] == [["base", 1000.0], ["curb_top", 1500.0], ["spring", 2000.0], ["crown", 3000.0]]
    rows = dict((r[0], r[1]) for r in g["tables"][1]["rows"])
    assert rows["panes"] == 20 and rows["plan size (mm)"] == "3970 x 3970" and rows["glass unit thickness (mm)"] == 30
    empty = dict(model, glazing=[])
    assert dict((r[0], r[1]) for r in sk.gate_view(None, empty, contents)["tables"][1]["rows"])[
        "glass unit thickness (mm)"] is None
    assert g["notes"] == contents["notes"] and g["notes"] is not contents["notes"]


def test_model_notes():
    assert sk.model_notes({"surface": None}) == []
    assert len(sk.model_notes({"surface": {"rise": 1}})) == 1


def test_render_read(built, tmp_path):
    out = sk.render_read(built[0], tmp_path / "sub" / "read.png")
    assert out["panes"] == 20 and Path(out["png"]).stat().st_size > 10000
    flat = dict(built[0], surface=None, oculus=None)
    assert sk.render_read(flat, tmp_path / "flat.png")["panes"] == 20


# ---------- step 2 ----------

def test_scene_lifts_panes_onto_the_dome(built):
    sc = sk.scene(built[0])
    glass = [n for n in sc.geometry if n.startswith("glass_G")]
    assert len(glass) == 20 and "wall_0" in sc.geometry and "glass_4" in sc.geometry
    tops = [sc.geometry[n].bounds[1][1] for n in glass]                    # Y-up, metres
    assert all(2.0 < t < 3.0 for t in tops)
    for g in built[0]["glazing"]:                                         # every pane is a 30 mm thick solid
        assert abs(sc.geometry[f"glass_{g['id']}"].volume) == pytest.approx(g["area_m2"] * 0.03, rel=0.05)
    corner = sc.geometry["glass_G001"].bounds
    assert corner[0][1] == pytest.approx(2.0 - 0.03, abs=0.01)             # the corner pane meets the spring line


def test_scene_without_surface_lays_panes_at_curb_top(built):
    sc = sk.scene(dict(built[0], surface=None))
    b = sc.geometry["glass_G001"].bounds
    assert b[1][1] == pytest.approx(1.5) and b[0][1] == pytest.approx(1.47)


def test_revit_parts_are_skipped():
    assert sk.build_revit(None, None) == {"skipped": sk.NO_REVIT, "failed_steps": [], "counts": None}
    assert sk.readback_revit(None, None) == {"skipped": sk.NO_REVIT}
    assert sk.verify_revit(None, None) == {"skipped": sk.NO_REVIT, "problems": [], "notes": [sk.NO_REVIT]}
    assert sk.TYPE.extra == {"revit": False, "revit_note": sk.NO_REVIT}


# ---------- smoke: steps 1 and 2 with model_type skylight ----------

def _project(tmp_path, **kw) -> StepContext:
    src = sh.make_dxf(tmp_path / "dome.dxf", **kw)
    p = Project.create(tmp_path / "projects", "sky", src, "test")
    return StepContext(project=p, revit=object())


def _tools(ctx, step="drawing"):
    return {t.name: t for t in SPECS[step].tools(ctx)}


def test_step1_and_step2_end_to_end(tmp_path):
    ctx = _project(tmp_path)
    t = _tools(ctx)
    assert t["dwg_to_dxf"].fn({})["bytes"] > 0
    t["list_layers"].fn({})
    det = t["detect_model_type"].fn({})
    assert "skylight" in json.dumps(det)
    out = t["set_params"].fn({"params_json": json.dumps({"model_type": "skylight", "sky_levels": {"base": 1000}})})
    assert out["rejected"] == {} and dr.model_type(ctx).name == "skylight"
    scan = t["skylight_scan"].fn({})
    assert scan["plan_outlines"] == 21 and scan["section_outlines"] == 8 and scan["datum"]["y0"] == 100.0
    built = t["build_model"].fn({})
    assert built["panes"] == 20 and built["read_plan"] == "drawing/read.png"
    rep = t["verify_drawing"].fn({})
    assert rep["problems"] == []
    t["render_plan"].fn({})
    d = ctx.project.step_dir("drawing")
    assert (d / "read.png").stat().st_size > 0 and (d / "plan.png").stat().st_size > 0
    assert dr.check(ctx) == []
    g = dr.gate(ctx)
    assert g["metrics"]["model_type"] == "skylight" and g["metrics"]["panes"] == 20
    assert g["images"] == ["drawing/read.png", "drawing/plan.png"]

    assert mo.has_revit_build(ctx) is False
    assert mo.check(ctx) == ["model.glb missing: run export_3d"]
    files = _tools(ctx, "model")["export_3d"].fn({})["files"]
    assert all(Path(f).stat().st_size > 0 for f in files.values())
    assert mo.check(ctx) == []                                             # no Revit problems with a Revit present
    g = mo.gate(ctx)
    assert sk.NO_REVIT in g["notes"] and g["glb"] == "model/model.glb"
    assert mo.build_revit(ctx)["skipped"] == sk.NO_REVIT


def test_raw_drawing_is_cached_until_the_dxf_or_layers_change(tmp_path, monkeypatch):
    ctx = _project(tmp_path)
    _tools(ctx)["dwg_to_dxf"].fn({})
    first = sk.raw_drawing(ctx)
    assert (ctx.project.step_dir("drawing") / "skylight_raw.json").is_file()
    monkeypatch.setattr(sk, "read_drawing", lambda *a: pytest.fail("read again"))
    assert sk.raw_drawing(ctx) == json.loads(json.dumps(first))
    calls = []
    monkeypatch.setattr(sk, "read_drawing", lambda dxf, layers: calls.append(layers) or first)
    ctx.project.params["glass_layers"] = ["GLASS"]
    sk.raw_drawing(ctx)
    assert calls == [["GLASS"]]


def test_verify_before_build_raises(tmp_path):
    ctx = _project(tmp_path)
    _tools(ctx)["dwg_to_dxf"].fn({})
    with pytest.raises(FileNotFoundError, match="build_model"):
        sk.verify(ctx)


def test_has_revit_build_without_a_model_is_true(tmp_path):
    assert mo.has_revit_build(_project(tmp_path)) is True
