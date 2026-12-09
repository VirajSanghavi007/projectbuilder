"""Read a DXF into plain data every part of the engine uses (all lengths drawing mm).

    read_drawing(dxf) -> {"outlines": [{"id", "layer", "kind": hatch|lwpolyline|polyline, "closed", "entity",
                                        "pts"}],
                          "circles": [{"layer", "c", "r"}], "texts": [{"text", "x", "y"}],
                          "levels": [[value, x, y]], "pitches": [[deg, x, y]], "dimensions": [[measured, text]]}

Outlines are every closed polyline, every open LWPOLYLINE with 3 or more points and every hatch boundary path,
inside blocks too, one entry per path (so a hatch with an island gives two, with the same entity number). solids() joins an outline with the
smaller ones inside it on the same layer into one polygon with holes. The data is JSON, so it can be cached.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

LEVEL_RE = re.compile(r"LEVEL\s*([+-]?\d+(?:\.\d+)?)\s*MM", re.I)
PITCH_RE = re.compile(r"(?:PITCH|ROOF\s*ANGLE|SLOPE)\D{0,6}(\d+(?:\.\d+)?)\s*(?:°|%%d|DEG)", re.I)
CLUSTER_GAP_MM = 1500.0
CLOSE_MM = 1.0


def bounds(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def box_gap(a, b) -> float:
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3], 0.0)


def clusters(polys: list[dict], gap=CLUSTER_GAP_MM) -> list[dict]:
    """Single-link groups of outlines whose bounding boxes lie within gap of each other (one drawn view each)."""
    groups: list[dict] = []
    for p in polys:
        b = bounds(p["pts"])
        near = [g for g in groups if box_gap(g["box"], b) <= gap]
        merged = {"box": b, "polys": [p]}
        for g in near:
            groups.remove(g)
            gb = g["box"]
            merged["box"] = (min(merged["box"][0], gb[0]), min(merged["box"][1], gb[1]),
                             max(merged["box"][2], gb[2]), max(merged["box"][3], gb[3]))
            merged["polys"] += g["polys"]
        groups.append(merged)
    return groups


def level_fit(levels: list[list]) -> dict | None:
    """From [value, x, y] labels: the drawing y of level 0 (mean of y - value) and the spread of the fit."""
    if not levels:
        return None
    offs = [y - v for v, _, y in levels]
    y0 = sum(offs) / len(offs)
    return {"y0": round(y0, 1), "spread": round(max(offs) - min(offs), 1)}


def within(box, outer) -> bool:
    return box[0] >= outer[0] and box[1] >= outer[1] and box[2] <= outer[2] and box[3] <= outer[3]


def _text(e) -> str:
    return e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text


def read_drawing(dxf: Path) -> dict:
    import ezdxf
    import arch_model as am
    import verify_maitri as vm
    from ezdxf import path as ezpath
    doc = ezdxf.readfile(str(dxf))
    outlines, circles, texts, levels, pitches = [], [], [], [], []

    def add(layer, kind, closed, pts, ent):
        if len(pts) >= 3:          # full precision: Maitri's two copies of the house tie-break on it
            outlines.append({"id": f"O{len(outlines) + 1}", "layer": layer, "kind": kind, "closed": closed,
                             "entity": ent, "pts": [[x, y] for x, y in pts]})

    for ent, e in enumerate(am._walk(doc.modelspace(), "*")):
        lay, t = e.dxf.layer, e.dxftype()
        try:
            if t in ("TEXT", "MTEXT"):
                txt = _text(e)
                p = e.dxf.insert
                texts.append({"text": txt, "x": round(p.x, 1), "y": round(p.y, 1)})
                for m in LEVEL_RE.finditer(txt):
                    levels.append([float(m.group(1)), round(p.x, 1), round(p.y, 1)])
                for m in PITCH_RE.finditer(txt):
                    pitches.append([float(m.group(1)), round(p.x, 1), round(p.y, 1)])
            elif t == "HATCH":
                for pth in ezpath.from_hatch(e):
                    add(lay, "hatch", True, [(v.x, v.y) for v in pth.flattening(20)], ent)
            elif t in ("LWPOLYLINE", "POLYLINE"):
                pts = [(v.x, v.y) for v in ezpath.make_path(e).flattening(20)]
                closed = bool(e.is_closed) or (len(pts) >= 4 and math.dist(pts[0], pts[-1]) <= CLOSE_MM)
                if closed or t == "LWPOLYLINE":
                    add(lay, t.lower(), closed, pts, ent)
            elif t == "CIRCLE":
                c = e.dxf.center
                circles.append({"layer": lay, "c": [round(c.x, 1), round(c.y, 1)], "r": round(e.dxf.radius, 1)})
        except Exception:      # a broken entity: the rest still counts
            continue
    return {"outlines": outlines, "circles": circles, "texts": texts, "levels": sorted(levels),
            "pitches": pitches, "dimensions": [[round(m, 1), t] for m, t in vm.read_dimensions(doc)]}


def polygon(o: dict):
    """The outline as a valid shapely Polygon, or None (fewer than 3 points, no area, or several pieces)."""
    import arch_model as am
    return am._poly([tuple(p) for p in o["pts"]])


def solids(outlines: list[dict]) -> list[dict]:
    """Closed outlines as polygons with holes: per layer, biggest first, an outline inside a bigger kept one becomes
    its hole; one that repeats a kept outline is dropped. [{"ids": [...], "layer", "poly"}]."""
    from shapely.geometry import Polygon
    by_layer: dict[str, list] = {}
    for o in outlines:
        if not o["closed"]:
            continue
        p = polygon(o)
        if p is not None:
            by_layer.setdefault(o["layer"], []).append((o["id"], p))
    out = []
    for layer, items in by_layer.items():
        kept: list[dict] = []
        for oid, p in sorted(items, key=lambda it: -it[1].area):
            host = next((k for k in kept if k["outer"].contains(p.representative_point())
                         and k["outer"].area > p.area * 1.001), None)
            if host is None:
                if any(abs(k["outer"].area - p.area) <= 1e-6 * max(p.area, 1.0) and k["outer"].equals_exact(p, 1.0)
                       for k in kept):
                    continue
                kept.append({"ids": [oid], "outer": p, "holes": []})
            elif not any(h.contains(p.representative_point()) for h in host["holes"]):
                host["holes"].append(p)
                host["ids"].append(oid)
        for k in kept:
            poly = Polygon(k["outer"].exterior.coords, [h.exterior.coords for h in k["holes"]])
            out.append({"ids": k["ids"], "layer": layer, "poly": poly})
    return out


def views(outlines: list[dict], plan_box=None) -> dict:
    """{"plan": ids, "others": [[ids], ...], "boxes": [box]}: the plan is plan_box's outlines, else the group with
    the most outlines; every other group is a view (section or elevation) of its own."""
    if not outlines:
        return {"plan": [], "others": [], "boxes": []}
    groups = clusters(outlines)
    boxes = [[round(v) for v in g["box"]] for g in groups]
    if plan_box:
        plan = [o["id"] for o in outlines if within(bounds(o["pts"]), plan_box)]
        others = [[o["id"] for o in g["polys"] if o["id"] not in set(plan)] for g in groups]
    else:
        best = max(groups, key=lambda g: len(g["polys"]))
        plan = [o["id"] for o in best["polys"]]
        others = [[o["id"] for o in g["polys"]] for g in groups if g is not best]
    return {"plan": plan, "others": [ids for ids in others if ids], "boxes": boxes}
