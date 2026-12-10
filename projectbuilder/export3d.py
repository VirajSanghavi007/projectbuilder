"""model.json (and imported BIPV panels) -> a trimesh scene -> model.glb (Blender, the viewer), model.obj and
model.dae (SketchUp). One scene for every project: General's walls, slabs, roofs and solids, then each Specialised
module's part (its own scene hook), then the panels. write_meshes saves the solids and special parts as triangles
(mm, Z-up, model frame) for the Revit build, which makes them DirectShapes.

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


def _prism(outline, z_of, holes=()) -> trimesh.Trimesh:
    """Outline (with holes) extruded 1 unit, then each vertex's height set by z_of(x, y, h) with h 0 (bottom) or
    1 (top)."""
    from shapely.geometry.polygon import orient
    poly = orient(Polygon(outline, [list(h) for h in holes or ()]), 1.0)
    m = trimesh.creation.extrude_polygon(poly, 1.0)
    v = np.array(m.vertices)
    v[:, 2] = [z_of(x, y, h) for x, y, h in v]
    return trimesh.Trimesh(vertices=to_scene(v), faces=m.faces, process=False)


def slab_mesh(f: dict) -> trimesh.Trimesh:
    return _prism(f["outline"], lambda x, y, h: f["top"] - SLAB_MM * (1 - h))


def roof_mesh(r: dict) -> trimesh.Trimesh:
    import arch_model as am
    return _prism(r["outline"], lambda x, y, h: am.roof_underside(r, (x, y)) + r["thickness"] * h)


def solid_mesh(s: dict) -> trimesh.Trimesh:
    return _prism(s["outline"], lambda x, y, h: s["base"] + (s["top"] - s["base"]) * h, s.get("holes") or ())


SOLID_COLOR = (205, 200, 190, 255)


def special_meshes(model: dict) -> list:
    """[(node name, mesh, rgba, module name)] of every Specialised part in the model. A part whose module is no
    longer installed is skipped."""
    from projectbuilder import special
    out = []
    for name, part in (model.get("special") or {}).items():
        s = special.specials().get(name)
        if s is None:
            continue
        out += [(n, m, c, name) for n, m, c in s.scene(model, part)]
    return out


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
    for so in model.get("solids", []):
        sc.add_geometry(_paint(solid_mesh(so), SOLID_COLOR), node_name=f"solid_{so['id']}",
                        geom_name=f"solid_{so['id']}")
    for n, m, c, _ in special_meshes(model):
        sc.add_geometry(_paint(m, c), node_name=n, geom_name=n)
    for p in panels:
        sc.add_geometry(_paint(panel_mesh(p), PANEL_COLORS.get(p.get("kind"), COLORS["panel"])),
                        node_name=f"panel_{p['id']}", geom_name=f"panel_{p['id']}")
    return sc


def export_all(model: dict, panels, out_dir: Path) -> dict[str, Path]:
    return write_scene(model_scene(model, panels), out_dir)


def _mm_z_up(mesh: trimesh.Trimesh) -> list:
    v = np.asarray(mesh.vertices, dtype=float) * 1000.0         # (x, z, -y) m -> (x, y, z) mm
    return np.column_stack([v[:, 0], -v[:, 2], v[:, 1]]).round(2).tolist()


def coplanar_polys(vertices, faces, flat: float = 0.5) -> list[list[int]]:
    """The mesh's faces as polygons: triangles that share an edge and lie in one plane (within `flat`, in the
    vertices' units) merge into one polygon along their joint outline, keeping the triangles' winding, with points
    on a straight edge dropped. Revit then shows a flat dome pane as one trapezium, not two triangles. A group whose
    outline is not one loop (a face with a hole) stays triangles."""
    V = np.asarray(vertices, dtype=float)
    F = [list(map(int, f)) for f in faces]
    if not F:
        return []
    T = V[np.array(F)]
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    ln = np.linalg.norm(n, axis=1)
    unit = np.divide(n, ln[:, None], out=np.zeros_like(n), where=ln[:, None] > 0)
    parent = list(range(len(F)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    by_edge = {}
    for i, f in enumerate(F):
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            by_edge.setdefault((min(a, b), max(a, b)), []).append(i)
    for fs in by_edge.values():
        for i in fs[1:]:
            j = fs[0]
            if ln[i] > 0 and ln[j] > 0 and float(unit[i] @ unit[j]) > 1 - 1e-6:
                parent[root(i)] = root(j)
    groups = {}
    for i in range(len(F)):
        groups.setdefault(root(i), []).append(i)
    out = []
    for g in groups.values():   # in order of their first face
        loop = _outline(F, g)
        if loop is not None:
            P = V[loop]
            if np.abs((P - P[0]) @ unit[g[0]]).max() > flat:
                loop = None
        if loop is None:
            out += [F[i] for i in g]
            continue
        keep = []
        for k, j in enumerate(loop):
            a, b = V[loop[k - 1]] - V[j], V[loop[(k + 1) % len(loop)]] - V[j]
            if np.linalg.norm(np.cross(a, b)) > 1e-9 * np.linalg.norm(a) * np.linalg.norm(b):
                keep.append(j)
        out.append(keep if len(keep) >= 3 else loop)
    return out


def _outline(F, group) -> list[int] | None:
    """The one boundary loop of a group of triangles (directed like the triangles), or None if it is not one."""
    edges = {(f[a], f[(a + 1) % 3]) for f in (F[i] for i in group) for a in range(3)}
    nxt = {}
    for a, b in edges:
        if (b, a) not in edges:
            nxt[a] = b
    if not nxt:
        return None
    start = next(iter(nxt))
    loop, cur = [start], nxt[start]
    while cur != start:
        if cur not in nxt or len(loop) > len(nxt):
            return None
        loop.append(cur)
        cur = nxt[cur]
    return loop if len(loop) == len(nxt) else None


def write_meshes(model: dict, path: Path) -> Path:
    """meshes.json: {"meshes": [{"name", "category": solid | <special module>, "vertices", "faces", "polys"}]} for
    the shapes Revit has no native element for. "polys" are the flat faces as polygons (coplanar_polys), which the
    Revit build uses, so a pane is one trapezium there."""
    import json
    meshes = [{"name": f"solid_{so['id']}", "category": "solid", "mesh": solid_mesh(so)}
              for so in model.get("solids", [])]
    meshes += [{"name": n, "category": mod, "mesh": m} for n, m, _, mod in special_meshes(model)]
    out = {"meshes": []}
    for d in meshes:
        v, f = _mm_z_up(d["mesh"]), np.asarray(d["mesh"].faces).tolist()
        out["meshes"].append({"name": d["name"], "category": d["category"], "vertices": v, "faces": f,
                              "polys": coplanar_polys(v, f)})
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out), encoding="utf-8")
    return path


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
