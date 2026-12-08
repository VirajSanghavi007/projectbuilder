"""Tile lift (section drawing: each tile's lower, eave-side edge sits on a clip about 11.6 mm above
the roof, its upper edge rests on the roof): bipv_core.tilt_tile, the Revit build, fit_tiles and
the corrections sheet."""

import json
import math

import ezdxf
import pytest
from openpyxl import load_workbook

import bipv_core as core
import bipv_revit as br
import corrections as corr
import fit_all
import fit_tiles as ft

FT = 304.8


def rect(x, y, w, h):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


# ------------------------------------------------------------------ tilt_tile

def flat_tile(order=(0, 1, 2, 3)):
    pts = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 5.0, 0.0), (0.0, 5.0, 0.0)]
    return {"corners": [pts[i] for i in order]}


def test_tilt_flat_roof_raises_eave_side_in_layout_order():
    t = core.tilt_tile(flat_tile(), (0, 0, 1), 2.0)
    assert [p[2] for p in t["corners"]] == pytest.approx([2, 2, 0, 0])
    assert t["corners"][2] == (10.0, 5.0, 0.0)
    assert t["normal"] == pytest.approx((0, 20 / math.hypot(20, 50), 50 / math.hypot(20, 50)))


def test_tilt_zero_lift_keeps_roof_plane_and_normal():
    t = core.tilt_tile(flat_tile(), (0, 0, 2), 0.0)               # normal need not be unit
    assert t["corners"] == flat_tile()["corners"] and t["normal"] == pytest.approx((0, 0, 1))


def test_tilt_downward_normal_is_flipped():
    t = core.tilt_tile(flat_tile(), (0, 0, -1), 2.0)
    assert [p[2] for p in t["corners"]] == pytest.approx([2, 2, 0, 0])
    assert t["normal"][2] > 0


def test_tilt_clockwise_corners_still_upward_normal():
    t = core.tilt_tile(flat_tile((3, 2, 1, 0)), (0, 0, 1), 2.0)
    assert [p[2] for p in t["corners"]] == pytest.approx([2, 2, 0, 0])   # first two = eave
    assert t["corners"][0][1] == 5.0                     # here the y = 5 edge is the raised one
    assert t["normal"][2] > 0 and t["normal"][1] < 0


def sloped(order):
    """Roof rising 0.1 per unit up y; corners lifted onto it in the given order."""
    pts = [(0, 0), (10, 0), (10, 5), (0, 5)]
    return {"corners": [(pts[i][0], pts[i][1], 0.1 * pts[i][1]) for i in order]}


@pytest.mark.parametrize("order", [(0, 1, 2, 3), (2, 3, 0, 1), (1, 2, 3, 0)])
def test_tilt_sloped_roof_finds_low_edge_by_height(order):
    n = core._unit((0, -0.1, 1))
    t = core.tilt_tile(sloped(order), n, 1.0)
    for before, after in zip(sloped(order)["corners"], t["corners"]):
        moved = math.dist(before, after)
        assert moved == pytest.approx(1.0 if before[1] == 0 else 0.0)
    # the tile is now flatter than the roof
    assert t["normal"][2] > n[2]


def test_unit_rejects_zero():
    with pytest.raises(ValueError):
        core._unit((0, 0, 0))


# ------------------------------------------------------------------ Revit build

def tile_json(tmp_path, lift=None, rows=1, name="R1"):
    """Rows of one 1200 x 420 tile, 10 mm head lap, on an 8 degree roof (plan coordinates)."""
    cos_p = math.cos(math.radians(8))
    tiles = []
    for r in range(rows):
        t1, t2 = 300 + 410 * r, 720 + 410 * r                  # sloped distances up the roof
        y1, y2 = t1 * cos_p, t2 * cos_p
        tiles.append({"centre_mm": [600, (y1 + y2) / 2], "upslope_mm": (t1 + t2) / 2,
                      "corners_mm": [[0, y1], [1200, y1], [1200, y2], [0, y2]]})
    data = {"roof": name, "pitch_deg": 8.0, "tiles": rows, "tile_watt": 100.0,
            "kwp": rows / 10, "tile_thickness_mm": 9.0, "eave_mm": [[0, 0], [12000, 0]],
            "layout": {"outline_mm": rect(0, 0, 12000, 9000), "along_eave": [1.0, 0.0],
                       "tiles": tiles}}
    if lift is not None:
        data["tile_lift_mm"] = lift
    p = tmp_path / f"{name} tiles.json"
    p.write_text(json.dumps(data))
    return p


class Api:
    """Fake Revit: roof plane through the eave line (y = 0, z = 0) at 8 degrees."""

    def __init__(self, symbol=None):
        self.ds, self.fam, self.symbol = [], [], symbol
        s = math.sin(math.radians(8))
        self.normal = (0.0, -s, math.cos(math.radians(8)))

    def level(self, name):
        return "L"

    def transaction(self, name):
        from contextlib import nullcontext
        return nullcontext()

    def delete_tagged(self, prefix):
        return 0

    def tile_symbol(self, name):
        return self.symbol

    def create_roof(self, plan, level, off, rtype):
        return {}

    def element_id(self, roof):
        return 1

    def top_face(self, roof):
        return {"origin": (0.0, 0.0, 0.0), "normal": self.normal}

    def place_directshape(self, corners, normal, thick, tag):
        self.ds.append((corners, normal, thick))

    def place_family(self, sym, top, centre, along, tag, watt):
        self.fam.append(centre)


def build(tmp_path, api, **inputs):
    return br.run({"link_dwg": False, "log_path": str(tmp_path / "log.json"), **inputs}, api)


def roof_z(p):
    """Height of the roof plane under plan point p (feet)."""
    return p[1] * math.tan(math.radians(8))


@pytest.mark.parametrize("in_json,given,want", [
    (11.6, None, 11.6), (5.0, 20.0, 5.0), (0.0, 20.0, 0.0), (None, None, 11.6), (None, 20.0, 20.0)])
def test_build_lift_prefers_json(tmp_path, in_json, given, want):
    api = Api()
    rep = build(tmp_path, api, tile_jsons=str(tile_json(tmp_path, in_json)), tile_lift_mm=given)
    assert rep["ok"], rep
    assert rep["roofs"][0]["tile_lift_mm"] == want
    assert rep["roofs"][0]["warnings"] == []           # DirectShape: lift is applied, no warning
    corners, normal, thick = api.ds[0]
    above = [(p[2] - roof_z(p)) * math.cos(math.radians(8)) * FT for p in corners]
    assert above[:2] == pytest.approx([want, want], abs=1e-6)       # eave side on its clip
    assert above[2:] == pytest.approx([0, 0], abs=1e-6)            # upper edge on the roof
    assert thick == pytest.approx(9 / FT)
    tilt = math.degrees(math.acos(normal[2]))
    assert tilt == pytest.approx(8 - math.degrees(math.atan(want / 420)), abs=1e-6)


def test_overlapping_rows_clear_each_other(tmp_path):
    api = Api()
    build(tmp_path, api, tile_jsons=str(tile_json(tmp_path, 11.6, rows=2)))
    (low, n_low, th), (up, _, _) = api.ds
    # top surface of the lower tile at its upper edge (corner 2) vs the underside of the upper
    # tile at its lower edge (corner 1), measured square to the roof
    roof_n = Api().normal
    top_low = tuple(c + th * d for c, d in zip(low[2], n_low))
    gap = sum((a - b) * d for a, b, d in zip(up[1], top_low, roof_n)) * FT
    assert gap == pytest.approx(11.6 - 9, abs=0.05)               # about 2.6 mm clear
    assert gap > 0


def test_family_mode_warns_lift_unused(tmp_path):
    api = Api(symbol="SYM")
    rep = build(tmp_path, api, tile_jsons=str(tile_json(tmp_path, 11.6)), tile_family_type="F : T")
    assert any("tile_lift_mm is only used for DirectShape" in w for w in rep["roofs"][0]["warnings"])
    assert len(api.fam) == 1 and api.ds == []
    api = Api(symbol="SYM")
    rep = build(tmp_path, api, tile_jsons=str(tile_json(tmp_path, 0.0)), tile_family_type="F : T")
    assert rep["roofs"][0]["warnings"] == []


def test_roof_plan_carries_lift(tmp_path):
    assert core.load_roof(str(tile_json(tmp_path, 7.5)))["tile_lift_mm"] == 7.5
    assert core.load_roof(str(tile_json(tmp_path)))["tile_lift_mm"] is None


def test_revit_defaults():
    assert br.DEFAULTS["tile_lift_mm"] == 11.6
    assert br.normalise({"tile_lift_mm": "3"})["tile_lift_mm"] == 3.0


# ------------------------------------------------------------------ fit_tiles / corrections

def make_inputs(tmp_path):
    js = tmp_path / "roofs.json"
    js.write_text(json.dumps({"north_deg_from_drawing_up": 0.0, "roofs": [
        {"id": "R1", "pitch_deg": 8.0, "outline_mm": rect(0, 0, 12830, 10920)}]}))
    base = tmp_path / "base.dxf"
    ezdxf.new().saveas(base)
    return js, base


def test_fit_tiles_writes_lift(tmp_path, capsys):
    js, base = make_inputs(tmp_path)
    assert ft.LIFT_MM == 11.6
    ft.run(js, "R1", base, tmp_path / "t.dxf", tmp_path / "t.json", lift=15)
    assert json.loads((tmp_path / "t.json").read_text())["tile_lift_mm"] == 15
    assert ft.main([str(js), "R1", str(base), str(tmp_path / "a.dxf"), "--lift", "12"]) == 0
    assert json.loads(capsys.readouterr().out)["tile_lift_mm"] == 12
    assert ft.main([str(js), "R1", str(base), str(tmp_path / "b.dxf")]) == 0
    assert json.loads(capsys.readouterr().out)["tile_lift_mm"] == 11.6
    s = ft.summary({"id": "R", "pitch_deg": 0}, {"tiles": [], "roof_sloped_m2": 1, "eave": {}},
                   (1200, 420), 100, 0, 0, 180)
    assert s["tile_lift_mm"] == 11.6


def test_corrections_lift_setting():
    assert corr.SETTINGS["tile_lift_mm"][1] == 11.6
    assert corr.parse_value("tile_lift_mm", "0") == 0.0
    assert corr.parse_value("tile_lift_mm", 12.5) == 12.5
    with pytest.raises(ValueError):
        corr.parse_value("tile_lift_mm", -0.1)


def values(**kw):
    return {**{k: d[1] for k, d in corr.SETTINGS.items()}, **kw}


def test_lift_below_thickness_clashes_only_with_overlap():
    assert corr.combination_errors(values()) == []
    assert corr.combination_errors(values(tile_lift_mm=9.0)) == []          # just touching
    clash = corr.combination_errors(values(tile_lift_mm=8.9))
    assert len(clash) == 1 and "cut into each other" in clash[0]
    assert corr.combination_errors(values(tile_lift_mm=0.0, overlap_mm=0.0)) == []


def test_fit_all_passes_lift(tmp_path):
    js = tmp_path / "roofs.json"
    js.write_text(json.dumps({"north_deg_from_drawing_up": 0.0, "roofs": [
        {"id": "R1", "pitch_deg": 0.0, "outline_mm": rect(0, 0, 6000, 4200)}]}))
    base = tmp_path / "base.dxf"
    ezdxf.new().saveas(base)
    sheet, out = tmp_path / "c.xlsx", tmp_path / "o"
    fit_all.fit_project(js, base, out, "P", sheet)
    assert json.loads((out / "R1 tiles.json").read_text())["tile_lift_mm"] == 11.6
    wb = load_workbook(sheet)
    ws = wb[corr.SHEET]
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, 3).value == "tile_lift_mm":
            ws.cell(r, 5).value, ws.cell(r, 6).value = 20, "this roof"
    wb.save(sheet)
    fit_all.fit_project(js, base, out, "P", sheet)
    assert json.loads((out / "R1 tiles.json").read_text())["tile_lift_mm"] == 20
