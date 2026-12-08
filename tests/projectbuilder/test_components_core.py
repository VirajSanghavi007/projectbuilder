"""dynamo/components_core.py: panel -> Revit extrusion profile (plain Python, no Revit)."""

import math

import numpy as np
import pytest

import components_core as cc

TILT = {"id": "T1", "kind": "roof_tiles", "surface": "roof:R1", "watt": 100.0, "thickness": 9.0,
        "corners": [[1000, 1000, 4190.5], [2200, 1000, 4190.5], [2200, 1420, 4249.5], [1000, 1420, 4249.5]]}


def test_profile_is_planar_and_normal_unit():
    loop, n, t = cc.panel_profile(TILT)
    assert len(loop) == 4
    assert np.linalg.norm(n) == pytest.approx(1.0)
    for p in loop:
        assert np.dot(np.subtract(p, loop[0]), n) == pytest.approx(0.0, abs=1e-9)
    assert n[2] > 0.9 and n[1] < 0                # up and down-slope (south)


def test_profile_in_feet():
    loop, n, t = cc.panel_profile(TILT)
    assert loop[0] == pytest.approx((1000 / 304.8, 1000 / 304.8, 4190.5 / 304.8))
    assert t == pytest.approx(9.0 / 304.8)


def test_non_planar_corners_rejected():
    bad = dict(TILT, corners=[[0, 0, 0], [1000, 0, 0], [1000, 1000, 0], [0, 1000, 50]])
    with pytest.raises(ValueError, match="flat"):
        cc.panel_profile(bad)


def test_degenerate_corners_rejected():
    bad = dict(TILT, corners=[[0, 0, 0], [0, 0, 0], [1000, 0, 0], [1000, 0, 0]])
    with pytest.raises(ValueError, match="area"):
        cc.panel_profile(bad)


def test_comment_tag():
    assert cc.comment(TILT) == "BIPV-AUTO roof_tiles 100W roof:R1"
    assert cc.comment(TILT).startswith(cc.TAG)


def test_vertical_panel_normal_horizontal():
    p = dict(TILT, corners=[[0, -100, 2825], [1200, -100, 2825], [1200, -100, 3100], [0, -100, 3100]])
    _, n, _ = cc.panel_profile(p)
    assert n == pytest.approx((0, -1, 0))
