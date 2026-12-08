"""arch_model with project parameters (ProjectBuilder): any drawing, roofs only, walls only."""
import json
import math
from pathlib import Path

import ezdxf
import pytest
from shapely.geometry import Polygon, box

import arch_model as am

ROOT = Path(__file__).resolve().parents[1]
ARCH_DWG = ROOT / "data" / "261017_Maitri_Architectural Drawings.dwg"


def _roof(rid, pts, pitch=8.0):
    return {"id": rid, "pitch_deg": pitch, "outline_mm": [list(p) for p in pts]}


def _ring(x0=0, y0=0, w=6000, h=4000, t=230):
    return [box(x0, y0, x0 + w, y0 + t), box(x0, y0 + h - t, x0 + w, y0 + h), box(x0, y0, x0 + t, y0 + h),
            box(x0 + w - t, y0, x0 + w, y0 + h)]


P0 = {"origin": [0, 0], "roof_offset": [0, 0], "slope_down": {"R1": "S"}}


def test_roofs_only_model_has_roofs_no_walls_no_floors():
    rj = {"roofs": [_roof("R1", [(0, 0), (8000, 0), (8000, 5000), (0, 5000)])]}
    m = am.build_model({}, rj, params=P0)
    assert [r["id"] for r in m["roofs"]] == ["R1"] and m["walls"] == [] and m["floors"] == []


def test_walls_only_model_has_walls_no_roofs_and_walls_stop_at_wall_top():
    m = am.build_model({am.WALL_LAYER: _ring()}, {"roofs": []}, params={**P0, "wall_top": 3300})
    assert m["roofs"] == [] and len(m["walls"]) == 4
    assert all(w["top"] == 3300 and w["attach_roof"] is None for w in m["walls"])
    assert len(m["floors"]) == 1
    assert Polygon(m["floors"][0]["outline"]).area == pytest.approx(6000 * 4000, rel=1e-6)
    assert m["floors"][0]["top"] == am.LEVELS["Slab top"]


def test_params_override_eave_slope_levels_and_thickness():
    rj = {"roofs": [_roof("R1", [(0, 0), (8000, 0), (8000, 5000), (0, 5000)], 10.0)]}
    m = am.build_model({am.WALL_LAYER: _ring(0, 0, 8000, 5000)}, rj,
                       params={**P0, "slope_down": {"R1": "N"}, "levels": {"Roof eave": 3000, "Slab top": 150},
                               "roof_thick": 120})
    r = m["roofs"][0]
    a, b = r["outline"][r["eave_edge"]], r["outline"][(r["eave_edge"] + 1) % 4]
    assert a[1] == b[1] == 5000                      # north edge is the eave
    assert r["eave_mm"] == 3000 and r["thickness"] == 120
    assert m["levels"]["Roof eave"] == 3000 and m["floors"][0]["top"] == 150
    south = next(w for w in m["walls"] if max(w["start"][1], w["end"][1]) < 300)
    assert south["top"] == pytest.approx(3000 + (5000 - 115) * math.tan(math.radians(10)), abs=1)


def test_no_params_keeps_maitri_defaults():
    rj = {"roofs": []}
    m = am.build_model({am.WALL_LAYER: [box(-140000, 205000, -135000, 205230)]}, rj)
    assert m["origin_in_drawing"] == list(am.ORIGIN) and m["levels"] == am.LEVELS
    assert m["walls"][0]["start"][1] == pytest.approx(115, abs=1)


def test_roof_offset_shifts_roofs():
    rj = {"roofs": [_roof("R1", [(0, 0), (8000, 0), (8000, 5000), (0, 5000)])]}
    m = am.build_model({}, rj, params={**P0, "roof_offset": [1000, 2000]})
    assert min(p[0] for p in m["roofs"][0]["outline"]) == 1000
    assert min(p[1] for p in m["roofs"][0]["outline"]) == 2000


def test_drawing_contents_reports_has():
    c = am.drawing_contents({am.WALL_LAYER: _ring(), am.GLASS_LAYER: [box(0, 0, 900, 40)]}, {"roofs": []})
    assert c == {"roofs": 0, "walls": 4, "glass": 1, "stone": 0, "has": {"roofs": False, "walls": True}}
    c = am.drawing_contents({}, {"roofs": [_roof("R1", [(0, 0), (1, 0), (1, 1)])]})
    assert c["has"] == {"roofs": True, "walls": False}


def test_roof_offset_fit_prefers_overlapping_candidate():
    rj = {"roofs": [_roof("R1", [(0, 0), (6000, 0), (6000, 4000), (0, 4000)])]}
    layers = {am.WALL_LAYER: _ring(50000, 0)}
    fits = am.roof_offset_fit(rj, layers, [(0, 0), (50000, 0)])
    assert fits[0]["offset"] == [50000, 0] and fits[0]["cover"] > 0.9
    assert fits[1]["cover"] == 0.0


def test_auto_origin_is_rounded_lower_left():
    o = am.auto_origin({am.WALL_LAYER: _ring(12345, 6789)}, {"roofs": []}, (0, 0))
    assert o == [12000.0, 6000.0]


def _dxf(tmp_path, layer="MyWalls"):
    doc = ezdxf.new()
    msp = doc.modelspace()
    doc.layers.add(layer)
    for p in _ring(100000, 100000):
        h = msp.add_hatch(dxfattribs={"layer": layer})
        h.paths.add_polyline_path(list(p.exterior.coords)[:-1], is_closed=True)
    msp.add_text("SLAB LVL +300", dxfattribs={"insert": (102000, 102000)})
    out = tmp_path / "t.dxf"
    doc.saveas(out)
    return out


def test_box_none_reads_whole_drawing_and_layer_map_custom_names(tmp_path):
    dxf = _dxf(tmp_path)
    assert am.read_layers(dxf)[am.WALL_LAYER] == []                        # Maitri box and layer name
    got = am.read_layers(dxf, box_=None, layer_map={"wall": ["MyWalls"], "glass": [], "stone": []})
    assert len(got[am.WALL_LAYER]) == 4
    assert am.read_slab_labels(dxf, box_=None) == [(102000.0, 102000.0, 300)]


def test_wall_polylines_when_asked(tmp_path):
    doc = ezdxf.new()
    msp = doc.modelspace()
    for p in _ring():
        msp.add_lwpolyline(list(p.exterior.coords)[:-1], close=True, dxfattribs={"layer": "W"})
    dxf = tmp_path / "p.dxf"
    doc.saveas(dxf)
    lm = {"wall": ["W"], "glass": [], "stone": [], "wall_from": "polyline"}
    assert len(am.read_layers(dxf, box_=None, layer_map=lm)[am.WALL_LAYER]) == 4
    assert am.read_layers(dxf, box_=None, layer_map={**lm, "wall_from": "hatch"})[am.WALL_LAYER] == []


def test_defaults_reproduce_maitri_model(accoreconsole_available, tmp_path):
    if not ARCH_DWG.exists():
        pytest.skip("Maitri DWG missing")
    import clean_roof
    dxf = clean_roof.dwg_to_dxf(ARCH_DWG, tmp_path / "maitri.dxf")
    rj = json.loads((ROOT / "data" / "clean" / "roofs.json").read_text())
    m = am.build_model(am.read_layers(dxf), rj, labels=am.read_slab_labels(dxf))
    ref = json.loads((ROOT / "data" / "clean" / "maitri_model.json").read_text())
    assert m == json.loads(json.dumps(m)) and json.loads(json.dumps(m)) == ref
