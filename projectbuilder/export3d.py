"""model.json (and imported BIPV panels) -> a trimesh scene -> model.glb (Blender, the viewer), model.obj and
model.dae (SketchUp). export_all asks the model's type for the scene; model_scene below is walls_roofs'.

Geometry follows what the Revit build makes from the same model: walls and glass are boxes along their centre
line from base to top, slabs are the outline 150 mm thick under the slab top, roofs are the outline lifted onto
the roof plane (underside from arch_model.roof_underside, plus the thickness), panels are their four corners
pushed out by their thickness. Units mm -> m, and Z-up (drawing) -> Y-up (glTF): (x, y, z) -> (x, z, -y).
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import trimesh
from shapely.geometry import Polygon

from projectbuilder.steps import ROOT  # noqa: F401  (puts tools/ on sys.path for arch_model)

SLAB_MM = 150.0
COLORS = {"wall": (236, 230, 218, 255), "glass": (150, 195, 225, 160), "stone": (160, 150, 130, 255),
          "roof": (88, 92, 98, 255), "slab": (200, 200, 200, 255), "panel": (30, 45, 90, 255)}
PANEL_COLORS = {"roof_tiles": (30, 45, 90, 255), "spandrel": (60, 40, 110, 255), "facade": (40, 70, 120, 255),
                "railing": (70, 110, 140, 255), "floor": (50, 60, 70, 255), "fins": (120, 60, 40, 255),
                "louvers": (140, 90, 30, 255)}


def to_scene(pts) -> np.ndarray:
    p = np.asarray(pts, dtype=float).reshape(-1, 3) / 1000.0
    return np.column_stack([p[:, 0], p[:, 2], -p[:, 1]])


def _paint(mesh: trimesh.Trimesh, rgba) -> trimesh.Trimesh:
    mesh.visual = trimesh.visual.ColorVisuals(mesh, face_colors=np.tile(rgba, (len(mesh.faces), 1)))
    return mesh


def _hull(pts_mm) -> trimesh.Trimesh:
    return trimesh.convex.convex_hull(to_scene(pts_mm))


def wall_mesh(w: dict) -> trimesh.Trimesh:
    (x1, y1), (x2, y2) = w["start"], w["end"]
    L = math.hypot(x2 - x1, y2 - y1) or 1.0
    nx, ny = -(y2 - y1) / L * w["thickness"] / 2, (x2 - x1) / L * w["thickness"] / 2
    ring = [(x1 + nx, y1 + ny), (x2 + nx, y2 + ny), (x2 - nx, y2 - ny), (x1 - nx, y1 - ny)]
    return _hull([(x, y, z) for z in (w["base"], w["top"]) for x, y in ring])


def _prism(outline, z_of) -> trimesh.Trimesh:
    """Outline extruded 1 unit, then each vertex's height set by z_of(x, y, h) with h 0 (bottom) or 1 (top)."""
    poly = Polygon(outline)
    if not poly.exterior.is_ccw:
        poly = Polygon(list(poly.exterior.coords)[::-1])
    m = trimesh.creation.extrude_polygon(poly, 1.0)
    v = np.array(m.vertices)
    v[:, 2] = [z_of(x, y, h) for x, y, h in v]
    return trimesh.Trimesh(vertices=to_scene(v), faces=m.faces, process=False)


def slab_mesh(f: dict) -> trimesh.Trimesh:
    return _prism(f["outline"], lambda x, y, h: f["top"] - SLAB_MM * (1 - h))


def roof_mesh(r: dict) -> trimesh.Trimesh:
    import arch_model as am
    return _prism(r["outline"], lambda x, y, h: am.roof_underside(r, (x, y)) + r["thickness"] * h)


def panel_mesh(p: dict) -> trimesh.Trimesh:
    c = np.asarray(p["corners"], dtype=float)
    n = np.cross(c[1] - c[0], c[3] - c[0])
    n = n / (np.linalg.norm(n) or 1.0)
    return _hull(np.vstack([c, c + n * p["thickness"]]))


def model_scene(model: dict, panels=()) -> trimesh.Scene:
    sc = trimesh.Scene()
    for i, w in enumerate(model.get("walls", [])):
        sc.add_geometry(_paint(wall_mesh(w), COLORS[w["kind"]]), node_name=f"{w['kind']}_{i}",
                        geom_name=f"{w['kind']}_{i}")
    for f in model.get("floors", []):
        sc.add_geometry(_paint(slab_mesh(f), COLORS["slab"]), node_name=f"slab_{f['id']}",
                        geom_name=f"slab_{f['id']}")
    for r in model.get("roofs", []):
        sc.add_geometry(_paint(roof_mesh(r), COLORS["roof"]), node_name=f"roof_{r['id']}",
                        geom_name=f"roof_{r['id']}")
    for p in panels:
        sc.add_geometry(_paint(panel_mesh(p), PANEL_COLORS.get(p.get("kind"), COLORS["panel"])),
                        node_name=f"panel_{p['id']}", geom_name=f"panel_{p['id']}")
    return sc


def export_all(model: dict, panels, out_dir: Path) -> dict[str, Path]:
    """The model's type draws the scene (walls_roofs: model_scene above); the three files are written here."""
    from projectbuilder import modeltypes
    return write_scene(modeltypes.for_model(model).scene(model, panels), out_dir)


def write_scene(sc: trimesh.Scene, out_dir: Path) -> dict[str, Path]:
    from trimesh.exchange.dae import export_collada
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {"glb": out_dir / "model.glb", "obj": out_dir / "model.obj", "dae": out_dir / "model.dae"}
    files["glb"].write_bytes(sc.export(file_type="glb"))
    obj = sc.export(file_type="obj")
    files["obj"].write_bytes(obj.encode("utf-8") if isinstance(obj, str) else obj)
    files["dae"].write_bytes(export_collada(list(sc.dump())))
    return files
