"""export3d: model.json (+ panels) -> trimesh scene -> .glb, .obj, .dae."""

import json
import math
from pathlib import Path

import numpy as np
import pytest

from projectbuilder import export3d

ROOT = Path(__file__).resolve().parents[2]


def small_model():
    return {
        "units": "mm", "origin_in_drawing": [0, 0],
        "levels": {"EGL": 0.0, "Slab top": 275.0, "Lintel": 2825.0, "Roof eave": 3900.0},
        "walls": [
            {"kind": "wall", "thickness": 200, "start": [0, 0], "end": [5000, 0], "base": 0.0, "top": 3000.0,
             "attach_roof": None, "outside": "right"},
            {"kind": "glass", "thickness": 20, "start": [0, 3000], "end": [2000, 3000], "base": 375.0,
             "top": 2825.0, "attach_roof": None, "outside": None},
        ],
        "roofs": [{"id": "R1", "outline": [[0, 0], [6000, 0], [6000, 4000], [0, 4000]], "pitch_deg": 8.0,
                   "eave_edge": 0, "eave_mm": 3900.0, "thickness": 150.0}],
        "floors": [{"id": "F-R1", "top": 275.0, "outline": [[0, 0], [5000, 0], [5000, 3000], [0, 3000]]}],
    }


PANEL = {"id": "T1", "kind": "roof_tiles", "surface": "roof:R1",
         "corners": [[1000, 1000, 4200], [2200, 1000, 4200], [2200, 1420, 4259], [1000, 1420, 4259]],
         "thickness": 9.0, "watt": 100}


def test_scene_has_node_per_wall_roof_panel():
    sc = export3d.model_scene(small_model(), [PANEL])
    names = set(sc.graph.nodes_geometry)
    assert {"wall_0", "glass_1", "roof_R1", "slab_F-R1", "panel_T1"} <= names


def test_scene_units_metres_and_y_up():
    sc = export3d.model_scene(small_model(), [])
    g = sc.geometry[sc.graph["wall_0"][1]]
    lo, hi = g.bounds
    assert hi[1] == pytest.approx(3.0, abs=1e-6)        # wall top 3000 mm -> 3 m, on +Y
    assert lo[1] == pytest.approx(0.0, abs=1e-6)
    assert hi[0] - lo[0] == pytest.approx(5.0, abs=1e-6)  # 5000 mm long along x
    assert hi[2] - lo[2] == pytest.approx(0.2, abs=1e-6)  # 200 thick, drawing y -> -Z


def test_roof_top_follows_pitch():
    sc = export3d.model_scene(small_model(), [])
    g = sc.geometry[sc.graph["roof_R1"][1]]
    v = np.asarray(g.vertices)
    # drawing y = -Z. Eave edge 0 runs along y = 0, ridge at y = 4000
    top_at = lambda z: v[np.isclose(v[:, 2], z)][:, 1].max()
    rise = top_at(-4.0) - top_at(0.0)
    assert rise == pytest.approx(math.tan(math.radians(8)) * 4.0, abs=0.001)
    assert top_at(0.0) == pytest.approx((3900 + 150) / 1000, abs=0.001)
    assert v[np.isclose(v[:, 2], 0.0)][:, 1].min() == pytest.approx(3.9, abs=0.001)


def test_slab_is_150_under_top():
    sc = export3d.model_scene(small_model(), [])
    lo, hi = sc.geometry[sc.graph["slab_F-R1"][1]].bounds
    assert hi[1] == pytest.approx(0.275) and lo[1] == pytest.approx(0.125)


def test_panel_box_from_corners_and_thickness():
    sc = export3d.model_scene(small_model(), [PANEL])
    g = sc.geometry[sc.graph["panel_T1"][1]]
    assert g.volume == pytest.approx(1.2 * math.hypot(0.42, 0.059) * 0.009, rel=1e-3)


def test_materials_by_kind():
    sc = export3d.model_scene(small_model(), [PANEL])
    col = lambda n: tuple(sc.geometry[sc.graph[n][1]].visual.main_color[:3])
    assert col("wall_0") != col("roof_R1") != col("panel_T1")
    assert col("glass_1") == tuple(export3d.COLORS["glass"][:3])


def test_export_all_writes_three_files(tmp_path):
    files = export3d.export_all(small_model(), [PANEL], tmp_path)
    assert set(files) == {"glb", "obj", "dae"}
    for p in files.values():
        assert p.is_file() and p.stat().st_size > 100
    import trimesh
    back = trimesh.load(files["glb"])
    assert "panel_T1" in back.graph.nodes_geometry


def test_maitri_model_exports(tmp_path):
    src = ROOT / "data" / "clean" / "maitri_model.json"
    if not src.exists():
        pytest.skip("data/clean/maitri_model.json missing (data/ is not in git)")
    m = json.loads(src.read_text())
    sc = export3d.model_scene(m, [])
    assert sum(n.startswith(("wall_", "glass_", "stone_")) for n in sc.graph.nodes_geometry) == len(m["walls"])
    assert sum(n.startswith("roof_") for n in sc.graph.nodes_geometry) == len(m["roofs"])


def test_wall_along_y_has_its_thickness_and_glass_its_base():
    m = small_model()
    m["walls"].append({"kind": "wall", "thickness": 300, "start": [0, 0], "end": [0, 4000], "base": 0.0,
                       "top": 3000.0, "attach_roof": None, "outside": "left"})
    sc = export3d.model_scene(m, [])
    lo, hi = sc.geometry[sc.graph["wall_2"][1]].bounds
    assert hi[0] - lo[0] == pytest.approx(0.3) and hi[2] - lo[2] == pytest.approx(4.0)
    lo, hi = sc.geometry[sc.graph["glass_1"][1]].bounds
    assert lo[1] == pytest.approx(0.375) and hi[1] == pytest.approx(2.825)
