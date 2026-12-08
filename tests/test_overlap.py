"""Tile overlap (head lap up the slope only; tiles butt side by side) and tile thickness:
fit_tiles maths, corrections validation, fit_all wiring and the Revit build pass-through."""

import json

import ezdxf
import pytest
from openpyxl import load_workbook
from shapely.geometry import Polygon

import bipv_core as core
import bipv_revit as br
import corrections as corr
import fit_all
import fit_tiles as ft

FT = 304.8


def rect(x, y, w, h):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


# ------------------------------------------------------------------ fit maths

def test_defaults_are_10mm_overlap_and_9mm_thick():
    assert ft.OVERLAP_MM == 10.0 and ft.THICKNESS_MM == 9.0
    assert corr.SETTINGS["overlap_mm"][1] == 10.0
    assert corr.SETTINGS["tile_thickness_mm"][1] == 9.0
    assert br.DEFAULTS["tile_thickness_mm"] == 9.0


def test_overlap_rows_lap_columns_butt():
    r = ft.fit(rect(0, 0, 3600, 1240), 0, margin=0, overlap=10)   # 3 x 3 exactly
    tiles = sorted(r["tiles"], key=lambda t: (t[1], t[0]))
    assert len(tiles) == 9
    row = [t for t in tiles if t[1] == 0]
    assert [b[0] - a[0] for a, b in zip(row, row[1:])] == pytest.approx([1200, 1200])
    rows = sorted({t[1] for t in tiles})
    assert [b - a for a, b in zip(rows, rows[1:])] == pytest.approx([410, 410])
    assert all(t[2] - t[0] == pytest.approx(1200) and t[3] - t[1] == pytest.approx(420)
               for t in tiles)                                       # full-size tiles


@pytest.mark.parametrize("width,height,want", [
    (12000, 420, 10), (11999, 420, 9),       # along the eave no lap: 10 tiles need 12000
    (1200, 2060, 5), (1200, 2059, 4),        # 5 rows up the slope need 5*420 - 4*10
    (1199, 420, 0)])
def test_overlap_count_at_exact_fit(width, height, want):
    assert len(ft.fit(rect(0, 0, width, height), 0, margin=0, overlap=10)["tiles"]) == want


def test_overlap_more_tiles_than_no_overlap_and_centred():
    lapped = ft.fit(rect(0, 0, 12000, 8400), 0, margin=0)            # default 10 mm
    flush = ft.fit(rect(0, 0, 12000, 8400), 0, margin=0, overlap=0)
    assert len(flush["tiles"]) == 200 and len(lapped["tiles"]) == 10 * 20
    wide = ft.fit(rect(0, 0, 12000, 8600), 0, margin=0)               # (8600-10)//410 = 20
    assert len(wide["tiles"]) == 200
    xs = [v for t in lapped["tiles"] for v in (t[0], t[2])]
    assert min(xs) == pytest.approx(12000 - max(xs)) and min(xs) == pytest.approx(0)
    off = ft.fit(rect(0, 0, 12600, 8400), 0, margin=0)               # 600 spare, 300 each side
    xs = [v for t in off["tiles"] for v in (t[0], t[2])]
    assert min(xs) == pytest.approx(300) and max(xs) == pytest.approx(12300)
    big = ft.fit(rect(0, 0, 12830, 10920), 8, margin=300)
    assert len(big["tiles"]) == 250 and big["overlap_mm"] == 10


def test_covered_area_counts_overlap_once():
    assert ft.covered_m2([]) == 0.0
    two = [(0, 0, 1200, 420), (0, 410, 1200, 830)]
    assert ft.covered_m2(two) == pytest.approx(1200 * 830 / 1e6)
    r = ft.fit(rect(0, 0, 2400, 830), 0, margin=0)                    # 2 x 2, rows lapped
    assert len(r["tiles"]) == 4 and r["exposed_m2"] == pytest.approx(2400 * 830 / 1e6)


def test_summary_overlap_fields_and_coverage_uses_covered_area():
    res = ft.fit(rect(0, 0, 2400, 830), 0, margin=0, overlap=10)
    s = ft.summary({"id": "R", "pitch_deg": 0}, res, (1200, 420), 100, 0, 0, 180, 7)
    assert s["overlap_mm"] == 10 and s["tile_thickness_mm"] == 7 and s["gap_mm"] == 0
    assert s["tile_area_m2"] == pytest.approx(2.02)                   # 4 full tiles
    assert s["exposed_area_m2"] == pytest.approx(1.99)
    assert s["coverage_pct"] == 100.0                                  # not 101.2
    old = ft.summary({"id": "R", "pitch_deg": 0},
                     {"tiles": [(0, 0, 1200, 420)], "roof_sloped_m2": 1.008, "eave": {}},
                     (1200, 420), 100, 0, 0, 180)
    assert old["overlap_mm"] == 0.0 and old["exposed_area_m2"] == 0.5
    assert old["coverage_pct"] == 50.0 and old["tile_thickness_mm"] == 9.0


@pytest.mark.parametrize("gap,overlap,msg", [
    (5, 10, "both set"), (-1, 0, "negative"), (0, -1, "negative"),
    (0, 420, "up-slope size 420"), (0, 500, "smaller than")])
def test_check_spacing_rejects(gap, overlap, msg):
    with pytest.raises(ValueError, match=msg):
        ft.check_spacing((1200, 420), gap, overlap)
    with pytest.raises(ValueError, match=msg):
        ft.fit(rect(0, 0, 5000, 5000), 0, gap=gap, overlap=overlap)


@pytest.mark.parametrize("gap,overlap", [(0, 0), (20, 0), (0, 10), (0, 419.9)])
def test_check_spacing_accepts(gap, overlap):
    ft.check_spacing((1200, 420), gap, overlap)
    ft.check_spacing((420, 1200), gap, overlap)


def test_check_spacing_uses_up_slope_side():
    ft.check_spacing((300, 1200), 0, 300)            # narrow tile, deep: fine, no side lap
    ft.check_spacing((300, 1200), 0, 1199)
    with pytest.raises(ValueError):
        ft.check_spacing((1200, 300), 0, 300)
    with pytest.raises(ValueError):
        ft.check_spacing((300, 1200), 0, 1200)


def test_draw_keeps_full_size_tiles_that_overlap():
    doc = ezdxf.new()
    ft.draw(doc, ft.fit(rect(0, 0, 1200, 830), 0, margin=0, overlap=10), "x")
    polys = [Polygon([(x, y) for x, y, *_ in e.get_points()])
             for e in doc.modelspace().query("LWPOLYLINE")]
    assert len(polys) == 2
    assert all(p.area == pytest.approx(1200 * 420) for p in polys)
    assert polys[0].intersection(polys[1]).area == pytest.approx(1200 * 10)


def make_inputs(tmp_path):
    js = tmp_path / "roofs.json"
    js.write_text(json.dumps({"north_deg_from_drawing_up": 0.0, "roofs": [
        {"id": "R1", "pitch_deg": 8.0, "outline_mm": rect(0, 0, 12830, 10920)}]}))
    base = tmp_path / "base.dxf"
    ezdxf.new().saveas(base)
    return js, base


def test_run_writes_overlap_and_thickness_to_json(tmp_path):
    js, base = make_inputs(tmp_path)
    s = ft.run(js, "R1", base, tmp_path / "t.dxf", tmp_path / "t.json", overlap=20,
               thickness=12)
    full = json.loads((tmp_path / "t.json").read_text())
    assert full["overlap_mm"] == 20 and full["tile_thickness_mm"] == 12
    assert full["tiles"] == s["tiles"] == len(full["layout"]["tiles"])
    assert full["exposed_area_m2"] < full["tile_area_m2"]
    with pytest.raises(ValueError, match="both set"):
        ft.run(js, "R1", base, tmp_path / "u.dxf", gap=5, overlap=10)


def test_cli_overlap_and_thickness(tmp_path, capsys):
    js, base = make_inputs(tmp_path)
    assert ft.main([str(js), "R1", str(base), str(tmp_path / "a.dxf"), "--overlap", "0",
                    "--thickness", "7"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tiles"] == 240 and out["overlap_mm"] == 0 and out["tile_thickness_mm"] == 7
    assert ft.main([str(js), "R1", str(base), str(tmp_path / "b.dxf")]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tiles"] == 250 and out["overlap_mm"] == 10 and out["tile_thickness_mm"] == 9


# ------------------------------------------------------------------ corrections

@pytest.mark.parametrize("setting,raw,want", [
    ("overlap_mm", "10", 10.0), ("overlap_mm", 0, 0.0), ("tile_thickness_mm", "9", 9.0),
    ("tile_thickness_mm", 0.5, 0.5)])
def test_parse_new_settings(setting, raw, want):
    assert corr.parse_value(setting, raw) == want


@pytest.mark.parametrize("setting,raw", [
    ("overlap_mm", -1), ("overlap_mm", "lots"), ("tile_thickness_mm", 0),
    ("tile_thickness_mm", -2)])
def test_parse_new_settings_bad(setting, raw):
    with pytest.raises(ValueError):
        corr.parse_value(setting, raw)


def values(**kw):
    return {**{k: d[1] for k, d in corr.SETTINGS.items()}, **kw}


def test_combination_errors():
    assert corr.combination_errors(values()) == []
    assert corr.combination_errors(values(gap_mm=5.0, overlap_mm=0.0)) == []
    assert corr.combination_errors(values(overlap_mm=419.0)) == []
    both = corr.combination_errors(values(gap_mm=5.0))
    assert len(both) == 1 and "both set" in both[0]
    big = corr.combination_errors(values(overlap_mm=420.0))
    assert len(big) == 1 and "smaller than tile_up_slope_mm (420 mm)" in big[0]
    assert corr.combination_errors(values(tile_along_eave_mm=300.0, overlap_mm=350.0,
                                          tile_up_slope_mm=1200.0)) == []   # no side lap
    deep = corr.combination_errors(values(tile_up_slope_mm=300.0, overlap_mm=350.0))
    assert len(deep) == 1 and "(300 mm)" in deep[0]
    assert len(corr.combination_errors(values(gap_mm=1.0, overlap_mm=500.0))) == 2


def test_update_sheet_refreshes_old_dropdown_and_help(tmp_path):
    sheet = tmp_path / "c.xlsx"
    wb = corr._new_workbook()
    for dv in wb[corr.SHEET].data_validations.dataValidation:
        if "C2:" in str(dv.sqref):
            dv.formula1 = '"include,gap_mm"'                    # an older sheet
    del wb[corr.HELP]
    wb.create_sheet(corr.HELP).append(["old help"])
    wb.save(sheet)
    corr.update_sheet(sheet, "P", {"R1": {}})
    wb = load_workbook(sheet)
    lists = [dv.formula1 for dv in wb[corr.SHEET].data_validations.dataValidation]
    assert any("overlap_mm" in f and "tile_thickness_mm" in f for f in lists)
    assert any("this roof" in f for f in lists)
    col_a = [c.value for c in wb[corr.HELP]["A"]]
    assert "old help" not in col_a and "overlap_mm" in col_a and "tile_thickness_mm" in col_a
    assert wb.sheetnames == [corr.SHEET, corr.HELP]


# ------------------------------------------------------------------ fit_all

def project(tmp_path):
    js = tmp_path / "roofs.json"
    js.write_text(json.dumps({"north_deg_from_drawing_up": 0.0, "roofs": [
        {"id": "R1", "pitch_deg": 0.0, "outline_mm": rect(0, 0, 12000, 8400)},
        {"id": "R2", "pitch_deg": 0.0, "outline_mm": rect(20000, 0, 6000, 4200)}]}))
    base = tmp_path / "base.dxf"
    ezdxf.new().saveas(base)
    return js, base


def correct(sheet, roof, setting, value):
    wb = load_workbook(sheet)
    ws = wb[corr.SHEET]
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, 2).value == roof and ws.cell(r, 3).value == setting:
            ws.cell(r, 5).value, ws.cell(r, 6).value = value, "this roof"
    wb.save(sheet)


def test_fit_all_overlap_thickness_and_gap_clash(tmp_path):
    js, base = project(tmp_path)
    sheet, out = tmp_path / "c.xlsx", tmp_path / "o"
    r = fit_all.fit_project(js, base, out, "P", sheet)
    by = {e["roof"]: e for e in r["roofs"]}
    assert by["R1"]["tiles"] == 9 * 19 and by["R1"]["settings"]["overlap_mm"] == 10
    data = json.loads((out / "R1 tiles.json").read_text())
    assert data["overlap_mm"] == 10 and data["tile_thickness_mm"] == 9
    rows = {(x.roof, x.setting): x.used for x in corr.read_rows(sheet)}
    assert rows[("R1", "overlap_mm")] == 10 and rows[("R1", "tile_thickness_mm")] == 9

    correct(sheet, "R1", "gap_mm", 20)
    correct(sheet, "R2", "tile_thickness_mm", 12)
    correct(sheet, "R2", "overlap_mm", 0)
    r = fit_all.fit_project(js, base, out, "P", sheet)
    by = {e["roof"]: e for e in r["roofs"]}
    assert by["R1"]["status"].startswith("skipped: gap_mm 20 and overlap_mm 10 both set")
    assert by["R1"]["tiles"] == 0
    assert any(x.startswith("R1: skipped: gap_mm") for x in r["review"])
    assert by["R2"]["status"] == "fitted" and by["R2"]["tiles"] == 4 * 8   # 5400 x 3600
    data = json.loads((out / "R2 tiles.json").read_text())
    assert data["tile_thickness_mm"] == 12 and data["overlap_mm"] == 0
    assert r["total_tiles"] == 32

    correct(sheet, "R1", "overlap_mm", 0)
    r = fit_all.fit_project(js, base, out, "P", sheet)
    by = {e["roof"]: e for e in r["roofs"]}
    assert by["R1"]["status"] == "fitted" and by["R1"]["tiles"] == 9 * 17   # gap 20 alone


# ------------------------------------------------------------------ Revit build

def tile_json(tmp_path, thickness=None, name="R1"):
    data = {"roof": name, "pitch_deg": 8.0, "tiles": 1, "tile_watt": 100.0, "kwp": 0.1,
            "eave_mm": [[0, 0], [12000, 0]],
            "layout": {"outline_mm": rect(0, 0, 12000, 9000), "along_eave": [1.0, 0.0],
                       "tiles": [{"centre_mm": [600, 510], "upslope_mm": 510,
                                  "corners_mm": rect(0, 300, 1200, 420)}]}}
    if thickness is not None:
        data["tile_thickness_mm"] = thickness
    p = tmp_path / f"{name} tiles.json"
    p.write_text(json.dumps(data))
    return p


def test_roof_plan_carries_thickness(tmp_path):
    assert core.load_roof(str(tile_json(tmp_path, 12)))["tile_thickness_mm"] == 12
    assert core.load_roof(str(tile_json(tmp_path)))["tile_thickness_mm"] is None


class ThickApi:
    def __init__(self):
        self.thick = []

    def level(self, name):
        return "L"

    def transaction(self, name):
        from contextlib import nullcontext
        return nullcontext()

    def delete_tagged(self, prefix):
        return 0

    def create_roof(self, plan, level, off, rtype):
        return {}

    def element_id(self, roof):
        return 1

    def top_face(self, roof):
        return {"origin": (0, 0, 0), "normal": (0, 0, 1)}

    def place_directshape(self, corners, normal, thick, tag):
        self.thick.append(thick)


@pytest.mark.parametrize("in_json,given,want", [
    (12, None, 12), (12, 15, 12), (None, None, 9), (None, 15, 15)])
def test_build_prefers_json_thickness(tmp_path, in_json, given, want):
    api = ThickApi()
    rep = br.run({"tile_jsons": str(tile_json(tmp_path, in_json)), "link_dwg": False,
                  "tile_thickness_mm": given, "log_path": str(tmp_path / "log.json")}, api)
    assert rep["ok"], rep
    assert api.thick == [pytest.approx(want / FT)]
    assert rep["roofs"][0]["tile_thickness_mm"] == want
