"""Step 1: read and clean the drawing.

DWG -> DXF, layers and labels listed, project parameters set (validated), roofs cleaned (clean_roof), walls,
slabs and levels built (arch_model), the drawing checked against the model (verify_maitri helpers) and a plan
PNG rendered. Every output goes in projects/<name>/drawing/. The agent never writes geometry: it only picks
parameters, and set_params rejects anything outside PARAM_SCHEMA.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from projectbuilder.agent import Tool, obj_schema

from . import StepContext, StepSpec, empty_gate

STEP = "drawing"
LEVEL_KEYS = ("EGL", "Slab top", "Lintel", "Roof eave")
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
COMPONENT_KINDS = ("roof_tiles", "spandrel", "facade", "railing", "floor", "fins", "louvers")
WALL_FROM = ("hatch", "polyline", "both")
PARAM_SCHEMA = {
    "layer_map": "{wall: [layer], glass: [layer], stone: [layer], wall_from?: hatch|polyline|both}",
    "roof_layers": "[layer, ...]",
    "levels": "{EGL?, Slab top?, Lintel?, Roof eave?: mm}",
    "north_deg": "number, degrees from drawing up to north",
    "slope_down": "{roof id: N|NE|E|SE|S|SW|W|NW}",
    "roof_offset": "[dx, dy] mm or null",
    "ground_box": "[x0, y0, x1, y1] or null (whole drawing)",
    "clad": "{name, thickness mm} or null",
    "site": "{lat, lon, tz}",
    "components": f"[{', '.join(COMPONENT_KINDS)}]",
}
MERGED = ("levels", "slope_down")      # set per key, so answers to separate questions add up
MAX_LIST = 30
REFINE_STEPS = (4000, 2000, 1000, 500, 250, 100)    # mm, roof_offset_fit's local search


# ---------- params ----------

def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _strs(v, allow_empty=True) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v) and (allow_empty or bool(v))


def _check(key, v) -> str | None:
    """None when v is a valid value for key, else the reason."""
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
        if not isinstance(v, dict) or not set(v) <= set(LEVEL_KEYS) or not all(_num(x) for x in v.values()):
            return f"must map some of {LEVEL_KEYS} to mm numbers"
    elif key == "north_deg":
        if not _num(v) or not -360 <= v <= 360:
            return "must be a number of degrees (-360 to 360)"
    elif key == "slope_down":
        if not isinstance(v, dict) or not all(isinstance(k, str) and x in COMPASS for k, x in v.items()):
            return f"must map roof ids to one of {COMPASS}"
    elif key == "roof_offset":
        if v is not None and not (isinstance(v, list) and len(v) == 2 and all(_num(x) for x in v)):
            return "must be [dx, dy] in mm or null"
    elif key == "ground_box":
        if v is not None and not (isinstance(v, list) and len(v) == 4 and all(_num(x) for x in v)
                                  and v[0] < v[2] and v[1] < v[3]):
            return "must be [x0, y0, x1, y1] with x0 < x1 and y0 < y1, or null"
    elif key == "clad":
        if v is not None and not (isinstance(v, dict) and set(v) == {"name", "thickness"}
                                  and isinstance(v["name"], str) and _num(v["thickness"]) and v["thickness"] > 0):
            return "must be {name, thickness mm > 0} or null"
    elif key == "site":
        if not (isinstance(v, dict) and set(v) == {"lat", "lon", "tz"} and _num(v["lat"]) and _num(v["lon"])
                and -90 <= v["lat"] <= 90 and -180 <= v["lon"] <= 180 and isinstance(v["tz"], str) and v["tz"]):
            return "must be {lat -90..90, lon -180..180, tz name}"
    elif key == "components":
        if not (isinstance(v, list) and all(x in COMPONENT_KINDS for x in v)):
            return f"must be a list of {COMPONENT_KINDS}"
    else:
        return "unknown key"
    return None


def validate_params(raw: dict) -> tuple[dict, dict]:
    """(good, rejected {key: reason})."""
    good, bad = {}, {}
    for k, v in raw.items():
        why = _check(k, v)
        if why is None:
            good[k] = v
        else:
            bad[k] = why
    return good, bad


# ---------- files ----------

def _dir(ctx: StepContext) -> Path:
    return ctx.project.step_dir(STEP)


def _dxf(ctx: StepContext) -> Path:
    p = _dir(ctx) / "drawing.dxf"
    if not p.is_file():
        raise FileNotFoundError("no drawing.dxf yet: call dwg_to_dxf first")
    return p


def _read_json(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _write_json(p: Path, data) -> None:
    p.write_text(json.dumps(data, indent=1), encoding="utf-8")


def _box(ctx):
    b = ctx.project.params.get("ground_box")
    return tuple(b) if b else None


def _layers(ctx):
    import arch_model as am
    return am.read_layers(_dxf(ctx), box_=_box(ctx), layer_map=ctx.project.params.get("layer_map"), blocks="*")


def _texts(ents) -> list[str]:
    return [e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text for e in ents if e.dxftype() in ("TEXT", "MTEXT")]


# ---------- tools ----------

def dwg_to_dxf(ctx: StepContext, _=None) -> dict:
    src = ctx.project.input_dwg()
    out = _dir(ctx) / "drawing.dxf"
    if src.suffix.lower() == ".dxf":
        shutil.copy2(src, out)
    else:
        import clean_roof
        clean_roof.dwg_to_dxf(src, out)
    return {"dxf": str(out), "bytes": out.stat().st_size}


def list_layers(ctx: StepContext, _=None) -> list[dict]:
    import arch_model as am
    import ezdxf
    doc = ezdxf.readfile(str(_dxf(ctx)))
    rows: dict[str, dict] = {}
    for e in am._walk(doc.modelspace(), "*"):
        r = rows.setdefault(e.dxf.layer, {"layer": e.dxf.layer, "entities": 0, "closed_polylines": 0,
                                         "hatches": 0, "sample_texts": []})
        r["entities"] += 1
        t = e.dxftype()
        if t == "HATCH":
            r["hatches"] += 1
        elif t in ("LWPOLYLINE", "POLYLINE") and e.is_closed:
            r["closed_polylines"] += 1
        elif t in ("TEXT", "MTEXT") and len(r["sample_texts"]) < 3:
            txt = " ".join(_texts([e])[0].split())[:80]
            if txt and txt not in r["sample_texts"]:
                r["sample_texts"].append(txt)
    return sorted(rows.values(), key=lambda r: (-r["entities"], r["layer"]))


def read_labels(ctx: StepContext, _=None) -> dict:
    import arch_model as am
    import clean_roof
    import ezdxf
    import verify_maitri as vm
    dxf = _dxf(ctx)
    doc = ezdxf.readfile(str(dxf))
    texts = _texts(am._walk(doc.modelspace(), "*"))
    slabs = am.read_slab_labels(dxf, box_=_box(ctx), blocks="*")
    notes = clean_roof.find_notes(doc.modelspace())
    return {"levels": vm.level_labels(texts),
            "slab_labels": [list(s) for s in slabs][:MAX_LIST],
            "roof_notes": [{"text": n.text, "at": [round(n.anchor[0], 1), round(n.anchor[1], 1)]}
                           for n in notes][:MAX_LIST]}


def set_params(ctx: StepContext, inp: dict) -> dict:
    try:
        raw = json.loads(inp["params_json"])
    except (json.JSONDecodeError, TypeError) as e:
        return {"accepted": [], "rejected": {"params_json": f"not valid JSON: {e}"}}
    if not isinstance(raw, dict):
        return {"accepted": [], "rejected": {"params_json": "must be a JSON object"}}
    good, bad = validate_params(raw)
    p = ctx.project.params
    for k, v in good.items():
        p[k] = {**(p.get(k) or {}), **v} if k in MERGED else v
    ctx.project.save()
    return {"accepted": sorted(good), "rejected": bad, "params": p}


def clean_roofs(ctx: StepContext, _=None) -> dict:
    import clean_roof
    import ezdxf
    params = ctx.project.params
    north = params.get("north_deg", 0.0)
    lm = params.get("layer_map") or {}
    walls = tuple(x for k in ("wall", "glass", "stone") for x in lm.get(k, [])) or clean_roof.WALL_LAYERS
    doc = ezdxf.readfile(str(_dxf(ctx)))
    roofs = clean_roof.clean(doc, north, roof_layers=tuple(params.get("roof_layers") or clean_roof.ROOF_LAYERS),
                             wall_layers=walls)
    summary = clean_roof.roofs_summary(roofs, north)
    _write_json(_dir(ctx) / "roofs.json", summary)
    out = {"roofs": [{k: r[k] for k in ("id", "pitch_deg", "plan_area_m2", "preference", "notes")}
                     for r in summary["roofs"]]}
    try:     # the cleaned DXF is only a picture for people; clean_roof's purge can leave a dimstyle broken
        doc.saveas(_dir(ctx) / "roofs_clean.dxf")
    except Exception as e:
        out["warning"] = f"roofs_clean.dxf not written ({type(e).__name__}: {e}); roofs.json is complete"
    return out


def _roofs_json(ctx) -> dict:
    return _read_json(_dir(ctx) / "roofs.json", {"roofs": []})


def roof_offset_fit(ctx: StepContext, _=None) -> list[dict]:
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


def build_model(ctx: StepContext, _=None) -> dict:
    import arch_model as am
    params = ctx.project.params
    dxf = _dxf(ctx)
    layers = _layers(ctx)
    rj = dict(_roofs_json(ctx))
    rj["north_deg_from_drawing_up"] = params.get("north_deg", rj.get("north_deg_from_drawing_up", 0.0))
    offset = params.get("roof_offset") or [0, 0]
    slope = params.get("slope_down") or {}
    mp = {"levels": params.get("levels") or {}, "slope_down": slope, "roof_offset": offset,
          "origin": am.auto_origin(layers, rj, offset)}
    model = am.build_model(layers, rj, labels=am.read_slab_labels(dxf, box_=_box(ctx), blocks="*"), params=mp)
    contents = am.drawing_contents(layers, rj)
    contents.update({
        "roofs_modelled": [r["id"] for r in model["roofs"]],
        "roofs_without_drain": [r["id"] for r in rj["roofs"] if r.get("pitch_deg") and r["id"] not in slope],
        "roofs_without_pitch": [r["id"] for r in rj["roofs"] if not r.get("pitch_deg")],
        "walls_modelled": sum(w["kind"] == "wall" for w in model["walls"]),
        "glass_modelled": sum(w["kind"] == "glass" for w in model["walls"]),
        "stone_modelled": sum(w["kind"] == "stone" for w in model["walls"]),
        "floors": [[f["id"], f["top"]] for f in model["floors"]],
        "levels": model["levels"], "origin": model["origin_in_drawing"]})
    _write_json(_dir(ctx) / "model.json", model)
    _write_json(_dir(ctx) / "contents.json", contents)
    from projectbuilder.readplan import render_read
    missing = ([f"{r} (no drain direction)" for r in contents["roofs_without_drain"]]
               + [f"{r} (no pitch)" for r in contents["roofs_without_pitch"]])
    render_read(model, _dir(ctx) / "read.png", north_deg=params.get("north_deg") or 0.0, missing=missing)
    return {**contents, "read_plan": f"{STEP}/read.png"}


def verify_drawing(ctx: StepContext, _=None) -> dict:
    """verify_maitri.check_dwg, but reading the walls with this project's box and layer map."""
    import arch_model as am
    import ezdxf
    import verify_maitri as vm
    from shapely.affinity import translate
    model = _read_json(_dir(ctx) / "model.json")
    if model is None:
        raise FileNotFoundError("no model.json yet: call build_model first")
    dxf = _dxf(ctx)
    doc = ezdxf.readfile(str(dxf))
    dims = vm.read_dimensions(doc)
    texts = _texts(am._walk(doc.modelspace(), "*"))
    layers = _layers(ctx)
    ox, oy = model["origin_in_drawing"]

    def moved(key):
        return [translate(p, -ox, -oy) for p in layers.get(key, [])]

    rep = {"dimensions": len(dims), "bad_dimensions": vm.bad_dimensions(dims), "labels": vm.level_labels(texts),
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
    _write_json(_dir(ctx) / "verify.json", rep)
    rep["bad_dimensions"] = rep["bad_dimensions"][:MAX_LIST]
    return rep


def render_plan(ctx: StepContext, _=None) -> dict:
    import render_preview
    b = _box(ctx)
    view = (b[0], b[2], b[1], b[3]) if b else None
    png = render_preview.render(_dxf(ctx), _dir(ctx) / "plan.png", view=view, dpi=100)
    return {"png": str(png)}


def tools(ctx: StepContext) -> list[Tool]:
    none = obj_schema()

    def t(name, desc, fn, schema=none):
        return Tool(name, desc, schema, lambda inp: fn(ctx, inp))

    return [
        t("dwg_to_dxf", "Convert the project's DWG to drawing/drawing.dxf (AutoCAD). Call first.", dwg_to_dxf),
        t("list_layers", "Every layer with entity, closed-polyline and hatch counts and three sample texts.",
          list_layers),
        t("read_labels", "Level labels (TOC, B.O. SLAB, Roof angle), SLAB LVL labels with positions, and the "
          "roof notes.", read_labels),
        t("set_params", "Set project parameters from a JSON object. Keys: " + json.dumps(PARAM_SCHEMA)
          + ". levels and slope_down add to what is set. Returns the rejected keys with reasons.",
          set_params, obj_schema(params_json={"type": "string"})),
        t("clean_roofs", "Find and number the roofs on roof_layers (clean_roof) and write roofs.json.",
          clean_roofs),
        t("roof_offset_fit", "For candidate roof shifts, the share of roof area over the building footprint, "
          "best first. Use it to choose roof_offset or to ask.", roof_offset_fit),
        t("build_model", "Build walls, roofs, slabs and levels from the drawing with the current params and "
          "write model.json. Reports what the drawing has and roofs still missing a drain direction.",
          build_model),
        t("verify_drawing", "Check the model against the drawing: levels, slab labels, dimensions, wall cover.",
          verify_drawing),
        t("render_plan", "Render the ground plan to drawing/plan.png for the reviewer.", render_plan),
    ]


# ---------- check and gate ----------

def check(ctx: StepContext) -> list[str]:
    d = _dir(ctx)
    contents = _read_json(d / "contents.json")
    if not (d / "model.json").is_file() or contents is None:
        return ["model.json missing: run build_model"]
    problems = []
    if not contents["has"]["roofs"] and not contents["has"]["walls"]:
        problems.append("the drawing gave no roofs and no walls: check the layer map and roof layers")
    verify = _read_json(d / "verify.json")
    if verify is None:
        problems.append("verify_drawing has not run")
    elif (d / "verify.json").stat().st_mtime < (d / "model.json").stat().st_mtime:
        problems.append("verify_drawing is older than model.json: run it again")
    else:
        problems += verify["problems"]
    return problems


def gate_images(d: Path) -> list[str]:
    """What was read (read.png) first, shown in the centre; the drawing itself (plan.png) after it."""
    return [f"{STEP}/{n}" for n in ("read.png", "plan.png") if (d / n).is_file()]


def gate(ctx: StepContext) -> dict:
    d = _dir(ctx)
    summary = ctx.project.step(STEP).get("summary", "")
    model, contents = _read_json(d / "model.json"), _read_json(d / "contents.json")
    if model is None or contents is None:
        return empty_gate(summary)
    verify = _read_json(d / "verify.json", {"problems": [], "notes": []})
    g = empty_gate(summary)
    g["metrics"] = {k: contents[k] for k in ("roofs", "walls", "glass", "stone", "has", "walls_modelled",
                                             "glass_modelled", "stone_modelled")}
    g["images"] = gate_images(d)
    g["tables"] = [
        {"title": "Levels (mm)", "columns": ["Level", "mm"], "rows": [[k, v] for k, v in model["levels"].items()]},
        {"title": "Roofs", "columns": ["Roof", "Pitch (deg)", "Drains", "Eave (mm)"],
         "rows": [[r["id"], r["pitch_deg"], ctx.project.params.get("slope_down", {}).get(r["id"]), r["eave_mm"]]
                  for r in model["roofs"]]}]
    g["notes"] = ([f"problem: {p}" for p in verify["problems"]] + verify["notes"]
                  + [f"roof {r} has no drain direction, not modelled" for r in contents["roofs_without_drain"]]
                  + [f"roof {r} has no pitch, not modelled" for r in contents["roofs_without_pitch"]])
    return g


SPEC = StepSpec(name=STEP, title="Read + clean drawing", tools=tools, check=check, gate=gate)
