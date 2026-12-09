"""Model type walls_roofs: houses like Maitri, with walls (hatches or closed polylines), pitched roofs, slabs and
levels. Wraps the existing tools: clean_roof (roofs), arch_model (walls, slabs, levels, roof planes),
verify_maitri (drawing and Revit checks), dynamo/maitri_revit.py and maitri_readback.py (Revit), export3d
(glb, obj and dae). Every behaviour is the one step 1 and step 2 had before model types existed.
"""

from __future__ import annotations

import json

from projectbuilder.agent import Tool, obj_schema
from projectbuilder.revit_job import run_fresh

from . import ROOT, ModelType
from ._common import (MAX_LIST, drawing_dir, dxf_path, failed_steps, model_json, num, read_json, revit, texts,
                      write_json)

NAME = "walls_roofs"
LEVEL_KEYS = ("EGL", "Slab top", "Lintel", "Roof eave")
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
WALL_FROM = ("hatch", "polyline", "both")
PARAMS = {
    "layer_map": "{wall: [layer], glass: [layer], stone: [layer], wall_from?: hatch|polyline|both}",
    "roof_layers": "[layer, ...]",
    "levels": "{EGL?, Slab top?, Lintel?, Roof eave?: mm}",
    "slope_down": "{roof id: N|NE|E|SE|S|SW|W|NW}",
    "roof_offset": "[dx, dy] mm or null",
    "ground_box": "[x0, y0, x1, y1] or null (whole drawing)",
    "clad": "{name, thickness mm} or null",
}
MERGED = ("levels", "slope_down")
REFINE_STEPS = (4000, 2000, 1000, 500, 250, 100)    # mm, roof_offset_fit's local search
BUILD_SCRIPT = ROOT / "dynamo" / "maitri_revit.py"
READBACK_SCRIPT = ROOT / "dynamo" / "maitri_readback.py"
ROOF_WORDS = ("roof",)
WALL_WORDS = ("wall", "brick", "masonry", "stone")


def _strs(v, allow_empty=True) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v) and (allow_empty or bool(v))


def check_param(key, v) -> str | None:
    if key == "layer_map":
        if not isinstance(v, dict) or not set(v) <= {"wall", "glass", "stone", "wall_from"}:
            return "needs keys wall, glass, stone (lists of layer names) and optional wall_from"
        if not all(_strs(v[k]) for k in ("wall", "glass", "stone") if k in v):
            return "wall, glass and stone must be lists of layer names"
        if "wall_from" in v and v["wall_from"] not in WALL_FROM:
            return f"wall_from must be one of {WALL_FROM}"
    elif key == "roof_layers":
        if not _strs(v, allow_empty=False):
            return "must be a non-empty list of layer names"
    elif key == "levels":
        if not isinstance(v, dict) or not set(v) <= set(LEVEL_KEYS) or not all(num(x) for x in v.values()):
            return f"must map some of {LEVEL_KEYS} to mm numbers"
    elif key == "slope_down":
        if not isinstance(v, dict) or not all(isinstance(k, str) and x in COMPASS for k, x in v.items()):
            return f"must map roof ids to one of {COMPASS}"
    elif key == "roof_offset":
        if v is not None and not (isinstance(v, list) and len(v) == 2 and all(num(x) for x in v)):
            return "must be [dx, dy] in mm or null"
    elif key == "ground_box":
        if v is not None and not (isinstance(v, list) and len(v) == 4 and all(num(x) for x in v)
                                  and v[0] < v[2] and v[1] < v[3]):
            return "must be [x0, y0, x1, y1] with x0 < x1 and y0 < y1, or null"
    elif key == "clad":
        if v is not None and not (isinstance(v, dict) and set(v) == {"name", "thickness"}
                                  and isinstance(v["name"], str) and num(v["thickness"]) and v["thickness"] > 0):
            return "must be {name, thickness mm > 0} or null"
    else:
        return "unknown key"
    return None


def detect(rows) -> dict:
    """Roof layers with closed outlines, and wall layers drawn as hatches or closed polylines."""
    roofs = [r["layer"] for r in rows if any(w in r["layer"].lower() for w in ROOF_WORDS) and r["closed_polylines"]]
    walls = [r["layer"] for r in rows if any(w in r["layer"].lower() for w in WALL_WORDS)
             and (r["hatches"] or r["closed_polylines"])]
    labels = [t for r in rows for t in r.get("sample_texts", [])
              if any(w in t.lower() for w in ("roof angle", "toc", "slab", "b.o."))]
    score, why = 0.15, ["the default type: walls, roofs and slabs"]
    if roofs:
        score += 0.45
        why.append(f"roof layers with outlines: {roofs[:3]}")
    if walls:
        score += 0.3
        why.append(f"wall layers with hatches or closed polylines: {walls[:3]}")
    if labels:
        score += 0.1
        why.append(f"house level labels: {labels[:2]}")
    return {"score": score, "why": why}


# ---------- step 1 ----------

def _box(ctx):
    b = ctx.project.params.get("ground_box")
    return tuple(b) if b else None


def _layers(ctx):
    import arch_model as am
    return am.read_layers(dxf_path(ctx), box_=_box(ctx), layer_map=ctx.project.params.get("layer_map"), blocks="*")


def _roofs_json(ctx) -> dict:
    return read_json(drawing_dir(ctx) / "roofs.json", {"roofs": []})


def clean_roofs(ctx, _=None) -> dict:
    import clean_roof
    import ezdxf
    params = ctx.project.params
    north = params.get("north_deg", 0.0)
    lm = params.get("layer_map") or {}
    walls = tuple(x for k in ("wall", "glass", "stone") for x in lm.get(k, [])) or clean_roof.WALL_LAYERS
    doc = ezdxf.readfile(str(dxf_path(ctx)))
    roofs = clean_roof.clean(doc, north, roof_layers=tuple(params.get("roof_layers") or clean_roof.ROOF_LAYERS),
                             wall_layers=walls)
    summary = clean_roof.roofs_summary(roofs, north)
    write_json(drawing_dir(ctx) / "roofs.json", summary)
    out = {"roofs": [{k: r[k] for k in ("id", "pitch_deg", "plan_area_m2", "preference", "notes")}
                     for r in summary["roofs"]]}
    try:     # the cleaned DXF is only a picture for people; clean_roof's purge can leave a dimstyle broken
        clean_roof.save_dxf(doc, drawing_dir(ctx) / "roofs_clean.dxf")
    except Exception as e:
        out["warning"] = f"roofs_clean.dxf not written ({type(e).__name__}: {e}); roofs.json is complete"
    return out


def roof_offset_fit(ctx, _=None) -> list[dict]:
    """Candidates: no shift, and every pairing of the roofs' and the footprint's bounding-box edges and
    centres (roof plans drawn on a separate sheet beside the ground plan). Best five, best first."""
    import arch_model as am
    from shapely.geometry import MultiPoint
    layers = _layers(ctx)
    rj = _roofs_json(ctx)
    walls = [q for k in (am.WALL_LAYER, am.GLASS_LAYER, am.STONE_LAYER) for q in layers.get(k, [])]
    pts = [tuple(p) for r in rj["roofs"] for p in r["outline_mm"]]
    cands = [(0, 0)]
    if walls and pts:
        fx0, fy0, fx1, fy1 = am.footprint(walls).bounds
        rx0, ry0, rx1, ry1 = MultiPoint(pts).bounds
        dxs = (fx0 - rx0, fx1 - rx1, (fx0 + fx1 - rx0 - rx1) / 2)
        dys = (fy0 - ry0, fy1 - ry1, (fy0 + fy1 - ry0 - ry1) / 2)
        cands += [(round(dx, 1), round(dy, 1)) for dx in dxs for dy in dys]
    fits = am.roof_offset_fit(rj, layers, list(dict.fromkeys(cands)))
    if fits[0]["cover"] > 0:     # walk from the best candidate while a step in x or y raises the cover
        best = fits[0]
        for step in REFINE_STEPS:
            moved = True
            while moved:
                x, y = best["offset"]
                near = [(round(x + step, 1), y), (round(x - step, 1), y), (x, round(y + step, 1)),
                        (x, round(y - step, 1))]
                top = am.roof_offset_fit(rj, layers, near)[0]
                moved = top["cover"] > best["cover"]
                if moved:
                    best = top
        fits = sorted([best] + [f for f in fits if f["offset"] != best["offset"]], key=lambda f: -f["cover"])
    return fits[:5]


def extra_tools(ctx) -> list[Tool]:
    none = obj_schema()
    return [
        Tool("clean_roofs", "walls_roofs: find and number the roofs on roof_layers (clean_roof) and write "
             "roofs.json.", none, lambda inp: clean_roofs(ctx, inp)),
        Tool("roof_offset_fit", "walls_roofs: for candidate roof shifts, the share of roof area over the building "
             "footprint, best first. Use it to choose roof_offset or to ask.", none,
             lambda inp: roof_offset_fit(ctx, inp)),
    ]


def build(ctx) -> dict:
    import arch_model as am
    params = ctx.project.params
    dxf = dxf_path(ctx)
    layers = _layers(ctx)
    rj = dict(_roofs_json(ctx))
    rj["north_deg_from_drawing_up"] = params.get("north_deg", rj.get("north_deg_from_drawing_up", 0.0))
    offset = params.get("roof_offset") or [0, 0]
    slope = params.get("slope_down") or {}
    mp = {"levels": params.get("levels") or {}, "slope_down": slope, "roof_offset": offset,
          "origin": am.auto_origin(layers, rj, offset)}
    model = am.build_model(layers, rj, labels=am.read_slab_labels(dxf, box_=_box(ctx), blocks="*"), params=mp)
    model["type"] = NAME
    contents = am.drawing_contents(layers, rj)
    contents.update({
        "type": NAME,
        "roofs_modelled": [r["id"] for r in model["roofs"]],
        "roofs_without_drain": [r["id"] for r in rj["roofs"] if r.get("pitch_deg") and r["id"] not in slope],
        "roofs_without_pitch": [r["id"] for r in rj["roofs"] if not r.get("pitch_deg")],
        "walls_modelled": sum(w["kind"] == "wall" for w in model["walls"]),
        "glass_modelled": sum(w["kind"] == "glass" for w in model["walls"]),
        "stone_modelled": sum(w["kind"] == "stone" for w in model["walls"]),
        "floors": [[f["id"], f["top"]] for f in model["floors"]],
        "levels": model["levels"], "origin": model["origin_in_drawing"]})
    d = drawing_dir(ctx)
    write_json(d / "model.json", model)
    write_json(d / "contents.json", contents)
    from projectbuilder.readplan import render_read
    missing = ([f"{r} (no drain direction)" for r in contents["roofs_without_drain"]]
               + [f"{r} (no pitch)" for r in contents["roofs_without_pitch"]])
    render_read(model, d / "read.png", north_deg=params.get("north_deg") or 0.0, missing=missing)
    return {**contents, "read_plan": "drawing/read.png"}


def verify(ctx) -> dict:
    """verify_maitri.check_dwg, but reading the walls with this project's box and layer map."""
    import arch_model as am
    import ezdxf
    import verify_maitri as vm
    from shapely.affinity import translate
    d = drawing_dir(ctx)
    model = read_json(d / "model.json")
    if model is None:
        raise FileNotFoundError("no model.json yet: call build_model first")
    dxf = dxf_path(ctx)
    doc = ezdxf.readfile(str(dxf))
    dims = vm.read_dimensions(doc)
    txt = texts(am._walk(doc.modelspace(), "*"))
    layers = _layers(ctx)
    ox, oy = model["origin_in_drawing"]

    def moved(key):
        return [translate(p, -ox, -oy) for p in layers.get(key, [])]

    rep = {"dimensions": len(dims), "bad_dimensions": vm.bad_dimensions(dims), "labels": vm.level_labels(txt),
           "walls": vm.area_overlap(moved(am.WALL_LAYER), [w for w in model["walls"] if w["kind"] == "wall"]),
           "stone": vm.area_overlap(moved(am.STONE_LAYER),
                                    [w for w in model["walls"] if w["kind"] in ("wall", "stone")])}
    problems, notes = vm.check_levels(rep["labels"], model)
    p2, n2 = vm.check_slab_labels(am.read_slab_labels(dxf, box_=_box(ctx), blocks="*"), model)
    problems += p2
    notes += n2
    if rep["bad_dimensions"]:
        problems.append(f"{len(rep['bad_dimensions'])} dimensions show a number that is not the drawn length")
    for k in ("walls", "stone"):
        if rep[k]["dwg_m2"] and rep[k]["overlap_pct"] < vm.MIN_WALL_OVERLAP_PCT:
            problems.append(f"{k}: model covers only {rep[k]['overlap_pct']}% of the DWG hatch")
    rep["problems"], rep["notes"] = problems, notes
    write_json(d / "verify.json", rep)
    rep["bad_dimensions"] = rep["bad_dimensions"][:MAX_LIST]
    return rep


def contents_problems(contents: dict) -> list[str]:
    if not contents["has"]["roofs"] and not contents["has"]["walls"]:
        return ["the drawing gave no roofs and no walls: check the layer map and roof layers"]
    return []


def gate_view(ctx, model: dict, contents: dict) -> dict:
    return {
        "metrics": {k: contents[k] for k in ("roofs", "walls", "glass", "stone", "has", "walls_modelled",
                                             "glass_modelled", "stone_modelled")},
        "tables": [
            {"title": "Levels (mm)", "columns": ["Level", "mm"], "rows": [[k, v] for k, v in model["levels"].items()]},
            {"title": "Roofs", "columns": ["Roof", "Pitch (deg)", "Drains", "Eave (mm)"],
             "rows": [[r["id"], r["pitch_deg"], ctx.project.params.get("slope_down", {}).get(r["id"]), r["eave_mm"]]
                      for r in model["roofs"]]}],
        "notes": ([f"roof {r} has no drain direction, not modelled" for r in contents["roofs_without_drain"]]
                  + [f"roof {r} has no pitch, not modelled" for r in contents["roofs_without_pitch"]]),
    }


def scene(model: dict, panels=()):
    from projectbuilder import export3d
    return export3d.model_scene(model, panels)


# ---------- step 2: Revit ----------

def _clad_mm(ctx) -> float:
    clad = ctx.project.params.get("clad")
    return float(clad["thickness"]) if clad else 0.0


def build_revit(ctx, d) -> dict:
    rv = revit(ctx)
    g = {"MODEL": str(model_json(ctx)), "DWG": str(ctx.project.input_dwg().resolve()),
         "RVT": str(d / "model.rvt"), "RESULT": str(d / "build.json"), "CHECKS": str(d),
         "CLAD": ctx.project.params.get("clad")}
    build_ = run_fresh(rv, "build_revit", BUILD_SCRIPT, g, d / "build.json", d,
                       ("model.rvt", "build.json", "readback.json", "revit_check.json"))
    return {"failed_steps": failed_steps(build_), "counts": build_.get("counts"),
            "revit_fixes": build_.get("revit_fixes"), "rvt": g["RVT"]}


def readback_revit(ctx, d) -> dict:
    rv = revit(ctx)
    if not (d / "model.rvt").is_file():
        raise FileNotFoundError("no model/model.rvt: call build_revit first")
    g = {"RVT": str(d / "model.rvt"), "OUT": str(d / "readback.json")}
    rb = run_fresh(rv, "readback_revit", READBACK_SCRIPT, g, d / "readback.json", d,
                   ("readback.json", "revit_check.json"))
    if "error" in rb:
        raise RuntimeError("readback failed in Revit:\n" + str(rb["error"])[-1500:])
    return {"walls": len(rb["walls"]), "floors": len(rb["floors"]), "roofs": len(rb["roofs"]),
            "linked": any(x.get("linked") for x in rb.get("link", []))}


def verify_revit(ctx, d) -> dict:
    import verify_maitri as vm
    rb = read_json(d / "readback.json")
    if rb is None:
        raise FileNotFoundError("no model/readback.json: call readback_revit first")
    model = read_json(model_json(ctx))
    rep = vm.check_revit(model, rb, clad_mm=_clad_mm(ctx))
    (d / "revit_check.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return {"problems": rep["problems"][:30], "notes": rep["notes"],
            "walls": {"model": rep["walls"]["model"], "revit": rep["walls"]["revit"]}}


TYPE = ModelType(name=NAME, title="Walls, roofs and slabs (houses)", params=PARAMS, merged=MERGED,
                 check_param=check_param, detect=detect, extra_tools=extra_tools, build=build, verify=verify,
                 contents_problems=contents_problems, gate_view=gate_view, scene=scene, build_revit=build_revit,
                 readback_revit=readback_revit, verify_revit=verify_revit)
