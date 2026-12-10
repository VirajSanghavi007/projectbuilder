"""General engine, part 1: reading the drawing and the layer roles."""

import pytest

import general_helpers as gh
from projectbuilder.general import read, roles


@pytest.fixture(scope="module")
def raw(tmp_path_factory):
    return read.read_drawing(gh.make_dxf(tmp_path_factory.mktemp("gen") / "g.dxf"))


def _by_layer(raw, layer):
    return [o for o in raw["outlines"] if o["layer"] == layer]


# ---------- reading ----------

def test_read_finds_hatches_polylines_texts(raw):
    walls = _by_layer(raw, "WALLS")
    assert sorted(o["kind"] for o in walls) == ["hatch", "hatch", "lwpolyline"]
    assert all(o["closed"] for o in walls)
    assert len(_by_layer(raw, "SLAB")) == 1 and len(_by_layer(raw, "PLANTER")) == 1
    assert [o["id"] for o in raw["outlines"]] == [f"O{i}" for i in range(1, len(raw["outlines"]) + 1)]
    assert {t["text"] for t in raw["texts"]} >= {"PITCH 20°", "LEVEL 0.00MM", "LEVEL +3000MM"}
    assert raw["levels"] == [[0.0, gh.SECTION_X + 11000, gh.Y0], [3000.0, gh.SECTION_X + 11000, gh.Y0 + 3000]]
    assert raw["pitches"] == [[20.0, 5000.0, 4000.0]]


def test_open_polylines_are_kept_but_not_closed(tmp_path):
    import ezdxf
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (1000, 0), (1000, 1000)], dxfattribs={"layer": "A"})       # open, 3 points
    msp.add_lwpolyline([(0, 0), (1000, 0)], dxfattribs={"layer": "A"})                     # a line: dropped
    msp.add_lwpolyline([(0, 0), (500, 0), (500, 500), (0, 500), (0, 0.5)], dxfattribs={"layer": "B"})  # ends meet
    doc.saveas(tmp_path / "o.dxf")
    got = read.read_drawing(tmp_path / "o.dxf")["outlines"]
    assert [(o["layer"], o["closed"]) for o in got] == [("A", False), ("B", True)]


def test_outlines_inside_blocks_are_read(tmp_path):
    import ezdxf
    doc = ezdxf.new()
    blk = doc.blocks.new("HOUSE")
    blk.add_lwpolyline(gh.rect(0, 0, 100, 100), close=True, dxfattribs={"layer": "IN"})
    doc.modelspace().add_blockref("HOUSE", (1000, 0))
    doc.saveas(tmp_path / "b.dxf")
    (o,) = read.read_drawing(tmp_path / "b.dxf")["outlines"]
    assert o["layer"] == "IN" and min(p[0] for p in o["pts"]) == 1000


@pytest.mark.parametrize("text,deg", [
    ("PITCH 20°", 20.0), ("ROOF ANGLE 15%%d", 15.0), ("PITCH 7.5 DEG", 7.5), ("Roof angle 15 degrees", 15.0),
    ("SLOPE 1:12", None), ("PITCH", None), ("LEVEL +3000MM", None)])
def test_pitch_re(text, deg):
    m = read.PITCH_RE.search(text)
    assert (float(m.group(1)) if m else None) == deg


def test_hatch_islands_become_holes(raw):
    walls = [s for s in read.solids(_by_layer(raw, "WALLS")) if s["poly"].interiors]
    (ring,) = walls
    assert len(ring["poly"].interiors) == 1
    assert ring["poly"].area == pytest.approx(10000 * 8000 - 9600 * 7600)
    assert len(ring["ids"]) == 2


def test_solids_drop_repeats_and_keep_separate_shapes(raw):
    got = read.solids([o for o in raw["outlines"] if o["layer"] in ("SLAB", "PLANTER")])
    assert sorted(s["layer"] for s in got) == ["PLANTER", "SLAB"]
    twice = _by_layer(raw, "SLAB") * 2
    twice = [{**o, "id": f"X{i}"} for i, o in enumerate(twice)]
    assert len(read.solids(twice)) == 1


def test_solids_skip_open_outlines():
    o = {"id": "O1", "layer": "A", "kind": "lwpolyline", "closed": False, "pts": gh.rect(0, 0, 10, 10)}
    assert read.solids([o]) == []


def test_views_split_plan_and_section(raw):
    solid = [o for o in raw["outlines"] if o["layer"] != "TITLE-BORDER"]
    v = read.views(solid)
    section_ids = {o["id"] for o in solid if min(p[0] for p in o["pts"]) >= gh.SECTION_X - 1000}
    assert set(v["others"][0]) == section_ids and len(v["others"]) == 1
    assert set(v["plan"]) == {o["id"] for o in solid} - section_ids


def test_views_plan_box_wins(raw):
    solid = [o for o in raw["outlines"] if o["layer"] != "TITLE-BORDER"]
    v = read.views(solid, plan_box=[gh.SECTION_X - 500, 0, gh.SECTION_X + 11000, 6000])
    assert {o["layer"] for o in solid if o["id"] in v["plan"]} == {"WALLS", "ROOF"}
    assert read.views([]) == {"plan": [], "others": [], "boxes": []}


def test_level_fit():
    assert read.level_fit([[0, 0, 100], [1000, 0, 1100]]) == {"y0": 100.0, "spread": 0.0}
    assert read.level_fit([[0, 0, 100], [1000, 0, 1160]]) == {"y0": 130.0, "spread": 60.0}
    assert read.level_fit([]) is None


# ---------- roles ----------

def test_roles_default_known_ignore_unassigned():
    got = roles.layer_roles(["A-wall-full", "A Elevation 03", "A-Brick", "TITLE-BORDER", "Wall - Interior", "X"], {})
    assert got == {"A-wall-full": "wall", "A Elevation 03": "roof", "A-Brick": "ignore", "TITLE-BORDER": "ignore",
                   "Wall - Interior": "unassigned", "X": "unassigned"}


def test_roles_param_wins_and_takes_the_role_from_known():
    got = roles.layer_roles(["A-wall-full", "MY WALLS", "A-Glass"], {"layer_roles": {"MY WALLS": "wall"}})
    assert got == {"A-wall-full": "unassigned", "MY WALLS": "wall", "A-Glass": "glass"}


def test_roles_from_legacy_params():
    p = {"layer_map": {"wall": ["W1"], "glass": ["G1"], "wall_from": "both"}, "roof_layers": ["R1"]}
    got = roles.layer_roles(["W1", "G1", "R1", "A Roof"], p)
    assert got == {"W1": "wall", "G1": "glass", "R1": "roof", "A Roof": "unassigned"}
    assert roles.layer_roles(["W1"], {**p, "layer_roles": {"W1": "solid"}}) == {"W1": "solid"}


def test_roles_accept_raw_outlines(raw):
    got = roles.layer_roles(raw["outlines"], {})
    assert got["TITLE-BORDER"] == "ignore" and got["WALLS"] == "unassigned"


@pytest.mark.parametrize("name,role", [
    ("WALLS", "wall"), ("A-Glazing", "glass"), ("glass base", None), ("Roof Plan", "roof"), ("A-Stone", "stone"),
    ("Dimensions", None), ("13.1 COLUMN", None)])
def test_suggest(name, role):
    assert roles.suggest(name) == role


def test_check_roles():
    assert roles.check_roles({"A": "wall", "B": "solid"}) is None
    assert "one of" in roles.check_roles({"A": "door"})
    assert roles.check_roles(["A"]) and roles.check_roles({"": "wall"})


def test_roles_on_maitri_layers(maitri_dxf_available):
    raw = read.read_drawing(maitri_dxf_available)
    got = roles.layer_roles(raw["outlines"], {})
    assert roles.layers_with(got, "wall") == ["A-wall-full"]
    assert roles.layers_with(got, "glass") == ["A-Glass"]
    assert roles.layers_with(got, "roof") == ["A Elevation 03", "A Roof"] or \
        roles.layers_with(got, "roof") == ["A Elevation 03"]
    assert got["Wall - Interior_Brick.Brick only_Pen_No__2"] == "unassigned"


# ---------- pinned by the mutation check ----------

def _o(oid, pts, layer="L", closed=True):
    return {"id": oid, "layer": layer, "kind": "lwpolyline", "closed": closed, "entity": oid, "pts": pts}


def test_within_checks_the_top_edge_too():
    assert read.within((0, 0, 1, 1), (0, 0, 2, 2))
    assert not read.within((0, 0, 1, 5), (0, 0, 2, 2))


def test_a_slightly_smaller_outline_inside_becomes_a_hole():
    [s] = read.solids([_o("A", gh.rect(0, 0, 1000, 1000)), _o("B", gh.rect(50, 50, 900, 900))])
    assert s["ids"] == ["A", "B"] and s["poly"].area == pytest.approx(1000 ** 2 - 900 ** 2)


def test_an_island_inside_a_hole_is_dropped_not_a_second_hole():
    [s] = read.solids([_o("A", gh.rect(0, 0, 1000, 1000)), _o("B", gh.rect(100, 100, 800, 800)),
                       _o("C", gh.rect(400, 400, 100, 100))])
    assert s["ids"] == ["A", "B"] and len(s["poly"].interiors) == 1


def test_plan_is_the_group_with_most_outlines_not_the_first():
    lone = _o("L1", gh.rect(0, 0, 100, 100))
    group = [_o(f"G{i}", gh.rect(50000 + i * 200, 0, 100, 100)) for i in range(3)]
    v = read.views([lone] + group)
    assert sorted(v["plan"]) == ["G0", "G1", "G2"] and v["others"] == [["L1"]]


def test_views_with_plan_box_drop_empty_groups():
    a = _o("A", gh.rect(0, 0, 100, 100))
    b = _o("B", gh.rect(50000, 0, 100, 100))
    v = read.views([a, b], plan_box=[-10, -10, 200, 200])
    assert v["plan"] == ["A"] and v["others"] == [["B"]]


def test_a_project_role_beats_a_known_layer_name():
    assert roles.layer_roles(["A Roof"], {"layer_roles": {"A Roof": "solid"}}) == {"A Roof": "solid"}


def test_a_repeated_outline_is_dropped_not_a_hole():
    [s] = read.solids([_o("A", gh.rect(0, 0, 1000, 1000)), _o("B", gh.rect(0, 0, 1000, 1000))])
    assert s["ids"] == ["A"] and len(s["poly"].interiors) == 0
