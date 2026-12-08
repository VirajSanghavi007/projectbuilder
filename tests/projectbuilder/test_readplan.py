"""The step 1 'what was read' plan: roofs with ids, pitch and drain arrows, walls, floors (audit fix A4)."""

import json
from pathlib import Path

import pytest

from projectbuilder import readplan

ROOT = Path(__file__).resolve().parents[2]
MODEL = {
    "units": "mm", "levels": {"EGL": 0},
    "walls": [{"kind": "wall", "thickness": 300, "start": [0, 0], "end": [8000, 0], "base": 0, "top": 3000},
              {"kind": "glass", "thickness": 50, "start": [0, 0], "end": [0, 6000], "base": 0, "top": 3000}],
    "roofs": [{"id": "R1", "outline": [[0, 0], [8000, 0], [8000, 6000], [0, 6000]], "pitch_deg": 8.0,
               "eave_edge": 0, "eave_mm": 3900, "thickness": 150}],
    "floors": [{"id": "F-R1", "top": 275, "outline": [[0, 0], [8000, 0], [8000, 6000], [0, 6000]]}],
}


def test_drain_arrow_points_from_the_centre_to_the_eave():
    (x0, y0), (x1, y1) = readplan.drain_arrow(MODEL["roofs"][0])
    assert (x0, y0) == pytest.approx((4000, 3000))
    assert (x1, y1) == pytest.approx((4000, 0))       # eave edge 0 is y = 0: water runs to -y (south)


def test_roof_label_has_id_pitch_and_compass_drain():
    assert readplan.roof_label(MODEL["roofs"][0], north_deg=0) == "R1  8 deg, drains S"
    assert readplan.roof_label(MODEL["roofs"][0], north_deg=90) == "R1  8 deg, drains E"


def test_render_read_writes_a_png_with_every_roof_and_wall(tmp_path):
    out = readplan.render_read(MODEL, tmp_path / "read.png", north_deg=0, missing=["R4 (no pitch)"])
    assert (tmp_path / "read.png").stat().st_size > 5000
    assert out["roofs"] == ["R1  8 deg, drains S"] and out["walls"] == 1 and out["glass"] == 1
    assert out["floors"] == 1 and out["missing"] == ["R4 (no pitch)"]


def test_render_read_of_an_empty_model_still_writes_a_png(tmp_path):
    out = readplan.render_read({"walls": [], "roofs": [], "floors": []}, tmp_path / "read.png")
    assert (tmp_path / "read.png").is_file() and out["roofs"] == [] and out["walls"] == 0


def test_render_read_on_the_maitri_model_smoke(tmp_path):
    m = json.loads((ROOT / "data" / "clean" / "maitri_model.json").read_text())
    out = readplan.render_read(m, tmp_path / "read.png")
    assert len(out["roofs"]) == 4 and out["walls"] + out["glass"] + out.get("stone", 0) == 137


@pytest.mark.parametrize("dx,dy,name", [(0, 1, "N"), (1, 1.6, "NE"), (1, 0, "E"), (1, -2, "SE"), (-1, 0.4, "W"),
                                        (-1, 1.5, "NW"), (0.3, 1, "N")])
def test_compass_rounds_to_the_nearest_of_eight(dx, dy, name):
    assert readplan.compass(dx, dy) == name


def test_centroid_of_a_flat_outline_is_the_vertex_mean():
    assert readplan._centroid([[0, 0], [10, 0], [20, 0]]) == pytest.approx((10, 0))
    assert readplan._centroid([[0, 0], [4, 0], [4, 2], [0, 2]]) == pytest.approx((2, 1))


def test_centroid_is_the_area_centre_not_the_vertex_mean():
    # an extra vertex on the bottom edge pulls the vertex mean down to y = 0.8; the area centre stays at y = 1
    assert readplan._centroid([[0, 0], [2, 0], [4, 0], [4, 2], [0, 2]]) == pytest.approx((2, 1))
