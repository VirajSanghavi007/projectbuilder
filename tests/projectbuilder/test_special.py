"""Specialised modules: the registry, apply (claims leave General), and dome_glazing against skylight."""

import pytest

import general_helpers as gh
import skylight_helpers as sh
from projectbuilder import special
from projectbuilder.general import elements as el
from projectbuilder.general import read
from projectbuilder.special import dome_glazing as dg


def _general(raw, params):
    return lambda claimed: el.build(raw, params, {"roofs": []}, [], claimed)


@pytest.fixture(scope="module")
def dome_raw(tmp_path_factory):
    return read.read_drawing(sh.make_dxf(tmp_path_factory.mktemp("dome") / "dome.dxf"))


@pytest.fixture(scope="module")
def house_raw(tmp_path_factory):
    return read.read_drawing(gh.make_dxf(tmp_path_factory.mktemp("house") / "g.dxf"))


# ---------- registry ----------

def test_specials_registry():
    s = special.specials()
    assert "dome_glazing" in s and "template" not in s and "_template" not in s
    assert special.get("dome_glazing") is s["dome_glazing"]
    with pytest.raises(ValueError, match="unknown special"):
        special.get("nope")


def test_a_new_special_is_one_module_in_the_folder(tmp_path, monkeypatch):
    pkg = tmp_path / "myspecials"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "pond.py").write_text(
        "from projectbuilder.special import Special\n"
        "SPECIAL = Special(name='pond', title='Pond', claims=lambda r, m, p: None, build=lambda r, m, c, p: {})\n")
    (pkg / "_notes.py").write_text("x = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert list(special.load_specials(pkg, "myspecials")) == ["pond"]


def test_a_module_named_unlike_its_special_is_refused(tmp_path, monkeypatch):
    pkg = tmp_path / "badspecials"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "pond.py").write_text(
        "from projectbuilder.special import Special\n"
        "SPECIAL = Special(name='lake', title='x', claims=lambda r, m, p: None, build=lambda r, m, c, p: {})\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(TypeError, match="pond"):
        special.load_specials(pkg, "badspecials")


# ---------- apply ----------

def _fake(monkeypatch, **mods):
    monkeypatch.setattr(special, "_SPECIALS", dict(mods))


def test_claimed_outlines_leave_general(house_raw, monkeypatch):
    planter = next(o["id"] for o in house_raw["outlines"] if o["layer"] == "PLANTER")
    _fake(monkeypatch, pond=special.Special(
        name="pond", title="Pond", claims=lambda r, m, p: {"ids": [planter], "why": "a pond"},
        build=lambda r, m, c, p: {"area": 2.0, "walls": [{"kind": "wall", "start": [0, 0], "end": [1000, 0],
                                                          "thickness": 100, "base": 0, "top": 500}]}))
    params = {"layer_roles": {"PLANTER": "solid", "SLAB": "solid"}}
    model, contents = special.apply(house_raw, params, _general(house_raw, params))
    assert [s["layer"] for s in model["solids"]] == ["SLAB"]
    assert model["special"] == {"pond": {"area": 2.0}}
    assert model["walls"][-1]["top"] == 500
    assert contents["specials"]["pond"] == {"claimed": 1, "why": "a pond", "walls": 1, "problems": []}


def test_broken_special_does_not_stop_the_build(house_raw, monkeypatch):
    def boom(*_):
        raise RuntimeError("bad drawing")
    _fake(monkeypatch,
          a=special.Special(name="a", title="A", claims=boom, build=lambda *_: {}),
          b=special.Special(name="b", title="B", claims=lambda r, m, p: {"ids": ["O1"], "why": ""}, build=boom))
    model, contents = special.apply(house_raw, {}, _general(house_raw, {}))
    assert model["special"] == {}
    assert any("special a failed to look" in n for n in contents["notes"])
    assert any("special b failed to build" in n and "bad drawing" in n for n in contents["notes"])


def test_specials_param_limits_the_run(house_raw, monkeypatch):
    seen = []
    _fake(monkeypatch, a=special.Special(name="a", title="A", claims=lambda *_: seen.append("a"), build=dict),
          b=special.Special(name="b", title="B", claims=lambda *_: seen.append("b"), build=dict))
    special.apply(house_raw, {"specials": ["b"]}, _general(house_raw, {}))
    assert seen == ["b"]


def test_nothing_claimed_builds_general_once(house_raw, monkeypatch):
    calls = []
    _fake(monkeypatch)

    def gen(claimed):
        calls.append(set(claimed))
        return el.build(house_raw, {}, {"roofs": []}, [], claimed)
    special.apply(house_raw, {}, gen)
    assert calls == [set()]


def test_promote_candidates(tmp_path):
    import json
    for name, used in (("p1", ["dome_glazing"]), ("p2", ["dome_glazing", "pond"]), ("p3", [])):
        d = tmp_path / name / "drawing"
        d.mkdir(parents=True)
        (d / "specials.json").write_text(json.dumps(used))
    assert special.used_by(tmp_path) == {"dome_glazing": ["p1", "p2"], "pond": ["p2"]}
    (got,) = special.promote_candidates(tmp_path)
    assert "dome_glazing" in got and "2 projects" in got


def _levelled(levels):
    return special.Special(name="dome", title="Dome", claims=lambda r, m, p: {"ids": ["O1"], "why": ""},
                           build=lambda r, m, c, p: {"levels": dict(levels)})


def test_special_levels_replace_unused_defaults_when_general_built_nothing(house_raw, monkeypatch):
    # Yugee: General made nothing, so Maitri's Slab top / Lintel / Roof eave only mislabel Revit
    _fake(monkeypatch, dome=_levelled({"base": 17120.0, "curb_top": 17898.0, "crown": 24921.4}))
    empty = {**house_raw, "outlines": []}
    model, contents = special.apply(empty, {}, _general(empty, {}))
    assert model["levels"] == {"EGL": 0.0, "Base": 17120.0, "Curb top": 17898.0, "Crown": 24921.4}
    assert contents["levels"] == model["levels"]


def test_special_levels_join_general_levels(house_raw, monkeypatch):
    _fake(monkeypatch, dome=_levelled({"crown": 9000.0, "lintel": 2900.0, "bad": "x"}))
    params = {"layer_roles": {"SLAB": "solid"}}
    model, _ = special.apply(house_raw, params, _general(house_raw, params))
    assert model["solids"]
    lv = model["levels"]
    assert {"EGL", "Slab top", "Lintel", "Roof eave"} <= set(lv) and lv["Crown"] == 9000.0
    assert lv["dome Lintel"] == 2900.0 and lv["Lintel"] != 2900.0  # a clash is named after its module
    assert "Bad" not in lv and "dome Bad" not in lv                # only numbers become levels


def test_levels_set_by_hand_are_kept(house_raw, monkeypatch):
    _fake(monkeypatch, dome=_levelled({"base": 17120.0}))
    empty = {**house_raw, "outlines": []}
    params = {"levels": {"EGL": 0.0, "Slab top": 300.0}}
    model, _ = special.apply(empty, params, _general(empty, params))
    assert model["levels"]["Slab top"] == 300.0 and model["levels"]["Base"] == 17120.0


def test_a_special_without_levels_leaves_the_levels_alone(house_raw, monkeypatch):
    _fake(monkeypatch, dome=_levelled({}))
    empty = {**house_raw, "outlines": []}
    before = el.build(empty, {}, {"roofs": []}, [], set())[0]["levels"]
    model, _ = special.apply(empty, {}, _general(empty, {}))
    assert model["levels"] == before and "Roof eave" in before


# ---------- dome_glazing ----------

def test_dome_claims_the_glass_and_general_keeps_the_rest(dome_raw):
    c = dg.claims(dome_raw, {}, {})
    glass = {o["id"] for o in dome_raw["outlines"] if o["layer"] in ("GLASS", "-glass")}
    assert set(c["ids"]) == glass and "20 glass panes" in c["why"] and "section" in c["why"]
    model, contents = special.apply(dome_raw, {}, _general(dome_raw, {}))
    assert "dome_glazing" in model["special"]
    assert {r["layer"] for r in contents["unassigned"]} == {"0_STEEL"}


def test_dome_needs_enough_panes_unless_named(dome_raw):
    few = {**dome_raw, "outlines": [o for o in dome_raw["outlines"]
                                    if o["layer"] != "GLASS" or o["id"] in ("O1", "O2", "O3")]}
    assert dg.claims(few, {}, {}) is None
    assert dg.claims(few, {}, {"specials": ["dome_glazing"]})["ids"]
    assert dg.claims({**dome_raw, "outlines": []}, {}, {}) is None


def test_yugee_parity_on_the_made_up_dome(dome_raw):
    drawn = {"layout": "drawing"}                                      # the old skylight kept the drawn panes
    model, contents = special.apply(dome_raw, drawn, _general(dome_raw, drawn))
    part = model["special"]["dome_glazing"]
    assert part["levels"] == {"base": 1000.0, "curb_top": 1500.0, "spring": 2000.0, "crown": 3000.0}
    assert len(part["glazing"]) == 20 and part["centre"] == [0.0, 0.0]
    assert model["origin_in_drawing"] == list(sh.PLAN_CENTRE)
    assert len(model["walls"]) == 8                                    # curb ring and glass band
    assert dg.part_z(part, 0, 0) == pytest.approx(3000) and dg.part_z(part, 2000, 0) == pytest.approx(2000)
    assert dg.verify(dome_raw, model, part, drawn)["problems"] == []
    assert contents["specials"]["dome_glazing"]["problems"] == []


def test_dome_beside_a_house_moves_into_the_house_frame(dome_raw):
    import copy
    raw = copy.deepcopy(dome_raw)
    raw["outlines"].append({"id": "H1", "layer": "PLANTER", "kind": "lwpolyline", "closed": True, "entity": -1,
                            "pts": gh.rect(600, 0, 1000, 1000)})
    params = {"layer_roles": {"PLANTER": "solid"}, "layout": "drawing"}
    model, _ = special.apply(raw, params, _general(raw, params))
    part = model["special"]["dome_glazing"]
    ox, oy = model["origin_in_drawing"]
    assert [ox, oy] == [0.0, 0.0]
    assert part["centre"] == [sh.PLAN_CENTRE[0] - ox, sh.PLAN_CENTRE[1] - oy]
    assert dg.part_z(part, part["centre"][0], part["centre"][1]) == pytest.approx(3000)
    assert dg.verify(raw, model, part, params)["problems"] == []


def test_dome_gate_scene_and_render(dome_raw, tmp_path):
    model, _ = special.apply(dome_raw, {}, _general(dome_raw, {}))
    part = model["special"]["dome_glazing"]
    g = dg.gate(model, part)
    assert g["metrics"]["panes"] == 8 and g["tables"][0]["title"] == "Dome levels (mm)"   # trapezium layout
    meshes = dg.scene(model, part)
    assert len(meshes) == 8 and all(m.is_volume or len(m.faces) for _, m, _ in meshes)
    top = max(m.bounds[1][1] for _, m, _ in meshes)                   # glTF Y-up: height is y, in m
    assert top == pytest.approx(3.0, abs=0.2)
    assert dg.render(model, part, tmp_path / "read_dome.png")["panes"] == 8
    assert (tmp_path / "read_dome.png").stat().st_size > 5000


def test_dome_problems():
    assert dg.problems({"glazing": [], "surface": None}) == [
        "dome_glazing: the drawing gave no glass panes: check glass_layers and plan_box",
        "dome_glazing: no dome profile: no section as wide as the plan, or no LEVEL labels"]


# What the skylight model type (removed) gave on the real Yugee sheet, measured 2026-12-09.
SKYLIGHT_YUGEE = {"panes": 162, "glass_m2": 718.37, "rise_mm": 5542.1, "oculus_radius": 2760.8,
                  "size": [27612.5, 27612.6],
                  "levels": {"base": 17120.0, "curb_top": 17898.0, "spring": 19379.3, "crown": 24921.4}}


@pytest.mark.timeout(900)
def test_yugee_parity(yugee_dxf_available):
    """General + dome_glazing on the real Yugee sheet gives what skylight gave."""
    want = SKYLIGHT_YUGEE
    raw = read.read_drawing(yugee_dxf_available)
    drawn = {"layout": "drawing"}                                      # the old skylight kept the drawn panes
    model, contents = special.apply(raw, drawn, _general(raw, drawn))
    part = model["special"]["dome_glazing"]
    assert len(part["glazing"]) == want["panes"]
    assert part["glass_m2"] == pytest.approx(want["glass_m2"], rel=0.01)
    assert part["rise_mm"] == pytest.approx(want["rise_mm"], abs=10)
    assert part["oculus"]["radius"] == pytest.approx(want["oculus_radius"], abs=10)
    assert part["size"] == pytest.approx(want["size"], abs=10)
    for k, v in want["levels"].items():
        assert part["levels"][k] == pytest.approx(v, abs=10)
    assert dg.verify(raw, model, part, drawn)["problems"] == []


def test_a_claim_with_no_ids_claims_nothing(house_raw, monkeypatch):
    _fake(monkeypatch, empty=special.Special(name="empty", title="E", claims=lambda *_: {"ids": [], "why": "x"},
                                             build=lambda *_: {"built": True}))
    model, contents = special.apply(house_raw, {}, _general(house_raw, {}))
    assert "empty" not in model["special"] and contents["specials"] == {}
