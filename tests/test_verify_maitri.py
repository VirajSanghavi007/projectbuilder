"""Tests for tools/verify_maitri.py and dynamo/maitri_readback.py (Maitri measurement check)."""
import copy
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from shapely.geometry import box

import verify_maitri as vm

ROOT = Path(__file__).resolve().parents[1]
ARCH_DWG = ROOT / "data" / "261017_Maitri_Architectural Drawings.dwg"
MODEL_JSON = ROOT / "data" / "clean" / "maitri_model.json"
READBACK = ROOT / "revit" / "checks" / "maitri_readback.json"
PYREVIT = Path(r"C:\Program Files\pyRevit-Master\bin\pyrevit.exe")
RVT = ROOT / "revit" / "Maitri.rvt"


# ---------- small model + matching readback ----------

def small_model():
    return {"origin_in_drawing": [0, 0], "levels": {"Slab top": 275.0},
            "walls": [
                {"kind": "wall", "thickness": 230, "start": [0, 0], "end": [5000, 0], "base": 0.0, "top": 3100.0},
                {"kind": "wall", "thickness": 230, "start": [5000, 115], "end": [5000, 4000], "base": 0.0,
                 "top": 4200.0},
                {"kind": "stone", "thickness": 375, "start": [0, 0], "end": [5000, 0], "base": 0.0, "top": 1200.0}],
            "floors": [{"id": "F-R1", "top": 275.0, "outline": [[0, 0], [5000, 0], [5000, 4000], [0, 4000]]}],
            "roofs": [{"id": "R1", "outline": [[-600, -600], [5600, -600], [5600, 4600], [-600, 4600]],
                       "pitch_deg": 8.0, "eave_mm": 3900.0, "thickness": 150.0}]}


def small_readback():
    return {"walls": [
        {"start": [0, 0], "end": [5000, 0], "width": 250.0, "type": "Maitri wall 230 + stone cladding 20",
         "base": 0.0, "height": 3100.0, "attached": 0, "bb_top": 3100.0},
        # joined: end pulled 115 mm to the other wall's centre line; attached to the roof
        {"start": [5000, 0], "end": [5000, 4000], "width": 230.0, "type": "Maitri wall 230",
         "base": 0.0, "height": 3000.0, "attached": 1, "bb_top": 4400.0},
        {"start": [5000, 0], "end": [0, 0], "width": 375.0, "type": "Maitri stone 375",
         "base": 0.0, "height": 1200.0, "attached": 0, "bb_top": 1200.0}],
        "floors": [{"pts": [[0, 0], [5000, 0], [5000, 4000], [0, 4000]], "top": 275.0, "thick": 275.0}],
        "roofs": [{"pts": [[-600, -600], [5600, -600], [5600, 4600], [-600, 4600]], "slopes_deg": [8.0],
                   "offset": 3900.0, "thick": 150.0, "zmin": 3900, "zmax": 4800}],
        "link": [{"linked": True, "origin": [0, 0]}]}


# ---------- unit: DWG side ----------

@pytest.mark.parametrize("text, want", [
    ("", None), (None, None), ("<>", None), ("{\\f@Arial Unicode MS|b0|i0|c0|p34;<>}", None),
    ("1800", 1800.0), ("{\\fArial|b0;2450}", 2450.0), ("approx 12.5 m", 12.5), ("TYP", None), ("-25", -25.0), ("<> x2", None)])
def test_override_value(text, want):
    assert vm.override_value(text) == want


def test_bad_dimensions_flags_only_real_overrides():
    dims = [(1800.0, ""), (1800.0, "<>"), (1800.0, "1800"), (1800.4, "1800"), (1800.0, "1900"),
            (352.0, "{\\f@Arial|p34;<>}")]
    bad = vm.bad_dimensions(dims)
    assert [b["shows"] for b in bad] == [1900.0]
    assert bad[0]["measured"] == 1800.0


def test_bad_dimensions_tolerance_edge():
    assert vm.bad_dimensions([(100.0, "101")]) == []
    assert len(vm.bad_dimensions([(100.0, "101.5")])) == 1


class _Dim:
    def __init__(self, meas, text, bad=False):
        self._m, self._bad = meas, bad
        self.dxf = type("D", (), {"get": lambda s, k, d=None: text})()

    def dxftype(self):
        return "DIMENSION"

    def get_measurement(self):
        if self._bad:
            raise TypeError("no measurement")
        return self._m


class _Ins:
    def __init__(self, inner, broken=False):
        self.inner, self.broken = inner, broken

    def dxftype(self):
        return "INSERT"

    def virtual_entities(self):
        if self.broken:
            raise ValueError("broken block")
        return iter(self.inner)


class _Doc:
    def __init__(self, ents):
        self.ents = ents

    def modelspace(self):
        return self.ents


def test_read_dimensions_walks_blocks_and_skips_bad():
    deep = _Ins([_Ins([_Ins([_Dim(9, "")])])])           # depth 3: beyond depth_max 2
    doc = _Doc([_Dim(100, "<>"), _Dim(5, "", bad=True), _Ins([_Dim(200, "")]), _Ins([], broken=True), deep])
    assert vm.read_dimensions(doc) == [(100.0, "<>"), (200.0, "")]
    assert (9.0, "") in vm.read_dimensions(doc, depth_max=3)


def test_level_labels_parse():
    t = ["Kitchen\nTOC +275mm\nFFL +375mm", "TOC +275mm", "Toilet\nTOC -25mm", "+3900 B.O.  SLAB",
         "Roof angle 8 degrees\n+solar", "Roof angle \n8 degrees", "nothing"]
    lab = vm.level_labels(t)
    assert lab["toc"] == {275: 2, -25: 1}
    assert lab["bottom_of_slab"] == {3900: 1}
    assert lab["roof_angle"] == {8.0: 2}


def test_check_levels_all_match_lists_other_levels():
    lab = {"toc": {275: 5, -25: 1, 625: 2}, "bottom_of_slab": {3900: 2}, "roof_angle": {8.0: 3}}
    problems, notes = vm.check_levels(lab, small_model())
    assert problems == []
    assert notes == ["section TOC levels with no plan to model them from (no basement plan exists): -25, +625"]


def test_check_levels_mismatches():
    lab = {"toc": {300: 5}, "bottom_of_slab": {4000: 1}, "roof_angle": {10.0: 1}}
    problems, notes = vm.check_levels(lab, small_model())
    assert len(problems) == 3 and notes == []
    assert "slab top 275.0" in problems[0] and "+300" in problems[0]


def test_check_levels_no_labels():
    assert vm.check_levels({"toc": {}, "bottom_of_slab": {}, "roof_angle": {}}, small_model()) == ([], [])


def test_area_overlap_exact_and_partial():
    w = {"start": [0, 0], "end": [1000, 0], "thickness": 200}
    full = vm.area_overlap([box(0, -100, 1000, 100)], [w])
    assert full == {"dwg_m2": 0.2, "model_m2": 0.2, "overlap_pct": 100.0, "model_extra_m2": 0.0, "dwg_missed_m2": 0.0}
    half = vm.area_overlap([box(0, -100, 2000, 100)], [w])
    assert half["overlap_pct"] == 50.0 and half["dwg_missed_m2"] == 0.2
    assert vm.area_overlap([], [w])["overlap_pct"] == 0.0
    assert vm.area_overlap([box(0, 0, 1, 1)], [])["model_m2"] == 0.0


# ---------- unit: Revit side ----------

def test_end_error_either_direction():
    m = {"start": [0, 0], "end": [10, 0]}
    assert vm.end_error(m, {"start": [10, 0], "end": [0, 0]}) == 0
    assert vm.end_error(m, {"start": [0, 3], "end": [10, 0]}) == 3


def test_match_walls_pairs_by_width_on_same_line():
    m = small_model()["walls"]
    r = small_readback()["walls"]
    pairs = vm.match_walls(m, r)
    assert [(i, j) for i, j, _ in pairs] == [(0, 0), (1, 1), (2, 2)]
    assert pairs[1][2] == 115.0


def test_match_walls_clad_wall_and_stone_same_thickness_use_top():
    """Real case: a clad 375 wall (3100 high) and a 375 stone wall (1200 high) on one line."""
    m = [{"kind": "wall", "thickness": 375, "start": [0, 0], "end": [3000, 0], "base": 0.0, "top": 3100.0},
         {"kind": "stone", "thickness": 375, "start": [0, 0], "end": [3000, 0], "base": 0.0, "top": 1200.0}]
    r = [{"start": [0, 0], "end": [3000, 0], "width": 375.0, "type": "Maitri stone 375", "base": 0.0,
          "height": 1200.0, "attached": 0, "bb_top": 1200.0},
         {"start": [0, 0], "end": [3000, 0], "width": 395.0, "type": "Maitri wall 375 + stone cladding 20",
          "base": 0.0, "height": 3100.0, "attached": 0, "bb_top": 3100.0}]
    assert [(i, j) for i, j, _ in vm.match_walls(m, r)] == [(0, 1), (1, 0)]
    assert vm._mismatch(m[0], r[1]) == 0.0 and vm._mismatch(m[0], r[0]) == 1900.0
    r[0]["attached"] = 1
    assert vm._mismatch(m[0], r[0]) == 0.0


def test_match_walls_uses_each_revit_wall_once():
    w = {"kind": "wall", "thickness": 230, "start": [0, 0], "end": [1000, 0], "base": 0.0, "top": 3100.0}
    r = {"start": [0, 0], "end": [1000, 0], "width": 230.0, "type": "x", "base": 0.0, "height": 3100.0,
         "attached": 0, "bb_top": 3100.0}
    assert [(i, j) for i, j, _ in vm.match_walls([w, dict(w)], [r])] == [(0, 0)]


def test_check_revit_clean():
    rep = vm.check_revit(small_model(), small_readback())
    assert rep["problems"] == []
    assert rep["notes"] == ["1 wall ends moved by Revit wall joins (at most half the other wall's thickness)"]
    assert rep["floors"]["F-R1"]["overlap_pct"] == 100.0 and rep["roofs"]["R1"]["overlap_pct"] == 100.0


@pytest.mark.parametrize("change, expect", [
    (lambda rb: rb["walls"].pop(), "walls: model 3, Revit 2"),
    (lambda rb: rb["walls"][1].update(start=[5000, -135]), "more than a wall join"),   # 250 mm: past 375/2 + 5
    (lambda rb: rb["walls"][0].update(width=230.0), "width 230.0"),
    (lambda rb: rb["walls"][2].update(base=10.0), "base 10.0"),
    (lambda rb: rb["walls"][0].update(height=3000.0), "top 3000.0"),
    (lambda rb: rb["walls"][1].update(bb_top=4000.0), "below the roof underside"),
    (lambda rb: rb["floors"][0].update(pts=[[0, 0], [2500, 0], [2500, 4000], [0, 4000]]), "floor F-R1"),
    (lambda rb: rb["floors"].clear(), "floor F-R1: 0.0%"),
    (lambda rb: rb["floors"][0].update(top=300.0), "floor F-R1: top 300.0"),
    (lambda rb: rb["floors"].append(dict(rb["floors"][0])), "floors: model 1, Revit 2"),
    (lambda rb: rb["roofs"][0].update(pts=[[0, 0], [5600, 0], [5600, 4600], [0, 4600]]), "roof R1"),
    (lambda rb: rb["roofs"][0].update(slopes_deg=[8.5]), "slopes [8.5]"),
    (lambda rb: rb["roofs"][0].update(slopes_deg=[]), "slopes []"),
    (lambda rb: rb["roofs"][0].update(offset=3800.0), "starts at 3800.0"),
    (lambda rb: rb["roofs"][0].update(thick=200.0), "200.0 thick"),
    (lambda rb: rb["link"].clear(), "not linked"),
])
def test_check_revit_catches(change, expect):
    rb = small_readback()
    change(rb)
    problems = vm.check_revit(small_model(), rb)["problems"]
    assert any(expect in p for p in problems), problems


def test_check_revit_tolerances_pass_small_noise():
    rb = small_readback()
    rb["walls"][0].update(width=250.4, height=3100.4)
    rb["walls"][1].update(start=[5000, 115 - 120.0 + 0.0])   # within half of 375 + slack
    rb["roofs"][0].update(slopes_deg=[8.005], offset=3900.4, thick=150.4)
    rb["floors"][0].update(top=275.4)
    assert vm.check_revit(small_model(), rb)["problems"] == []


def test_poly_overlap_empty():
    assert vm.poly_overlap([[0, 0], [1000, 0], [1000, 1000]], [])["overlap_pct"] == 0.0


class _Space(list):
    def query(self, q):
        return [e for e in self if e.dxftype() in q.split()]


class _Text:
    def __init__(self, t):
        self.dxf = type("D", (), {"text": t})()

    def dxftype(self):
        return "TEXT"


def _fake_dwg(monkeypatch, wall_polys, stone_polys, texts=("TOC +275mm", "+3900 B.O. SLAB", "Roof angle 8 degrees"),
              slab_labels=((2500, 2000, 275),)):
    import ezdxf
    import arch_model as am
    space = _Space([_Dim(1800.0, "<>"), *(_Text(t) for t in texts)])
    monkeypatch.setattr(ezdxf, "readfile", lambda p: _Doc(space))
    monkeypatch.setattr(am, "read_layers", lambda p: {am.WALL_LAYER: wall_polys, am.STONE_LAYER: stone_polys})
    monkeypatch.setattr(am, "read_slab_labels", lambda p: list(slab_labels))


def test_check_dwg_clean_with_fake_drawing(monkeypatch):
    m = small_model()
    _fake_dwg(monkeypatch, [box(0, -115, 5000, 115), box(4885, 115, 5115, 4000)], [box(0, -187.5, 5000, 187.5)])
    rep = vm.check_dwg(Path("x.dxf"), m)
    assert rep["problems"] == [] and rep["dimensions"] == 1
    assert rep["walls"]["overlap_pct"] == 100.0 and rep["stone"]["overlap_pct"] == 100.0
    assert rep["labels"]["toc"] == {275: 1}


def test_check_dwg_flags_wrong_slab_level(monkeypatch):
    _fake_dwg(monkeypatch, [box(0, -115, 5000, 115), box(4885, 115, 5115, 4000)], [box(0, -187.5, 5000, 187.5)],
              slab_labels=[(2500, 2000, 450)])
    rep = vm.check_dwg(Path("x.dxf"), small_model())
    assert rep["problems"] == ["floor F-R1 top 275.0, plan says SLAB LVL +450"]


def test_check_dwg_stone_drawn_over_a_wall_counts_as_covered(monkeypatch):
    m = small_model()
    m["walls"] = [w for w in m["walls"] if w["kind"] != "stone"]
    _fake_dwg(monkeypatch, [box(0, -115, 5000, 115), box(4885, 115, 5115, 4000)], [box(0, -115, 5000, 115)])
    assert vm.check_dwg(Path("x.dxf"), m)["problems"] == []


# ---------- unit: plan slab levels ----------

def _two_floor_model():
    m = small_model()
    m["origin_in_drawing"] = [100, 200]
    m["floors"] = [{"id": "A", "top": 275.0, "outline": [[0, 0], [1000, 0], [1000, 1000], [0, 1000]]},
                   {"id": "B", "top": 450.0, "outline": [[2000, 0], [3000, 0], [3000, 1000], [2000, 1000]]}]
    return m


def test_check_slab_labels_match_in_model_frame():
    m = _two_floor_model()
    labels = [(600, 700, 275), (2600, 700, 450)]          # drawing frame = model + origin
    assert vm.check_slab_labels(labels, m) == ([], [])
    # (1050, 700) is inside A only after the origin shift; unshifted it lies between the slabs
    assert vm.check_slab_labels([(1050, 700, 300)], m) == (["floor A top 275.0, plan says SLAB LVL +300"], [])


def test_check_slab_labels_mismatch_and_loose_levels():
    m = _two_floor_model()
    labels = [(600, 700, 275), (700, 700, -25), (2600, 700, 275), (2700, 700, 275), (2650, 750, 450),
              (9000, 9000, 1150)]
    problems, notes = vm.check_slab_labels(labels, m)
    assert problems == ["floor B top 450.0, plan says SLAB LVL +275"]
    assert notes == ["plan slab levels not modelled: -25 inside A, +450 inside B, +1150 outside the slabs"]


def test_check_slab_labels_tie_prefers_modelled_top():
    m = _two_floor_model()
    labels = [(600, 700, 275), (700, 700, -25)]
    problems, notes = vm.check_slab_labels(labels, m)
    assert problems == [] and notes == ["plan slab levels not modelled: -25 inside A"]


def test_check_dwg_flags_unmodelled_hatch_and_overrides(monkeypatch):
    m = small_model()
    _fake_dwg(monkeypatch, [box(0, -115, 5000, 115), box(10000, 0, 20000, 230)], [], texts=("TOC +300mm",))
    import ezdxf
    space = _Space([_Dim(1800.0, "1900"), _Text("TOC +300mm")])
    monkeypatch.setattr(ezdxf, "readfile", lambda p: _Doc(space))
    rep = vm.check_dwg(Path("x.dxf"), m)
    assert any("walls: model covers only" in p for p in rep["problems"])
    assert any("1 dimensions show" in p for p in rep["problems"])
    assert any("slab top" in p for p in rep["problems"])
    assert not any(p.startswith("stone") for p in rep["problems"])   # no stone hatch: nothing to check


# ---------- smoke: CLI ----------

def test_cli_revit_ok_and_problem(tmp_path):
    mj, rj, out = tmp_path / "m.json", tmp_path / "r.json", tmp_path / "o.json"
    mj.write_text(json.dumps(small_model()))
    rj.write_text(json.dumps(small_readback()))
    tool = str(ROOT / "tools" / "verify_maitri.py")
    r = subprocess.run([sys.executable, tool, "revit", str(mj), str(rj), str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "0 problems" in r.stdout and json.loads(out.read_text())["problems"] == []
    bad = small_readback(); bad["roofs"][0]["slopes_deg"] = [10.0]
    rj.write_text(json.dumps(bad))
    r = subprocess.run([sys.executable, tool, "revit", str(mj), str(rj), str(out)], capture_output=True, text=True)
    assert r.returncode == 1 and "PROBLEM" in r.stdout
    rj.write_text(json.dumps({"error": "Traceback boom"}))
    assert vm.main(["revit", str(mj), str(rj), str(out)]) == 2


def test_readback_script_compiles():
    src = (ROOT / "dynamo" / "maitri_readback.py").read_text(encoding="utf-8")
    compile(src, "maitri_readback.py", "exec")
    assert src.startswith("#! python3")


# ---------- integration: real drawing and real Revit file ----------

@pytest.fixture
def pyrevit_available():
    if not PYREVIT.exists():
        pytest.skip("pyRevit not installed")
    if not RVT.exists():
        pytest.skip("revit/Maitri.rvt not built")
    return PYREVIT


def test_real_dwg_measurements(accoreconsole_available, tmp_path):
    if not ARCH_DWG.exists():
        pytest.skip("Maitri DWG missing")
    import clean_roof
    dxf = clean_roof.dwg_to_dxf(ARCH_DWG, tmp_path / "maitri.dxf")
    rep = vm.check_dwg(dxf, json.loads(MODEL_JSON.read_text()))
    assert rep["problems"] == []
    assert rep["dimensions"] > 300 and rep["bad_dimensions"] == []
    assert rep["walls"]["overlap_pct"] >= 95 and rep["stone"]["overlap_pct"] >= 95
    assert any("plan slab levels not modelled" in n for n in rep["notes"])


def test_real_revit_readback(pyrevit_available):
    """Compares the last real readback of Maitri.rvt. Refresh it with the pyrevit run in dynamo/README.md."""
    if not READBACK.exists() or READBACK.stat().st_mtime < RVT.stat().st_mtime:
        pytest.skip("maitri_readback.json missing or older than Maitri.rvt")
    rb = json.loads(READBACK.read_text())
    assert "error" not in rb, rb.get("error")
    rep = vm.check_revit(json.loads(MODEL_JSON.read_text()), rb)
    assert rep["problems"] == []
    assert rep["walls"]["revit"] == 137   # stone outlines drawn over wall hatches are not built twice
    assert {round(f["top"], 1) for f in rb["floors"]} == {275.0, 450.0}
