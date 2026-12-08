"""Unit tests (synthetic drawings, AutoCAD mocked) and a CLI smoke test for tools/clean_roof.py."""

import json
import math
import subprocess
import sys
from pathlib import Path
from unittest import mock

import ezdxf
import pytest
from shapely.geometry import Point, Polygon

import clean_roof as cr

TOOL = Path(__file__).resolve().parents[1] / "tools" / "clean_roof.py"


def rect(x, y, w, h):
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def hatch(msp, pts, layer="A Elevation 03"):
    h = msp.add_hatch(dxfattribs={"layer": layer})
    h.paths.add_polyline_path(pts, is_closed=True)
    return h


def build_doc():
    """Two roofs (one hatched, one polyline plus a duplicate hatch), a partial hatch inside the
    first, notes with leaders, a framed BIPV note, walls, junk, and a block holding the site."""
    doc = ezdxf.new("R2018")
    for name in ("A Elevation 03", "A Roof", "A-Brick", "Text", "Site Boundary", "Plumbing"):
        doc.layers.add(name)
    msp = doc.modelspace()
    hatch(msp, rect(0, 0, 10000, 8000))                       # roof A 80 m2
    hatch(msp, rect(0, 0, 10000, 6000))                       # part of A, 60 m2
    msp.add_lwpolyline(rect(20000, 0, 5000, 4000), close=True,
                       dxfattribs={"layer": "A Roof"})       # roof B 20 m2
    hatch(msp, rect(20000, 0, 5000, 4000))                    # duplicate of B
    msp.add_lwpolyline(rect(40000, 0, 1000, 1000), close=True,
                       dxfattribs={"layer": "A Roof"})       # 1 m2, too small
    msp.add_mtext("Roof angle 8 degrees MOST PREFERRED",
                  dxfattribs={"layer": "Text", "insert": (12000, 12000)})
    msp.add_leader([(5000, 4000), (11000, 11000), (12000, 12000)], dxfattribs={"layer": "Text"})
    msp.add_mtext("Roof angle 10 degrees LEAST PREFERRED",
                  dxfattribs={"layer": "Text", "insert": (22000, 2000)})
    msp.add_mtext("BIPV ROOFTILE TOTAL 120",
                  dxfattribs={"layer": "Text", "insert": (2000, 7000), "char_height": 200})
    msp.add_lwpolyline(rect(1500, 6500, 4000, 1200), close=True)   # frame round BIPV note
    msp.add_mtext("Kitchen", dxfattribs={"layer": "Text", "insert": (3000, 3000)})
    msp.add_line((0, -500), (10000, -500), dxfattribs={"layer": "A-Brick"})
    msp.add_line((0, -900), (10000, -900), dxfattribs={"layer": "Plumbing"})
    blk = doc.blocks.new("SITE")
    blk.add_lwpolyline(rect(-5000, -5000, 40000, 20000), close=True,
                       dxfattribs={"layer": "Site Boundary"})
    blk.add_circle((0, 0), 500, dxfattribs={"layer": "Plumbing"})
    blk.add_lwpolyline(rect(-4000, -4000, 38000, 18000), close=True,
                       dxfattribs={"layer": "A-Brick"})                 # compound wall
    msp.add_blockref("SITE", (0, 0))
    junk = doc.blocks.new("CAR")
    junk.add_circle((0, 0), 100)
    msp.add_blockref("CAR", (50000, 0))
    doc.header["$INSUNITS"] = 1
    return doc


# ------------------------------------------------------------- geometry

def test_polygon_drops_repeated_end_and_rejects_short():
    p = cr._polygon([(0, 0), (1, 0), (1, 1), (0, 0)])
    assert p is not None and len(p.exterior.coords) == 4
    assert cr._polygon([(0, 0), (1, 1)]) is None
    assert cr._polygon([(0, 0), (1, 1), (0, 0)]) is None


def test_polygon_repairs_bowtie_to_none_or_valid():
    p = cr._polygon([(0, 0), (2, 2), (2, 0), (0, 2)])
    assert p is None or p.is_valid


def test_outline_candidates_layers_and_closure():
    doc = ezdxf.new()
    msp = doc.modelspace()
    hatch(msp, rect(0, 0, 3000, 3000))
    msp.add_lwpolyline(rect(5000, 0, 3000, 3000), close=True, dxfattribs={"layer": "A Roof"})
    msp.add_lwpolyline(rect(9000, 0, 3000, 3000) + [(9050, 0)],
                       dxfattribs={"layer": "A Roof"})               # ends 50 mm apart
    msp.add_lwpolyline(rect(13000, 0, 3000, 3000) + [(13500, 0)],
                       dxfattribs={"layer": "A Roof"})               # ends 500 mm apart
    msp.add_lwpolyline(rect(17000, 0, 3000, 3000), close=True, dxfattribs={"layer": "Other"})
    msp.add_line((0, 0), (1, 1), dxfattribs={"layer": "A Roof"})
    c = cr.outline_candidates(msp)
    xs = sorted(round(r.poly.bounds[0]) for r in c)
    assert xs == [0, 5000, 9000]
    assert {r.source.split("/")[0] for r in c} == {"HATCH", "LWPOLYLINE"}


def mk(pts, src="t"):
    return cr.Roof(Polygon(pts), src)


def test_dedupe_min_area_duplicates_and_contained():
    a = mk(rect(0, 0, 10000, 8000))
    part = mk(rect(0, 0, 10000, 6000))
    dup = mk(rect(30, 0, 10000, 8000))
    b = mk(rect(20000, 0, 5000, 4000))
    tiny = mk(rect(40000, 0, 1000, 1000))
    kept = cr.dedupe_roofs([tiny, part, b, dup, a])
    assert [round(r.plan_area_m2) for r in kept] == [80, 20]


def test_dedupe_keeps_partly_overlapping():
    a = mk(rect(0, 0, 10000, 10000))
    b = mk(rect(5000, 0, 10000, 10000))      # half inside a
    assert len(cr.dedupe_roofs([a, b])) == 2


def test_dedupe_min_area_boundary():
    r = mk(rect(0, 0, 1000, 5000))           # exactly 5 m2
    assert len(cr.dedupe_roofs([r])) == 1
    assert cr.dedupe_roofs([r], min_area_m2=5.01) == []


def test_roof_parts_attaches_sub_areas_only():
    a = mk(rect(0, 0, 10000, 8000))
    part = mk(rect(0, 0, 10000, 6000))
    same = mk(rect(10, 0, 10000, 8000))
    small = mk(rect(0, 0, 1000, 1000))
    outside = mk(rect(50000, 0, 4000, 4000))
    kept = [a]
    cr.roof_parts([a, part, same, small, outside], kept)
    assert [round(p.area / 1e6) for p in a.parts] == [60]


def test_roof_parts_skips_duplicate_parts():
    a = mk(rect(0, 0, 10000, 8000))
    p1 = mk(rect(0, 0, 10000, 6000))
    p2 = mk(rect(10, 0, 10000, 6000))
    cr.roof_parts([a, p1, p2], [a])
    assert len(a.parts) == 1


# ------------------------------------------------------------- notes

@pytest.mark.parametrize("text,want", [
    ("Roof angle 8 degrees", 8.0), ("slope 7.5 deg", 7.5), ("12°", 12.0),
    ("Roof angle  8 degree", 8.0), ("no pitch", None), ("8 m wide", None)])
def test_parse_pitch(text, want):
    assert cr.parse_pitch(text) == want


@pytest.mark.parametrize("text,want", [
    ("solar MOST PREFERRED", "MOST PREFERRED"), ("least preferred", "LEAST PREFERRED"),
    ("nothing", "")])
def test_parse_preference(text, want):
    assert cr.parse_preference(text) == want


def test_find_notes_leader_anchor_and_filter():
    doc = build_doc()
    notes = cr.find_notes(doc.modelspace())
    texts = [n.text for n in notes]
    assert not any("Kitchen" in t for t in texts)
    assert len(notes) == 3
    most = next(n for n in notes if "MOST" in n.text)
    assert most.anchor == pytest.approx((5000, 4000))
    assert most.leader is not None
    least = next(n for n in notes if "LEAST" in n.text)
    assert least.leader is None and least.anchor == pytest.approx((22000, 2000))


def test_find_notes_leader_out_of_reach():
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_mtext("Roof angle 8 degrees", dxfattribs={"insert": (0, 0)})
    msp.add_leader([(9000, 9000), (5000, 5000), (3000, 0)])
    (n,) = cr.find_notes(msp)
    assert n.leader is None
    assert cr.find_notes(msp, reach=3000)[0].leader is not None


def test_find_notes_each_leader_used_once():
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_mtext("Roof angle 8 degrees", dxfattribs={"insert": (0, 0)})
    msp.add_mtext("Roof angle 9 degrees", dxfattribs={"insert": (10, 0)})
    msp.add_leader([(100, 100), (50, 50), (0, 0)])
    notes = cr.find_notes(msp)
    assert sum(n.leader is not None for n in notes) == 1


def test_find_notes_reads_plain_text():
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_text("Roof angle 6 degrees", dxfattribs={"insert": (0, 0)})
    (n,) = cr.find_notes(msp)
    assert n.text == "Roof angle 6 degrees"


def test_assign_notes_contain_then_nearest_first_wins():
    a, b = mk(rect(0, 0, 1000, 1000)), mk(rect(5000, 0, 1000, 1000))
    notes = [cr.Note("8 deg MOST PREFERRED", (500, 500), None),
             cr.Note("9 deg LEAST PREFERRED", (500, 600), None),
             cr.Note("Roof angle 3 degrees", (6500, 500), None)]
    cr.assign_notes([a, b], notes)
    assert a.pitch_deg == 8 and a.preference == "MOST PREFERRED" and len(a.notes) == 2
    assert b.pitch_deg == 3 and b.preference == ""


def test_assign_notes_no_roofs():
    cr.assign_notes([], [cr.Note("8 deg", (0, 0), None)])


def test_number_roofs_order():
    big, small = mk(rect(0, 0, 9000, 9000)), mk(rect(0, 0, 3000, 3000))
    most, least = mk(rect(0, 0, 2000, 2000)), mk(rect(0, 0, 9500, 9500))
    most.preference, least.preference = "MOST PREFERRED", "LEAST PREFERRED"
    out = cr.number_roofs([small, least, big, most])
    assert [r.id for r in out] == ["R1", "R2", "R3", "R4"]
    assert out == [most, big, small, least]


# ------------------------------------------------------------- orientation

def test_edge_bearings_square_both_windings():
    for pts in (rect(0, 0, 4000, 2000), rect(0, 0, 4000, 2000)[::-1]):
        e = cr.edge_bearings(Polygon(pts))
        faces = sorted((x["faces"], x["length_m"]) for x in e)
        assert faces == [("E", 2.0), ("N", 4.0), ("S", 4.0), ("W", 2.0)]


def test_edge_bearings_north_offset_and_short_edges():
    e = cr.edge_bearings(Polygon(rect(0, 0, 4000, 2000)), north_deg=90)
    assert sorted(x["faces_deg"] for x in e) == [0.0, 90.0, 180.0, 270.0]
    south = next(x for x in cr.edge_bearings(Polygon(rect(0, 0, 4000, 2000)))
                 if x["faces"] == "S")
    assert south["faces_deg"] == 180.0
    tiny = Polygon([(0, 0), (4000, 0), (4000, 0.5), (4000, 2000), (0, 2000)])
    assert len(cr.edge_bearings(tiny)) == 4


def test_edge_bearings_triangle_faces_outward():
    tri = Polygon([(0, 0), (4000, 0), (0, 2000)])
    got = {x["faces"]: x["length_m"] for x in cr.edge_bearings(tri)}
    assert got == {"S": 4.0, "W": 2.0, "NE": 4.47}
    turned = {x["length_m"]: x["faces_deg"] for x in cr.edge_bearings(tri, north_deg=90)}
    assert turned[4.0] == 270.0 and turned[2.0] == 0.0


@pytest.mark.parametrize("deg,want", [(0, "N"), (22.4, "N"), (22.5, "NE"), (90, "E"),
                                      (180, "S"), (270, "W"), (337.5, "N"), (359, "N"),
                                      (-90, "W")])
def test_compass(deg, want):
    assert cr.compass(deg) == want


def test_sloped_area():
    r = mk(rect(0, 0, 10000, 10000))
    assert r.sloped_area_m2 == pytest.approx(100)
    r.pitch_deg = 60
    assert r.sloped_area_m2 == pytest.approx(200)


# ------------------------------------------------------------- frames and cleaning

def test_note_frames_smallest_and_skips_roof_layers():
    doc = ezdxf.new()
    doc.layers.add("A Roof")
    msp = doc.modelspace()
    t = msp.add_mtext("BIPV", dxfattribs={"insert": (1000, 1000)})
    small = msp.add_lwpolyline(rect(0, 0, 3000, 2000), close=True)
    msp.add_lwpolyline(rect(-500, -500, 4000, 4000), close=True)
    msp.add_lwpolyline(rect(-100, -100, 3100, 2100), close=True, dxfattribs={"layer": "A Roof"})
    msp.add_lwpolyline(rect(-9000, -9000, 20000, 20000), close=True)   # over 25 m2
    frames = cr.note_frames(msp, [cr.Note("BIPV", (0, 0), t)])
    assert frames == [small]


def test_note_frames_ignores_big_boxes():
    doc = ezdxf.new()
    msp = doc.modelspace()
    t = msp.add_mtext("BIPV", dxfattribs={"insert": (1000, 1000)})
    msp.add_lwpolyline(rect(-9000, -9000, 20000, 20000), close=True)   # 400 m2
    assert cr.note_frames(msp, [cr.Note("BIPV", (0, 0), t)]) == []


def test_purge_keeps_inserted_and_nested_blocks():
    doc = ezdxf.new()
    doc.layers.add("Inner")
    doc.layers.add("Unused")
    inner = doc.blocks.new("INNER")
    inner.add_line((0, 0), (1, 1), dxfattribs={"layer": "Inner"})
    outer = doc.blocks.new("OUTER")
    outer.add_blockref("INNER", (0, 0))
    doc.blocks.new("GONE").add_line((0, 0), (1, 1))
    doc.modelspace().add_blockref("OUTER", (0, 0))
    cr._purge(doc, {"INNER", "OUTER", "GONE"})
    assert "OUTER" in doc.blocks and "INNER" in doc.blocks and "GONE" not in doc.blocks
    assert "Inner" in doc.layers and "Unused" not in doc.layers


def test_note_frames_none_when_text_outside():
    doc = ezdxf.new()
    msp = doc.modelspace()
    t = msp.add_mtext("BIPV", dxfattribs={"insert": (90000, 90000)})
    msp.add_lwpolyline(rect(0, 0, 3000, 2000), close=True)
    assert cr.note_frames(msp, [cr.Note("BIPV", (0, 0), t)]) == []


def test_clean_end_to_end_synthetic(tmp_path):
    doc = build_doc()
    roofs = cr.clean(doc, north_deg=15)
    msp = doc.modelspace()
    assert doc.header["$INSUNITS"] == 4
    assert doc.header["$NORTHDIRECTION"] == pytest.approx(math.radians(15))
    assert [(r.id, r.preference, r.pitch_deg, round(r.plan_area_m2)) for r in roofs] == [
        ("R1", "MOST PREFERRED", 8.0, 80), ("R2", "LEAST PREFERRED", 10.0, 20)]
    by_layer = {}
    for e in msp:
        by_layer.setdefault(e.dxf.layer, []).append(e.dxftype())
    assert by_layer[cr.OUT_ROOF] == ["LWPOLYLINE", "LWPOLYLINE"]
    assert by_layer[cr.OUT_PART] == ["LWPOLYLINE"]
    assert by_layer[cr.OUT_LABEL] == ["MTEXT", "MTEXT"]
    assert sorted(by_layer[cr.OUT_NOTES]) == ["LEADER", "LWPOLYLINE", "MTEXT", "MTEXT", "MTEXT"]
    assert by_layer["Site Boundary"] == ["LWPOLYLINE"]
    assert sorted(by_layer["A-Brick"]) == ["LINE", "LWPOLYLINE"]
    assert "Plumbing" not in by_layer and "Text" not in by_layer
    assert not list(msp.query("INSERT"))
    assert "SITE" not in doc.blocks and "CAR" not in doc.blocks
    assert "Plumbing" not in doc.layers and "Text" not in doc.layers
    labels = [e.plain_text() for e in msp.query("MTEXT") if e.dxf.layer == cr.OUT_LABEL]
    assert any("R1" in s and "MOST PREFERRED" in s and "8 deg" in s and "80.0 m2" in s
               for s in labels)
    out = tmp_path / "c.dxf"
    doc.saveas(out)
    assert ezdxf.readfile(out).header["$INSUNITS"] == 4


def test_clean_keeps_blocks_still_inserted():
    doc = build_doc()
    doc.blocks.new("WIN").add_line((0, 0), (1, 1), dxfattribs={"layer": "A-Brick"})
    doc.modelspace().add_blockref("WIN", (0, 0), dxfattribs={"layer": "A-Brick"})
    doc.blocks.new("ARROWLIKE").add_line((0, 0), (1, 1))   # never inserted
    cr.clean(doc)
    assert "ARROWLIKE" in doc.blocks
    assert "SITE" not in doc.blocks


def test_roofs_summary_fields():
    r = mk(rect(0, 0, 10000, 5000))
    r.id, r.pitch_deg, r.preference = "R1", 8.0, "MOST PREFERRED"
    r.parts.append(Polygon(rect(0, 0, 5000, 5000)))
    s = cr.roofs_summary([r], north_deg=10)
    (d,) = s["roofs"]
    assert s["units"] == "mm" and s["north_deg_from_drawing_up"] == 10
    assert d["plan_area_m2"] == 50.0
    assert d["sloped_area_m2"] == pytest.approx(50 / math.cos(math.radians(8)), abs=0.01)
    assert d["parts_plan_area_m2"] == [25.0]
    assert len(d["outline_mm"]) == 4 and len(d["edges"]) == 4
    json.dumps(s)


# ------------------------------------------------------------- AutoCAD wrappers (mocked)

def fake_accore(make_file):
    def run(cmd, **kw):
        scr = Path(cmd[cmd.index("/s") + 1]).read_text()
        fake_accore.calls.append((cmd, scr))
        if make_file:
            target = scr.split('"')[1]
            Path(target).write_text("x")
        return subprocess.CompletedProcess(cmd, 0)
    fake_accore.calls = []
    return run


def test_dwg_to_dxf_builds_script(tmp_path, monkeypatch):
    exe = tmp_path / "acc.exe"
    exe.write_text("")
    monkeypatch.setattr(cr, "ACCORECONSOLE", str(exe))
    with mock.patch.object(cr.subprocess, "run", side_effect=fake_accore(True)):
        out = cr.dwg_to_dxf(tmp_path / "a.dwg", tmp_path / "o.dxf")
    assert out.exists()
    cmd, scr = fake_accore.calls[0]
    assert cmd[0] == str(exe) and cmd[1] == "/i" and cmd[2].endswith("a.dwg")
    assert "_.DXFOUT" in scr and "o.dxf" in scr and "_.QUIT" in scr


def test_dxf_to_dwg_builds_script(tmp_path, monkeypatch):
    exe = tmp_path / "acc.exe"
    exe.write_text("")
    monkeypatch.setattr(cr, "ACCORECONSOLE", str(exe))
    old = tmp_path / "o.dwg"
    old.write_text("stale")
    with mock.patch.object(cr.subprocess, "run", side_effect=fake_accore(True)):
        cr.dxf_to_dwg(tmp_path / "a.dxf", old)
    _, scr = fake_accore.calls[0]
    assert "_.SAVEAS 2018" in scr and old.read_text() == "x"


def test_conversion_fails_when_nothing_written(tmp_path, monkeypatch):
    exe = tmp_path / "acc.exe"
    exe.write_text("")
    monkeypatch.setattr(cr, "ACCORECONSOLE", str(exe))
    stale = tmp_path / "o.dxf"
    stale.write_text("old")
    with mock.patch.object(cr.subprocess, "run", side_effect=fake_accore(False)):
        with pytest.raises(RuntimeError):
            cr.dwg_to_dxf(tmp_path / "a.dwg", stale)
        stale_dwg = tmp_path / "o.dwg"
        stale_dwg.write_text("old")
        with pytest.raises(RuntimeError):
            cr.dxf_to_dwg(tmp_path / "a.dxf", stale_dwg)


def test_missing_accoreconsole(tmp_path, monkeypatch):
    monkeypatch.setattr(cr, "ACCORECONSOLE", str(tmp_path / "nope.exe"))
    with pytest.raises(FileNotFoundError, match="accoreconsole not found"):
        cr.dwg_to_dxf(tmp_path / "a.dwg", tmp_path / "o.dxf")


def test_run_dxf_input_writes_outputs(tmp_path):
    src = tmp_path / "in.dxf"
    build_doc().saveas(src)
    out, js = tmp_path / "sub" / "out.dxf", tmp_path / "r.json"
    with mock.patch.object(cr, "dxf_to_dwg") as to_dwg, \
            mock.patch.object(cr, "dwg_to_dxf") as to_dxf:
        s = cr.run(src, out, js, tmp_path / "o.dwg", north_deg=5)
    to_dxf.assert_not_called()
    to_dwg.assert_called_once_with(out, tmp_path / "o.dwg")
    assert out.exists() and json.loads(js.read_text()) == s
    assert [r["id"] for r in s["roofs"]] == ["R1", "R2"]


def test_run_dwg_input_converts_first(tmp_path):
    src = tmp_path / "in.dxf"
    build_doc().saveas(src)

    def conv(dwg, dxf):
        Path(dxf).write_bytes(src.read_bytes())
        return Path(dxf)
    with mock.patch.object(cr, "dwg_to_dxf", side_effect=conv) as to_dxf:
        s = cr.run(tmp_path / "x.DWG", tmp_path / "o.dxf")
    to_dxf.assert_called_once()
    assert len(s["roofs"]) == 2


def test_main_prints_roofs(tmp_path, capsys):
    src = tmp_path / "in.dxf"
    build_doc().saveas(src)
    assert cr.main([str(src), str(tmp_path / "o.dxf"), "--north", "3"]) == 0
    out = capsys.readouterr().out
    assert "R1" in out and "MOST PREFERRED" in out and "R2" in out


# ------------------------------------------------------------- smoke

def test_cli_smoke(tmp_path):
    src = tmp_path / "in.dxf"
    build_doc().saveas(src)
    out = tmp_path / "out.dxf"
    p = subprocess.run([sys.executable, str(TOOL), str(src), str(out), "--json",
                        str(tmp_path / "r.json")], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    assert out.exists() and (tmp_path / "r.json").exists()
