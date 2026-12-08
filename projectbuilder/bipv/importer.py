"""Import the partner's placed BIPV components onto the model.

This is the ONLY module that knows the import file layout (interim format "projectbuilder-bipv/1", documented in
docs/formats/bipv-components.md). When the partner's real format arrives, change this module and that page;
the rest of ProjectBuilder only sees the Panel dicts it returns:

    {"id", "kind", "host", "surface", "corners": [[x, y, z] x4], "thickness", "watt", "area_m2", "tilt_deg",
     "azimuth_deg", "name", "price_key", "placeholder", "orientation"}

in model mm, corners counter-clockwise seen from the side that collects sun (right-hand normal). Nothing is
placed or moved here: each component is lifted onto its host exactly where the partner drew it, or rejected.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Point, Polygon

from . import HOST_KIND, KINDS
from .surfaces import Surface, surfaces_from_model, tilt_azimuth

FORMAT = "projectbuilder-bipv/1"
WALL_FACE_SLACK_MM = 100.0      # spandrel / facade line within the wall thickness plus this
RAILING_EDGE_MM = 300.0
BLADE_WALL_MM = 500.0           # fins / louvers within this of their wall
ON_HOST_TOL_MM = 1.0
PARALLEL_SIN = math.sin(math.radians(5))
FIXED_ORIENTATION = {"fins": "vertical", "louvers": "horizontal"}
GEOMETRY = {"roof_tiles": "outline", "floor": "outline", "louvers": "outline+z1",
            "spandrel": "line+z2", "facade": "line+z2", "railing": "line+z2", "fins": "line+z2"}


class Reject(Exception):
    pass


@dataclass
class ImportResult:
    panels: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    notes: list = field(default_factory=list)


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _points(v, n=None) -> list | None:
    if not isinstance(v, list) or not all(isinstance(p, list) and len(p) == 2 and all(map(_num, p)) for p in v):
        return None
    if n is not None and len(v) != n:
        return None
    return [(float(p[0]), float(p[1])) for p in v]


def _spec(c: dict) -> dict:
    s = c.get("spec")
    if not isinstance(s, dict):
        raise Reject("spec missing: needs name, watt and thickness_mm")
    if not isinstance(s.get("name"), str) or not s["name"]:
        raise Reject("spec.name missing")
    for k in ("watt", "thickness_mm"):
        if not _num(s.get(k)) or s[k] <= 0:
            raise Reject(f"spec.{k} must be a number above 0")
    if "price_key" in s and not (isinstance(s["price_key"], str) and s["price_key"]):
        raise Reject("spec.price_key must be text")
    return s


def _geometry(c: dict, kind: str, to_model) -> tuple:
    want = GEOMETRY[kind]
    if want.startswith("outline"):
        pts = _points(c.get("outline"))
        if pts is None:
            raise Reject(f"{kind} needs an outline: a list of [x, y] points")
        if len(pts) != 4:
            raise Reject(f"outline needs 4 corners, got {len(pts)}")
        pts = [to_model(p) for p in pts]
        if not Polygon(pts).exterior.is_ccw:
            pts = pts[::-1]
        if Polygon(pts).area <= 0:
            raise Reject("outline has no area")
    else:
        pts = _points(c.get("line"), 2)
        if pts is None:
            raise Reject(f"{kind} needs a line: [[x0, y0], [x1, y1]]")
        pts = [to_model(p) for p in pts]
        if math.dist(*pts) <= 0:
            raise Reject("line has no length")
    z = c.get("z")
    if want.endswith("z1"):
        if not (isinstance(z, list) and len(z) == 1 and _num(z[0])):
            raise Reject(f"{kind} needs z: [height mm]")
    elif want.endswith("z2"):
        if not (isinstance(z, list) and len(z) == 2 and all(map(_num, z)) and z[1] > z[0]):
            raise Reject(f"{kind} needs z: [bottom, top] mm with top above bottom")
    return pts, z


def _find(surfs: list[Surface], kind: str, host, pick):
    """The host surface: the named one (must exist and be of the right kind) or pick(candidates)."""
    cands = [s for s in surfs if s.kind == kind]
    if host is not None:
        if not isinstance(host, str):
            raise Reject("host must be text or null")
        named = [s for s in cands if s.host_id == host or s.id == host]
        if not named:
            what = {"roof": "roof", "wall": "outside wall", "slab": "floor"}[kind]
            raise Reject(f"host {host} is not a{'n' if what[0] == 'o' else ''} {what} in the model")
        return named[0]
    if not cands:
        raise Reject({"roof": "no roof in the model to host it", "wall": "no outside wall in the model",
                      "slab": "no floor slab in the model"}[kind])
    s = pick(cands)
    if s is None:
        raise Reject({"roof": "no roof contains it", "wall": "no outside wall near enough",
                      "slab": "no floor near enough"}[kind])
    return s


def _wall_line(s: Surface):
    L = s.outline_uv[1][0]
    a = np.asarray(s.origin[:2])
    return a, a + np.asarray(s.u[:2]) * L, L


def _dist_to_wall(s: Surface, p) -> float:
    a, b, _ = _wall_line(s)
    face = LineString([a, b])
    return face.distance(Point(p))


def _panel(c, kind, host, surf_id, corners, spec, orientation, north_deg) -> dict:
    cs = np.asarray(corners, dtype=float)
    n = np.cross(cs[1] - cs[0], cs[3] - cs[0])
    tilt, az = tilt_azimuth(n, north_deg)
    area = 0.5 * np.linalg.norm(np.cross(cs[2] - cs[0], cs[3] - cs[1]))
    return {"id": c["id"], "kind": kind, "host": host, "surface": surf_id,
            "corners": [[round(float(x), 3) for x in q] for q in cs], "thickness": float(spec["thickness_mm"]),
            "watt": float(spec["watt"]), "area_m2": round(area / 1e6, 4), "tilt_deg": tilt, "azimuth_deg": az,
            "name": spec["name"], "price_key": spec.get("price_key") or f"{kind}:{spec['name']}",
            "placeholder": bool(spec.get("placeholder", False)), "orientation": orientation}


def _lift(c: dict, kind: str, surfs, model, to_model, north_deg) -> dict:
    spec = _spec(c)
    orientation = c.get("orientation")
    fixed = FIXED_ORIENTATION.get(kind)
    if fixed and orientation not in (None, fixed):
        raise Reject(f"orientation {orientation!r}: {kind} are always {fixed}")
    orientation = fixed or orientation
    pts, z = _geometry(c, kind, to_model)
    host = c.get("host")
    hk = HOST_KIND[kind]
    if kind == "roof_tiles":
        poly = Polygon(pts)
        s = _find(surfs, hk, host, lambda cs: next(
            (x for x in cs if Polygon(_roof(model, x.host_id)["outline"]).contains(poly.centroid)), None))
        roof = _roof(model, s.host_id)
        if not Polygon(roof["outline"]).buffer(ON_HOST_TOL_MM).contains(poly):
            raise Reject(f"outline lies outside roof {s.host_id}")
        n, o = s.normal, s.origin                 # on the exact top plane (roof_underside rounds to 0.1 mm)
        corners = [(x, y, o[2] - (n[0] * (x - o[0]) + n[1] * (y - o[1])) / n[2]) for x, y in pts]
        return _panel(c, kind, s.host_id, s.id, corners, spec, orientation, north_deg)
    if kind == "floor":
        poly = Polygon(pts)
        s = _find(surfs, hk, host, lambda cs: next((x for x in cs if Polygon(x.outline_uv).contains(poly.centroid)),
                                                   None))
        if not Polygon(s.outline_uv).buffer(ON_HOST_TOL_MM).contains(poly):
            raise Reject(f"outline lies outside floor {s.host_id}")
        top = s.meta["level"]
        return _panel(c, kind, s.host_id, s.id, [(x, y, top) for x, y in pts], spec, orientation, north_deg)
    if kind in ("spandrel", "facade"):
        mid = np.mean(pts, axis=0)
        d = np.subtract(pts[1], pts[0]) / math.dist(*pts)

        def near(cs):
            ok = [(abs(d[0] * x.u[1] - d[1] * x.u[0]), _dist_to_wall(x, mid), x) for x in cs]
            ok = [(dist, x) for sin, dist, x in ok
                  if sin <= PARALLEL_SIN and dist <= x.meta["thickness"] + WALL_FACE_SLACK_MM]
            return min(ok, key=lambda t: t[0])[1] if ok else None
        s = _find(surfs, hk, host, near)
        o = np.asarray(s.origin[:2])
        us = sorted(float(np.dot(np.subtract(p, o), s.u[:2])) for p in pts)
        L = s.outline_uv[1][0]
        if us[0] < -ON_HOST_TOL_MM or us[1] > L + ON_HOST_TOL_MM:
            raise Reject(f"line runs past the ends of {s.id}")
        z0, z1 = z
        base = s.origin[2]
        corners = [s.point((us[0], z0 - base)), s.point((us[1], z0 - base)), s.point((us[1], z1 - base)),
                   s.point((us[0], z1 - base))]
        return _panel(c, kind, s.id, s.id, corners, spec, orientation, north_deg)
    if kind == "railing":
        line = LineString(pts)

        def near(cs):
            ok = [(Polygon(x.outline_uv).exterior.distance(line.centroid), x) for x in cs]
            ok = [t for t in ok if t[0] <= RAILING_EDGE_MM]
            return min(ok, key=lambda t: t[0])[1] if ok else None
        s = _find(surfs, hk, host, near)
        a, b = pts
        cen = Polygon(s.outline_uv).centroid
        out = np.array([b[1] - a[1], -(b[0] - a[0])])           # right of a -> b
        if np.dot(out, np.subtract(line.centroid.coords[0], cen.coords[0])) < 0:
            a, b = b, a
        z0, z1 = z
        corners = [(*a, z0), (*b, z0), (*b, z1), (*a, z1)]
        return _panel(c, kind, s.host_id, s.id, corners, spec, orientation, north_deg)
    if kind == "fins":
        s = _find(surfs, hk, host, lambda cs: _nearest_wall(cs, Point(pts[0])))
        a, b = pts
        right = np.array([b[1] - a[1], -(b[0] - a[0])])          # the face a -> b, z up, looks right
        if right[1] > 0:                                         # face south (northern hemisphere sites)
            a, b = b, a
        z0, z1 = z
        corners = [(*a, z0), (*b, z0), (*b, z1), (*a, z1)]
        return _panel(c, kind, s.id, s.id, corners, spec, orientation, north_deg)
    # louvers: a horizontal blade at one height
    s = _find(surfs, hk, host, lambda cs: _nearest_wall(cs, Polygon(pts)))
    return _panel(c, kind, s.id, s.id, [(x, y, z[0]) for x, y in pts], spec, orientation, north_deg)


def _nearest_wall(cs, geom):
    ok = [(_wall_geom(x).distance(geom), x) for x in cs]
    ok = [t for t in ok if t[0] <= BLADE_WALL_MM + t[1].meta["thickness"]]
    return min(ok, key=lambda t: t[0])[1] if ok else None


def _wall_geom(s: Surface):
    a, b, _ = _wall_line(s)
    return LineString([a, b])


def _roof(model, rid) -> dict:
    return next(r for r in model["roofs"] if r["id"] == rid)


def load(path: Path, model: dict, kinds=None, north_deg: float = 0.0) -> ImportResult:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"{Path(path).name} is not valid JSON: {e}") from None
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ValueError(f'{Path(path).name}: "format" must be "{FORMAT}" (see docs/formats/bipv-components.md)')
    if doc.get("units", "mm") != "mm":
        raise ValueError('only "units": "mm" is supported')
    frame = doc.get("frame", "drawing")
    if frame not in ("drawing", "model"):
        raise ValueError('"frame" must be "drawing" or "model"')
    shift = doc.get("shift", [0, 0])
    if not (isinstance(shift, list) and len(shift) == 2 and all(map(_num, shift))):
        raise ValueError('"shift" must be [dx, dy] in mm')
    comps = doc.get("components")
    if not isinstance(comps, list):
        raise ValueError('"components" must be a list')
    ox, oy = model["origin_in_drawing"] if frame == "drawing" else (0.0, 0.0)

    def to_model(p):
        return (round(p[0] + shift[0] - ox, 3), round(p[1] + shift[1] - oy, 3))

    surfs = surfaces_from_model(model, north_deg)
    res = ImportResult()
    seen, skipped = set(), {}
    for c in comps:
        cid = c.get("id") if isinstance(c, dict) else None
        kind = c.get("type") if isinstance(c, dict) else None
        try:
            if not isinstance(cid, str) or not cid:
                raise Reject("id missing")
            if cid in seen:
                raise Reject(f"duplicate id {cid}")
            seen.add(cid)
            if kind not in KINDS:
                raise Reject(f"unknown type {kind!r}: use one of {', '.join(KINDS)}")
            if kinds is not None and kind not in kinds:
                skipped[kind] = skipped.get(kind, 0) + 1
                continue
            res.panels.append(_lift(c, kind, surfs, model, to_model, north_deg))
        except Reject as e:
            res.rejected.append({"id": cid, "type": kind, "reason": str(e)})
    for k, n in skipped.items():
        res.notes.append(f"{n} {k} component{'s' if n > 1 else ''} skipped: not in this project's components")
    return res
