"""Tests for tools/arch_model.py (Maitri drawing -> model.json for Revit)."""
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest
from shapely.affinity import rotate
from shapely.geometry import Point, Polygon, box

import arch_model as am

ROOT = Path(__file__).resolve().parents[1]
ARCH_DWG = ROOT / "data" / "261017_Maitri_Architectural Drawings.dwg"


# ---------- unit ----------

def test_main_angle_rotated_box():
    p = rotate(box(0, 0, 5000, 230), 10, origin=(0, 0))
    assert am.main_angle(p) == pytest.approx(10, abs=0.01)


def test_rectangles_l_shape_gives_two():
    L = Polygon([(0, 0), (4000, 0), (4000, 230), (230, 230), (230, 3000), (0, 3000)])
    rs = am.rectangles(L)
    assert len(rs) == 2
    assert sum(r.area for r in rs) == pytest.approx(L.area, rel=1e-6)


def test_rectangles_u_shape_rotated_keeps_area():
    U = Polygon([(0, 0), (3000, 0), (3000, 2000), (2770, 2000), (2770, 230), (230, 230),
                 (230, 2000), (0, 2000)])
    U = rotate(U, -12, origin=(0, 0))
    rs = am.rectangles(U)
    assert len(rs) == 3
    assert sum(r.area for r in rs) == pytest.approx(U.area, rel=1e-3)


def test_rectangles_degenerate():
    assert isinstance(am.rectangles(Polygon([(0, 0), (1000, 0), (1000, 1000)])), list)   # triangle: no crash


def test_rectangles_t_shape_picks_fewer():
    T = Polygon([(1000, 0), (1230, 0), (1230, 2000), (3000, 2000), (3000, 2230), (0, 2230),
                 (0, 2000), (1000, 2000)])
    assert len(am.rectangles(T)) == 2


def test_centreline_long_axis_both_orientations():
    for r in (box(0, 0, 3000, 200), box(0, 0, 200, 3000)):
        a, b, t, length = am.centreline(r)
        assert t == pytest.approx(200) and length == pytest.approx(3000)
        assert math.dist(a, b) == pytest.approx(3000)


def test_dedupe_drops_near_copies():
    a = box(0, 0, 1000, 200)
    b = box(1, 0, 1001, 200)
    c = box(5000, 0, 6000, 200)
    assert len(am.dedupe([a, b, c])) == 2


def test_wall_pieces_filters_small_and_thin():
    big = box(0, 0, 3000, 230)
    thin = box(0, 1000, 3000, 1050)       # 50 thick: below MIN_THICK
    short = box(0, 2000, 200, 2230)       # 200 long: below MIN_LEN
    ps = am.wall_pieces([big, thin, short, None], "wall")
    assert len(ps) == 1 and ps[0]["thickness"] == 230 and ps[0]["kind"] == "wall"


def test_glass_pieces_keeps_thin_rectangles_only():
    pane = box(0, 0, 2000, 40)
    tri = Polygon([(0, 0), (900, 0), (0, 900)])          # door swing triangle
    thick = box(0, 0, 2000, 400)
    sliver = Polygon([(0, 0), (2000, 0), (2000, 100)])   # thin but not a rectangle
    ps = am.glass_pieces([pane, tri, thick, sliver])
    assert len(ps) == 1 and ps[0]["kind"] == "glass" and ps[0]["thickness"] == 40


def test_edge_faces_ccw_square():
    sq = [(0, 0), (10, 0), (10, 10), (0, 10)]  # CCW: bottom, right, top, left
    assert [f for f, _ in am.edge_faces(sq)] == ["S", "E", "N", "W"]


def test_edge_faces_north_rotation():
    sq = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert am.edge_faces(sq, north_deg=90)[0][0] == "W"


def _roof(rid, pts, pitch=8.0):
    return {"id": rid, "pitch_deg": pitch, "outline_mm": pts, "edges": []}


def test_place_roofs_picks_drain_edge_and_orients_ccw():
    cw = [(0, 0), (0, 5000), (8000, 5000), (8000, 0)]   # clockwise
    out = am.place_roofs([_roof("R1", cw)], slope_down={"R1": "S"})
    r = out[0]
    assert Polygon(r["outline"]).exterior.is_ccw
    i = r["eave_edge"]
    a, b = r["outline"][i], r["outline"][(i + 1) % 4]
    assert a[1] == pytest.approx(b[1])                       # horizontal edge
    assert a[1] == pytest.approx(min(p[1] for p in r["outline"]))   # the bottom (south) one


def test_place_roofs_skips_unknown_and_flat():
    sq = [(0, 0), (10, 0), (10, 10), (0, 10)]
    assert am.place_roofs([_roof("R4", sq, None), _roof("R9", sq)], slope_down={"R4": "S"}) == []


def test_place_roofs_raises_when_no_edge_faces_direction():
    tri = [(0, 0), (10, 0), (5, 10)]
    with pytest.raises(ValueError):
        am.place_roofs([_roof("R1", tri)], slope_down={"R1": "W"})


def test_place_roofs_longest_matching_edge():
    # two south-facing edges: the longer one wins
    pts = [(0, 0), (2000, 0), (2000, 1000), (8000, 1000), (8000, 6000), (0, 6000)]
    r = am.place_roofs([_roof("R1", pts)], slope_down={"R1": "S"})[0]
    i = r["eave_edge"]
    a, b = r["outline"][i], r["outline"][(i + 1) % len(r["outline"])]
    assert math.dist(a, b) == pytest.approx(6000)


def test_roof_underside_rises_with_distance():
    roof = {"outline": [(0, 0), (10000, 0), (10000, 5000), (0, 5000)], "eave_edge": 0,
            "eave_mm": 3900.0, "pitch_deg": 8.0}
    assert am.roof_underside(roof, (5000, 0)) == pytest.approx(3900)
    assert am.roof_underside(roof, (5000, 4000)) == pytest.approx(3900 + 4000 * math.tan(math.radians(8)), abs=0.1)
    assert am.roof_underside(roof, (5000, -500)) == pytest.approx(3900)   # outside: never below eave


def _roofs_json():
    dx = am.SAMPLE_TO_ROOFPLAN[0] + am.ROOFPLAN_TO_GROUND[0]
    dy = am.SAMPLE_TO_ROOFPLAN[1] + am.ROOFPLAN_TO_GROUND[1]
    ox, oy = am.ORIGIN
    # a roof covering model x 0..10000, y 0..6000
    pts = [(x + ox - dx, y + oy - dy) for x, y in [(0, 0), (10000, 0), (10000, 6000), (0, 6000)]]
    return {"north_deg_from_drawing_up": 0.0, "roofs": [_roof("R1", pts)]}


def test_build_model_walls_attach_and_heights():
    ox, oy = am.ORIGIN
    inside = box(ox + 1000, oy + 3000, ox + 6000, oy + 3230)
    outside = box(ox + 20000, oy, ox + 25000, oy + 230)
    stone = box(ox + 30000, oy, ox + 35000, oy + 300)
    pane = box(ox + 1000, oy + 1000, ox + 3000, oy + 1040)
    m = am.build_model({am.WALL_LAYER: [inside, outside], am.STONE_LAYER: [stone],
                        am.GLASS_LAYER: [pane]}, _roofs_json())
    by = {(w["kind"], w["attach_roof"]): w for w in m["walls"]}
    w_in = by[("wall", "R1")]
    assert w_in["top"] == pytest.approx(3900 + 3115 * math.tan(math.radians(8)), abs=1)
    assert w_in["start"][1] == pytest.approx(3115, abs=1)        # moved by the origin
    assert by[("wall", None)]["top"] == am.WALL_TOP_MM
    assert by[("stone", None)]["top"] == am.STONE_TOP_MM
    g = by[("glass", None)]
    assert (g["base"], g["top"]) == (am.GLASS_BASE_MM, am.GLASS_TOP_MM)
    assert [r["id"] for r in m["roofs"]] == ["R1"]
    assert m["roofs"][0]["outline"][0] == [0.0, 0.0]
    f = m["floors"][0]
    assert f["top"] == am.LEVELS["Slab top"]
    assert Polygon(f["outline"]).area == pytest.approx((10000 - 1200) * (6000 - 1200), rel=1e-6)


def _ring_walls(x0=0, y0=0, w=6000, h=4000, t=230, door=None):
    """Four walls around a room; door = (x_from, x_to) gap in the south wall."""
    south = [box(x0, y0, x0 + w, y0 + t)]
    if door:
        south = [box(x0, y0, door[0], y0 + t), box(door[1], y0, x0 + w, y0 + t)]
    return south + [box(x0, y0 + h - t, x0 + w, y0 + h), box(x0, y0, x0 + t, y0 + h),
                    box(x0 + w - t, y0, x0 + w, y0 + h)]


def test_footprint_fills_room_and_closes_door():
    fp = am.footprint(_ring_walls(door=(2000, 3000)))
    assert fp.contains(Point(3000, 2000))            # room filled
    assert fp.contains(Point(2500, 100))             # 1 m door closed
    assert fp.area == pytest.approx(6000 * 4000, rel=0.01)


def test_footprint_wide_gap_stays_open():
    fp = am.footprint(_ring_walls(door=(1000, 4000)), close=600)
    assert not fp.contains(Point(3000, 2000))


def test_footprint_empty_and_skips_none():
    assert am.footprint([]).is_empty
    assert am.footprint([None, Polygon()]).is_empty


def test_footprint_two_buildings_union():
    fp = am.footprint(_ring_walls() + _ring_walls(x0=20000))
    assert fp.geom_type == "MultiPolygon"
    assert fp.contains(Point(23000, 2000)) and not fp.contains(Point(13000, 2000))


def test_outside_side_ring():
    fp = am.footprint(_ring_walls())
    # south wall drawn west->east: outside (south) is on the right
    assert am.outside_side((0, 115), (6000, 115), 230, fp) == "right"
    assert am.outside_side((6000, 115), (0, 115), 230, fp) == "left"
    # west wall drawn south->north: outside (west) is on the left
    assert am.outside_side((115, 0), (115, 4000), 230, fp) == "left"


def test_outside_side_interior_and_degenerate():
    fp = am.footprint(_ring_walls())
    assert am.outside_side((3000, 0), (3000, 4000), 230, fp) is None     # inside both sides
    assert am.outside_side((0, -5000), (6000, -5000), 230, fp) is None   # outside both sides
    assert am.outside_side((1, 1), (1, 1), 230, fp) is None
    assert am.outside_side((0, 115), (6000, 115), 230, Polygon()) is None


def test_outside_side_probe_clears_thick_wall():
    # 600 thick wall: a probe that does not clear the wall face would land in the wall itself
    fp = am.footprint(_ring_walls(t=600))
    assert am.outside_side((0, 300), (6000, 300), 600, fp) == "right"
    assert am.outside_side((0, 300), (6000, 300), 600, fp, probe=50) == "right"
    assert am.outside_side((0, 3000), (6000, 3000), 230, fp, probe=2000) == "left"


def test_build_model_marks_outside_walls():
    walls = _ring_walls(x0=-140000, y0=205000) + [box(-137100, 205000, -136870, 209000)]
    m = am.build_model({am.WALL_LAYER: walls}, {"roofs": []})
    sides = sorted(str(w["outside"]) for w in m["walls"])
    assert sides.count("None") == 1 and len(sides) == 5
    assert all(w["outside"] in ("left", "right") for w in m["walls"] if w["start"][0] != w["end"][0]
               or abs(w["start"][0] - 3015) > 1)


def test_outside_side_uses_half_thickness():
    # narrow room (700 deep): the probe past half the wall still lands in the footprint,
    # one past the full thickness would leave it on both sides
    fp = am.footprint(_ring_walls(h=700))
    assert am.outside_side((0, 115), (6000, 115), 230, fp, probe=400) == "right"


def test_outside_side_default_probe_clears_plinth():
    # a 150 plinth outside the south wall: the default probe looks past it
    fp = am.footprint(_ring_walls() + [box(0, -150, 6000, 0)])
    assert am.outside_side((0, 115), (6000, 115), 230, fp) == "right"


def test_build_model_footprint_includes_slab():
    # a lone wall on the north edge of the R1 slab: only the slab says which side is inside
    ox, oy = am.ORIGIN
    wall = box(ox + 2000, oy + 5400, ox + 8000, oy + 5630)
    m = am.build_model({am.WALL_LAYER: [wall]}, _roofs_json())
    assert m["walls"][0]["outside"] in ("left", "right")
    (x1, y1), (x2, y2) = m["walls"][0]["start"], m["walls"][0]["end"]
    north_is_left = x2 > x1
    assert m["walls"][0]["outside"] == ("left" if north_is_left else "right")


def test_drop_covered_keeps_only_uncovered_pieces():
    walls = [box(0, 0, 5000, 375)]
    same = {"poly": box(0, 0, 5000, 375)}
    mostly = {"poly": box(0, 0, 5000, 400)}              # 94% inside: drawn over the wall
    half = {"poly": box(2500, 0, 7500, 375)}             # 50% inside: a real stone wall
    apart = {"poly": box(0, 2000, 5000, 2375)}
    assert am.drop_covered([same, mostly, half, apart], walls) == [half, apart]
    assert am.drop_covered([same], []) == [same]


def test_slab_level_majority_default_and_tie():
    poly = box(0, 0, 1000, 1000)
    assert am.slab_level(poly, [], 275.0) == 275.0
    assert am.slab_level(poly, [(5000, 5000, 450)], 275.0) == 275.0            # outside: ignored
    assert am.slab_level(poly, [(10, 10, 450), (20, 20, 450), (30, 30, -25)], 275.0) == 450.0
    assert am.slab_level(poly, [(10, 10, 450), (30, 30, 300)], 275.0) == 300.0  # tie: nearest the default
    # majority wins even when a minority level sits nearer the default
    assert am.slab_level(poly, [(10, 10, 450), (20, 20, 450), (30, 30, 300)], 275.0) == 450.0


def _slab_centre_in_drawing():
    m = am.build_model({}, _roofs_json())
    c = Polygon(m["floors"][0]["outline"]).centroid
    return c.x + am.ORIGIN[0], c.y + am.ORIGIN[1]


def test_build_model_slab_level_from_labels():
    x, y = _slab_centre_in_drawing()
    labels = [(x, y, 450), (x + 100, y, 450), (x + 200, y, -25), (x + 1e6, y, 1150)]
    m = am.build_model({}, _roofs_json(), labels=labels)
    assert m["floors"][0]["top"] == 450.0
    used = m["slab_labels"]
    assert [(u["level"], u["floor"], u["modelled"]) for u in used] == [
        (450, "F-R1", True), (450, "F-R1", True), (-25, "F-R1", False), (1150, None, False)]
    assert used[0]["at"] == [round(x - am.ORIGIN[0], 1), round(y - am.ORIGIN[1], 1)]
    assert am.build_model({}, _roofs_json())["floors"][0]["top"] == am.LEVELS["Slab top"]


def test_build_model_drops_stone_drawn_over_a_wall():
    ox, oy = am.ORIGIN
    wall = box(ox + 20000, oy, ox + 25000, oy + 375)
    over = box(ox + 20000, oy, ox + 25000, oy + 375)
    apart = box(ox + 30000, oy, ox + 35000, oy + 375)
    m = am.build_model({am.WALL_LAYER: [wall], am.STONE_LAYER: [over, apart]}, {"roofs": []})
    stones = [w for w in m["walls"] if w["kind"] == "stone"]
    assert len(stones) == 1 and stones[0]["start"][0] >= 30000 - 1
    assert sum(1 for w in m["walls"] if w["kind"] == "wall") == 1


def test_read_slab_labels_from_dxf(tmp_path):
    import ezdxf
    doc = ezdxf.new(); msp = doc.modelspace()
    x0, y0 = -140000, 205000
    msp.add_text("SLAB LVL +275MM", dxfattribs={"insert": (x0, y0)})
    msp.add_text("Slab LVL +450MM (Sunken Slab)", dxfattribs={"insert": (x0 + 1000, y0)})
    msp.add_mtext("SLAB LVL -25MM", dxfattribs={"insert": (x0 + 2000, y0)})
    msp.add_text("SLAB LVL +275MM", dxfattribs={"insert": (x0, y0)})            # repeat: kept once
    msp.add_text("SLAB LVL +999MM", dxfattribs={"insert": (0, 0)})              # off the ground plan
    msp.add_text("TOC +275mm", dxfattribs={"insert": (x0 + 3000, y0)})          # not a slab label
    blk = doc.blocks.new("LW")
    blk.add_text("SLAB LVL +1150MM", dxfattribs={"insert": (0, 0)})
    msp.add_blockref("LW", (x0 + 4000, y0))
    dxf = tmp_path / "l.dxf"; doc.saveas(dxf)
    got = am.read_slab_labels(dxf)
    assert sorted(v for _, _, v in got) == [-25, 275, 450, 1150]
    assert (x0 + 4000, y0, 1150) in [(round(a), round(b), v) for a, b, v in got]


# ---------- smoke: CLI on a tiny DXF ----------

def _tiny_dxf(path):
    import ezdxf
    doc = ezdxf.new(); msp = doc.modelspace()
    x0, y0 = -140000, 205000
    h = msp.add_hatch(dxfattribs={"layer": am.WALL_LAYER})
    h.paths.add_polyline_path([(x0, y0), (x0 + 4000, y0), (x0 + 4000, y0 + 230), (x0, y0 + 230)])
    msp.add_lwpolyline([(x0, y0 + 2000), (x0 + 2000, y0 + 2000), (x0 + 2000, y0 + 2040),
                        (x0, y0 + 2040)], close=True, dxfattribs={"layer": am.GLASS_LAYER})
    far = msp.add_hatch(dxfattribs={"layer": am.WALL_LAYER})   # outside the ground plan box
    far.paths.add_polyline_path([(0, 0), (4000, 0), (4000, 230), (0, 230)])
    msp.add_lwpolyline([(0, 0), (10, 0), (10, 10)], close=True, dxfattribs={"layer": am.GLASS_LAYER})
    doc.saveas(path)


def test_cli_smoke(tmp_path):
    dxf = tmp_path / "t.dxf"; _tiny_dxf(dxf)
    roofs = tmp_path / "roofs.json"; roofs.write_text(json.dumps(_roofs_json()))
    out = tmp_path / "model.json"
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "arch_model.py"), str(dxf), str(roofs), str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    m = json.loads(out.read_text())
    assert sorted(w["kind"] for w in m["walls"]) == ["glass", "wall"]
    assert "roofs" in r.stdout and "floors" in r.stdout
    assert m["slab_labels"] == []


# ---------- integration: the real drawing ----------

def test_real_maitri_drawing(accoreconsole_available, tmp_path):
    if not ARCH_DWG.exists():
        pytest.skip("Maitri DWG missing")
    import clean_roof
    dxf = clean_roof.dwg_to_dxf(ARCH_DWG, tmp_path / "maitri.dxf")
    m = am.build_model(am.read_layers(dxf), json.loads((ROOT / "data" / "clean" / "roofs.json").read_text()))
    kinds = {}
    for w in m["walls"]:
        kinds[w["kind"]] = kinds.get(w["kind"], 0) + 1
    assert kinds.get("wall", 0) > 60 and kinds.get("glass", 0) > 20
    assert [r["id"] for r in m["roofs"]] == ["R1", "R2", "R3", "R5"]
    assert sum(1 for w in m["walls"] if w["attach_roof"]) > 30
    m = am.build_model(am.read_layers(dxf), json.loads((ROOT / "data" / "clean" / "roofs.json").read_text()),
                       labels=am.read_slab_labels(dxf))
    assert {f["id"]: f["top"] for f in m["floors"]} == {"F-R1": 275.0, "F-R2": 275.0, "F-R3": 275.0, "F-R5": 450.0}
    assert not any(w["kind"] == "stone" for w in m["walls"])   # every stone outline is also a wall hatch


def test_rectangles_of_a_ring_follow_the_hole():
    from shapely.geometry import Polygon
    ring = Polygon([(0, 0), (10000, 0), (10000, 8000), (0, 8000)], [[(200, 200), (9800, 200), (9800, 7800), (200, 7800)]])
    rects = am.rectangles(ring)
    assert len(rects) == 4 and sum(r.area for r in rects) == pytest.approx(ring.area)
