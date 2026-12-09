"""Model type skylight: a glazed dome or vault on a curb (the Yugee rectangular dome skylight).

What the drawing gives, and where it is read from (all lengths mm):
  plan      the glass layers' closed outlines in the biggest cluster (the plan view): one outline per glass pane,
            an optional round opening (a circle on a glass layer near the plan centre, the oculus)
  profile   a second cluster on the glass layers about as wide as the plan (the elevation or section): its upper
            envelope is the dome's height along the centre line
  levels    "LEVEL +17120MM" labels: the curb's base and top, and the datum that turns drawing heights into levels
The model is a curb ring (base to curb top), a vertical glass band up to the dome's spring line, and the glass
panes lifted onto the surface z(x, y) = spring + rise * p(|x| / half width) * p(|y| / half depth), where p is the
profile scaled to 0..1 (1 at the crown, 0 at the edge). Along the centre lines that is exactly the drawn profile;
elsewhere it is the one surface that keeps every edge at the spring height. Revit is not built for this type:
the 3D model is the .glb, .obj and .dae from the scene below.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

from projectbuilder.agent import Tool, obj_schema

from . import ModelType
from ._common import MAX_LIST, drawing_dir, dxf_path, num, read_json, write_json

NAME = "skylight"
PARAMS = {
    "glass_layers": "[layer, ...] glass layers (default: every layer with 'glass' or 'glaz' in its name, "
                    "except base, sealant and hatch layers)",
    "plan_box": "[x0, y0, x1, y1] drawing mm around the plan view, or null (the biggest glass cluster)",
    "section_box": "[x0, y0, x1, y1] drawing mm around the elevation or section, or null (a cluster as wide as "
                   "the plan)",
    "sky_levels": "{base?, curb_top?: mm} curb base and top levels, else the LEVEL +NNNNNMM labels",
    "glass_thickness": "mm of one glass unit (default 30)",
    "curb_width": "mm of the curb and frame ring around the panes (default: what the drawing leaves)",
    "oculus_radius": "mm of the round opening at the dome's centre; 0 = none (default: the drawn circle)",
}
MERGED = ("sky_levels",)
SKY_LEVEL_KEYS = ("base", "curb_top")
GLASS_WORDS = ("glass", "glaz")
NOT_GLASS_WORDS = ("base", "sealant", "hatch")
DOME_WORDS = ("dome", "skylight", "vault", "glazing", "glazed")
LEVEL_RE = re.compile(r"LEVEL\s*([+-]?\d+(?:\.\d+)?)\s*MM", re.I)
DIAMETER_RE = re.compile(r"^\s*(?:D|%%[cC]|Ø|R)\s*\d", re.I)     # "D90", "%%c90", "R45": not the drawn length
CLUSTER_GAP_MM = 1500.0
CLOSE_MM = 1.0
MIN_PANE_M2 = 0.05
FRAME_MIN_INSIDE = 3
THICKNESS_MM = 30.0
CURB_MM = 190.0
VERTICAL_GLASS_MM = 30.0
SECTION_WIDTH_TOL = 0.10
MIN_OVERLAP_PCT = 95.0
LEVEL_TOL_MM = 60.0
PROFILE_BUCKET_MM = 100.0
RAW_VERSION = 2
OCULUS_SEGMENTS = 48


def _strs(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, str) and x for x in v)


def _box(v) -> bool:
    return v is None or (isinstance(v, list) and len(v) == 4 and all(num(x) for x in v) and v[0] < v[2]
                         and v[1] < v[3])


def check_param(key, v) -> str | None:
    if key == "glass_layers":
        return None if _strs(v) else "must be a non-empty list of layer names"
    if key in ("plan_box", "section_box"):
        return None if _box(v) else "must be [x0, y0, x1, y1] with x0 < x1 and y0 < y1, or null"
    if key == "sky_levels":
        ok = isinstance(v, dict) and set(v) <= set(SKY_LEVEL_KEYS) and all(num(x) for x in v.values())
        return None if ok else f"must map some of {SKY_LEVEL_KEYS} to mm numbers"
    if key in ("glass_thickness", "curb_width"):
        return None if num(v) and 0 < v <= 1000 else "must be a number of mm between 0 and 1000"
    if key == "oculus_radius":
        return None if num(v) and 0 <= v <= 50000 else "must be a number of mm, 0 or more"
    return "unknown key"


def detect(rows) -> dict:
    """Glass layers with many closed outlines (panes), dome or skylight wording, LEVEL +NNNNNMM labels."""
    glass = [r for r in rows if _is_glass_layer(r["layer"]) and r["closed_polylines"] >= 20]
    named = [r["layer"] for r in rows if any(w in r["layer"].lower() for w in DOME_WORDS)]
    words = [t for r in rows for t in r.get("sample_texts", []) if any(w in t.lower() for w in DOME_WORDS)]
    levels = [t for r in rows for t in r.get("sample_texts", []) if LEVEL_RE.search(t)]
    score, why = 0.0, []
    if glass:
        score += 0.5
        why.append(f"glass layers with many closed outlines: {[r['layer'] for r in glass][:3]}")
    if named or words:
        score += 0.25
        why.append(f"dome or skylight wording: {(named + words)[:2]}")
    if levels:
        score += 0.15
        why.append(f"level labels like {levels[0]!r}")
    return {"score": score, "why": why or ["no glass layers with panes"]}


def _is_glass_layer(name: str) -> bool:
    n = name.lower()
    return any(w in n for w in GLASS_WORDS) and not any(w in n for w in NOT_GLASS_WORDS)


# ---------- reading the drawing ----------

def read_drawing(dxf: Path, glass_layers=None) -> dict:
    """Everything this type needs from the DXF, as plain data: glass outlines (closed polylines, drawing mm),
    circles on glass layers, LEVEL labels and dimensions. glass_layers None: every glass-looking layer."""
    import ezdxf
    import verify_maitri as vm
    from ezdxf import path as ezpath
    import arch_model as am
    doc = ezdxf.readfile(str(dxf))
    layers = set(glass_layers) if glass_layers else None
    polys, circles, levels = [], [], []
    for e in am._walk(doc.modelspace(), "*"):
        lay, t = e.dxf.layer, e.dxftype()
        if t in ("TEXT", "MTEXT"):
            txt = e.plain_text() if t == "MTEXT" else e.dxf.text
            m = LEVEL_RE.search(txt)
            if m:
                p = e.dxf.insert
                levels.append([float(m.group(1)), round(p.x, 1), round(p.y, 1)])
            continue
        if not (lay in layers if layers else _is_glass_layer(lay)):
            continue
        try:
            if t in ("LWPOLYLINE", "POLYLINE"):
                pts = [(round(v.x, 1), round(v.y, 1)) for v in ezpath.make_path(e).flattening(20)]
                if e.is_closed or _outline_open(pts):
                    polys.append({"layer": lay, "pts": pts})
            elif t == "CIRCLE":
                c = e.dxf.center
                circles.append({"layer": lay, "c": [round(c.x, 1), round(c.y, 1)], "r": round(e.dxf.radius, 1)})
        except Exception:      # a broken entity: the rest still counts
            continue
    return {"glass_polys": polys, "circles": circles, "levels": sorted(levels),
            "dimensions": [[round(m, 1), t] for m, t in vm.read_dimensions(doc)]}


def _outline_open(pts) -> bool:
    """An open polyline that still outlines a piece: a triangle (3 points: a pane cut by a diagonal beam) or one whose
    last point meets its first."""
    return len(pts) == 3 or (len(pts) >= 4 and math.dist(pts[0], pts[-1]) <= CLOSE_MM)


def _bounds(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _gap(a, b) -> float:
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3], 0.0)


def clusters(polys: list[dict], gap=CLUSTER_GAP_MM) -> list[dict]:
    """Single-link groups of outlines whose bounding boxes lie within gap of each other (one drawn view each)."""
    groups: list[dict] = []
    for p in polys:
        b = _bounds(p["pts"])
        near = [g for g in groups if _gap(g["box"], b) <= gap]
        merged = {"box": b, "polys": [p]}
        for g in near:
            groups.remove(g)
            gb = g["box"]
            merged["box"] = (min(merged["box"][0], gb[0]), min(merged["box"][1], gb[1]),
                             max(merged["box"][2], gb[2]), max(merged["box"][3], gb[3]))
            merged["polys"] += g["polys"]
        groups.append(merged)
    return groups


def _within(box, outer) -> bool:
    return box[0] >= outer[0] and box[1] >= outer[1] and box[2] <= outer[2] and box[3] <= outer[3]


def find_views(polys: list[dict], plan_box=None, section_box=None) -> dict:
    """{"plan": [outlines], "section": [outlines], "views": [{box, n}]}: the plan is plan_box's outlines, else the
    cluster with the most outlines; the section is section_box's, else the cluster with the most outlines whose width
    is within SECTION_WIDTH_TOL of the plan's and that is flatter than wide."""
    if not polys:
        return {"plan": [], "section": [], "views": []}
    groups = clusters(polys)
    views = [{"box": [round(v) for v in g["box"]], "n": len(g["polys"])} for g in groups]
    if plan_box:
        plan = [p for p in polys if _within(_bounds(p["pts"]), plan_box)]
    else:
        plan = max(groups, key=lambda g: len(g["polys"]))["polys"]
    if not plan:
        return {"plan": [], "section": [], "views": views}
    pb = _bounds([q for p in plan for q in p["pts"]])
    width = pb[2] - pb[0]
    if section_box:
        section = [p for p in polys if _within(_bounds(p["pts"]), section_box)]
    else:
        pick = [g for g in groups if _gap(g["box"], pb) > 0
                and abs((g["box"][2] - g["box"][0]) - width) <= SECTION_WIDTH_TOL * width
                and (g["box"][3] - g["box"][1]) < (g["box"][2] - g["box"][0])]
        section = max(pick, key=lambda g: len(g["polys"]))["polys"] if pick else []
    return {"plan": plan, "section": section, "views": views}


def level_fit(levels: list[list]) -> dict | None:
    """From [value, x, y] labels: the drawing y of level 0 (mean of y - value) and the spread of the fit."""
    if not levels:
        return None
    offs = [y - v for v, _, y in levels]
    y0 = sum(offs) / len(offs)
    return {"y0": round(y0, 1), "spread": round(max(offs) - min(offs), 1)}


def sky_levels(levels: list[list], params: dict) -> dict:
    """base and curb_top (mm): params first, else the labels: the lowest label above ground is the base, the next
    one up the curb top. Missing ones are left out."""
    out = {}
    above = sorted({v for v, _, _ in levels if v > 0})
    if above:
        out["base"] = above[0]
    if len(above) > 1:
        out["curb_top"] = above[1]
    out.update({k: v for k, v in (params.get("sky_levels") or {}).items()})
    return out


def pane_polygons(plan: list[dict]):
    """Distinct shapely polygons of the plan's outlines (a drawn pane twice counts once), slivers dropped, and
    outlines that only frame the others (they hold the centres of FRAME_MIN_INSIDE or more other outlines)."""
    from shapely.geometry import Point, Polygon
    from shapely.ops import unary_union
    from shapely.validation import make_valid
    seen, out = set(), []
    for p in plan:
        poly = Polygon(p["pts"])
        if not poly.is_valid:      # a crossed outline: keep every lobe (buffer(0) would drop one)
            fixed = make_valid(poly)
            poly = unary_union([g for g in getattr(fixed, "geoms", [fixed]) if g.geom_type in ("Polygon", "MultiPolygon")])
        if poly.is_empty or poly.area < MIN_PANE_M2 * 1e6:
            continue
        key = (round(poly.centroid.x), round(poly.centroid.y), round(poly.area / 1000))
        if key in seen:
            continue
        seen.add(key)
        out.append(poly)
    centres = [Point(q.centroid) for q in out]
    return [q for q in out if sum(q.contains(c) for c in centres) - 1 < FRAME_MIN_INSIDE]


def oculus_from(circles: list[dict], plan_box, centre, radius_param) -> dict | None:
    """The round opening: radius_param when given (0 = none), else the biggest circle whose centre is within a
    tenth of the plan's width of the plan centre."""
    if radius_param is not None:
        return {"centre": [0.0, 0.0], "radius": float(radius_param)} if radius_param > 0 else None
    near = [c for c in circles if math.dist(c["c"], centre) <= 0.1 * (plan_box[2] - plan_box[0])]
    if not near:
        return None
    big = max(near, key=lambda c: c["r"])
    return {"centre": [round(big["c"][0] - centre[0], 1), round(big["c"][1] - centre[1], 1)], "radius": big["r"]}


def envelope(section: list[dict]) -> list[list[float]]:
    """The section's upper envelope: [[r mm from its centre line, y]] from the centre outward, never rising
    with r. Each r is a vertex x of an outline (both sides of the centre averaged, bucketed to 100 mm)."""
    pts = [q for p in section for q in p["pts"]]
    if not pts:
        return []
    x0, _, x1, _ = _bounds(pts)
    cx = (x0 + x1) / 2
    best: dict[int, list[float]] = {}
    for x, y in pts:
        k = round(abs(x - cx) / PROFILE_BUCKET_MM)
        cur = best.setdefault(k, [0.0, -1e18])
        if y > cur[1]:
            best[k] = [abs(x - cx), y]
    prof, top = [], 1e18
    for k in sorted(best):
        r, y = best[k]
        top = min(top, y)
        prof.append([round(r, 1), round(top, 1)])
    return prof


def interp(table: list[list[float]], u: float) -> float:
    """Linear interpolation in a [[u, value]] table sorted by u, clamped at both ends."""
    if u <= table[0][0]:
        return table[0][1]
    for (u0, v0), (u1, v1) in zip(table, table[1:]):
        if u <= u1:
            return v0 + (v1 - v0) * (u - u0) / ((u1 - u0) or 1.0)
    return table[-1][1]


def surface_z(surface: dict, x: float, y: float) -> float:
    """Height (mm) of the dome surface at model (x, y): spring + rise * p(|x| / hw) * p(|y| / hd)."""
    px = interp(surface["profile"], abs(x) / surface["half_w"])      # interp holds the edge value past 1
    py = interp(surface["profile"], abs(y) / surface["half_d"])
    return surface["spring"] + surface["rise"] * px * py


# ---------- step 1 ----------

def _raw_path(ctx) -> Path:
    return drawing_dir(ctx) / "skylight_raw.json"


def raw_drawing(ctx) -> dict:
    """read_drawing of the project's DXF, kept in drawing/skylight_raw.json while the DXF and glass_layers stay the
    same (reading the sheet takes a while)."""
    dxf = dxf_path(ctx)
    layers = ctx.project.params.get("glass_layers")
    stamp = {"v": RAW_VERSION, "dxf_size": dxf.stat().st_size, "dxf_mtime": dxf.stat().st_mtime, "glass_layers": layers}
    cached = read_json(_raw_path(ctx))
    if cached and cached.get("stamp") == stamp:
        return cached["raw"]
    raw = read_drawing(dxf, layers)
    write_json(_raw_path(ctx), {"stamp": stamp, "raw": raw})
    return raw


def scan(ctx, _=None) -> dict:
    """What the glass layers hold: the drawn views (box and outline count), which is taken as plan and section,
    the levels and the round opening. Use it to choose plan_box, section_box or glass_layers."""
    raw = raw_drawing(ctx)
    p = ctx.project.params
    v = find_views(raw["glass_polys"], p.get("plan_box"), p.get("section_box"))
    return {"views": v["views"][:MAX_LIST], "plan_outlines": len(v["plan"]), "section_outlines": len(v["section"]),
            "levels": raw["levels"][:MAX_LIST], "datum": level_fit(raw["levels"]),
            "circles": raw["circles"][:MAX_LIST], "dimensions": len(raw["dimensions"])}


def extra_tools(ctx) -> list[Tool]:
    return [Tool("skylight_scan", "skylight: the views found on the glass layers (box, outline count), which one is "
                 "the plan and which the section, the LEVEL labels and the round opening.", obj_schema(),
                 lambda inp: scan(ctx, inp))]


def make_model(raw: dict, params: dict) -> tuple[dict, dict]:
    """(model, contents) from read_drawing's data and the params. Raises ValueError when there is no plan."""
    from shapely.geometry import Point
    v = find_views(raw["glass_polys"], params.get("plan_box"), params.get("section_box"))
    panes = pane_polygons(v["plan"])
    if not panes:
        raise ValueError("no glass panes found: check glass_layers and plan_box (skylight_scan lists the views)")
    from shapely.ops import unary_union
    pb = unary_union(panes).bounds
    centre = [round((pb[0] + pb[2]) / 2, 1), round((pb[1] + pb[3]) / 2, 1)]
    half_w, half_d = (pb[2] - pb[0]) / 2, (pb[3] - pb[1]) / 2
    fit = level_fit(raw["levels"])
    lv = sky_levels(raw["levels"], params)
    prof = envelope(v["section"])
    notes = []
    surface = None
    if prof and fit:
        crown, spring = prof[0][1] - fit["y0"], prof[-1][1] - fit["y0"]
        rise = crown - spring
        half_e = prof[-1][0] or 1.0
        surface = {"spring": round(spring, 1), "rise": round(rise, 1), "half_w": round(half_w, 1),
                   "half_d": round(half_d, 1),
                   "profile": [[round(r / half_e, 4), round((y - fit["y0"] - spring) / (rise or 1.0), 4)]
                               for r, y in prof]}
    elif prof:
        notes.append("no LEVEL labels: dome heights cannot be tied to levels")
    thick = params.get("glass_thickness") or THICKNESS_MM
    margin = 0.0
    if v["plan"]:
        allb = _bounds([q for p in v["plan"] for q in p["pts"]])
        margin = max(0.0, ((allb[2] - allb[0]) - (pb[2] - pb[0])) / 2)
    curb_w = params.get("curb_width") or margin or CURB_MM
    ocu = oculus_from(raw["circles"], pb, centre, params.get("oculus_radius"))
    hole = Point(*ocu["centre"]).buffer(ocu["radius"], OCULUS_SEGMENTS) if ocu else None
    glazing = []
    for i, poly in enumerate(sorted(panes, key=lambda q: (round(q.centroid.y, -2), q.centroid.x)), 1):
        from shapely.affinity import translate
        poly = translate(poly, -centre[0], -centre[1])
        if hole is not None:
            poly = poly.difference(hole)
        parts = [poly] if poly.geom_type == "Polygon" else [g for g in getattr(poly, "geoms", []) if g.geom_type == "Polygon"]
        for j, g in enumerate(q for q in parts if q.area >= MIN_PANE_M2 * 1e6):
            glazing.append({"id": f"G{i:03d}" + (f"-{j + 1}" if j else ""),
                            "outline": [[round(x, 1), round(y, 1)] for x, y in list(g.exterior.coords)[:-1]],
                            "area_m2": round(g.area / 1e6, 3), "thickness": thick})
    base, curb_top = lv.get("base"), lv.get("curb_top")
    if base is None:
        notes.append("no base level: the curb starts at 0")
        base = 0.0
    if curb_top is None or curb_top <= base:
        curb_top = base + 780.0
        notes.append(f"no curb top level: assumed {curb_top:.0f} mm")
    spring_abs = surface["spring"] if surface else curb_top + 1000.0
    levels = {"base": base, "curb_top": curb_top, "spring": round(spring_abs, 1),
              "crown": round(spring_abs + surface["rise"], 1) if surface else None}
    walls = (_ring(half_w + curb_w / 2, half_d + curb_w / 2, curb_w, base, curb_top, "wall")
             + _ring(half_w, half_d, VERTICAL_GLASS_MM, curb_top, max(spring_abs, curb_top), "glass"))
    model = {"type": NAME, "units": "mm", "origin_in_drawing": centre, "levels": levels, "walls": walls, "roofs": [],
             "floors": [], "slab_labels": [], "glazing": glazing, "surface": surface, "oculus": ocu,
             "size": [round(2 * half_w, 1), round(2 * half_d, 1)], "curb_width": round(curb_w, 1)}
    contents = {"type": NAME, "panes": len(glazing), "glass_m2": round(sum(g["area_m2"] for g in glazing), 2),
                "size_mm": model["size"], "levels": levels, "oculus_radius": ocu["radius"] if ocu else None,
                "rise_mm": surface["rise"] if surface else None, "views": len(v["views"]),
                "has": {"glazing": bool(glazing), "profile": surface is not None}, "notes": notes,
                "origin": centre, "walls_modelled": len(walls)}
    return model, contents


def _ring(hw, hd, thick, base, top, kind) -> list[dict]:
    """Four wall segments around a rectangle hw by hd (centre lines), base to top."""
    pts = [(-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)]
    return [{"kind": kind, "start": list(a), "end": list(b), "thickness": thick, "base": base, "top": top}
            for a, b in zip(pts, pts[1:] + pts[:1])]


def build(ctx) -> dict:
    raw = raw_drawing(ctx)
    model, contents = make_model(raw, ctx.project.params)
    d = drawing_dir(ctx)
    write_json(d / "model.json", model)
    write_json(d / "contents.json", contents)
    render_read(model, d / "read.png")
    return {**contents, "read_plan": "drawing/read.png"}


def verify(ctx) -> dict:
    raw = raw_drawing(ctx)
    model = read_json(drawing_dir(ctx) / "model.json")
    if model is None:
        raise FileNotFoundError("no model.json yet: call build_model first")
    rep = check_model(model, raw, ctx.project.params)
    write_json(drawing_dir(ctx) / "verify.json", rep)
    rep = dict(rep)
    rep["bad_dimensions"] = rep["bad_dimensions"][:MAX_LIST]
    return rep


def bad_dimensions(dims: list[list]) -> list[dict]:
    """Dimensions whose typed number differs from the drawn length, leaving out diameter and radius labels
    (D90, %%c90, R45), which show a size that is not the measured chord."""
    import verify_maitri as vm
    return vm.bad_dimensions([(m, t) for m, t in dims if not DIAMETER_RE.match(t or "")])


def check_model(model: dict, raw: dict, params: dict) -> dict:
    """verify.json: the model against the drawing. Problems stop the gate, notes are for the reviewer."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    from shapely.affinity import translate
    problems, notes = [], []
    v = find_views(raw["glass_polys"], params.get("plan_box"), params.get("section_box"))
    ox, oy = model["origin_in_drawing"]
    drawn = unary_union([translate(p, -ox, -oy) for p in pane_polygons(v["plan"])])
    ocu = model.get("oculus")
    if ocu:
        from shapely.geometry import Point
        drawn = drawn.difference(Point(*ocu["centre"]).buffer(ocu["radius"], OCULUS_SEGMENTS))
    made = unary_union([Polygon(g["outline"]) for g in model["glazing"]]) if model["glazing"] else Polygon()
    pct = round(100 * made.intersection(drawn).area / drawn.area, 1) if drawn.area else 0.0
    if pct < MIN_OVERLAP_PCT:
        problems.append(f"glass: the model covers only {pct}% of the drawn panes")
    fit = level_fit(raw["levels"])
    if fit and fit["spread"] > LEVEL_TOL_MM:
        notes.append(f"LEVEL labels disagree by {fit['spread']:.0f} mm about where level 0 is on the sheet")
    lv = model["levels"]
    wanted = sky_levels(raw["levels"], params)
    for k in SKY_LEVEL_KEYS:
        if k in wanted and abs(lv[k] - wanted[k]) > 0.5:
            problems.append(f"{k} level is {lv[k]} but the drawing says {wanted[k]}")
    if not model.get("surface"):
        problems.append("no dome height: the glass layers have no section as wide as the plan "
                        "(set section_box), or no LEVEL labels")
    else:
        s = model["surface"]
        if s["rise"] <= 0:
            problems.append("the section gives no rise: the crown is not above the spring line")
        if lv["spring"] < lv["curb_top"]:
            problems.append(f"the dome starts at {lv['spring']} mm, below the curb top at {lv['curb_top']} mm")
        ps = [p for _, p in s["profile"]]
        if any(b > a + 1e-9 for a, b in zip(ps, ps[1:])):
            problems.append("the dome profile rises again towards the edge")
    bad = bad_dimensions(raw["dimensions"])
    if bad:
        problems.append(f"{len(bad)} dimensions show a number that is not the drawn length")
    if ocu:
        notes.append(f"round opening of radius {ocu['radius']:.0f} mm at the centre is left open (no glass)")
    notes += model_notes(model)
    return {"dimensions": len(raw["dimensions"]), "bad_dimensions": bad, "glass_overlap_pct": pct,
            "problems": problems, "notes": notes}


def model_notes(model: dict) -> list[str]:
    s = model.get("surface")
    out = ["dome surface: the drawn profile along both centre lines, edges held at the spring height"] if s else []
    return out


def contents_problems(contents: dict) -> list[str]:
    out = []
    if not contents["has"]["glazing"]:
        out.append("the drawing gave no glass panes: check glass_layers and plan_box")
    if not contents["has"]["profile"]:
        out.append("no dome profile: the drawing has no section as wide as the plan, or no LEVEL labels")
    return out


def gate_view(ctx, model: dict, contents: dict) -> dict:
    lv = model["levels"]
    return {
        "metrics": {k: contents[k] for k in ("panes", "glass_m2", "size_mm", "rise_mm", "oculus_radius", "has",
                                             "walls_modelled")},
        "tables": [
            {"title": "Levels (mm)", "columns": ["Level", "mm"], "rows": [[k, v] for k, v in lv.items()]},
            {"title": "Glass", "columns": ["Item", "Value"],
             "rows": [["panes", contents["panes"]], ["glass area (m2)", contents["glass_m2"]],
                      ["plan size (mm)", " x ".join(str(round(x)) for x in model["size"])],
                      ["rise (mm)", contents["rise_mm"]], ["round opening radius (mm)", contents["oculus_radius"]],
                      ["glass unit thickness (mm)", model["glazing"][0]["thickness"] if model["glazing"] else None]]}],
        "notes": list(contents["notes"]),
    }


# ---------- the read plan (drawing/read.png) ----------

def render_read(model: dict, out_png: Path, dpi: int = 110) -> dict:
    """What was read: the plan with every pane and the round opening, and the dome profile beside it."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle, Polygon as MplPolygon
    out_png = Path(out_png)
    fig, (ax, ax2) = plt.subplots(1, 2, figsize=(12, 6), gridspec_kw={"width_ratios": [1.1, 1]})
    hw, hd = model["size"][0] / 2, model["size"][1] / 2
    ring = model["curb_width"]
    ax.add_patch(MplPolygon([(-hw - ring, -hd - ring), (hw + ring, -hd - ring), (hw + ring, hd + ring),
                             (-hw - ring, hd + ring)], closed=True, fc="#e5e7eb", ec="#6b7280", lw=1.0, zorder=1))
    for g in model["glazing"]:
        ax.add_patch(MplPolygon(g["outline"], closed=True, fc="#93c5fd", ec="#1d4ed8", lw=0.6, alpha=0.85, zorder=2))
    if model.get("oculus"):
        o = model["oculus"]
        ax.add_patch(Circle(o["centre"], o["radius"], fc="white", ec="#b45309", lw=1.4, zorder=3))
        ax.text(o["centre"][0], o["centre"][1], "opening", ha="center", va="center", fontsize=9, zorder=4)
    ax.set_aspect("equal")
    ax.autoscale_view()
    ax.margins(0.06)
    ax.set_xlabel("mm (model frame, plan centre at 0)")
    ax.grid(True, lw=0.3, color="#d1d5db")
    s, lv = model.get("surface"), model["levels"]
    if s:
        us = [i / 40 for i in range(41)]
        zs = [surface_z({**s, "half_d": 1.0}, u * s["half_w"], 0.0) for u in us]
        ax2.plot([-u * hw for u in reversed(us)] + [u * hw for u in us], list(reversed(zs)) + zs, color="#1d4ed8", lw=2)
    for name, z in (("curb base", lv["base"]), ("curb top", lv["curb_top"])):
        ax2.axhline(z, color="#9ca3af", lw=0.8, ls="--")
        ax2.text(-hw, z, f" {name} {z:.0f}", va="bottom", fontsize=8, color="#4b5563")
    ax2.set_xlabel("mm along the centre line")
    ax2.set_ylabel("level (mm)")
    ax2.grid(True, lw=0.3, color="#d1d5db")
    ax2.set_title("Dome profile (centre line)", fontsize=10)
    rise = s["rise"] if s else None
    ax.set_title(f"What was read: {len(model['glazing'])} glass panes, "
                 f"{model['size'][0] / 1000:.1f} x {model['size'][1] / 1000:.1f} m"
                 + (f", rise {rise / 1000:.2f} m" if rise else ", no dome height"), fontsize=11)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=dpi, bbox_inches="tight")
    plt.close(fig)
    return {"png": str(out_png), "panes": len(model["glazing"])}


# ---------- step 2: the 3D scene; no Revit build for this type ----------

def scene(model: dict, panels=()):
    """Curb ring and vertical glass band like walls_roofs' walls, the panes as thin solids on the dome surface, and
    any imported panels."""
    from projectbuilder import export3d
    sc = export3d.model_scene({**model, "roofs": [], "floors": []}, panels)
    s = model.get("surface")
    for g in model.get("glazing", []):
        z = (lambda x, y, h, t=g["thickness"]: surface_z(s, x, y) - t * (1 - h)) if s else \
            (lambda x, y, h, t=g["thickness"]: model["levels"]["curb_top"] - t * (1 - h))
        sc.add_geometry(export3d._paint(export3d._prism(g["outline"], z), export3d.COLORS["glass"]),
                        node_name=f"glass_{g['id']}", geom_name=f"glass_{g['id']}")
    return sc


NO_REVIT = "skylight has no Revit build: the 3D model is the .glb, .obj and .dae"


def build_revit(ctx, d) -> dict:
    return {"skipped": NO_REVIT, "failed_steps": [], "counts": None}


def readback_revit(ctx, d) -> dict:
    return {"skipped": NO_REVIT}


def verify_revit(ctx, d) -> dict:
    return {"skipped": NO_REVIT, "problems": [], "notes": [NO_REVIT]}


TYPE = ModelType(name=NAME, title="Glazed dome or vault skylight", params=PARAMS, merged=MERGED,
                 check_param=check_param, detect=detect, extra_tools=extra_tools, build=build, verify=verify,
                 contents_problems=contents_problems, gate_view=gate_view, scene=scene, build_revit=build_revit,
                 readback_revit=readback_revit, verify_revit=verify_revit, extra={"revit": False, "revit_note": NO_REVIT})
