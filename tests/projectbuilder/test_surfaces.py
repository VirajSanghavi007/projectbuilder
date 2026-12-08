"""bipv.surfaces: roof planes, outside wall faces and slabs from model.json."""

import json
import math
from pathlib import Path

import numpy as np
import pytest

from projectbuilder.bipv.surfaces import surfaces_from_model

ROOT = Path(__file__).resolve().parents[2]


def house():
    """A 6 x 4 m box: south wall (y=0, outside right), north wall (outside left of its line), a glass piece on
    the south wall line, an inner wall, one roof draining south, one floor."""
    return {
        "units": "mm", "origin_in_drawing": [1000, 2000],
        "levels": {"EGL": 0.0, "Slab top": 275.0, "Lintel": 2825.0, "Roof eave": 3900.0},
        "walls": [
            {"kind": "wall", "thickness": 200, "start": [0, 0], "end": [6000, 0], "base": 0.0, "top": 3100.0,
             "attach_roof": None, "outside": "right"},
            {"kind": "wall", "thickness": 200, "start": [0, 4000], "end": [6000, 4000], "base": 0.0, "top": 3100.0,
             "attach_roof": None, "outside": "left"},
            {"kind": "glass", "thickness": 20, "start": [1000, 0], "end": [2500, 0], "base": 375.0, "top": 2825.0,
             "attach_roof": None, "outside": None},
            {"kind": "wall", "thickness": 115, "start": [3000, 0], "end": [3000, 4000], "base": 0.0,
             "top": 3100.0, "attach_roof": None, "outside": None},
        ],
        "roofs": [{"id": "R1", "outline": [[0, 0], [6000, 0], [6000, 4000], [0, 4000]], "pitch_deg": 8.0,
                   "eave_edge": 0, "eave_mm": 3900.0, "thickness": 150.0}],
        "floors": [{"id": "F-R1", "top": 275.0, "outline": [[0, 0], [6000, 0], [6000, 4000], [0, 4000]]}],
    }


def by_id(surfs):
    return {s.id: s for s in surfs}


def test_roof_surface_tilt_and_azimuth_from_model():
    s = by_id(surfaces_from_model(house()))["roof:R1"]
    assert s.kind == "roof" and s.host_id == "R1"
    assert s.tilt_deg == pytest.approx(8.0)
    assert s.azimuth_deg == pytest.approx(180.0)        # drains to -y = south with north up
    assert s.origin[2] == pytest.approx(3900 + 150)     # top plane at the eave
    assert s.area_m2 == pytest.approx(6 * 4 / math.cos(math.radians(8)), rel=1e-3)


def test_roof_azimuth_turns_with_north():
    s = by_id(surfaces_from_model(house(), north_deg=90.0))["roof:R1"]
    assert s.azimuth_deg == pytest.approx(270.0)


def test_roof_plane_point_heights_match_underside_plus_thickness():
    import arch_model as am
    m = house()
    s = by_id(surfaces_from_model(m))["roof:R1"]
    for u, v in s.outline_uv:
        p = np.add(s.origin, np.multiply(s.u, u) + np.multiply(s.v, v))
        assert p[2] == pytest.approx(am.roof_underside(m["roofs"][0], p[:2]) + 150, abs=0.2)


def test_wall_surface_outward_normal_matches_outside_side():
    ss = by_id(surfaces_from_model(house()))
    south, north = ss["wall:0"], ss["wall:1"]
    assert south.azimuth_deg == pytest.approx(180.0) and north.azimuth_deg == pytest.approx(0.0)
    assert south.tilt_deg == pytest.approx(90.0)
    assert south.origin[1] == pytest.approx(-100.0)     # outer face, half the thickness out
    assert north.origin[1] == pytest.approx(4100.0)
    n = np.cross(south.u, south.v)
    assert n == pytest.approx([0, -1, 0])
    assert south.meta == {"base": 0.0, "top": 3100.0, "thickness": 200, "wall": 0}


def test_inner_walls_and_glass_are_not_surfaces():
    ids = set(by_id(surfaces_from_model(house())))
    assert "wall:3" not in ids and "wall:2" not in ids


def test_glass_on_wall_becomes_opening():
    s = by_id(surfaces_from_model(house()))["wall:0"]
    assert len(s.openings_uv) == 1
    us = sorted(p[0] for p in s.openings_uv[0])
    vs = sorted(p[1] for p in s.openings_uv[0])
    # wall runs west -> east seen from the south: u from x=0
    assert (us[0], us[-1]) == pytest.approx((1000.0, 2500.0)) and (vs[0], vs[-1]) == pytest.approx((375.0, 2825.0))
    assert s.area_m2 == pytest.approx(6 * 3.1 - 1.5 * 2.45, rel=1e-3)


def test_glass_off_the_wall_line_is_no_opening():
    m = house()
    m["walls"][2]["start"], m["walls"][2]["end"] = [1000, 900], [2500, 900]
    assert by_id(surfaces_from_model(m))["wall:0"].openings_uv == []


def test_slab_surface_flat_at_floor_top():
    s = by_id(surfaces_from_model(house()))["floor:F-R1"]
    assert s.kind == "slab" and s.tilt_deg == 0.0 and s.origin[2] == 275.0 and s.meta["level"] == 275.0
    assert s.area_m2 == pytest.approx(24.0)


def test_walls_only_and_roofs_only_models():
    m = house()
    m["roofs"] = []
    kinds = {s.kind for s in surfaces_from_model(m)}
    assert kinds == {"wall", "slab"}
    m = house()
    m["walls"], m["floors"] = [], []
    assert {s.kind for s in surfaces_from_model(m)} == {"roof"}


def test_maitri_surfaces():
    src = ROOT / "data" / "clean" / "maitri_model.json"
    if not src.exists():
        pytest.skip("data/clean/maitri_model.json missing (data/ is not in git)")
    m = json.loads(src.read_text())
    ss = surfaces_from_model(m)
    assert sum(s.kind == "roof" for s in ss) == 4
    assert sum(s.kind == "wall" for s in ss) == 47           # 25 right + 22 left outside walls
    for s in ss:
        assert abs(np.linalg.norm(s.u) - 1) < 1e-9 and abs(np.linalg.norm(s.v) - 1) < 1e-9
        assert abs(np.dot(s.u, s.v)) < 1e-9


def _glass(start, end, base=375.0, top=2825.0):
    return {"kind": "glass", "thickness": 20, "start": start, "end": end, "base": base, "top": top,
            "attach_roof": None, "outside": None}


def test_glass_across_the_wall_is_no_opening():
    m = house()
    m["walls"][2] = _glass([1000, -90], [2500, 90])          # 7 degrees off the wall line
    assert by_id(surfaces_from_model(m))["wall:0"].openings_uv == []


def test_glass_past_the_wall_end_is_clipped_or_dropped():
    m = house()
    m["walls"][2] = _glass([5000, 0], [7000, 0])
    m["walls"].append(_glass([6500, 0], [8000, 0]))
    ops = by_id(surfaces_from_model(m))["wall:0"].openings_uv
    assert len(ops) == 1
    assert sorted(p[0] for p in ops[0])[-1] == pytest.approx(6000.0)


def test_opening_heights_are_from_the_wall_base():
    m = house()
    m["walls"][0]["base"] = 500.0
    s = by_id(surfaces_from_model(m))["wall:0"]
    vs = sorted(p[1] for p in s.openings_uv[0])
    assert (vs[0], vs[-1]) == pytest.approx((0.0, 2325.0))


def test_wall_origin_is_the_left_end_seen_from_outside():
    north = by_id(surfaces_from_model(house()))["wall:1"]
    assert north.origin[:2] == pytest.approx((6000.0, 4100.0))


def test_clockwise_floor_outline_becomes_ccw():
    from shapely.geometry import Polygon
    m = house()
    m["floors"][0]["outline"] = m["floors"][0]["outline"][::-1]
    s = by_id(surfaces_from_model(m))["floor:F-R1"]
    assert Polygon(s.outline_uv).exterior.is_ccw


def test_ccw_floor_outline_stays_ccw():
    from shapely.geometry import Polygon
    s = by_id(surfaces_from_model(house()))["floor:F-R1"]
    assert Polygon(s.outline_uv).exterior.is_ccw
