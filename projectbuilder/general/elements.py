"""Raw drawing + params -> model.json and contents.json (General's part; Specialised modules add theirs after).

    build(raw, params, roofs_json, slab_labels, claimed=()) -> (model, contents)

Walls, glass, stone, roofs and floor slabs go through tools/arch_model.py exactly as the Maitri house did (so its
Revit script keeps working): arch_layers hands it the wall, glass and stone polygons by role instead of by fixed
layer names. Solid layers become prisms (outline with holes, base and top from heights.py) in the plan view.
Outlines a Specialised module claimed (claimed ids) are left out of all of it. Layers with outlines that no role
names are listed in contents["unassigned"] (and model["leftovers"]) with the role their name suggests.
"""

from __future__ import annotations

import math

from . import heights as hg
from . import read, roles

WALL_FROM = ("hatch", "polyline", "both")


def wall_from(params: dict) -> str:
    return params.get("wall_from") or (params.get("layer_map") or {}).get("wall_from") or "hatch"


def _box(params):
    b = params.get("ground_box")
    return tuple(b) if b else None


def _in_box(o, box) -> bool:
    import arch_model as am
    return am._in_box([tuple(p) for p in o["pts"]], box)


def arch_layers(raw: dict, role_of: dict, params: dict, claimed: set) -> tuple[dict, list[str]]:
    """({WALL_LAYER: [Polygon], GLASS_LAYER: [...], STONE_LAYER: [...]}, used outline ids): what
    arch_model.read_layers reads, by role. Walls from hatches, closed polylines or both (wall_from); glass and stone
    from LWPOLYLINEs; only inside ground_box when it is set."""
    import arch_model as am
    key = {"wall": am.WALL_LAYER, "glass": am.GLASS_LAYER, "stone": am.STONE_LAYER}
    wf = wall_from(params)
    box = _box(params)
    out = {k: [] for k in key.values()}
    used = []
    hatches: dict = {}           # one hatch's paths: the islands become holes of the path around them
    for o in raw["outlines"]:
        if o["kind"] == "hatch":
            hatches.setdefault(o.get("entity", o["id"]), []).append(o)
    joined = {}
    for paths in hatches.values():
        if len(paths) > 1:
            for s in read.solids(paths):
                joined[s["ids"][0]] = s["poly"]
                joined.update({i: None for i in s["ids"][1:]})
    for o in raw["outlines"]:
        role = role_of.get(o["layer"])
        if role not in key or o["id"] in claimed:
            continue
        if role == "wall":
            ok = (o["kind"] == "hatch" and wf in ("hatch", "both")) or \
                 (o["kind"] == "lwpolyline" and o["closed"] and wf in ("polyline", "both"))
        else:
            ok = o["kind"] == "lwpolyline"
        if not ok or not _in_box(o, box):
            continue
        p = joined[o["id"]] if o["id"] in joined else read.polygon(o)
        if p is not None:
            out[key[role]].append(p)
            used.append(o["id"])
    return out, used


def _ring(coords, ox, oy):
    return [[round(x - ox, 1), round(y - oy, 1)] for x, y in list(coords)[:-1]]


def build(raw: dict, params: dict, roofs_json: dict, slab_labels, claimed=frozenset()):
    import arch_model as am
    claimed = set(claimed)
    role_of = roles.layer_roles(raw["outlines"], params)
    layers, used = arch_layers(raw, role_of, params, claimed)
    rj = dict(roofs_json)
    rj["north_deg_from_drawing_up"] = params.get("north_deg", rj.get("north_deg_from_drawing_up", 0.0))
    offset = params.get("roof_offset") or [0, 0]
    slope = params.get("slope_down") or {}
    box = _box(params)

    # solids and unassigned layers: closed outlines in the plan view (ground_box, else the biggest group)
    live = [o for o in raw["outlines"] if o["id"] not in claimed and role_of.get(o["layer"]) != "ignore"
            and _in_box(o, box)]
    plan = set(read.views([o for o in live if o["closed"]], params.get("plan_box"))["plan"])
    in_plan = [o for o in live if o["id"] in plan]
    solid_layers = roles.layers_with(role_of, "solid")
    shapes = read.solids([o for o in in_plan if o["layer"] in solid_layers])
    hts = hg.heights({**raw, "outlines": [o for o in raw["outlines"] if o["id"] not in claimed]},
                     sorted({s["layer"] for s in shapes}), params)

    origin = params.get("origin") or am.auto_origin(layers, rj, offset)
    if not (layers[am.WALL_LAYER] or layers[am.GLASS_LAYER] or layers[am.STONE_LAYER] or rj.get("roofs")) \
            and shapes and not params.get("origin"):
        x0 = min(s["poly"].bounds[0] for s in shapes)
        y0 = min(s["poly"].bounds[1] for s in shapes)
        origin = [float(math.floor(x0 / 1000) * 1000), float(math.floor(y0 / 1000) * 1000)]
    mp = {"levels": params.get("levels") or {}, "slope_down": slope, "roof_offset": offset, "origin": origin}
    model = am.build_model(layers, rj, labels=list(slab_labels or []), params=mp)
    ox, oy = model["origin_in_drawing"]
    model["solids"] = [{"id": f"S{i}", "layer": s["layer"], "outline": _ring(s["poly"].exterior.coords, ox, oy),
                        "holes": [_ring(h.coords, ox, oy) for h in s["poly"].interiors],
                        "base": hts[s["layer"]]["base"], "top": hts[s["layer"]]["top"]}
                       for i, s in enumerate(sorted(shapes, key=lambda s: (s["layer"], s["poly"].bounds)), 1)]
    used += [i for s in shapes for i in s["ids"]]

    unassigned = {}
    for o in in_plan:
        if role_of.get(o["layer"]) != "unassigned" or not o["closed"]:
            continue
        p = read.polygon(o)
        r = unassigned.setdefault(o["layer"], {"layer": o["layer"], "outlines": 0, "area_m2": 0.0,
                                               "suggest": roles.suggest(o["layer"]), "ids": []})
        r["outlines"] += 1
        r["ids"].append(o["id"])
        r["area_m2"] += p.area / 1e6 if p is not None else 0.0
    left = sorted(({**r, "area_m2": round(r["area_m2"], 2)} for r in unassigned.values()),
                  key=lambda r: (-r["outlines"], r["layer"]))
    model["leftovers"] = left
    model["special"] = {}
    model["engine"] = "general"

    contents = am.drawing_contents(layers, rj)
    contents["has"]["solids"] = bool(model["solids"])
    contents.update({
        "roles": role_of,
        "roofs_modelled": [r["id"] for r in model["roofs"]],
        "roofs_without_drain": [r["id"] for r in rj.get("roofs", []) if r.get("pitch_deg") and r["id"] not in slope],
        "roofs_without_pitch": [r["id"] for r in rj.get("roofs", []) if not r.get("pitch_deg")],
        "walls_modelled": sum(w["kind"] == "wall" for w in model["walls"]),
        "glass_modelled": sum(w["kind"] == "glass" for w in model["walls"]),
        "stone_modelled": sum(w["kind"] == "stone" for w in model["walls"]),
        "solids": len(model["solids"]), "heights": hts,
        "guessed": sorted(k for k, v in hts.items() if v["source"] == "default"),
        "floors": [[f["id"], f["top"]] for f in model["floors"]],
        "levels": model["levels"], "origin": model["origin_in_drawing"],
        "unassigned": left, "claimed": len(claimed), "used_outlines": len(used)})
    return model, contents
