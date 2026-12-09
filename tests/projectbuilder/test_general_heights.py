"""General engine, part 2: base and top heights of solid layers."""

import pytest

import general_helpers as gh
from projectbuilder.general import heights as hg
from projectbuilder.general import read


def _raw(tmp_path, **kw):
    raw = read.read_drawing(gh.make_dxf(tmp_path / "g.dxf", **kw))
    raw["outlines"] = [o for o in raw["outlines"] if o["layer"] != "TITLE-BORDER"]
    return raw


LAYERS = ["WALLS", "ROOF", "SLAB", "PLANTER"]


def test_heights_from_section(tmp_path):
    got = hg.heights(_raw(tmp_path), LAYERS, {})
    assert got["WALLS"] == {"base": 0.0, "top": 3000.0, "source": "section"}
    assert got["ROOF"] == {"base": 3000.0, "top": 4800.0, "source": "section"}


def test_section_extent_is_per_layer(tmp_path):
    got = hg.heights(_raw(tmp_path), LAYERS, {})
    assert got["PLANTER"] == {"base": 0.0, "top": 3000.0, "source": "labels"}
    assert got["SLAB"]["source"] == "labels"


def test_heights_param_wins_and_fills_the_other_key(tmp_path):
    got = hg.heights(_raw(tmp_path), LAYERS, {"layer_heights": {"WALLS": {"top": 2700}, "PLANTER": {"base": 0,
                                                                                                   "top": 600}}})
    assert got["WALLS"] == {"base": 0.0, "top": 2700.0, "source": "param"}
    assert got["PLANTER"] == {"base": 0.0, "top": 600.0, "source": "param"}


def test_heights_from_labels_without_section(tmp_path):
    got = hg.heights(_raw(tmp_path, section=False), LAYERS, {})
    assert {k: v["source"] for k, v in got.items()} == dict.fromkeys(LAYERS, "labels")
    assert got["WALLS"]["base"] == 0.0 and got["WALLS"]["top"] == 3000.0


def test_heights_default_when_no_labels(tmp_path):
    got = hg.heights(_raw(tmp_path, labels=False), LAYERS, {})
    assert got == dict.fromkeys(LAYERS, {"base": 0.0, "top": hg.DEFAULT_HEIGHT_MM, "source": "default"})


def test_one_label_gives_a_base_and_the_default_height():
    raw = {"outlines": [], "levels": [[500.0, 0, 600]]}
    assert hg.heights(raw, ["A"], {}) == {"A": {"base": 500.0, "top": 500.0 + hg.DEFAULT_HEIGHT_MM,
                                                "source": "labels"}}


def test_negative_labels_are_below_the_base():
    raw = {"outlines": [], "levels": [[-450.0, 0, 0], [0.0, 0, 450], [2800.0, 0, 3250]]}
    assert hg.heights(raw, ["A"], {})["A"] == {"base": 0.0, "top": 2800.0, "source": "labels"}


def test_a_param_top_below_the_base_is_kept_for_verify_to_flag():
    raw = {"outlines": [], "levels": []}
    got = hg.heights(raw, ["A"], {"layer_heights": {"A": {"base": 500, "top": 100}}})
    assert got["A"] == {"base": 500.0, "top": 100.0, "source": "param"}


def test_check_layer_heights():
    assert hg.check_layer_heights({"A": {"base": 0, "top": 100}, "B": {"top": 3}}) is None
    for bad in ({"A": {"bottom": 0}}, {"A": {"top": "x"}}, {"A": 5}, [1], {"A": {"top": True}}):
        assert hg.check_layer_heights(bad), bad


@pytest.mark.parametrize("plan_box,src", [(None, "section"), ([-1000, -1000, 15000, 10000], "section")])
def test_plan_box_keeps_the_section_a_section(tmp_path, plan_box, src):
    got = hg.heights(_raw(tmp_path), ["WALLS"], {"plan_box": plan_box})
    assert got["WALLS"]["source"] == src
