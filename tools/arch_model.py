"""Turn the Maitri architectural drawing into a simple 3D model description for Revit.

Reads the ground floor plan of the architectural DWG/DXF (wall hatches, glass and stone outlines)
and the cleaned roofs (data/clean/roofs.json), and writes model.json with:
  * walls: straight pieces (centre line start/end, thickness, kind wall | glass | stone)
  * roofs: outline, pitch, the eave (low) edge index and the low-edge height
  * levels and an offset that moves the model near the Revit origin
All lengths in millimetres, in the model frame (ground plan coordinates minus `origin`).

    python tools/arch_model.py "<Maitri>.dxf" data/clean/roofs.json model.json

Heights come from the sections of the drawing (EGL 0, slab top +275, lintel +2825, roof eave +3900).
Each floor slab takes the "SLAB LVL" written inside it on the ground plan (default +275).
A stone outline that a wall hatch already covers is dropped (the drawing hatches one strip on both layers).
Slope directions come from sections A, D and K (see SLOPE_DOWN below).
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path

from shapely.affinity import rotate, translate
from shapely.geometry import Point, Polygon, box

# Ground plan region of the drawing (the "LW" and "RW" building blocks sit here).
GROUND_BOX = (-160000.0, 186000.0, -105000.0, 222000.0)
WALL_LAYER = "A-wall-full"
GLASS_LAYER = "A-Glass"
STONE_LAYER = "A-Stone"

# sample roof.dwg -> arch roof plan, then roof plan -> ground plan (frames sit side by side)
SAMPLE_TO_ROOFPLAN = (-72567.7, 152714.0)
ROOFPLAN_TO_GROUND = (-143770.0, 0.0)
ORIGIN = (-140000.0, 205000.0)

LEVELS = {"EGL": 0.0, "Slab top": 275.0, "Lintel": 2825.0, "Roof eave": 3900.0}
EAVE_MM = 3900.0
ROOF_THICK_MM = 150.0
WALL_TOP_MM = 3100.0        # walls not under a sloped roof
STONE_TOP_MM = 1200.0
FLOOR_INSET_MM = 600.0      # roof overhang beyond the walls, taken off for the floor slab
GLASS_BASE_MM = 375.0
GLASS_TOP_MM = 2825.0
# The side each roof drains to, read from the sections (compass label of the eave edge).
SLOPE_DOWN = {"R1": "S", "R2": "E", "R3": "N", "R5": "S"}

SLAB_LABEL_RE = re.compile(r"SLAB\s*LVL\s*([+-]?\d+)", re.I)
COVERED_FRAC = 0.9          # a stone piece this much inside wall hatches is the same wall drawn twice

MIN_THICK_MM = 80.0
MIN_LEN_MM = 300.0
SNAP_MM = 15.0
CLOSE_MM = 600.0            # gaps up to 2x this (doors, openings) are closed when finding the footprint
PROBE_MM = 200.0            # how far past the wall face the outside test looks


# ---------- geometry ----------

def main_angle(poly: Polygon) -> float:
    """Angle (degrees) of the longest side of the polygon's minimum rotated rectangle."""
    pts = list(poly.minimum_rotated_rectangle.exterior.coords)
    best, ang = -1.0, 0.0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        d = math.hypot(x1 - x0, y1 - y0)
        if d > best:
            best, ang = d, math.degrees(math.atan2(y1 - y0, x1 - x0))
    return ((ang + 45.0) % 90.0) - 45.0     # fold into [-45, 45)


def _snap(values, tol=SNAP_MM):
    out = []
    for v in sorted(values):
        if not out or v - out[-1] > tol:
            out.append(v)
    return out


def _runs(cells, nx, ny, transpose=False):
    """Greedy rectangles from a boolean grid: runs along one axis, merged across the other."""
    a, b = (ny, nx) if transpose else (nx, ny)
    get = (lambda i, j: cells[j][i]) if not transpose else (lambda i, j: cells[i][j])
    open_runs, done = {}, []
    for j in range(b):
        row, i = [], 0
        while i < a:
            if get(i, j):
                k = i
                while k + 1 < a and get(k + 1, j):
                    k += 1
                row.append((i, k))
                i = k + 1
            else:
                i += 1
        nxt = {}
        for r in row:
            if r in open_runs:
                nxt[r] = open_runs.pop(r)
            else:
                nxt[r] = j
        for r, j0 in open_runs.items():
            done.append((r[0], r[1], j0, j - 1))
        open_runs = nxt
    for r, j0 in open_runs.items():
        done.append((r[0], r[1], j0, b - 1))
    if transpose:
        return [(j0, j1, i0, i1) for (i0, i1, j0, j1) in done]
    return done


def rectangles(poly: Polygon, snap=SNAP_MM) -> list[Polygon]:
    """Split a (rotated) rectilinear polygon into few rectangles, in the original frame."""
    ang = main_angle(poly)
    p = rotate(poly, -ang, origin=(0, 0)).buffer(0)
    corners = list(p.exterior.coords) + [c for h in p.interiors for c in h.coords]    # a hole's edges cut too
    xs = _snap([c[0] for c in corners], snap)
    ys = _snap([c[1] for c in corners], snap)
    if len(xs) < 2 or len(ys) < 2:
        return []
    nx, ny = len(xs) - 1, len(ys) - 1
    cells = [[p.contains(Point((xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2))
              for i in range(nx)] for j in range(ny)]
    best = min((_runs(cells, nx, ny, t) for t in (False, True)), key=len)
    return [rotate(box(xs[i0], ys[j0], xs[i1 + 1], ys[j1 + 1]), ang, origin=(0, 0))
            for (i0, i1, j0, j1) in best]


def centreline(rect: Polygon) -> tuple[tuple, tuple, float, float]:
    """(start, end, thickness, length) of a rectangle's long axis."""
    c = list(rect.exterior.coords)[:4]
    d01 = math.dist(c[0], c[1]); d12 = math.dist(c[1], c[2])
    if d01 >= d12:
        a = ((c[0][0] + c[3][0]) / 2, (c[0][1] + c[3][1]) / 2)
        b = ((c[1][0] + c[2][0]) / 2, (c[1][1] + c[2][1]) / 2)
        return a, b, d12, d01
    a = ((c[0][0] + c[1][0]) / 2, (c[0][1] + c[1][1]) / 2)
    b = ((c[3][0] + c[2][0]) / 2, (c[3][1] + c[2][1]) / 2)
    return a, b, d01, d12


def dedupe(polys: list[Polygon], tol=0.05) -> list[Polygon]:
    kept: list[Polygon] = []
    for p in sorted(polys, key=lambda q: -q.area):
        if not any(p.symmetric_difference(k).area < tol * p.area for k in kept):
            kept.append(p)
    return kept


def _poly(pts):
    if len(pts) < 3:
        return None
    p = Polygon(pts).buffer(0)
    if p.is_empty or p.geom_type != "Polygon":
        return None
    return p


# ---------- walls ----------

def wall_pieces(polys: list[Polygon], kind: str, min_thick=MIN_THICK_MM, min_len=MIN_LEN_MM):
    out = []
    for p in dedupe([q for q in polys if q is not None]):
        for r in rectangles(p):
            a, b, t, length = centreline(r)
            if t < min_thick or length < min_len:
                continue
            out.append({"kind": kind, "start": a, "end": b, "thickness": round(t), "poly": r})
    return out


def glass_pieces(polys: list[Polygon], max_thick=150.0, min_len=MIN_LEN_MM):
    """Thin, nearly rectangular outlines on the glass layer (door swings and triangles are skipped)."""
    out = []
    for p in dedupe([q for q in polys if q is not None]):
        mrr = p.minimum_rotated_rectangle
        if mrr.area <= 0 or p.area / mrr.area < 0.9:
            continue
        a, b, t, length = centreline(mrr)
        if 5 <= t <= max_thick and length >= min_len:
            out.append({"kind": "glass", "start": a, "end": b, "thickness": round(max(t, 25)), "poly": mrr})
    return out


# ---------- outside faces (for cladding) ----------

def footprint(polys: list[Polygon], close=CLOSE_MM):
    """Building footprint: wall pieces merged, door gaps closed, rooms and courtyards filled in."""
    from shapely.ops import unary_union
    polys = [p for p in polys if p is not None and not p.is_empty]
    if not polys:
        return Polygon()
    u = unary_union(polys).buffer(close, join_style=2).buffer(-close, join_style=2)
    parts = [u] if u.geom_type == "Polygon" else list(getattr(u, "geoms", []))
    return unary_union([Polygon(q.exterior) for q in parts if q.geom_type == "Polygon" and not q.is_empty])


def outside_side(start, end, thickness, fp, probe=PROBE_MM):
    """Which side of the line start->end faces outside the footprint: "left", "right" or None
    (both sides inside, e.g. a wall between rooms, or both outside)."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    n = math.hypot(dx, dy)
    if n == 0 or fp.is_empty:
        return None
    lx, ly = -dy / n, dx / n
    mx, my = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
    d = thickness / 2 + probe
    left_in = fp.contains(Point(mx + lx * d, my + ly * d))
    right_in = fp.contains(Point(mx - lx * d, my - ly * d))
    if left_in == right_in:
        return None
    return "right" if left_in else "left"


# ---------- roofs ----------

COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def edge_faces(pts, north_deg=0.0) -> list[tuple[str, float]]:
    """(compass label, length) of the outward side of edge i (pts[i] -> pts[i+1]); pts must be CCW."""
    out = []
    for i, (x1, y1) in enumerate(pts):
        x2, y2 = pts[(i + 1) % len(pts)]
        dx, dy = x2 - x1, y2 - y1
        bearing = (math.degrees(math.atan2(dy, -dx)) + north_deg) % 360
        out.append((COMPASS[int((bearing + 22.5) // 45) % 8], math.hypot(dx, dy)))
    return out


def place_roofs(roofs: list[dict], slope_down=SLOPE_DOWN, eave=EAVE_MM, north_deg=0.0, offset=None,
                thickness=ROOF_THICK_MM) -> list[dict]:
    """Move roofs into ground plan coordinates (CCW outline) and pick the eave: the longest edge
    whose outward side faces the drain direction. offset None = the Maitri roof-plan-to-ground shift;
    (0, 0) when the roofs are already drawn over the ground plan."""
    if offset is None:
        dx = SAMPLE_TO_ROOFPLAN[0] + ROOFPLAN_TO_GROUND[0]
        dy = SAMPLE_TO_ROOFPLAN[1] + ROOFPLAN_TO_GROUND[1]
    else:
        dx, dy = offset
    out = []
    for r in roofs:
        if r["id"] not in slope_down or not r.get("pitch_deg"):
            continue
        pts = [(x + dx, y + dy) for x, y in r["outline_mm"]]
        if pts[0] == pts[-1]:
            pts = pts[:-1]
        if not Polygon(pts).exterior.is_ccw:
            pts = pts[::-1]
        faces = edge_faces(pts, north_deg)
        want = slope_down[r["id"]]
        idx = [i for i, (f, _) in enumerate(faces) if f == want]
        if not idx:
            raise ValueError(f"{r['id']}: no edge faces {want}")
        best = max(idx, key=lambda i: faces[i][1])
        out.append({"id": r["id"], "outline": pts, "pitch_deg": r["pitch_deg"],
                    "eave_edge": best, "eave_mm": eave, "thickness": thickness})
    return out


def roof_underside(roof: dict, pt) -> float:
    """Height of the roof's underside above point pt: eave height plus rise from the eave line."""
    pts = roof["outline"]; i = roof["eave_edge"]
    (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % len(pts)]
    L = math.hypot(x2 - x1, y2 - y1)
    # inward distance from the eave line (outline is CCW, so the inside is on the left)
    d = ((x2 - x1) * (pt[1] - y1) - (y2 - y1) * (pt[0] - x1)) / L
    return round(roof["eave_mm"] + max(d, 0.0) * math.tan(math.radians(roof["pitch_deg"])), 1)


def drop_covered(pieces: list[dict], cover: list[Polygon], frac=COVERED_FRAC) -> list[dict]:
    """Pieces whose outline is not (mostly) inside the cover polygons."""
    from shapely.ops import unary_union
    if not cover:
        return list(pieces)
    u = unary_union(cover)
    return [p for p in pieces if p["poly"].area == 0 or p["poly"].intersection(u).area / p["poly"].area < frac]


def slab_level(poly: Polygon, labels: list[tuple], default: float) -> float:
    """Most common SLAB LVL label inside the slab outline (ties: the one nearest the default)."""
    c = Counter(v for x, y, v in labels if poly.contains(Point(x, y)))
    if not c:
        return default
    top = max(c.values())
    return float(min((v for v, n in c.items() if n == top), key=lambda v: abs(v - default)))


# ---------- assembly ----------

DEFAULT_LAYER_MAP = {"wall": [WALL_LAYER], "glass": [GLASS_LAYER], "stone": [STONE_LAYER], "wall_from": "hatch"}
DEFAULT_BLOCKS = ("LW", "RW")


def _walk(ents, blocks, depth=0):
    """Entities, exploding INSERTs of the named blocks (blocks="*": every block) and anything nested in them."""
    for e in ents:
        if e.dxftype() == "INSERT":
            if blocks == "*" or e.dxf.name in blocks or depth > 0:
                try:
                    yield from _walk(e.virtual_entities(), blocks, depth + 1)
                except Exception:
                    continue
        else:
            yield e


def _in_box(pts, box_) -> bool:
    if box_ is None:
        return True
    x0, y0, x1, y1 = box_
    xs = [q[0] for q in pts]; ys = [q[1] for q in pts]
    return min(xs) > x0 and max(xs) < x1 and min(ys) > y0 and max(ys) < y1


def read_layers(dxf_path: Path, box_=GROUND_BOX, layer_map: dict | None = None,
                blocks=DEFAULT_BLOCKS) -> dict[str, list[Polygon]]:
    """Polygons per kind inside the ground plan box (box_=None: the whole drawing), keyed by WALL_LAYER,
    GLASS_LAYER and STONE_LAYER whatever the drawing's own layer names are (layer_map). Walls come from
    hatches ("wall_from": "hatch"), closed polylines ("polyline") or both."""
    import ezdxf
    from ezdxf import path as ezpath
    lm = {**DEFAULT_LAYER_MAP, **(layer_map or {})}
    kind_of = {}
    for kind, key in (("wall", WALL_LAYER), ("glass", GLASS_LAYER), ("stone", STONE_LAYER)):
        for lay in lm.get(kind) or []:
            kind_of[lay] = key
    wall_from = lm.get("wall_from", "hatch")
    doc = ezdxf.readfile(str(dxf_path))
    out: dict[str, list[Polygon]] = {k: [] for k in (WALL_LAYER, GLASS_LAYER, STONE_LAYER)}
    for e in _walk(doc.modelspace(), blocks):
        key = kind_of.get(e.dxf.layer)
        if key is None:
            continue
        t = e.dxftype()
        try:
            if key == WALL_LAYER:
                if t == "HATCH" and wall_from in ("hatch", "both"):
                    paths = list(ezpath.from_hatch(e))
                elif t == "LWPOLYLINE" and wall_from in ("polyline", "both") and e.closed:
                    paths = [ezpath.make_path(e)]
                else:
                    continue
            elif t == "LWPOLYLINE":
                paths = [ezpath.make_path(e)]
            else:
                continue
        except Exception:
            continue
        for pth in paths:
            pts = [(v.x, v.y) for v in pth.flattening(20)]
            if len(pts) < 3 or not _in_box(pts, box_):
                continue
            p = _poly(pts)
            if p is not None:
                out[key].append(p)
    return out


def read_slab_labels(dxf_path: Path, box_=GROUND_BOX, blocks=DEFAULT_BLOCKS) -> list[tuple[float, float, int]]:
    """(x, y, level mm) of every "SLAB LVL" text on the ground plan, drawing coordinates, no repeats."""
    import ezdxf
    doc = ezdxf.readfile(str(dxf_path))
    out = set()
    for e in _walk(doc.modelspace(), blocks):
        if e.dxftype() not in ("TEXT", "MTEXT"):
            continue
        m = SLAB_LABEL_RE.search(e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text)
        p = e.dxf.insert
        if m and _in_box([(p.x, p.y), (p.x, p.y)], box_):
            out.add((round(p.x, 1), round(p.y, 1), int(m.group(1))))
    return sorted(out)


def build_model(layers: dict[str, list[Polygon]], roofs_json: dict, origin=ORIGIN, labels=None,
                params: dict | None = None) -> dict:
    """params (ProjectBuilder, any project) may set: levels {EGL, Slab top, Lintel, Roof eave}, eave,
    roof_thick, wall_top, slope_down {roof id: compass}, roof_offset [dx, dy], origin [x, y].
    Without params every value is the Maitri one, so the output is unchanged."""
    labels = labels or []
    p = params or {}
    levels = {**LEVELS, **(p.get("levels") or {})}
    eave = p.get("eave", levels["Roof eave"])
    levels["Roof eave"] = eave
    wall_top = p.get("wall_top", WALL_TOP_MM)
    glass_top = levels["Lintel"]
    if p.get("origin") is not None:
        origin = tuple(p["origin"])
    roofs = place_roofs(roofs_json["roofs"], slope_down=p.get("slope_down", SLOPE_DOWN), eave=eave,
                        north_deg=roofs_json.get("north_deg_from_drawing_up", 0.0),
                        offset=p.get("roof_offset"), thickness=p.get("roof_thick", ROOF_THICK_MM))
    roof_polys = [Polygon(r["outline"]) for r in roofs]
    solid = wall_pieces(layers.get(WALL_LAYER, []), "wall")
    stone = drop_covered(wall_pieces(layers.get(STONE_LAYER, []), "stone"), [w["poly"] for w in solid])
    pieces = solid + glass_pieces(layers.get(GLASS_LAYER, [])) + stone
    ox, oy = origin
    slabs = [rp.buffer(-FLOOR_INSET_MM, join_style=2) for rp in roof_polys]
    fp = footprint([w["poly"] for w in pieces] + slabs)
    walls = []
    for w in pieces:
        mid = w["poly"].centroid
        under = next((r["id"] for r, rp in zip(roofs, roof_polys) if rp.buffer(300).contains(mid)), None)
        if w["kind"] == "glass":
            base, top = GLASS_BASE_MM, glass_top
        elif w["kind"] == "stone":
            base, top = 0.0, STONE_TOP_MM
        else:
            base, top = 0.0, wall_top
            if under:
                r = roofs[[q["id"] for q in roofs].index(under)]
                top = min(roof_underside(r, w["start"]), roof_underside(r, w["end"]))
        walls.append({"kind": w["kind"], "thickness": w["thickness"],
                      "start": [round(w["start"][0] - ox, 1), round(w["start"][1] - oy, 1)],
                      "end": [round(w["end"][0] - ox, 1), round(w["end"][1] - oy, 1)],
                      "base": base, "top": top, "attach_roof": under if w["kind"] == "wall" else None,
                      "outside": outside_side(w["start"], w["end"], w["thickness"], fp)})
    floors, slab_polys = [], []
    # slabs under each roof (roof outline minus the overhang); with no params this is always the
    # Maitri behaviour, so a default call stays byte-identical even without walls
    if roofs and (pieces or params is None):
        sources = [("F-" + r["id"], rp.buffer(-FLOOR_INSET_MM, join_style=2)) for r, rp in zip(roofs, roof_polys)]
    elif pieces:              # walls only: one slab per building footprint
        parts = [fp] if fp.geom_type == "Polygon" else list(getattr(fp, "geoms", []))
        sources = [(f"F-{i + 1}", q) for i, q in enumerate(parts)]
    else:                     # roofs only: nothing to stand a slab on
        sources = []
    for fid, inner in sources:
        if inner.geom_type == "Polygon" and not inner.is_empty:
            ring = list(inner.exterior.coords)[:-1]
            floors.append({"id": fid, "top": slab_level(inner, labels, levels["Slab top"]),
                           "outline": [[round(x - ox, 1), round(y - oy, 1)] for x, y in ring]})
            slab_polys.append(inner)
    used = []
    for x, y, v in labels:
        fid = next((f["id"] for f, sp in zip(floors, slab_polys) if sp.contains(Point(x, y))), None)
        top = next((f["top"] for f in floors if f["id"] == fid), None)
        used.append({"at": [round(x - ox, 1), round(y - oy, 1)], "level": v, "floor": fid,
                     "modelled": top is not None and abs(top - v) < 0.5})
    for r in roofs:
        r["outline"] = [[round(x - ox, 1), round(y - oy, 1)] for x, y in r["outline"]]
    return {"units": "mm", "origin_in_drawing": list(origin), "levels": levels,
            "walls": walls, "roofs": roofs, "floors": floors, "slab_labels": used}


def drawing_contents(layers: dict, roofs_json: dict) -> dict:
    """What the drawing has, so later steps know which hosts exist."""
    walls = len(layers.get(WALL_LAYER, []))
    roofs = len(roofs_json.get("roofs", []))
    return {"roofs": roofs, "walls": walls, "glass": len(layers.get(GLASS_LAYER, [])),
            "stone": len(layers.get(STONE_LAYER, [])), "has": {"roofs": roofs > 0, "walls": walls > 0}}


def roof_offset_fit(roofs_json: dict, layers: dict, candidates: list) -> list[dict]:
    """For each candidate (dx, dy): the share of the roofs' area that lies over the building footprint
    (walls + glass + stone). Best first. Roof plans drawn on a separate sheet need a shift."""
    from shapely.affinity import translate
    from shapely.ops import unary_union
    fp = footprint([q for k in (WALL_LAYER, GLASS_LAYER, STONE_LAYER) for q in layers.get(k, [])])
    polys = [_poly([tuple(p) for p in r["outline_mm"]]) for r in roofs_json.get("roofs", [])]
    polys = [q for q in polys if q is not None]
    out = []
    for dx, dy in candidates:
        if not polys or fp.is_empty:
            cover = 0.0
        else:
            u = unary_union([translate(q, dx, dy) for q in polys])
            cover = round(u.intersection(fp.buffer(FLOOR_INSET_MM)).area / u.area, 3)
        out.append({"offset": [dx, dy], "cover": cover})
    return sorted(out, key=lambda x: -x["cover"])


def auto_origin(layers: dict, roofs_json: dict, roof_offset) -> list[float]:
    """Lower-left corner of everything (walls and shifted roofs), rounded down to 1000 mm."""
    xs, ys = [], []
    for k in (WALL_LAYER, GLASS_LAYER, STONE_LAYER):
        for q in layers.get(k, []):
            x0, y0, _, _ = q.bounds
            xs.append(x0); ys.append(y0)
    dx, dy = roof_offset or (0, 0)
    for r in roofs_json.get("roofs", []):
        xs += [p[0] + dx for p in r["outline_mm"]]; ys += [p[1] + dy for p in r["outline_mm"]]
    if not xs:
        return [0.0, 0.0]
    return [float(math.floor(min(xs) / 1000) * 1000), float(math.floor(min(ys) / 1000) * 1000)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dxf", type=Path)
    ap.add_argument("roofs", type=Path)
    ap.add_argument("out", type=Path)
    a = ap.parse_args(argv)
    model = build_model(read_layers(a.dxf), json.loads(a.roofs.read_text()), labels=read_slab_labels(a.dxf))
    a.out.write_text(json.dumps(model, indent=1))
    kinds = {}
    for w in model["walls"]:
        kinds[w["kind"]] = kinds.get(w["kind"], 0) + 1
    print(f"walls {kinds}, roofs {[r['id'] for r in model['roofs']]}, "
          f"floors {[(f['id'], f['top']) for f in model['floors']]} -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
