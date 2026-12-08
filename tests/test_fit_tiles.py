"""Unit and smoke tests for tools/fit_tiles.py, plus integration on the sample roof."""

import json
import math
import subprocess
import sys
from pathlib import Path
from unittest import mock

import ezdxf
import pytest

import clean_roof as cr
import fit_tiles as ft

TOOL = Path(__file__).resolve().parents[1] / "tools" / "fit_tiles.py"


def rect(x, y, w, h):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def rotate(pts, deg, cx=0, cy=0):
    a = math.radians(deg)
    return [[cx + (x - cx) * math.cos(a) - (y - cy) * math.sin(a),
             cy + (x - cx) * math.sin(a) + (y - cy) * math.cos(a)] for x, y in pts]


# ------------------------------------------------------------- frame

def test_bearing_diff():
    assert ft.bearing_diff(10, 350) == 20
    assert ft.bearing_diff(180, 180) == 0
    assert ft.bearing_diff(0, 180) == 180
    assert ft.bearing_diff(-90, 270) == 0


def test_frame_round_trip_and_slope_stretch():
    f = ft.Frame(100, 200, math.cos(0.3), math.sin(0.3), math.cos(math.radians(30)))
    for x, y in [(100, 200), (5000, -300), (-7000, 9000)]:
        s, t = f.to_local(x, y)
        assert f.to_plan(s, t) == pytest.approx((x, y))
    flat = ft.Frame(0, 0, 1, 0, math.cos(math.radians(60)))
    assert flat.to_local(300, 1000) == pytest.approx((300, 2000))


@pytest.mark.parametrize("down,want_len,faces", [(180, 4.0, "S"), (0, 4.0, "N"),
                                                 (90, 2.0, "E"), (270, 2.0, "W")])
def test_eave_frame_picks_edge_facing_downslope(down, want_len, faces):
    _, eave = ft.eave_frame(rect(0, 0, 4000, 2000), 0, down)
    assert eave["eave_length_m"] == want_len and eave["eave_faces"] == faces


def test_eave_frame_both_windings_and_north():
    f, eave = ft.eave_frame(rect(0, 0, 4000, 2000)[::-1], 10, 180)
    assert eave["eave_faces_deg"] == 180.0
    s, t = f.to_local(2000, 1000)
    assert 0 < s < 4000 and t > 0          # roof lies up-slope of the eave
    _, turned = ft.eave_frame(rect(0, 0, 4000, 2000), 0, 180, north_deg=90)
    assert turned["eave_faces_deg"] == 180.0 and turned["eave_length_m"] == 2.0


def test_eave_frame_tie_prefers_longer_and_skips_tiny_edges():
    tri = [[0, 0], [4000, 0], [4000, 0.5], [0, 3000]]
    _, eave = ft.eave_frame(tri, 0, 180)
    assert eave["eave_length_m"] == 4.0
    sq = [[0, 0], [1000, 0], [1000, 1000], [0, 1000]]
    _, e2 = ft.eave_frame(sq, 0, 135)        # SE: S and E tie, equal length
    assert e2["eave_faces"] in {"S", "E"}


def test_eave_frame_near_tie_takes_longer_edge():
    # notch edge exactly south (2 m), main south edge 1 deg off (4 m): main edge wins
    a = math.radians(1)
    shape = [[0, 0], [2000, 0], [2000, 1000], [2000 + 4000 * math.cos(a), 1000 + 4000 * math.sin(a)],
             [6000, 3000], [0, 3000]]
    _, eave = ft.eave_frame(shape, 0, 180)
    assert eave["eave_length_m"] == 4.0
    _, far = ft.eave_frame(rotate(rect(0, 0, 4000, 2000), 3), 0, 180)
    assert far["eave_length_m"] == 4.0
    # 3 deg off is outside the 2 deg band: the exactly-south short edge wins
    b = math.radians(3)
    shape2 = [[0, 0], [2000, 0], [2000, 1000], [2000 + 4000 * math.cos(b), 1000 + 4000 * math.sin(b)],
              [6000, 3000], [0, 3000]]
    _, e2 = ft.eave_frame(shape2, 0, 180)
    assert e2["eave_length_m"] == 2.0


def test_eave_frame_tie_takes_longer_edge():
    shape = [[0, 0], [2000, 0], [2000, 1000], [6000, 1000], [6000, 3000], [0, 3000]]
    _, eave = ft.eave_frame(shape, 0, 180)    # two south-facing edges, 2 m and 4 m
    assert eave["eave_length_m"] == 4.0


def test_eave_frame_zero_length_edge_and_north_sign():
    dup = [[0, 0], [0, 0], [4000, 0], [4000, 2000], [0, 2000]]
    _, eave = ft.eave_frame(dup, 0, 180)
    assert eave["eave_length_m"] == 4.0
    _, e = ft.eave_frame(rect(0, 0, 4000, 2000), 0, 210, north_deg=30)
    assert e["eave_length_m"] == 4.0 and e["eave_faces_deg"] == 210.0


def test_fit_gap_spacing_and_centring():
    r = ft.fit(rect(0, 0, 12000, 8400), 0, margin=0, gap=20, overlap=0)
    row = sorted(t for t in r["tiles"] if t[1] == 0)
    assert all(b[0] - a[2] == pytest.approx(20) for a, b in zip(row, row[1:]))
    assert row[0][0] == pytest.approx(12000 - row[-1][2])


def test_fit_gap_exact_width_fits_last_column():
    # 10 tiles + 9 gaps of 20 = 12180 exactly
    r = ft.fit(rect(0, 0, 12180, 420), 0, margin=0, gap=20, overlap=0)
    assert len(r["tiles"]) == 10


def test_summary_zero_area_roof():
    res = {"tiles": [], "roof_sloped_m2": 0.0, "eave": {}}
    assert ft.summary({"id": "R", "pitch_deg": 0}, res, (1200, 420), 100, 0, 0, 180)[
        "coverage_pct"] == 0.0


def test_run_uses_north_from_json(tmp_path):
    js, base = make_inputs(tmp_path)
    d = json.loads(js.read_text())
    d["north_deg_from_drawing_up"] = 90
    js.write_text(json.dumps(d))
    s = ft.run(js, "R1", base, tmp_path / "t.dxf")
    assert s["eave_length_m"] == 10.92


# ------------------------------------------------------------- fitting

def test_fit_exact_rectangle_counts():
    # 12 m x 8.4 m flat, no margin: 10 x 20 tiles of 1200 x 420
    r = ft.fit(rect(0, 0, 12000, 8400), 0, margin=0)
    assert len(r["tiles"]) == 200
    assert r["usable_m2"] == pytest.approx(100.8)


def test_fit_margin_gap_and_pitch():
    base = ft.fit(rect(0, 0, 12600, 9000), 0, margin=300, overlap=0)  # usable 12000 x 8400
    assert len(base["tiles"]) == 200
    gapped = ft.fit(rect(0, 0, 12600, 9000), 0, margin=300, gap=20, overlap=0)
    assert len(gapped["tiles"]) == 9 * 19
    # pitch 60 deg doubles the true depth: 8400 plan -> 16800 sloped -> 40 rows
    steep = ft.fit(rect(0, 0, 12000, 8400), 60, margin=0, overlap=0)
    assert len(steep["tiles"]) == 400
    assert steep["roof_sloped_m2"] == pytest.approx(201.6)


def test_fit_tiles_inside_roof_and_centred():
    outline = rect(0, 0, 12830, 10920)
    r = ft.fit(outline, 8, margin=300, overlap=0)
    assert len(r["tiles"]) == 240
    xs = [t[0] for t in r["tiles"]] + [t[2] for t in r["tiles"]]
    left, right = min(xs), max(xs)
    assert left == pytest.approx(12830 - right)                     # centred along the eave
    assert min(t[1] for t in r["tiles"]) == pytest.approx(300)       # first row on the eave margin


def test_fit_rotated_same_as_axis_aligned():
    a = ft.fit(rect(0, 0, 12830, 10920), 8, overlap=0)
    b = ft.fit(rotate(rect(0, 0, 12830, 10920), 10, 5000, 5000), 8, overlap=0)
    assert len(a["tiles"]) == len(b["tiles"]) == 240
    c = ft.fit(rect(0, 0, 12830, 10920), 8)
    d = ft.fit(rotate(rect(0, 0, 12830, 10920), 10, 5000, 5000), 8)
    assert len(c["tiles"]) == len(d["tiles"]) == 250


def test_fit_irregular_shape_skips_notch():
    l_shape = [[0, 0], [6000, 0], [6000, 2100], [3600, 2100], [3600, 4200], [0, 4200]]
    r = ft.fit(l_shape, 0, margin=0)
    assert len(r["tiles"]) == 5 * 5 + 3 * 5


def test_fit_too_small_or_tile_larger():
    assert ft.fit(rect(0, 0, 500, 500), 0)["tiles"] == []
    assert ft.fit(rect(0, 0, 1000, 5000), 0, margin=0)["tiles"] == []


def test_fit_keepout_removes_tiles_under_other_roof():
    base = ft.fit(rect(0, 0, 12000, 8400), 0, margin=0, overlap=0)
    cut = ft.fit(rect(0, 0, 12000, 8400), 0, margin=0, keepout=[rect(-1000, -1000, 3400, 1840)],
                 overlap=0)
    # zone covers columns 0-1 and rows 0-1 (to x 2400, y 840): 4 tiles gone
    assert len(base["tiles"]) - len(cut["tiles"]) == 4
    from shapely.geometry import box as sbox, Polygon as P
    zone = P(rect(-1000, -1000, 3400, 1840))
    assert not any(sbox(*t).intersects(zone.buffer(-1)) for t in cut["tiles"])
    m = ft.fit(rect(0, 0, 12000, 8400), 0, margin=300, keepout=[rect(5000, 3000, 1000, 1000)])
    from shapely.geometry import Point
    assert all(sbox(*t).distance(P(rect(5000, 3000, 1000, 1000))) >= 300 - 1e-6
               for t in m["tiles"])


def test_keepout_roofs_only_smaller_overlapping():
    roofs = [{"id": "A", "outline_mm": rect(0, 0, 10000, 10000)},
             {"id": "B", "outline_mm": rect(9000, 0, 3000, 3000)},      # small, overlaps A
             {"id": "C", "outline_mm": rect(50000, 0, 3000, 3000)},     # far away
             {"id": "D", "outline_mm": rect(-5000, -5000, 30000, 30000)},  # bigger than A
             {"id": "E", "outline_mm": rect(10000, 5000, 2000, 2000)}]   # touches edge only
    assert [r["id"] for r in ft.keepout_roofs(roofs, "A")] == ["B"]
    assert [r["id"] for r in ft.keepout_roofs(roofs, "B")] == []
    assert [r["id"] for r in ft.keepout_roofs(roofs, "D")] == ["A", "B", "E"]


def test_run_reports_keepouts(tmp_path):
    roofs = {"north_deg_from_drawing_up": 0.0, "roofs": [
        {"id": "R1", "pitch_deg": 0.0, "outline_mm": rect(0, 0, 12000, 8400)},
        {"id": "R2", "pitch_deg": 0.0, "outline_mm": rect(-1000, -1000, 3400, 1840)}]}
    js = tmp_path / "roofs.json"
    js.write_text(json.dumps(roofs))
    base = tmp_path / "base.dxf"
    ezdxf.new().saveas(base)
    s = ft.run(js, "R1", base, tmp_path / "t.dxf", margin=0, overlap=0)
    assert s["keepout_roofs"] == ["R2"] and s["tiles"] == 200 - 4


def test_summary_numbers():
    res = ft.fit(rect(0, 0, 12000, 8400), 0, margin=0, overlap=0)
    s = ft.summary({"id": "R9", "pitch_deg": 0}, res, (1200, 420), 100, 0, 0, 180)
    assert s["tiles"] == 200 and s["rows"] == 20 and s["max_per_row"] == 10
    assert s["kwp"] == 20.0 and s["tile_area_m2"] == pytest.approx(100.8)
    assert s["coverage_pct"] == 100.0 and s["preference"] == ""
    empty = ft.summary({"id": "R9", "pitch_deg": 0}, {**res, "tiles": []}, (1200, 420), 100,
                       0, 0, 180)
    assert empty["tiles"] == 0 and empty["max_per_row"] == 0 and empty["kwp"] == 0


def test_draw_adds_layers_and_plan_geometry():
    doc = ezdxf.new()
    res = ft.fit(rotate(rect(0, 0, 12000, 8400), 10), 0, margin=0)
    ft.draw(doc, res, "lbl")
    msp = doc.modelspace()
    tiles = [e for e in msp if e.dxf.layer == ft.OUT_TILE and e.dxftype() == "LWPOLYLINE"]
    assert len(tiles) == 200 and all(e.closed for e in tiles)
    assert len([e for e in msp if e.dxf.layer == ft.OUT_EAVE]) == 1
    assert [e.plain_text() for e in msp.query("MTEXT")] == ["lbl"]
    total = sum(abs(ezdxf.math.area([(x, y) for x, y, *_ in e.get_points()])) for e in tiles)
    assert total / 1e6 == pytest.approx(100.8, rel=1e-6)


def test_draw_plan_shrinks_with_pitch():
    doc = ezdxf.new()
    res = ft.fit(rect(0, 0, 1200, 420), 60, margin=0, overlap=0)  # sloped 840 -> 2 rows
    ft.draw(doc, res, "x")
    ys = [y for e in doc.modelspace().query("LWPOLYLINE") for _, y, *_ in e.get_points()]
    assert max(ys) == pytest.approx(420)


def test_draw_no_tiles_no_label():
    doc = ezdxf.new()
    ft.draw(doc, ft.fit(rect(0, 0, 500, 500), 0), "x")
    assert not list(doc.modelspace().query("MTEXT"))


# ------------------------------------------------------------- run / CLI

def make_inputs(tmp_path, pitch=8.0):
    roofs = {"north_deg_from_drawing_up": 0.0, "roofs": [
        {"id": "R1", "preference": "MOST PREFERRED", "pitch_deg": pitch,
         "outline_mm": rect(0, 0, 12830, 10920)}]}
    js = tmp_path / "roofs.json"
    js.write_text(json.dumps(roofs))
    base = tmp_path / "base.dxf"
    ezdxf.new().saveas(base)
    return js, base


def test_run_writes_outputs(tmp_path):
    js, base = make_inputs(tmp_path)
    with mock.patch.object(cr, "dxf_to_dwg") as to_dwg:
        s = ft.run(js, "R1", base, tmp_path / "o" / "t.dxf", tmp_path / "s.json",
                   tmp_path / "t.dwg")
    to_dwg.assert_called_once()
    assert s["tiles"] == 250 and s["kwp"] == 25.0 and s["eave_faces"] == "S"
    assert s["overlap_mm"] == 10 and s["tile_thickness_mm"] == 9
    full = json.loads((tmp_path / "s.json").read_text())
    lay = full.pop("layout")
    assert full == s
    assert len(lay["tiles"]) == 250 and lay["outline_mm"][2] == [12830.0, 10920.0]
    assert s["eave_mm"] == [[0.0, 0.0], [12830.0, 0.0]] and lay["along_eave"] == [1.0, 0.0]
    first = min(lay["tiles"], key=lambda d: (d["upslope_mm"], d["centre_mm"][0]))
    assert first["upslope_mm"] == 300 + 210
    assert first["centre_mm"][1] == pytest.approx(510 * math.cos(math.radians(8)), abs=0.1)
    xs = [c[0] for c in first["corners_mm"]]
    assert max(xs) - min(xs) == pytest.approx(1200)
    doc = ezdxf.readfile(tmp_path / "o" / "t.dxf")
    assert ft.OUT_TILE in doc.layers


def test_run_pitch_override_and_errors(tmp_path):
    js, base = make_inputs(tmp_path, pitch=None)
    with pytest.raises(SystemExit, match="pass --pitch"):
        ft.run(js, "R1", base, tmp_path / "t.dxf")
    s = ft.run(js, "R1", base, tmp_path / "t.dxf", pitch_deg=0, overlap=0)
    assert s["pitch_deg"] == 0 and s["tiles"] == 10 * 24
    with pytest.raises(SystemExit, match="R7 not in"):
        ft.run(js, "R7", base, tmp_path / "t.dxf")


def test_run_custom_tile_and_watt(tmp_path):
    js, base = make_inputs(tmp_path)
    s = ft.run(js, "R1", base, tmp_path / "t.dxf", tile=(1700, 1000), watt=400, margin=0,
               downslope_deg=180, overlap=0)
    assert s["tiles"] == 7 * 11 and s["kwp"] == pytest.approx(30.8)


def test_main_and_cli_smoke(tmp_path, capsys):
    js, base = make_inputs(tmp_path)
    assert ft.main([str(js), "R1", str(base), str(tmp_path / "a.dxf"), "--watt", "50",
                    "--overlap", "0"]) == 0
    assert json.loads(capsys.readouterr().out)["kwp"] == 12.0
    p = subprocess.run([sys.executable, str(TOOL), str(js), "R1", str(base),
                        str(tmp_path / "b.dxf"), "--tile", "1200", "420", "--margin", "0",
                        "--overlap", "0"],
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["tiles"] == 10 * 26


# ------------------------------------------------------------- integration

def test_sample_r1_integration(accoreconsole_available, tmp_path):
    roofs, clean = tmp_path / "roofs.json", tmp_path / "clean.dxf"
    cr.run(accoreconsole_available, clean, roofs)
    s = ft.run(roofs, "R1", clean, tmp_path / "t.dxf", tmp_path / "t.json", tmp_path / "t.dwg")
    assert s["tiles"] == 250 and s["kwp"] == 25.0 and s["eave_faces"] == "S"
    back = ezdxf.readfile(cr.dwg_to_dxf(tmp_path / "t.dwg", tmp_path / "back.dxf"))
    n = sum(1 for e in back.modelspace() if e.dxf.layer == ft.OUT_TILE
            and e.dxftype() == "LWPOLYLINE")
    assert n == 250
