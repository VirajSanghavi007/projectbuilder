"""Host surfaces of a model.json: roof top planes, outside wall faces (glass on the wall line cut out as
openings) and floor slabs. Each is a plane frame: origin plus unit vectors u and v, with the outline in (u, v) mm.
The outward normal is u x v; its tilt and azimuth (0 = N, clockwise, after north_deg) feed the yield.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from shapely.geometry import Polygon

PARALLEL_SIN = math.sin(math.radians(5))
ON_LINE_SLACK_MM = 10.0


@dataclass
class Surface:
    id: str
    kind: str                      # "roof" | "wall" | "slab"
    host_id: str
    origin: tuple
    u: tuple
    v: tuple
    outline_uv: list
    openings_uv: list = field(default_factory=list)
    tilt_deg: float = 0.0
    azimuth_deg: float = 180.0
    area_m2: float = 0.0
    meta: dict = field(default_factory=dict)

    @property
    def normal(self) -> np.ndarray:
        return np.cross(self.u, self.v)

    def point(self, uv) -> np.ndarray:
        return np.add(self.origin, np.multiply(self.u, uv[0]) + np.multiply(self.v, uv[1]))


def tilt_azimuth(n, north_deg: float = 0.0) -> tuple[float, float]:
    n = np.asarray(n, dtype=float)
    n = n / np.linalg.norm(n)
    tilt = math.degrees(math.acos(max(-1.0, min(1.0, n[2]))))
    if math.hypot(n[0], n[1]) < 1e-9:
        return round(tilt, 3), 180.0
    az = (math.degrees(math.atan2(n[0], n[1])) + north_deg) % 360
    return round(tilt, 3), round(az, 3)


def _ccw(pts):
    return pts if Polygon(pts).exterior.is_ccw else pts[::-1]


def roof_surface(r: dict, north_deg: float) -> Surface:
    pts = [tuple(p) for p in r["outline"]]
    i = r["eave_edge"]
    (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % len(pts)]
    L = math.hypot(x2 - x1, y2 - y1)
    ux, uy = (x2 - x1) / L, (y2 - y1) / L
    p = math.radians(r["pitch_deg"])
    u = (ux, uy, 0.0)
    v = (-uy * math.cos(p), ux * math.cos(p), math.sin(p))
    origin = (x1, y1, r["eave_mm"] + r["thickness"])
    uv = []
    for x, y in pts:
        d = (x2 - x1) * (y - y1) / L - (y2 - y1) * (x - x1) / L     # inward distance from the eave line
        uv.append((round((x - x1) * ux + (y - y1) * uy, 3), round(d / math.cos(p), 3)))
    tilt, az = tilt_azimuth(np.cross(u, v), north_deg)
    return Surface(f"roof:{r['id']}", "roof", r["id"], origin, u, v, uv, [], tilt, az,
                   round(Polygon(uv).area / 1e6, 3), {"pitch_deg": r["pitch_deg"], "eave_mm": r["eave_mm"]})


def _openings(i: int, w: dict, walls: list, origin, u) -> list:
    (x1, y1), (x2, y2) = w["start"], w["end"]
    L = math.hypot(x2 - x1, y2 - y1)
    dx, dy = (x2 - x1) / L, (y2 - y1) / L
    out = []
    for g in walls:
        if g["kind"] != "glass":
            continue
        (gx1, gy1), (gx2, gy2) = g["start"], g["end"]
        gl = math.hypot(gx2 - gx1, gy2 - gy1)
        if gl == 0 or abs(dx * (gy2 - gy1) - dy * (gx2 - gx1)) / gl > PARALLEL_SIN:
            continue
        off = [abs(dx * (py - y1) - dy * (px - x1)) for px, py in ((gx1, gy1), (gx2, gy2))]
        if max(off) > w["thickness"] / 2 + ON_LINE_SLACK_MM:
            continue
        us = sorted((px - origin[0]) * u[0] + (py - origin[1]) * u[1] for px, py in ((gx1, gy1), (gx2, gy2)))
        u0, u1 = max(us[0], 0.0), min(us[1], L)
        if u1 - u0 <= 1.0:
            continue
        v0, v1 = max(g["base"], w["base"]) - w["base"], min(g["top"], w["top"]) - w["base"]
        if v1 > v0:
            out.append([(round(u0, 3), round(v0, 3)), (round(u1, 3), round(v0, 3)), (round(u1, 3), round(v1, 3)),
                        (round(u0, 3), round(v1, 3))])
    return out


def wall_surface(i: int, w: dict, walls: list, north_deg: float) -> Surface:
    (x1, y1), (x2, y2) = w["start"], w["end"]
    L = math.hypot(x2 - x1, y2 - y1)
    if w["outside"] == "left":
        nx, ny = -(y2 - y1) / L, (x2 - x1) / L
    else:
        nx, ny = (y2 - y1) / L, -(x2 - x1) / L
    u = (-ny, nx, 0.0)
    h = w["thickness"] / 2
    ends = [(x1 + nx * h, y1 + ny * h), (x2 + nx * h, y2 + ny * h)]
    ox, oy = min(ends, key=lambda p: p[0] * u[0] + p[1] * u[1])
    origin = (round(ox, 3), round(oy, 3), w["base"])
    height = w["top"] - w["base"]
    outline = [(0.0, 0.0), (round(L, 3), 0.0), (round(L, 3), height), (0.0, height)]
    holes = _openings(i, w, walls, origin, u)
    area = L * height - sum(Polygon(o).area for o in holes)
    tilt, az = tilt_azimuth((nx, ny, 0.0), north_deg)
    return Surface(f"wall:{i}", "wall", f"wall:{i}", origin, u, (0.0, 0.0, 1.0), outline, holes, tilt, az,
                   round(area / 1e6, 3), {"base": w["base"], "top": w["top"], "thickness": w["thickness"], "wall": i})


def slab_surface(f: dict) -> Surface:
    pts = _ccw([tuple(p) for p in f["outline"]])
    return Surface(f"floor:{f['id']}", "slab", f["id"], (0.0, 0.0, f["top"]), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0),
                   pts, [], 0.0, 180.0, round(Polygon(pts).area / 1e6, 3), {"level": f["top"]})


def surfaces_from_model(model: dict, north_deg: float = 0.0) -> list[Surface]:
    out = [roof_surface(r, north_deg) for r in model.get("roofs", [])]
    walls = model.get("walls", [])
    out += [wall_surface(i, w, walls, north_deg) for i, w in enumerate(walls)
            if w["kind"] == "wall" and w.get("outside") in ("left", "right")
            and math.hypot(w["end"][0] - w["start"][0], w["end"][1] - w["start"][1]) > 0]
    out += [slab_surface(f) for f in model.get("floors", [])]
    return out
