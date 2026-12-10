"""Specialised: a glazed dome or vault (the Yugee rectangular dome skylight). What General cannot draw here is the
glass lifted onto a curved surface; the curb ring and the vertical glass band under it are plain walls.

What the drawing gives, and where it is read from (all lengths mm):
  plan      the glass layers' outlines in the biggest cluster (the plan view): one per pane, an optional round
            opening (a circle on a glass layer near the plan centre, the oculus)
  profile   a second cluster on the glass layers about as wide as the plan (the elevation or section): its upper
            envelope is the dome's height along the centre line
  levels    "LEVEL +17120MM" labels: the curb's base and top, and the datum that turns drawing heights into levels
Pane layout (param layout), "trapezium" by default (Viraj's standing choice, 2026-12-10): the glass is laid out
again in square rings from the opening to the edge, cut by the four corner-to-centre hips and by mullions square to
the edge on a pane_mm grid through the centre line. Every pane is a trapezium (rectangles in the middle of a band,
one 45-degree side at a hip), and the surface is a cloister vault z = spring + rise * p(max(|x| / hw, |y| / hd)) with
p linear between ring lines, so every band is flat and every pane is flat glass. The round opening becomes a square
of the same width. "drawing" keeps the drawn panes on z = spring + rise * p(|x| / hw) * p(|y| / hd), p the profile
scaled to 0..1 (1 at the crown, 0 at the edge): along the centre lines that is the drawn profile; elsewhere it is the
one surface that keeps every edge at the spring height.

Claims: every outline on the glass layers when the plan view holds MIN_PANES or more panes (or when the project's
specials param names this module). Part: glazing, surface, oculus, size, curb_width, levels, centre, and the curb
ring and glass band as walls. Coordinates are model coordinates; the dome centre sits at part["centre"].
"""

from __future__ import annotations

import math
import re
from pathlib import Path

from projectbuilder.general.heights import _num as num
from projectbuilder.general.read import LEVEL_RE, bounds as _bounds, box_gap as _gap  # noqa: F401
from projectbuilder.general.read import clusters, level_fit, within as _within

from . import Special

NAME = "dome_glazing"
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
    "layout": "'trapezium' (default: square rings of flat trapezium panes, square opening) or 'drawing' (the drawn "
              "panes as they are, triangles included)",
    "pane_mm": "mm pitch of the trapezium layout's mullions and rings (default: the typical drawn pane)",
}
MERGED = ("sky_levels",)
SKY_LEVEL_KEYS = ("base", "curb_top")
GLASS_WORDS = ("glass", "glaz")
NOT_GLASS_WORDS = ("base", "sealant", "hatch")
DOME_WORDS = ("dome", "skylight", "vault", "glazing", "glazed")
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
LAYOUTS = ("trapezium", "drawing")
PANE_MM = 1500.0
END_MIN_FRAC = 0.25        # a band's end pane keeps at least this share of pane_mm on its inner edge
MAX_OPEN_U = 0.95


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
    if key == "layout":
        return None if v in LAYOUTS else f"must be one of {LAYOUTS}"
    if key == "pane_mm":
        return None if num(v) and 0 < v <= 20000 else "must be a number of mm between 0 and 20000"
    return "unknown key"


MIN_PANES = 20


# ---------- the raw drawing, as the dome code reads it ----------

def dome_raw(raw: dict, params: dict) -> dict:
    """General's raw drawing in the form the dome code reads: glass outlines (closed, or open triangles and
    outlines whose ends meet), circles on glass layers, LEVEL labels and dimensions."""
    layers = set(params.get("glass_layers") or [])
    ok = (lambda lay: lay in layers) if layers else _is_glass_layer
    polys = [{"id": o["id"], "layer": o["layer"], "pts": [tuple(p) for p in o["pts"]]} for o in raw["outlines"]
             if ok(o["layer"]) and (o["closed"] or _outline_open(o["pts"]))]
    return {"glass_polys": polys, "circles": [c for c in raw.get("circles", []) if ok(c["layer"])],
            "levels": raw.get("levels", []), "dimensions": raw.get("dimensions", [])}


def claims(raw: dict, model: dict, params: dict) -> dict | None:
    d = dome_raw(raw, params)
    v = find_views(d["glass_polys"], params.get("plan_box"), params.get("section_box"))
    panes = pane_polygons(v["plan"])
    forced = NAME in (params.get("specials") or [])
    if not panes or (len(panes) < MIN_PANES and not forced):
        return None
    return {"ids": [p["id"] for p in d["glass_polys"]],
            "why": f"{len(panes)} glass panes in the plan" + (", a section beside it" if v["section"] else "")}


def _shift(pts, dx, dy):
    return [[round(x + dx, 1), round(y + dy, 1)] for x, y in pts]


def build(raw: dict, model: dict, claim: dict, params: dict) -> dict:
    """The dome in the model's frame: computed about the pane centre, then moved by (centre - model origin)."""
    m, c = make_model(dome_raw(raw, params), params)
    centre = m["origin_in_drawing"]
    general_empty = not (model["walls"] or model["roofs"] or model["floors"] or model.get("solids"))
    ox, oy = centre if general_empty else model["origin_in_drawing"]
    dx, dy = round(centre[0] - ox, 1), round(centre[1] - oy, 1)
    walls = [{**w, "start": _shift([w["start"]], dx, dy)[0], "end": _shift([w["end"]], dx, dy)[0]} for w in m["walls"]]
    glazing = [{**g, "outline": _shift(g["outline"], dx, dy)} for g in m["glazing"]]
    oculus = ({**m["oculus"], "centre": _shift([m["oculus"]["centre"]], dx, dy)[0]} if m["oculus"] else None)
    return {"glazing": glazing, "surface": m["surface"], "oculus": oculus, "size": m["size"], "layout": m["layout"],
            "curb_width": m["curb_width"], "levels": m["levels"], "centre": [dx, dy], "walls": walls,
            "origin_in_drawing": centre, "notes": c["notes"], "views": c["views"],
            "glass_m2": c["glass_m2"], "rise_mm": c["rise_mm"]}


def local(part: dict) -> dict:
    """The part with the dome centre at 0 (the frame the dome code works in)."""
    cx, cy = part["centre"]
    return {**part, "glazing": [{**g, "outline": _shift(g["outline"], -cx, -cy)} for g in part["glazing"]],
            "oculus": ({**part["oculus"], "centre": _shift([part["oculus"]["centre"]], -cx, -cy)[0]}
                       if part.get("oculus") else None)}


def part_z(part: dict, x: float, y: float) -> float:
    s = part.get("surface")
    cx, cy = part["centre"]
    return surface_z(s, x - cx, y - cy) if s else part["levels"]["curb_top"]


def verify(raw: dict, model: dict, part: dict, params: dict) -> dict:
    loc = local(part)
    cx, cy = part["centre"]
    ox, oy = model["origin_in_drawing"]
    m = {**loc, "origin_in_drawing": [ox + cx, oy + cy]}
    return check_model(m, dome_raw(raw, params), params)


def problems(part: dict) -> list[str]:
    out = []
    if not part.get("glazing"):
        out.append("dome_glazing: the drawing gave no glass panes: check glass_layers and plan_box")
    if not part.get("surface"):
        out.append("dome_glazing: no dome profile: no section as wide as the plan, or no LEVEL labels")
    return out


def gate(model: dict, part: dict) -> dict:
    lv = part["levels"]
    g = part["glazing"]
    return {
        "metrics": {"panes": len(g), "glass_m2": part["glass_m2"], "size_mm": part["size"],
                    "rise_mm": part["rise_mm"], "oculus_radius": part["oculus"]["radius"] if part.get("oculus") else None},
        "tables": [
            {"title": "Dome levels (mm)", "columns": ["Level", "mm"], "rows": [[k, v] for k, v in lv.items()]},
            {"title": "Dome glass", "columns": ["Item", "Value"],
             "rows": [["panes", len(g)], ["glass area (m2)", part["glass_m2"]],
                      ["plan size (mm)", " x ".join(str(round(x)) for x in part["size"])],
                      ["rise (mm)", part["rise_mm"]],
                      ["pane layout", part.get("layout", "drawing")],
                      ["opening", _opening_text(part.get("oculus"))],
                      ["glass unit thickness (mm)", g[0]["thickness"] if g else None]]}],
        "notes": list(part.get("notes", [])),
    }


def _opening_text(ocu) -> str | None:
    if not ocu:
        return None
    if ocu.get("shape") == "square":
        return f"square {2 * ocu['half'][0]:.0f} x {2 * ocu['half'][1]:.0f} mm"
    return f"round, radius {ocu['radius']:.0f} mm"


def scene(model: dict, part: dict) -> list:
    """The panes as thin solids on the dome surface (their top face on it)."""
    from projectbuilder import export3d
    out = []
    for g in part["glazing"]:
        z = (lambda x, y, h, t=g["thickness"]: part_z(part, x, y) - t * (1 - h))
        out.append((f"glass_{g['id']}", export3d._prism(g["outline"], z), export3d.COLORS["glass"]))
    return out


def render(model: dict, part: dict, png: Path):
    return render_read({**local(part), "levels": part["levels"]}, png)


def _is_glass_layer(name: str) -> bool:
    n = name.lower()
    return any(w in n for w in GLASS_WORDS) and not any(w in n for w in NOT_GLASS_WORDS)


def _outline_open(pts) -> bool:
    """An open polyline that still outlines a piece: a triangle (3 points: a pane cut by a diagonal beam) or one whose
    last point meets its first."""
    return len(pts) == 3 or (len(pts) >= 4 and math.dist(pts[0], pts[-1]) <= CLOSE_MM)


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
    """Height (mm) of the dome surface at model (x, y): spring + rise * p(|x| / hw) * p(|y| / hd), or for a cloister
    vault spring + rise * p(max(|x| / hw, |y| / hd))."""
    if surface.get("kind") == "cloister":
        u = max(abs(x) / surface["half_w"], abs(y) / surface["half_d"])
        return surface["spring"] + surface["rise"] * interp(surface["profile"], u)
    px = interp(surface["profile"], abs(x) / surface["half_w"])      # interp holds the edge value past 1
    py = interp(surface["profile"], abs(y) / surface["half_d"])
    return surface["spring"] + surface["rise"] * px * py


def ring_us(u_open: float, min_half: float, pane: float) -> list[float]:
    """Ring lines as fractions of the half size, from the opening's edge to 1: as many even rings as pane fits."""
    n = max(1, round((1 - u_open) * min_half / pane))
    return [round(u_open + (1 - u_open) * i / n, 6) for i in range(n + 1)]


def trapezium_panes(half_w: float, half_d: float, us: list[float], pane: float) -> list[list[tuple]]:
    """Outlines (counterclockwise, mm about the centre) of the bands between ring lines us, each band cut at the
    hips and by mullions square to the edge at multiples of pane from the centre line (none that would leave an
    end pane narrower than END_MIN_FRAC * pane on its inner edge). Every outline is a trapezium."""
    from shapely.geometry import Polygon
    from shapely.geometry.polygon import orient
    out = []
    for u0, u1 in zip(us, us[1:]):
        for along, ortho, sign, swap in ((half_d, half_w, 1, False), (half_d, half_w, -1, False),
                                         (half_w, half_d, 1, True), (half_w, half_d, -1, True)):
            a0, a1 = u0 * along, u1 * along
            x0, x1 = sign * u0 * ortho, sign * u1 * ortho
            j = int(a0 // pane) + 1
            cuts = [k * pane for k in range(-j, j + 1) if abs(k * pane) < a0 - END_MIN_FRAC * pane]
            cuts = [-a0] + cuts + [a0]
            for i, (lo, hi) in enumerate(zip(cuts, cuts[1:])):
                lo_out = -a1 if i == 0 else lo
                hi_out = a1 if i == len(cuts) - 2 else hi
                pts = [(x0, lo), (x1, lo_out), (x1, hi_out), (x0, hi)]
                if swap:
                    pts = [(y, x) for x, y in pts]
                poly = orient(Polygon(pts), 1.0)
                out.append([(round(x, 1), round(y, 1)) for x, y in list(poly.exterior.coords)[:-1]])
    return out


def drawn_pane_mm(panes) -> float:
    """The typical drawn pane: the median of each pane's longer bounding-box side, PANE_MM with none."""
    import statistics
    sides = [max(q.bounds[2] - q.bounds[0], q.bounds[3] - q.bounds[1]) for q in panes]
    return round(statistics.median(sides), 1) if sides else PANE_MM


def is_trapezium(outline) -> bool:
    """Four corners with at least one pair of opposite sides parallel."""
    if len(outline) != 4:
        return False
    v = [(outline[(k + 1) % 4][0] - outline[k][0], outline[(k + 1) % 4][1] - outline[k][1]) for k in range(4)]
    par = lambda a, b: abs(a[0] * b[1] - a[1] * b[0]) <= 1e-6 * math.hypot(*a) * math.hypot(*b)  # noqa: E731
    return par(v[0], v[2]) or par(v[1], v[3])


def opening_shape(ocu: dict | None):
    """The opening as a shapely polygon (square or round), or None."""
    from shapely.geometry import Point, box
    if not ocu:
        return None
    cx, cy = ocu["centre"]
    if ocu.get("shape") == "square":
        hx, hy = ocu["half"]
        return box(cx - hx, cy - hy, cx + hx, cy + hy)
    return Point(cx, cy).buffer(ocu["radius"], OCULUS_SEGMENTS)


def _trapezium_layout(panes, half_w, half_d, ocu, surface, params, notes):
    """(outlines, opening, surface) of the trapezium layout: see the module docstring."""
    pane = params.get("pane_mm") or drawn_pane_mm(panes)
    min_half = min(half_w, half_d)
    extra = []
    if ocu:
        if math.hypot(*ocu["centre"]) > 1.0:
            notes.append(f"the drawn opening is {math.hypot(*ocu['centre']):.0f} mm off centre: the square opening "
                         "sits at the centre")
        u_open = min(ocu["radius"] / min_half, MAX_OPEN_U)
        ocu = {"centre": [0.0, 0.0], "radius": ocu["radius"], "shape": "square",
               "half": [round(u_open * half_w, 1), round(u_open * half_d, 1)]}
    else:
        u_open = min(pane / 2 / min_half, MAX_OPEN_U)
        hx, hy = round(u_open * half_w, 1), round(u_open * half_d, 1)
        extra = [[(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]]
    us = ring_us(u_open, min_half, pane)
    if surface:
        top = interp(surface["profile"], u_open) or 1.0
        surface = {**surface, "kind": "cloister", "rise": round(surface["rise"] * top, 1),
                   "profile": [[round(u, 4), round(interp(surface["profile"], u) / top, 4)] for u in us]}  # flat inside us[0]
    return extra + trapezium_panes(half_w, half_d, us, pane), ocu, surface


def make_model(raw: dict, params: dict) -> tuple[dict, dict]:
    """(model, contents) from read_drawing's data and the params. Raises ValueError when there is no plan."""
    from shapely.geometry import Point
    v = find_views(raw["glass_polys"], params.get("plan_box"), params.get("section_box"))
    panes = pane_polygons(v["plan"])
    if not panes:
        raise ValueError("no glass panes found: check glass_layers and plan_box (list_specials says what was found)")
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
    layout = params.get("layout") or "trapezium"
    if layout == "trapezium":
        from shapely.geometry import Polygon
        outlines, ocu, surface = _trapezium_layout(panes, half_w, half_d, ocu, surface, params, notes)
        laid, shift, hole = [Polygon(o) for o in outlines], False, None
    else:
        laid, shift, hole = panes, True, (Point(*ocu["centre"]).buffer(ocu["radius"], OCULUS_SEGMENTS) if ocu else None)
    glazing = []
    for i, poly in enumerate(sorted(laid, key=lambda q: (round(q.centroid.y, -2), q.centroid.x)), 1):
        from shapely.affinity import translate
        if shift:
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
    model = {"type": NAME, "units": "mm", "layout": layout, "origin_in_drawing": centre, "levels": levels, "walls": walls, "roofs": [],
             "floors": [], "slab_labels": [], "glazing": glazing, "surface": surface, "oculus": ocu,
             "size": [round(2 * half_w, 1), round(2 * half_d, 1)], "curb_width": round(curb_w, 1)}
    contents = {"type": NAME, "layout": layout, "panes": len(glazing), "glass_m2": round(sum(g["area_m2"] for g in glazing), 2),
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
        drawn = drawn.difference(opening_shape(ocu))
    made = unary_union([Polygon(g["outline"]) for g in model["glazing"]]) if model["glazing"] else Polygon()
    pct = round(100 * made.intersection(drawn).area / drawn.area, 1) if drawn.area else 0.0
    if pct < MIN_OVERLAP_PCT:
        problems.append(f"glass: the model covers only {pct}% of the drawn panes")
    if (params.get("layout") or model.get("layout", "drawing")) == "trapezium":
        problems += [f"pane {g['id']} is not a trapezium ({len(g['outline'])} corners)"
                     for g in model["glazing"] if not is_trapezium(g["outline"])]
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
    if ocu and ocu.get("shape") == "square":
        notes.append(f"square opening {2 * ocu['half'][0]:.0f} x {2 * ocu['half'][1]:.0f} mm at the centre is left "
                     "open (no glass), in place of the drawn round one")
    elif ocu:
        notes.append(f"round opening of radius {ocu['radius']:.0f} mm at the centre is left open (no glass)")
    notes += model_notes(model)
    return {"glass_overlap_pct": pct,
            "problems": problems, "notes": notes}


def model_notes(model: dict) -> list[str]:
    s = model.get("surface")
    if not s:
        return []
    if s.get("kind") == "cloister":
        return ["dome surface: flat bands between square rings (a cloister vault) on the drawn profile, edges at "
                "the spring height: every pane a flat trapezium"]
    return ["dome surface: the drawn profile along both centre lines, edges held at the spring height"]


def render_read(model: dict, out_png: Path, dpi: int = 110) -> dict:
    """What was read: the plan with every pane and the round opening, and the dome profile beside it."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Circle, Polygon as MplPolygon, Rectangle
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
        if o.get("shape") == "square":
            hx, hy = o["half"]
            ax.add_patch(Rectangle((o["centre"][0] - hx, o["centre"][1] - hy), 2 * hx, 2 * hy, fc="white",
                                   ec="#b45309", lw=1.4, zorder=3))
        else:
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


SPECIAL = Special(name=NAME, title="Glazed dome or vault (glass on a curved surface)", claims=claims, build=build,
                  params=PARAMS, merged=MERGED, check_param=check_param, verify=verify, gate=gate, scene=scene,
                  render=render, problems=problems)
