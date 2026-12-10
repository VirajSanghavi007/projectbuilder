"""General engine, part 3: elements (walls, glass, stone, roofs, slabs through arch_model; solids; leftovers)."""

import pytest

import general_helpers as gh
from projectbuilder.general import elements as el
from projectbuilder.general import read

ROLES = {"WALLS": "wall", "PLANTER": "solid", "SLAB": "solid", "ROOF": "roof"}


@pytest.fixture(scope="module")
def raw(tmp_path_factory):
    return read.read_drawing(gh.make_dxf(tmp_path_factory.mktemp("el") / "g.dxf"))


def _build(raw, params=None, claimed=frozenset(), roofs=None):
    return el.build(raw, {"layer_roles": ROLES, **(params or {})}, roofs or {"roofs": []}, [], claimed)


def test_walls_come_from_the_hatch_ring(raw):
    model, contents = _build(raw)
    walls = [w for w in model["walls"] if w["kind"] == "wall"]
    assert len(walls) == 4 and all(w["thickness"] == pytest.approx(200, abs=1) for w in walls)
    assert contents["walls_modelled"] == 4 and contents["has"]["walls"]


def test_wall_from_polyline_adds_the_closed_outlines(raw):
    hatch = el.arch_layers(raw, el.roles.layer_roles(raw["outlines"], {"layer_roles": ROLES}), {}, set())
    both = el.arch_layers(raw, el.roles.layer_roles(raw["outlines"], {"layer_roles": ROLES}),
                          {"wall_from": "both"}, set())
    import arch_model as am
    assert len(both[0][am.WALL_LAYER]) == len(hatch[0][am.WALL_LAYER]) + 1


def test_solids_in_the_plan_view_with_heights(raw):
    model, contents = _build(raw)
    got = {s["layer"]: s for s in model["solids"]}
    assert set(got) == {"PLANTER", "SLAB"}                      # the section has none of these layers
    assert got["PLANTER"]["base"] == 0.0 and got["PLANTER"]["top"] == 3000.0
    ox, oy = model["origin_in_drawing"]
    assert min(p[0] for p in got["PLANTER"]["outline"]) == pytest.approx(11000 - ox)
    assert contents["solids"] == 2 and contents["heights"]["PLANTER"]["source"] == "labels"


def test_solid_holes_are_kept(raw):
    model, _ = _build(raw, {"layer_roles": {**ROLES, "WALLS": "solid"}})
    ring = next(s for s in model["solids"] if s["layer"] == "WALLS")
    assert len(ring["holes"]) == 1 and ring["base"] == 0.0 and ring["top"] == 3000.0
    assert not [w for w in model["walls"]]


def test_claimed_outlines_are_skipped(raw):
    planter = next(o["id"] for o in raw["outlines"] if o["layer"] == "PLANTER")
    walls = {o["id"] for o in raw["outlines"] if o["layer"] == "WALLS"}
    model, contents = _build(raw, claimed={planter} | walls)
    assert {s["layer"] for s in model["solids"]} == {"SLAB"}
    assert model["walls"] == [] and contents["claimed"] == len(walls) + 1


def test_unassigned_layers_are_listed_not_modelled(raw):
    model, contents = _build(raw, {"layer_roles": {"WALLS": "wall"}})
    left = {r["layer"]: r for r in contents["unassigned"]}
    assert set(left) == {"PLANTER", "SLAB", "ROOF"}            # TITLE-BORDER is annotation
    assert left["ROOF"]["suggest"] == "roof" and left["PLANTER"]["outlines"] == 1
    assert left["SLAB"]["area_m2"] == pytest.approx(80.0)
    assert model["solids"] == [] and model["leftovers"] == contents["unassigned"]


def test_guessed_heights_are_listed(tmp_path):
    raw = read.read_drawing(gh.make_dxf(tmp_path / "n.dxf", labels=False))
    _, contents = _build(raw)
    assert contents["guessed"] == ["PLANTER", "SLAB"]


def test_origin_from_solids_when_there_are_no_walls_or_roofs(raw):
    model, _ = _build(raw, {"layer_roles": {"PLANTER": "solid"}})
    assert model["origin_in_drawing"] == [11000.0, 0.0]
    assert model["solids"][0]["outline"][0] == [0.0, 0.0]


def test_ground_box_limits_everything(raw):
    model, contents = _build(raw, {"ground_box": [10500, -100, 13500, 1100]})
    assert [s["layer"] for s in model["solids"]] == ["PLANTER"] and model["walls"] == []


def test_empty_drawing_builds_an_empty_model():
    model, contents = el.build({"outlines": [], "levels": [], "texts": [], "pitches": []}, {}, {"roofs": []}, [])
    assert model["walls"] == model["solids"] == model["roofs"] == []
    assert contents["has"] == {"roofs": False, "walls": False, "solids": False}


# ---------- Maitri parity ----------

def test_arch_layers_match_read_layers_on_maitri(maitri_dxf_available):
    import arch_model as am
    raw = read.read_drawing(maitri_dxf_available)
    got, _ = el.arch_layers(raw, el.roles.layer_roles(raw["outlines"], {}), {}, set())
    want = am.read_layers(maitri_dxf_available, box_=None, layer_map=None, blocks="*")
    for k in (am.WALL_LAYER, am.GLASS_LAYER, am.STONE_LAYER):
        assert len(got[k]) == len(want[k]), k
        assert sum(p.area for p in got[k]) == pytest.approx(sum(p.area for p in want[k]), rel=1e-6), k


def test_maitri_parity(maitri_dxf_available):
    """General on the Maitri drawing gives walls_roofs' model: same walls, roofs and floors."""
    import arch_model as am
    import clean_roof
    import ezdxf
    doc = ezdxf.readfile(str(maitri_dxf_available))
    rj = clean_roof.roofs_summary(clean_roof.clean(doc, 0.0), 0.0)
    labels = am.read_slab_labels(maitri_dxf_available, box_=None, blocks="*")
    layers = am.read_layers(maitri_dxf_available, box_=None, layer_map=None, blocks="*")
    params = {"slope_down": am.SLOPE_DOWN}
    mp = {"levels": {}, "slope_down": am.SLOPE_DOWN, "roof_offset": [0, 0],
          "origin": am.auto_origin(layers, {**rj, "north_deg_from_drawing_up": 0.0}, [0, 0])}
    want = am.build_model(layers, {**rj, "north_deg_from_drawing_up": 0.0}, labels=labels, params=mp)
    got, contents = el.build(read.read_drawing(maitri_dxf_available), params, rj, labels)
    assert [w["kind"] for w in got["walls"]] == [w["kind"] for w in want["walls"]]
    assert len(got["walls"]) > 50
    for a, b in zip(got["walls"], want["walls"]):
        assert a["thickness"] == pytest.approx(b["thickness"], abs=1)
        assert a["start"] == pytest.approx(b["start"], abs=1) and a["end"] == pytest.approx(b["end"], abs=1)
        assert (a["base"], a["top"]) == pytest.approx((b["base"], b["top"]), abs=1)
    assert [(r["id"], r["pitch_deg"]) for r in got["roofs"]] == [(r["id"], r["pitch_deg"]) for r in want["roofs"]]
    assert [(f["id"], f["top"]) for f in got["floors"]] == [(f["id"], f["top"]) for f in want["floors"]]
    assert got["origin_in_drawing"] == want["origin_in_drawing"] and got["solids"] == []
    assert contents["unassigned"]                         # Maitri has plenty of layers no role names


def test_an_open_polyline_on_a_wall_layer_is_not_a_wall():
    o = {"id": "O1", "layer": "W", "kind": "lwpolyline", "closed": False, "entity": "O1",
         "pts": gh.rect(0, 0, 1000, 200)}
    layers, used = el.arch_layers({"outlines": [o]}, {"W": "wall"}, {"layer_roles": {"W": "wall"},
                                                                     "wall_from": "polyline"}, set())
    assert used == [] and not any(layers.values())
