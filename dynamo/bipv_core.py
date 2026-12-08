"""Pure-Python geometry for the Revit build (standard library only, so it runs inside Dynamo).

Reads the per-roof tile JSON written by tools/fit_tiles.py and turns it into what the Revit
adapter needs, in Revit internal units (feet): footprint segments, which segment is the eave,
the slope ratio, and each tile's position and corners. No Revit imports here.
"""

from __future__ import annotations

import json
import math

MM_PER_FT = 304.8
TAG = "BIPV-AUTO"
MATCH_TOL_FT = 0.05  # ~15 mm, for matching Revit's sketch lines to the eave


def ft(mm: float) -> float:
    return mm / MM_PER_FT


def parse_paths(value) -> list[str]:
    """A Dynamo input may be one path, a list, or several separated by ';' or new lines."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items = [str(v) for v in value]
    else:
        items = str(value).replace("\n", ";").split(";")
    return [p.strip().strip('"') for p in items if p and p.strip().strip('"')]


def footprint_ft(outline_mm: list) -> list[tuple]:
    """Closed list of segments ((x1, y1), (x2, y2)) in feet; repeated points are dropped."""
    pts = [(ft(x), ft(y)) for x, y in outline_mm]
    clean = []
    for p in pts:
        if not clean or math.dist(p, clean[-1]) > 1e-6:
            clean.append(p)
    if len(clean) > 1 and math.dist(clean[0], clean[-1]) <= 1e-6:
        clean.pop()
    if len(clean) < 3:
        raise ValueError("roof outline needs at least 3 distinct points")
    return [(clean[i], clean[(i + 1) % len(clean)]) for i in range(len(clean))]


def same_segment(a, b, tol=MATCH_TOL_FT) -> bool:
    (a1, a2), (b1, b2) = a, b
    return ((math.dist(a1, b1) <= tol and math.dist(a2, b2) <= tol)
            or (math.dist(a1, b2) <= tol and math.dist(a2, b1) <= tol))


def eave_index(segments: list, eave_seg, tol=MATCH_TOL_FT) -> int:
    for i, seg in enumerate(segments):
        if same_segment(seg, eave_seg, tol):
            return i
    raise ValueError("eave edge not found in the roof outline")


def slope_ratio(pitch_deg: float) -> float:
    """Revit's FootPrintRoof slope is rise over run."""
    return math.tan(math.radians(pitch_deg))


def plane_z(x: float, y: float, origin, normal) -> float:
    """Height of the plane (origin, normal) above the point (x, y)."""
    nx, ny, nz = normal
    if abs(nz) < 1e-9:
        raise ValueError("plane is vertical")
    ox, oy, oz = origin
    return oz - (nx * (x - ox) + ny * (y - oy)) / nz


def load_roof(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return roof_plan(data, source=path)


def roof_plan(data: dict, source: str = "") -> dict:
    """One roof's build plan in feet, with warnings for anything the reviewer should see."""
    lay = data.get("layout")
    if not lay:
        raise ValueError(f"{source or data.get('roof')}: no 'layout' (re-run fit_tiles.py with --json)")
    segs = footprint_ft(lay["outline_mm"])
    eave = tuple(tuple(ft(c) for c in p) for p in data["eave_mm"])
    warnings = []
    pitch = data.get("pitch_deg")
    if pitch is None or pitch <= 0:
        warnings.append("pitch missing or zero: roof will be flat")
    try:
        idx = eave_index(segs, eave)
    except ValueError:
        idx = None
        warnings.append("eave edge not found: roof will be flat")
    tiles = [{
        "centre": tuple(ft(c) for c in t["centre_mm"]),
        "corners": [tuple(ft(c) for c in p) for p in t["corners_mm"]],
    } for t in lay.get("tiles", [])]
    if not tiles:
        warnings.append("no tiles in layout")
    if data.get("tiles") is not None and data["tiles"] != len(tiles):
        warnings.append(f"summary says {data['tiles']} tiles but layout has {len(tiles)}")
    return {
        "roof": data["roof"],
        "tag": f"{TAG} {data['roof']}",
        "segments": segs,
        "eave_index": idx,
        "slope": slope_ratio(pitch) if pitch and idx is not None else 0.0,
        "pitch_deg": pitch,
        "along_eave": tuple(lay["along_eave"]),
        "tiles": tiles,
        "tile_watt": data.get("tile_watt"),
        "tile_thickness_mm": data.get("tile_thickness_mm"),
        "tile_lift_mm": data.get("tile_lift_mm"),
        "kwp": data.get("kwp"),
        "warnings": warnings,
    }


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    if n < 1e-12:
        raise ValueError("zero-length vector")
    return tuple(c / n for c in v)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def tilt_tile(points: dict, normal, lift: float) -> dict:
    """Raise a tile's lower (eave-side) edge by `lift` along the roof normal, leaving the upper
    edge on the roof, as in the section drawing (clip under the lower edge). points: corners
    already on the roof plane (tile_points_on_plane). Returns the new corners (the tile's
    underside) and the tile's own upward normal, to extrude the thickness along."""
    n = _unit(normal)
    if n[2] < 0:
        n = tuple(-c for c in n)
    corners = [tuple(p) for p in points["corners"]]
    # the two lowest corners form the eave-side edge; on a flat roof, sorted() keeps the
    # layout order, whose first two corners are the eave side
    low = set(sorted(range(len(corners)), key=lambda i: corners[i][2])[:2])
    out = [tuple(c + lift * d for c, d in zip(p, n)) if i in low else p
           for i, p in enumerate(corners)]
    a, b, c = out[0], out[1], out[2]
    tn = _unit(_cross(tuple(q - p for p, q in zip(a, b)), tuple(q - p for p, q in zip(b, c))))
    if sum(x * y for x, y in zip(tn, n)) < 0:
        tn = tuple(-x for x in tn)
    return {"corners": out, "normal": tn}


def tile_points_on_plane(tile: dict, origin, normal) -> dict:
    """Lift a tile's plan centre and corners onto the roof's top plane."""
    lift = lambda p: (p[0], p[1], plane_z(p[0], p[1], origin, normal))  # noqa: E731
    return {"centre": lift(tile["centre"]), "corners": [lift(p) for p in tile["corners"]]}
