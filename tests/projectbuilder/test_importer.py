"""bipv.importer: the partner's placed components (interim JSON format) lifted onto the model."""

import json
import math

import numpy as np
import pytest

from projectbuilder.bipv import importer
from test_surfaces import house

SPEC = {"name": "P1", "watt": 100, "thickness_mm": 9}


def write(tmp_path, comps, **top):
    doc = {"format": importer.FORMAT, "units": "mm", "frame": "model", "components": comps, **top}
    p = tmp_path / "components.json"
    p.write_text(json.dumps(doc))
    return p


def tile(id_="T1", outline=((1000, 1000), (2200, 1000), (2200, 1420), (1000, 1420)), host="R1", **kw):
    return {"id": id_, "type": "roof_tiles", "host": host, "outline": [list(p) for p in outline],
            "orientation": "landscape", "spec": dict(SPEC), **kw}


def normal(p):
    c = np.asarray(p["corners"], float)
    n = np.cross(c[1] - c[0], c[3] - c[0])
    return n / np.linalg.norm(n)


def test_import_roof_tile_lies_on_roof_top_plane(tmp_path):
    import arch_model as am
    m = house()
    res = importer.load(write(tmp_path, [tile()]), m)
    assert res.rejected == [] and len(res.panels) == 1
    p = res.panels[0]
    assert p["kind"] == "roof_tiles" and p["surface"] == "roof:R1" and p["host"] == "R1"
    for x, y, z in p["corners"]:
        assert z == pytest.approx(am.roof_underside(m["roofs"][0], (x, y)) + 150.0, abs=0.5)
    assert p["tilt_deg"] == pytest.approx(8.0) and p["azimuth_deg"] == pytest.approx(180.0)
    assert normal(p)[2] > 0.9
    assert p["watt"] == 100 and p["thickness"] == 9 and p["placeholder"] is False
    assert p["price_key"] == "roof_tiles:P1" and p["name"] == "P1"
    assert p["area_m2"] == pytest.approx(1.2 * 0.42 / math.cos(math.radians(8)), rel=1e-3)


def test_tile_host_found_from_geometry_when_missing(tmp_path):
    res = importer.load(write(tmp_path, [tile(host=None)]), house())
    assert res.panels[0]["host"] == "R1"


def test_clockwise_outline_still_faces_up(tmp_path):
    t = tile(outline=((1000, 1420), (2200, 1420), (2200, 1000), (1000, 1000)))
    assert normal(importer.load(write(tmp_path, [t]), house()).panels[0])[2] > 0.9


def test_import_spandrel_on_outside_face_of_nearest_wall(tmp_path):
    c = {"id": "S1", "type": "spandrel", "host": None, "line": [[3000, -60], [4200, -60]], "z": [2825, 3100],
         "spec": dict(SPEC)}
    res = importer.load(write(tmp_path, [c]), house())
    assert res.rejected == []
    p = res.panels[0]
    assert p["surface"] == "wall:0" and p["host"] == "wall:0"
    ys = {round(q[1], 3) for q in p["corners"]}
    assert ys == {-100.0}                                     # on the outer face
    assert sorted({q[2] for q in p["corners"]}) == [2825, 3100]
    assert normal(p) == pytest.approx([0, -1, 0], abs=1e-9)
    assert p["tilt_deg"] == pytest.approx(90) and p["azimuth_deg"] == pytest.approx(180)


def test_spandrel_given_inner_wall_rejected(tmp_path):
    c = {"id": "S1", "type": "facade", "host": "wall:3", "line": [[3000, 500], [3000, 1500]], "z": [0, 3000],
         "spec": dict(SPEC)}
    res = importer.load(write(tmp_path, [c]), house())
    assert res.panels == [] and "wall:3" in res.rejected[0]["reason"]


def test_import_fins_vertical_louvers_horizontal_wrong_orientation_rejected(tmp_path):
    fin = {"id": "F1", "type": "fins", "line": [[500, -100], [500, -700]], "z": [400, 2800],
           "orientation": "vertical", "spec": dict(SPEC)}
    louv = {"id": "L1", "type": "louvers", "outline": [[1000, -100], [2500, -100], [2500, -500], [1000, -500]],
            "z": [2900], "orientation": "horizontal", "spec": dict(SPEC)}
    bad = {**fin, "id": "F2", "orientation": "horizontal"}
    bad2 = {**louv, "id": "L2", "orientation": "vertical"}
    res = importer.load(write(tmp_path, [fin, louv, bad, bad2]), house())
    got = {p["id"]: p for p in res.panels}
    assert set(got) == {"F1", "L1"}
    assert {r["id"] for r in res.rejected} == {"F2", "L2"}
    assert all("orientation" in r["reason"] for r in res.rejected)
    f = got["F1"]
    assert {round(q[0], 3) for q in f["corners"]} == {500.0} and f["tilt_deg"] == pytest.approx(90)
    assert f["azimuth_deg"] in (pytest.approx(90), pytest.approx(270))
    assert f["host"] == "wall:0" and f["orientation"] == "vertical"
    lv = got["L1"]
    assert {q[2] for q in lv["corners"]} == {2900} and lv["tilt_deg"] == pytest.approx(0)
    assert normal(lv)[2] == pytest.approx(1.0)


def test_fin_faces_the_side_nearer_south(tmp_path):
    # a fin on the east wall line runs east-west; its faces point north and south: south wins
    fin = {"id": "F1", "type": "fins", "line": [[6100, 2000], [6700, 2000]], "z": [0, 2000], "spec": dict(SPEC)}
    m = house()
    m["walls"].append({"kind": "wall", "thickness": 200, "start": [6000, 0], "end": [6000, 4000], "base": 0.0,
                       "top": 3100.0, "attach_roof": None, "outside": "right"})
    p = importer.load(write(tmp_path, [fin]), m).panels[0]
    assert p["azimuth_deg"] == pytest.approx(180)


def test_railing_faces_away_from_its_floor(tmp_path):
    c = {"id": "R1", "type": "railing", "line": [[6000, 0], [6000, 4000]], "z": [275, 1275], "spec": dict(SPEC)}
    p = importer.load(write(tmp_path, [c]), house()).panels[0]
    assert p["host"] == "F-R1" and p["surface"] == "floor:F-R1"
    assert normal(p) == pytest.approx([1, 0, 0], abs=1e-9) and p["azimuth_deg"] == pytest.approx(90)


def test_floor_panel_at_slab_top(tmp_path):
    c = {"id": "FL1", "type": "floor", "outline": [[100, 100], [700, 100], [700, 700], [100, 700]],
         "spec": dict(SPEC)}
    p = importer.load(write(tmp_path, [c]), house()).panels[0]
    assert {q[2] for q in p["corners"]} == {275.0} and p["surface"] == "floor:F-R1" and normal(p)[2] == 1.0


def test_import_unknown_host_and_far_geometry_rejected_with_reason(tmp_path):
    comps = [tile("A", host="R9"),
             tile("B", outline=((50000, 0), (51200, 0), (51200, 420), (50000, 420)), host=None),
             tile("C", outline=((5500, 1000), (6700, 1000), (6700, 1420), (5500, 1420))),
             {"id": "D", "type": "spandrel", "line": [[0, -3000], [1000, -3000]], "z": [0, 1000],
              "spec": dict(SPEC)},
             {"id": "E", "type": "solar_window", "outline": [[0, 0], [1, 0], [1, 1]], "spec": dict(SPEC)},
             {"id": "F", "type": "floor", "outline": [[0, 0], [1, 0], [1, 1], [0, 1]], "spec": {"name": "x"}},
             {"id": "G", "type": "spandrel", "outline": [[0, 0], [1, 0], [1, 1], [0, 1]], "spec": dict(SPEC)}]
    res = importer.load(write(tmp_path, comps), house())
    assert res.panels == []
    why = {r["id"]: r["reason"] for r in res.rejected}
    assert "R9" in why["A"] and "no roof" in why["B"] and "outside" in why["C"]
    assert "no outside wall" in why["D"] and "unknown type" in why["E"]
    assert "watt" in why["F"] and "line" in why["G"]


def test_duplicate_ids_rejected(tmp_path):
    res = importer.load(write(tmp_path, [tile("A"), tile("A")]), house())
    assert len(res.panels) == 1 and "duplicate" in res.rejected[0]["reason"]


def test_import_drawing_frame_subtracts_origin_and_applies_shift(tmp_path):
    m = house()                                      # origin_in_drawing [1000, 2000]
    t = tile(outline=((1000 + 1000 - 50, 1000 + 2000 - 70), (2200 + 1000 - 50, 1000 + 2000 - 70),
                      (2200 + 1000 - 50, 1420 + 2000 - 70), (1000 + 1000 - 50, 1420 + 2000 - 70)))
    res = importer.load(write(tmp_path, [t], frame="drawing", shift=[50, 70]), m)
    xs = sorted({round(q[0], 3) for q in res.panels[0]["corners"]})
    ys = sorted({round(q[1], 3) for q in res.panels[0]["corners"]})
    assert xs == [1000.0, 2200.0] and ys == [1000.0, 1420.0]


def test_import_kinds_filter_skips_with_note(tmp_path):
    c = {"id": "FL1", "type": "floor", "outline": [[100, 100], [700, 100], [700, 700], [100, 700]],
         "spec": dict(SPEC)}
    res = importer.load(write(tmp_path, [tile(), c]), house(), kinds=["roof_tiles"])
    assert [p["id"] for p in res.panels] == ["T1"] and res.rejected == []
    assert any("1 floor" in n for n in res.notes)


def test_import_walls_only_model_rejects_roof_tiles(tmp_path):
    m = house()
    m["roofs"] = []
    res = importer.load(write(tmp_path, [tile(host=None)]), m)
    assert res.panels == [] and "no roof" in res.rejected[0]["reason"]


def test_bad_file_raises(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"format": "something-else", "components": []}))
    with pytest.raises(ValueError, match="format"):
        importer.load(p, house())
    p.write_text("{nope")
    with pytest.raises(ValueError, match="JSON"):
        importer.load(p, house())
    p.write_text(json.dumps({"format": importer.FORMAT, "units": "inch", "components": []}))
    with pytest.raises(ValueError, match="units"):
        importer.load(p, house())


def test_spec_extras_price_key_and_placeholder(tmp_path):
    t = tile(spec={**SPEC, "price_key": "tile-1200", "placeholder": True})
    p = importer.load(write(tmp_path, [t]), house()).panels[0]
    assert p["price_key"] == "tile-1200" and p["placeholder"] is True


def test_outline_needs_four_corners(tmp_path):
    t = tile(outline=((1000, 1000), (2200, 1000), (2200, 1420)))
    res = importer.load(write(tmp_path, [t]), house())
    assert "4 corners" in res.rejected[0]["reason"]


def test_format_doc_names_the_importer_and_every_kind():
    from pathlib import Path
    from projectbuilder.bipv import KINDS
    doc = (Path(__file__).resolve().parents[2] / "docs" / "formats" / "bipv-components.md").read_text("utf-8")
    assert importer.FORMAT in doc and "importer.py" in doc
    for k in KINDS:
        assert f"`{k}`" in doc


def _rej(tmp_path, comps, model=None):
    res = importer.load(write(tmp_path, comps), model or house())
    return {r["id"]: r["reason"] for r in res.rejected}, res


def test_vertical_piece_needs_top_above_bottom_and_spec_positive(tmp_path):
    c = {"id": "S", "type": "spandrel", "line": [[3000, -60], [4200, -60]], "z": [3100, 2825], "spec": dict(SPEC)}
    w = {**c, "id": "W", "z": [2825, 3100], "spec": {**SPEC, "watt": 0}}
    why, _ = _rej(tmp_path, [c, w])
    assert "top above bottom" in why["S"] and "watt" in why["W"]


def test_spandrel_across_a_wall_is_rejected(tmp_path):
    c = {"id": "S", "type": "spandrel", "line": [[3500, -60], [3500, -200]], "z": [0, 1000], "spec": dict(SPEC)}
    why, _ = _rej(tmp_path, [c])
    assert "no outside wall" in why["S"]


def test_spandrel_takes_the_nearest_of_two_walls(tmp_path):
    m = house()
    m["walls"].append({"kind": "wall", "thickness": 400, "start": [0, 150], "end": [6000, 150], "base": 0.0,
                       "top": 3100.0, "attach_roof": None, "outside": "right"})
    c = {"id": "S", "type": "spandrel", "line": [[3000, -95], [4200, -95]], "z": [0, 1000], "spec": dict(SPEC)}
    _, res = _rej(tmp_path, [c], m)
    assert res.panels[0]["host"] == "wall:0"


def test_spandrel_past_the_wall_end_rejected(tmp_path):
    c = {"id": "S", "type": "facade", "line": [[5500, -60], [7000, -60]], "z": [0, 1000], "spec": dict(SPEC)}
    why, _ = _rej(tmp_path, [c])
    assert "past the ends" in why["S"]


def test_floor_panel_partly_off_the_slab_rejected(tmp_path):
    c = {"id": "F", "type": "floor", "outline": [[5500, 100], [6300, 100], [6300, 700], [5500, 700]],
         "spec": dict(SPEC)}
    why, _ = _rej(tmp_path, [c])
    assert "outside floor" in why["F"]


def test_railing_and_fin_far_away_rejected(tmp_path):
    r = {"id": "R", "type": "railing", "line": [[9000, 0], [9000, 4000]], "z": [275, 1275], "spec": dict(SPEC)}
    f = {"id": "F", "type": "fins", "line": [[3000, -3000], [3000, -3600]], "z": [0, 2000], "spec": dict(SPEC)}
    why, _ = _rej(tmp_path, [r, f])
    assert "no floor near" in why["R"] and "no outside wall near" in why["F"]


def test_railing_line_given_backwards_still_faces_out(tmp_path):
    c = {"id": "R1", "type": "railing", "line": [[6000, 4000], [6000, 0]], "z": [275, 1275], "spec": dict(SPEC)}
    p = importer.load(write(tmp_path, [c]), house()).panels[0]
    assert normal(p) == pytest.approx([1, 0, 0], abs=1e-9)
