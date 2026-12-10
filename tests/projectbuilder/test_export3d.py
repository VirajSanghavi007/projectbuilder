"""export3d: model.json (+ panels) -> trimesh scene -> .glb, .obj, .dae."""

import json
import math
from pathlib import Path

import numpy as np
import pytest
import trimesh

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


# ---------- General: solids, holes, special parts, meshes.json for Revit ----------

RING = {"id": "S1", "layer": "WALLS", "outline": [[0, 0], [10000, 0], [10000, 8000], [0, 8000]],
        "holes": [[[200, 200], [9800, 200], [9800, 7800], [200, 7800]]], "base": 0.0, "top": 1000.0}


def test_prism_with_hole_volume():
    m = export3d._prism(RING["outline"], lambda x, y, h: 1000.0 * h, holes=RING["holes"])
    assert m.volume == pytest.approx((10 * 8 - 9.6 * 7.6) * 1.0, rel=1e-6)


def test_solid_mesh_heights():
    m = export3d.solid_mesh({**RING, "base": 500.0, "top": 2500.0})
    assert m.bounds[0][1] == pytest.approx(0.5) and m.bounds[1][1] == pytest.approx(2.5)


def test_scene_has_solids_and_special_nodes(monkeypatch):
    from projectbuilder import special
    import trimesh
    box = trimesh.creation.box((1, 1, 1))
    monkeypatch.setattr(special, "_SPECIALS", {"pond": special.Special(
        name="pond", title="Pond", claims=lambda *_: None, build=lambda *_: {},
        scene=lambda model, part: [("pond_1", box, (0, 0, 255, 255))])})
    model = {"walls": [], "roofs": [], "floors": [], "solids": [RING], "special": {"pond": {"x": 1}}}
    sc = export3d.model_scene(model)
    assert set(sc.geometry) == {"solid_S1", "pond_1"}


def test_scene_skips_a_special_that_is_no_longer_installed(monkeypatch):
    from projectbuilder import special
    monkeypatch.setattr(special, "_SPECIALS", {"other": None})
    sc = export3d.model_scene({"walls": [], "roofs": [], "floors": [], "special": {"gone": {}}})
    assert len(sc.geometry) == 0


def test_meshes_json_matches_the_scene_in_mm_z_up(tmp_path, monkeypatch):
    model = {"walls": [], "roofs": [], "floors": [], "solids": [RING], "special": {}}
    out = export3d.write_meshes(model, tmp_path / "meshes.json")
    data = json.loads(out.read_text())
    (m,) = data["meshes"]
    assert m["name"] == "solid_S1" and m["category"] == "solid"
    zs = [v[2] for v in m["vertices"]]
    assert min(zs) == pytest.approx(0) and max(zs) == pytest.approx(1000)
    assert max(v[0] for v in m["vertices"]) == pytest.approx(10000)
    assert len(m["faces"]) == len(export3d.solid_mesh(RING).faces)


# ---------- flat faces as polygons (Revit shows a pane as one trapezium, not two triangles) ----------

def _box(lo, hi):
    m = trimesh.creation.box(bounds=[lo, hi])
    return m.vertices.tolist(), m.faces.tolist()


def test_coplanar_polys_turn_a_box_into_six_quads():
    v, f = _box([0, 0, 0], [2, 3, 4])
    polys = export3d.coplanar_polys(v, f)
    assert len(polys) == 6 and all(len(p) == 4 for p in polys)
    assert sorted(i for p in polys for i in p) == sorted([i for i in range(8)] * 3)


def test_coplanar_polys_keep_the_winding_of_the_triangles():
    v, f = _box([0, 0, 0], [1, 1, 1])
    V = np.array(v, dtype=float)
    tri_n = {tuple(np.round(trimesh.triangles.normals(V[np.array(f)])[0][i], 6)) for i in range(len(f))}
    for p in export3d.coplanar_polys(v, f):
        n = np.cross(V[p[1]] - V[p[0]], V[p[2]] - V[p[1]])
        assert tuple(np.round(n / np.linalg.norm(n), 6)) in tri_n


def test_coplanar_polys_trapezium_pane():
    # one flat trapezium slab, as the dome writes a pane: top and bottom are one polygon each
    top = [[0, 0, 10], [4, 0, 10], [3, 1, 10], [1, 1, 10]]
    v = top + [[x, y, 0] for x, y, _ in top]
    f = [[0, 1, 2], [0, 2, 3], [4, 6, 5], [4, 7, 6],
         [0, 4, 5], [0, 5, 1], [1, 5, 6], [1, 6, 2], [2, 6, 7], [2, 7, 3], [3, 7, 4], [3, 4, 0]]
    polys = export3d.coplanar_polys(v, f)
    assert sorted(len(p) for p in polys) == [4] * 6
    assert sorted(sorted(p) for p in polys)[0] == [0, 1, 2, 3]


def test_coplanar_polys_leave_a_bent_pair_as_triangles():
    v = [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 1]]
    f = [[0, 1, 2], [0, 2, 3]]
    assert sorted(map(sorted, export3d.coplanar_polys(v, f))) == [[0, 1, 2], [0, 2, 3]]


def test_coplanar_polys_drop_points_on_a_straight_edge():
    v = [[0, 0, 0], [1, 0, 0], [2, 0, 0], [2, 1, 0], [0, 1, 0]]
    f = [[0, 1, 4], [1, 3, 4], [1, 2, 3]]
    (p,) = export3d.coplanar_polys(v, f)
    assert sorted(p) == [0, 2, 3, 4]


def test_coplanar_polys_ring_face_stays_triangles():
    # a face with a hole has two boundary loops: it cannot be one polygon, so its triangles stay
    polys = export3d.coplanar_polys(export3d.solid_mesh(RING).vertices.tolist(),
                                    export3d.solid_mesh(RING).faces.tolist())
    assert all(len(p) >= 3 for p in polys) and any(len(p) == 3 for p in polys)


def test_meshes_json_has_polys(tmp_path):
    model = {"walls": [], "roofs": [], "floors": [], "solids": [RING], "special": {}}
    (m,) = json.loads(export3d.write_meshes(model, tmp_path / "meshes.json").read_text())["meshes"]
    assert m["polys"] == export3d.coplanar_polys(m["vertices"], m["faces"])


def test_coplanar_polys_keep_a_nearly_flat_pair_that_is_bent_beyond_tolerance():
    # 10 m square, one corner 5 mm up: the normals differ by under 0.1 degree, but the corner sits 2.5 mm off
    # the plane of the other triangle, more than flat=0.5: a polygon there would not be flat in Revit
    v = [[0, 0, 0], [10000, 0, 0], [10000, 10000, 5], [0, 10000, 0]]
    f = [[0, 1, 2], [0, 2, 3]]
    assert sorted(map(sorted, export3d.coplanar_polys(v, f))) == [[0, 1, 2], [0, 2, 3]]
    assert len(export3d.coplanar_polys(v, f, flat=10)) == 1
