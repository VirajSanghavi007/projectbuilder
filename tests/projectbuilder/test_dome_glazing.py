"""Specialised module dome_glazing: unit tests of its dome geometry on the made-up dome drawing (skylight_helpers).
The module as a whole (claims, apply, the real Yugee sheet) is in test_special.py."""

import copy
import json
import math
from pathlib import Path

import pytest

import skylight_helpers as sh
from projectbuilder.general import read
from projectbuilder.special import dome_glazing as sk
from projectbuilder.project import Project
from projectbuilder.steps import SPECS, StepContext
from projectbuilder.steps import drawing as dr
from projectbuilder.steps import model as mo


@pytest.fixture(scope="module")
def raw(tmp_path_factory):
    return sk.dome_raw(read.read_drawing(sh.make_dxf(tmp_path_factory.mktemp("sky") / "dome.dxf")), {})


@pytest.fixture(scope="module")
def built(raw):
    return sk.make_model(raw, {"layout": "drawing"})


@pytest.fixture(scope="module")
def trap(raw):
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
    ("layout", "trapezium", True), ("layout", "drawing", True), ("layout", "triangle", False),
    ("layout", None, False), ("pane_mm", 2770, True), ("pane_mm", 0, False), ("pane_mm", 20001, False),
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


# ---------- reading ----------


def test_outline_open():
    assert sk._outline_open([(0, 0), (1, 0), (1, 1)])
    assert sk._outline_open([(0, 0), (1, 0), (1, 1), (0.5, 2)]) is False
    assert sk._outline_open([(0, 0), (1, 0), (1, 1), (0, 0.9)])            # ends within 1 mm
    assert sk._outline_open([(0, 0), (1, 0), (1, 1), (0, 1.0)])            # exactly 1 mm
    assert not sk._outline_open([(0, 0), (1, 0), (1, 1), (0, 1.1)])
    assert not sk._outline_open([(0, 0), (1, 0)])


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
    assert model["type"] == "dome_glazing" and model["units"] == "mm"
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
    model, contents = sk.make_model(raw, {"layout": "drawing", "glass_thickness": 12, "curb_width": 190, "oculus_radius": 0,
                                          "sky_levels": {"base": 900}})
    assert {g["thickness"] for g in model["glazing"]} == {12}
    assert model["curb_width"] == 190 and model["oculus"] is None and contents["oculus_radius"] is None
    assert model["levels"]["base"] == 900 and len(model["glazing"]) == 20
    assert contents["glass_m2"] == pytest.approx(12 * 0.9409 + 8 * 0.9409 / 2, abs=0.01)


def test_make_model_without_frame_uses_default_curb(tmp_path):
    raw = sk.dome_raw(read.read_drawing(sh.make_dxf(tmp_path / "d.dxf", frame=False)), {})
    assert sk.make_model(raw, {})[0]["curb_width"] == sk.CURB_MM


def test_make_model_without_labels_or_section(raw):
    no_labels = dict(raw, levels=[])
    model, contents = sk.make_model(no_labels, {"layout": "drawing"})
    assert model["surface"] is None and contents["rise_mm"] is None
    assert model["levels"] == {"base": 0.0, "curb_top": 780.0, "spring": 1780.0, "crown": None}
    assert contents["notes"] == ["no LEVEL labels: dome heights cannot be tied to levels",
                                 "no base level: the curb starts at 0", "no curb top level: assumed 780 mm"]
    no_section = dict(raw, glass_polys=[p for p in raw["glass_polys"] if p["layer"] == "GLASS"])
    model, contents = sk.make_model(no_section, {"layout": "drawing"})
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
    model, _ = sk.make_model(raw, {"layout": "drawing", "oculus_radius": 500})
    assert [g["id"] for g in model["glazing"]] == ["G001", "G001-2"]
    assert all(g["area_m2"] == pytest.approx(0.3, abs=0.01) for g in model["glazing"])
    tiny, _ = sk.make_model(raw, {"layout": "drawing", "oculus_radius": 1950})                 # two 50 x 200 mm leftovers: dropped
    assert tiny["glazing"] == []


def test_make_model_glass_band_never_runs_downward(raw):
    model, _ = sk.make_model(raw, {"sky_levels": {"curb_top": 2500}})     # above the 2000 spring line
    band = [w for w in model["walls"] if w["kind"] == "glass"]
    assert {(w["base"], w["top"]) for w in band} == {(2500, 2500)}


# ---------- checks ----------

def test_check_model_passes_on_the_made_up_dome(built, raw):
    rep = sk.check_model(built[0], raw, {"layout": "drawing"})
    assert rep["problems"] == [] and rep["glass_overlap_pct"] == 100.0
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
    rep = sk.check_model(model, bad_raw, {"layout": "drawing"})
    p = rep["problems"]
    assert p[0].startswith("glass: the model covers only ") and rep["glass_overlap_pct"] < 95
    assert "base level is 900 but the drawing says 1000.0" in p
    assert "the section gives no rise: the crown is not above the spring line" in p
    assert "the dome starts at 1400 mm, below the curb top at 1500.0 mm" in p
    assert "the dome profile rises again towards the edge" in p
    assert not any("dimensions" in x for x in p)                     # General checks dimensions once
    assert any("LEVEL labels disagree by 100 mm" in n for n in rep["notes"])


def test_check_model_level_tolerance(built, raw):
    model = copy.deepcopy(built[0])
    model["levels"]["curb_top"] = 1500.5
    assert sk.check_model(model, raw, {"layout": "drawing"})["problems"] == []
    model["levels"]["curb_top"] = 1500.6
    assert sk.check_model(model, raw, {"layout": "drawing"})["problems"] == ["curb_top level is 1500.6 but the drawing says 1500.0"]
    near = dict(raw, levels=raw["levels"] + [[2000.0, 0.0, 2160.0]])         # spread 60: no note
    assert not any("disagree" in n for n in sk.check_model(built[0], near, {"layout": "drawing"})["notes"])


def test_check_model_without_surface_or_glazing(built, raw):
    model = dict(copy.deepcopy(built[0]), surface=None, glazing=[], oculus=None)
    rep = sk.check_model(model, raw, {"layout": "drawing"})
    assert rep["glass_overlap_pct"] == 0.0
    assert rep["problems"][-1].startswith("no dome height")
    assert rep["notes"] == []


def test_check_model_overlap_threshold(built, raw):
    model = copy.deepcopy(built[0])
    tri = copy.deepcopy(built[0])
    tri["glazing"] = tri["glazing"][1:]                                    # G001 is a corner triangle: 3.5%
    rep = sk.check_model(tri, raw, {"layout": "drawing"})
    assert 96 < rep["glass_overlap_pct"] < 97 and rep["problems"] == []
    sq = copy.deepcopy(built[0])
    sq["glazing"] = [g for g in sq["glazing"] if g["id"] != "G002"]       # a whole square: 6.9%
    rep = sk.check_model(sq, raw, {"layout": "drawing"})
    assert 92 < rep["glass_overlap_pct"] < 94 and rep["problems"][0].startswith("glass: the model covers only")


def test_model_notes():
    assert sk.model_notes({"surface": None}) == []
    assert len(sk.model_notes({"surface": {"rise": 1}})) == 1


def test_render_read(built, tmp_path):
    out = sk.render_read(built[0], tmp_path / "sub" / "read.png")
    assert out["panes"] == 20 and Path(out["png"]).stat().st_size > 10000
    flat = dict(built[0], surface=None, oculus=None)
    assert sk.render_read(flat, tmp_path / "flat.png")["panes"] == 20


# ---------- step 2 ----------




# ---------- trapezium layout (the default) ----------

def _is_trapezium(outline) -> bool:
    if len(outline) != 4:
        return False
    v = [(outline[(k + 1) % 4][0] - outline[k][0], outline[(k + 1) % 4][1] - outline[k][1]) for k in range(4)]
    par = lambda a, b: abs(a[0] * b[1] - a[1] * b[0]) <= 1e-6 * math.hypot(*a) * math.hypot(*b)
    return par(v[0], v[2]) or par(v[1], v[3])


def test_surface_z_cloister():
    s = {"kind": "cloister", "spring": 2000, "rise": 1000, "half_w": 2000, "half_d": 1000,
         "profile": [[0, 1], [1, 0]]}
    assert sk.surface_z(s, 0, 0) == 3000
    assert sk.surface_z(s, 1000, 0) == 2500 and sk.surface_z(s, 0, 500) == 2500
    assert sk.surface_z(s, 1000, 250) == 2500                              # max(0.5, 0.25): on the x band
    assert sk.surface_z(s, 1000, 750) == 2250                              # max(0.5, 0.75)
    assert sk.surface_z(s, 5000, 0) == 2000


def test_ring_us():
    assert sk.ring_us(0.2, 10000, 2000) == [0.2, 0.4, 0.6, 0.8, 1.0]
    assert sk.ring_us(0.9, 10000, 2000) == [0.9, 1.0]                     # never fewer than one ring
    assert sk.ring_us(0.5, 10000, 3000) == [0.5, 0.75, 1.0]               # 5000 / 3000 rounds to 2


def test_trapezium_panes_cover_the_band_with_trapeziums_only():
    from shapely.geometry import Polygon, box
    from shapely.ops import unary_union
    hw, hd, us = 4000.0, 3000.0, [0.25, 0.5, 0.75, 1.0]
    panes = sk.trapezium_panes(hw, hd, us, 1000.0)
    assert panes and all(_is_trapezium(p) for p in panes)
    polys = [Polygon(p) for p in panes]
    assert all(q.is_valid and q.area > 0 for q in polys)
    assert sum(q.area for q in polys) == pytest.approx(unary_union(polys).area)          # no overlaps
    want = box(-hw, -hd, hw, hd).difference(box(-0.25 * hw, -0.25 * hd, 0.25 * hw, 0.25 * hd))
    assert unary_union(polys).symmetric_difference(want).area < 1.0
    assert 0 in {round(y) for p in panes for x, y in p}                   # a mullion on the centre line


def test_trapezium_panes_one_pane_on_a_short_band():
    panes = sk.trapezium_panes(1000.0, 1000.0, [0.2, 1.0], 5000.0)
    assert len(panes) == 4 and all(_is_trapezium(p) for p in panes)


def test_trapezium_panes_keep_end_panes_wider_than_a_sliver():
    panes = sk.trapezium_panes(5000.0, 5000.0, [0.3, 1.0], 1000.0)         # inner edge +-1500: mullions at 0, +-1000
    east = sorted((p for p in panes if min(x for x, _ in p) >= 1499), key=lambda p: min(y for _, y in p))
    inner = [sorted(y for x, y in p if abs(x - 1500) < 1) for p in east]
    assert inner == [[-1500, -1000], [-1000, 0], [0, 1000], [1000, 1500]]
    close = sk.trapezium_panes(5000.0, 5000.0, [0.21, 1.0], 1000.0)       # +-1050: +-1000 would leave 50 mm ends
    east = [p for p in close if min(x for x, _ in p) >= 1049]
    assert len(east) == 2


def test_trapezium_layout_on_the_made_up_dome(trap, raw):
    from shapely.geometry import Polygon
    model, contents = trap
    assert contents["layout"] == "trapezium" and model["layout"] == "trapezium" and contents["notes"] == []
    assert model["glazing"] and all(_is_trapezium(g["outline"]) for g in model["glazing"])
    assert model["oculus"] == {"centre": [0.0, 0.0], "radius": 700.0, "shape": "square", "half": [700.0, 700.0]}
    s = model["surface"]
    assert s["kind"] == "cloister" and s["profile"][-1] == [1.0, 0.0]
    assert model["levels"]["crown"] == pytest.approx(sk.surface_z(s, 0, 0)) and model["levels"]["crown"] < 3000
    assert sk.surface_z(s, 1985, 0) == pytest.approx(2000) and sk.surface_z(s, 1985, 1985) == pytest.approx(2000)
    hole = Polygon([(-699, -699), (699, -699), (699, 699), (-699, 699)])
    assert not any(Polygon(g["outline"]).intersects(hole) for g in model["glazing"])
    assert contents["glass_m2"] == pytest.approx(3.97 ** 2 - 1.4 ** 2, abs=0.01)
    rep = sk.check_model(model, raw, {})
    assert rep["problems"] == [] and rep["glass_overlap_pct"] == 100.0
    assert rep["notes"][0] == "square opening 1400 x 1400 mm at the centre is left open (no glass), in place of the drawn round one"
    assert "every pane a flat trapezium" in rep["notes"][-1]


def test_trapezium_panes_are_flat_on_the_dome(trap):
    import numpy as np
    model, _ = trap
    s = model["surface"]
    for g in model["glazing"]:
        p = np.array([[x, y, sk.surface_z(s, x, y)] for x, y in g["outline"]])
        n = np.cross(p[1] - p[0], p[2] - p[0])
        assert abs(np.dot(p[3] - p[0], n / np.linalg.norm(n))) < 0.5, g["id"]


def test_trapezium_layout_pane_size_and_no_opening(raw):
    model, _ = sk.make_model(raw, {"oculus_radius": 0, "pane_mm": 500})
    g = model["glazing"]
    assert model["oculus"] is None and all(_is_trapezium(x["outline"]) for x in g)
    assert sum(x["area_m2"] for x in g) == pytest.approx(3.97 ** 2, abs=0.01)  # a flat crown pane fills the centre
    centre = [x for x in g if all(abs(a) < 300 for a, b in x["outline"]) and all(abs(b) < 300 for a, b in x["outline"])]
    assert len(centre) == 1
    s = model["surface"]
    zs = {round(sk.surface_z(s, x, y), 3) for x, y in centre[0]["outline"]}
    assert len(zs) == 1 and zs.pop() == pytest.approx(model["levels"]["crown"], abs=0.05)
    assert len(g) > len(sk.make_model(raw, {"oculus_radius": 0})[0]["glazing"])


def test_trapezium_layout_needs_a_surface_for_flatness_only(raw):
    model, contents = sk.make_model(dict(raw, levels=[]), {})
    assert model["surface"] is None and all(_is_trapezium(g["outline"]) for g in model["glazing"])


def test_check_model_flags_a_pane_that_is_not_a_trapezium(trap, raw):
    model = copy.deepcopy(trap[0])
    model["glazing"][0]["outline"] = model["glazing"][0]["outline"][:3]
    rep = sk.check_model(model, raw, {})
    assert any(p.startswith(f"pane {model['glazing'][0]['id']} is not a trapezium") for p in rep["problems"])
    drawn = sk.check_model(model, raw, {"layout": "drawing"})["problems"]
    assert not any("trapezium" in p for p in drawn)                       # the drawing's own panes may be triangles


def test_default_pane_size_comes_from_the_drawing(raw):
    from shapely.geometry import Polygon
    assert sk.drawn_pane_mm([Polygon([(0, 0), (970, 0), (970, 970), (0, 970)])] * 3
                            + [Polygon([(0, 0), (400, 0), (400, 100), (0, 100)])]) == 970
    assert sk.drawn_pane_mm([]) == sk.PANE_MM


def test_render_read_square_opening(trap, tmp_path):
    out = sk.render_read(trap[0], tmp_path / "trap.png")
    assert out["panes"] == len(trap[0]["glazing"]) and Path(out["png"]).stat().st_size > 10000


def test_gate_names_the_layout(trap):
    model, _ = trap
    part = {**model, "centre": [0.0, 0.0], "glass_m2": 1.0, "rise_mm": 1.0}
    rows = dict(r for t in sk.gate({}, part)["tables"] for r in t["rows"] if len(r) == 2)
    assert rows["pane layout"] == "trapezium" and rows["opening"] == "square 1400 x 1400 mm"


def test_trapezium_layout_centres_an_off_centre_opening(raw):
    moved = dict(raw, circles=[{**c, "c": [c["c"][0] + 50, c["c"][1]]} for c in raw["circles"]])
    model, contents = sk.make_model(moved, {})
    assert model["oculus"]["centre"] == [0.0, 0.0]
    assert contents["notes"] == ["the drawn opening is 50 mm off centre: the square opening sits at the centre"]
