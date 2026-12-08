"""Tests for the corrections sheet (tools/corrections.py) and the batch fitter (tools/fit_all.py)."""

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

import ezdxf
import pytest
from openpyxl import load_workbook

import corrections as corr
import fit_all

TOOLS = Path(__file__).resolve().parents[1] / "tools"


def rect(x, y, w, h):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def row(setting, correct, scope="this roof", project="P", roof="R1", date=None, line=2):
    return corr.Row(line, project, roof, setting, None, correct, scope, "", date)


# ------------------------------------------------------------------ parse_value

@pytest.mark.parametrize("setting,raw,want", [
    ("include", "Yes", True), ("include", "y", True), ("include", "n", False), ("include", True, True),
    ("include", "0", False), ("downslope_deg", "W", 270.0), ("downslope_deg", "se", 135.0),
    ("downslope_deg", "450", 90.0), ("downslope_deg", -90, 270.0), ("pitch_deg", "8", 8.0),
    ("pitch_deg", 0, 0.0), ("margin_mm", "0", 0.0), ("gap_mm", 15, 15.0),
    ("tile_watt", "110.5", 110.5), ("expected_tiles", "120", 120), ("expected_tiles", 0, 0),
    ("margin_mm", None, None), ("margin_mm", "  ", None)])
def test_parse_value_ok(setting, raw, want):
    assert corr.parse_value(setting, raw) == want


@pytest.mark.parametrize("setting,raw", [
    ("include", "maybe"), ("downslope_deg", "up"), ("pitch_deg", "90"), ("pitch_deg", -1),
    ("tile_watt", 0), ("tile_along_eave_mm", -5), ("tile_up_slope_mm", 0), ("margin_mm", -1),
    ("gap_mm", -0.5), ("expected_tiles", "12.5"), ("expected_tiles", -3), ("colour", 1)])
def test_parse_value_bad(setting, raw):
    with pytest.raises(ValueError):
        corr.parse_value(setting, raw)


# ------------------------------------------------------------------ resolve

def test_resolve_defaults():
    v, s, w = corr.resolve([], "P", "R1")
    assert v == {k: d[1] for k, d in corr.SETTINGS.items()} and w == []
    assert set(s.values()) == {"default"}


def test_resolve_precedence_roof_over_project_over_all():
    rows = [row("margin_mm", 100, "all projects", project="X", roof="R9", line=2),
            row("margin_mm", 200, "this project", roof="R7", line=3),
            row("margin_mm", 400, "this roof", line=4),
            row("gap_mm", 5, "all projects", project="X", line=5),
            row("tile_watt", 120, "this project", line=6)]
    v, s, w = corr.resolve(rows, "P", "R1")
    assert (v["margin_mm"], s["margin_mm"]) == (400, "this roof")
    assert (v["gap_mm"], s["gap_mm"]) == (5, "all projects")
    assert (v["tile_watt"], s["tile_watt"]) == (120, "this project")
    v2, s2, _ = corr.resolve(rows, "P", "R2")          # other roof: project level wins
    assert (v2["margin_mm"], s2["margin_mm"]) == (200, "this project")
    v3, s3, _ = corr.resolve(rows, "Q", "R1")          # other project: only all projects
    assert (v3["margin_mm"], s3["margin_mm"]) == (100, "all projects")
    assert v3["tile_watt"] == 100.0


def test_resolve_order_independent():
    rows = [row("margin_mm", 400, "this roof", line=2), row("margin_mm", 100, "all projects",
                                                            line=3)]
    assert corr.resolve(rows, "P", "R1")[0]["margin_mm"] == 400
    assert corr.resolve(rows[::-1], "P", "R1")[0]["margin_mm"] == 400


def test_resolve_same_level_later_date_then_lower_row():
    rows = [row("gap_mm", 10, date=dt.date(2026, 12, 9), line=2),
            row("gap_mm", 20, date="2026-12-01", line=3)]
    v, _, w = corr.resolve(rows, "P", "R1")
    assert v["gap_mm"] == 10 and any("two 'this roof'" in x for x in w)
    same = [row("gap_mm", 10, line=2), row("gap_mm", 20, line=3)]
    assert corr.resolve(same, "P", "R1")[0]["gap_mm"] == 20
    agree = [row("gap_mm", 10, line=2), row("gap_mm", 10, line=3)]
    assert corr.resolve(agree, "P", "R1")[2] == []


def test_resolve_skips_empty_bad_scope_and_bad_values():
    rows = [row("gap_mm", None), row("gap_mm", " ", line=3),
            row("gap_mm", 5, scope="everything", line=4),
            row("margin_mm", "abc", line=5), row("margin_mm", 50, scope="This Roof", line=6)]
    v, s, w = corr.resolve(rows, "P", "R1")
    assert v["gap_mm"] == 0.0 and s["gap_mm"] == "default"
    assert any(x.startswith("row 4") and "Applies to" in x for x in w)
    assert any(x.startswith("row 5") and "not a number" in x for x in w)
    assert v["margin_mm"] == 300.0     # scope compared lower-cased by read_rows, not resolve


@pytest.mark.parametrize("v,want", [
    (dt.datetime(2026, 1, 2, 3), dt.datetime(2026, 1, 2, 3)), (dt.date(2026, 1, 2),
                                                               dt.datetime(2026, 1, 2)),
    ("2026-01-02", dt.datetime(2026, 1, 2)), ("02-01-2026", dt.datetime(2026, 1, 2)),
    ("02/01/2026", dt.datetime(2026, 1, 2)), ("soon", dt.datetime.min), (None, dt.datetime.min)])
def test_date_key(v, want):
    assert corr._date_key(v) == want


# ------------------------------------------------------------------ workbook round trip

def test_update_sheet_creates_then_keeps_reviewer_columns(tmp_path):
    p = tmp_path / "sub" / "c.xlsx"
    used = {"R1": {"margin_mm": 300.0, "include": True, "pitch_deg": 8.0}}
    assert corr.update_sheet(p, "P", used, when="t1") == len(corr.SETTINGS)
    wb = load_workbook(p)
    ws = wb[corr.SHEET]
    assert [c.value for c in ws[1]] == corr.HEADERS and corr.HELP in wb.sheetnames
    rows = {r[2]: r for r in ws.iter_rows(min_row=2, values_only=True)}
    assert rows["margin_mm"][3] == 300 and rows["include"][3] == "yes"
    assert rows["pitch_deg"][3] == 8 and rows["gap_mm"][3] is None and rows["gap_mm"][9] == "t1"
    r = next(i for i in range(2, ws.max_row + 1) if ws.cell(i, 3).value == "margin_mm")
    ws.cell(r, 5).value = 450
    ws.cell(r, 6).value = "this roof"
    ws.cell(r, 7).value = "parapet"
    wb.save(p)
    assert corr.update_sheet(p, "P", {"R1": {"margin_mm": 450.0}, "R2": {}}, when="t2") == \
        len(corr.SETTINGS)
    rows2 = [r for r in load_workbook(p)[corr.SHEET].iter_rows(min_row=2, values_only=True)]
    m = next(r for r in rows2 if r[1] == "R1" and r[2] == "margin_mm")
    assert m[3:7] == (450, 450, "this roof", "parapet") and m[9] == "t2"
    assert len(rows2) == 2 * len(corr.SETTINGS)
    got = corr.read_rows(p)
    v, s, _ = corr.resolve(got, "P", "R1")
    assert v["margin_mm"] == 450.0 and s["margin_mm"] == "this roof"


def test_read_rows_missing_file_blank_rows_and_scope_case(tmp_path):
    assert corr.read_rows(tmp_path / "none.xlsx") == []
    p = tmp_path / "c.xlsx"
    corr.update_sheet(p, "P", {"R1": {}}, when="t")
    wb = load_workbook(p)
    ws = wb[corr.SHEET]
    ws.append([])
    ws.append(["P", "R1", "gap_mm", None, 7, " This Project ", "x", "me", "2026-12-05"])
    wb.save(p)
    rows = corr.read_rows(p)
    assert len(rows) == len(corr.SETTINGS) + 1
    extra = rows[-1]
    assert (extra.scope, extra.correct, extra.line) == ("this project", 7, ws.max_row)
    assert corr.resolve(rows, "P", "R5")[0]["gap_mm"] == 7.0


def test_fmt():
    assert corr._fmt(True) == "yes" and corr._fmt(False) == "no"
    assert corr._fmt(300.0) == 300 and isinstance(corr._fmt(300.0), int)
    assert corr._fmt(1.5) == 1.5 and corr._fmt("x") == "x"


def test_new_workbook_validations():
    ws = corr._new_workbook()[corr.SHEET]
    formulas = sorted(dv.formula1 for dv in ws.data_validations.dataValidation)
    assert any("this roof" in f and "all projects" in f for f in formulas)
    assert any("expected_tiles" in f for f in formulas)


# ------------------------------------------------------------------ fit_all

def project(tmp_path):
    roofs = {"north_deg_from_drawing_up": 0.0, "roofs": [
        {"id": "R1", "pitch_deg": 0.0, "outline_mm": rect(0, 0, 12000, 8400)},
        {"id": "R2", "pitch_deg": None, "outline_mm": rect(20000, 0, 6000, 4200)},
        {"id": "R3", "pitch_deg": 0.0, "outline_mm": rect(40000, 0, 6000, 4200)}]}
    js = tmp_path / "roofs.json"
    js.write_text(json.dumps(roofs))
    base = tmp_path / "base.dxf"
    ezdxf.new().saveas(base)
    return js, base


def set_correction(sheet, roof, setting, value, scope="this roof", project_name="P"):
    wb = load_workbook(sheet)
    ws = wb[corr.SHEET]
    for r in range(2, ws.max_row + 1):
        if (ws.cell(r, 1).value, ws.cell(r, 2).value, ws.cell(r, 3).value) == \
                (project_name, roof, setting):
            ws.cell(r, 5).value = value
            ws.cell(r, 6).value = scope
            break
    else:
        raise AssertionError("row not found")
    wb.save(sheet)


def test_fit_all_first_run_then_corrections_apply(tmp_path):
    js, base = project(tmp_path)
    sheet = tmp_path / "c.xlsx"
    out = tmp_path / "out"
    r = fit_all.fit_project(js, base, out, "P", sheet)
    by = {e["roof"]: e for e in r["roofs"]}
    # 300 mm margin, 10 mm overlap: usable 11400 x 7800 at steps of 1190 x 410
    assert by["R1"]["tiles"] == 9 * 19 and by["R1"]["status"] == "fitted"
    assert by["R2"]["status"].startswith("skipped: no pitch")
    assert by["R2"]["sources"]["pitch_deg"] == "missing"
    assert by["R1"]["sources"]["pitch_deg"] == "drawing"
    assert r["total_tiles"] == by["R1"]["tiles"] + by["R3"]["tiles"]
    assert any(x.startswith("R2: skipped") for x in r["review"])
    assert (out / "R1 tiles.json").exists() and not (out / "R2 tiles.json").exists()
    assert (out / "All roofs tiles.dxf").exists() and (out / "fit_report.json").exists()
    assert r["rows_added_to_sheet"] == 3 * len(corr.SETTINGS)

    set_correction(sheet, "R2", "pitch_deg", 0)
    set_correction(sheet, "R1", "margin_mm", 0)
    set_correction(sheet, "R3", "include", "no")
    set_correction(sheet, "R1", "expected_tiles", 120)
    set_correction(sheet, "R1", "tile_watt", 50, scope="this project")
    r2 = fit_all.fit_project(js, base, out, "P", sheet)
    by2 = {e["roof"]: e for e in r2["roofs"]}
    assert by2["R1"]["tiles"] == 200 and by2["R1"]["sources"]["margin_mm"] == "this roof"
    assert by2["R1"]["kwp"] == 10.0 and by2["R2"]["sources"]["tile_watt"] == "this project"
    assert by2["R2"]["status"] == "fitted" and by2["R2"]["tiles"] > 0
    assert by2["R3"]["status"] == "skipped: include = no" and by2["R3"]["tiles"] == 0
    assert any("R1: 200 tiles but expected 120 (this roof)" == x for x in r2["review"])
    assert by2["R1"]["expected_tiles"] == 120
    assert r2["rows_added_to_sheet"] == 0
    set_correction(sheet, "R1", "expected_tiles", 200)
    r3 = fit_all.fit_project(js, base, out, "P", sheet)
    assert not any(x.startswith("R1") for x in r3["review"])
    assert "expected_tiles" not in {e["roof"]: e for e in r3["roofs"]}["R1"]
    assert r2["total_kwp"] == pytest.approx(by2["R1"]["kwp"] + by2["R2"]["kwp"])
    rows = {(x.roof, x.setting): x for x in corr.read_rows(sheet)}
    assert rows[("R1", "margin_mm")].used == 0 and rows[("R1", "expected_tiles")].used == 200
    combined = ezdxf.readfile(out / "All roofs tiles.dxf")
    n = sum(1 for e in combined.modelspace() if e.dxf.layer == "BIPV-TILE"
            and e.dxftype() == "LWPOLYLINE")
    assert n == by2["R1"]["tiles"] + by2["R2"]["tiles"]


def test_fit_all_sheet_warnings_and_dwg(tmp_path):
    js, base = project(tmp_path)
    sheet = tmp_path / "c.xlsx"
    fit_all.fit_project(js, base, tmp_path / "o", "P", sheet)
    set_correction(sheet, "R1", "gap_mm", "wide")
    with mock.patch.object(fit_all.cr, "dxf_to_dwg") as to_dwg:
        r = fit_all.fit_project(js, base, tmp_path / "o", "P", sheet, dwg=True)
    to_dwg.assert_called_once()
    assert len(r["sheet_warnings"]) == 1 and "not a number" in r["sheet_warnings"][0]
    assert r["review"][-1].startswith("sheet: row")


def test_fit_all_cli(tmp_path):
    js, base = project(tmp_path)
    p = subprocess.run([sys.executable, str(TOOLS / "fit_all.py"), str(js), str(base),
                        str(tmp_path / "o"), "--project", "P", "--corrections",
                        str(tmp_path / "c.xlsx")], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    assert "R1" in p.stdout and "REVIEW: R2: skipped" in p.stdout and "total" in p.stdout


def test_fit_all_main_prints_corrected(tmp_path, capsys):
    js, base = project(tmp_path)
    sheet = tmp_path / "c.xlsx"
    fit_all.main([str(js), str(base), str(tmp_path / "o"), "--project", "P", "--corrections",
                  str(sheet)])
    set_correction(sheet, "R1", "margin_mm", 0)
    capsys.readouterr()
    fit_all.main([str(js), str(base), str(tmp_path / "o"), "--project", "P", "--corrections",
                  str(sheet)])
    out = capsys.readouterr().out
    assert "corrected: margin_mm=0.0 (this roof)" in out
