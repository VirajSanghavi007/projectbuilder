"""The General engine as the steps use it: parameters, step 1 (build, verify, gate) and step 2 (Revit).

Step 1, build(ctx): read the DXF once (drawing/raw.json caches it), clean the roofs when there are roof layers and
no roofs.json yet, run General then the Specialised modules that claim something (special.apply), and write
model.json, contents.json, specials.json (the modules used), read.png (General's read plan) and read_<module>.png
(each module's own). verify(ctx) checks General's part against the drawing and asks each module to check its own.

Step 2: the one Revit script (dynamo/maitri_revit.py) builds walls, slabs and roofs natively and every solid and
Specialised part as a DirectShape from model/meshes.json; maitri_readback.py reads it back; verify_revit compares.
"""

from __future__ import annotations

import json
import re

from projectbuilder.agent import Tool, obj_schema
from projectbuilder.revit_job import run_fresh

from . import ROOT, elements, heights, read, roles
from .files import MAX_LIST, drawing_dir, dxf_path, failed_steps, model_json, num, read_json, revit, write_json

COMPONENT_KINDS = ("roof_tiles", "spandrel", "facade", "railing", "floor", "fins", "louvers")
LEVEL_KEYS = ("EGL", "Slab top", "Lintel", "Roof eave")
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
REFINE_STEPS = (4000, 2000, 1000, 500, 250, 100)    # mm, roof_offset_fit's local search
BUILD_SCRIPT = ROOT / "dynamo" / "maitri_revit.py"
READBACK_SCRIPT = ROOT / "dynamo" / "maitri_readback.py"
RAW_VERSION = 1
DIAMETER_RE = re.compile(r"^\s*(?:D|%%[cC]|Ø|R)\s*\d", re.I)     # "D90", "%%c90", "R45": not the drawn length
SOLID_MIN_MM = 1.0

COMMON_PARAMS = {
    "north_deg": "number, degrees from drawing up to north",
    "site": "{lat, lon, tz}",
    "components": f"[{', '.join(COMPONENT_KINDS)}]",
}
GENERAL_PARAMS = {
    "layer_roles": "{layer: wall|glass|stone|roof|solid|ignore|unassigned}: what each layer is (list_layers "
                   "suggests roles; unassigned layers are not modelled)",
    "wall_from": "hatch|polyline|both: which outlines on wall layers are walls (default hatch)",
    "layer_heights": "{layer: {base?, top?: mm}} for solid layers (default: a section beside the plan, else the "
                     "LEVEL labels, else 0 to 3000)",
    "levels": "{EGL?, Slab top?, Lintel?, Roof eave?: mm} for walls, glass, slabs and roofs",
    "slope_down": "{roof id: N|NE|E|SE|S|SW|W|NW}: the side each roof drains to",
    "roof_offset": "[dx, dy] mm or null: shift of the roof plan onto the ground plan",
    "ground_box": "[x0, y0, x1, y1] or null (whole drawing): the ground plan",
    "plan_box": "[x0, y0, x1, y1] or null: the plan view for solids (default: the biggest group of outlines)",
    "clad": "{name, thickness mm} or null: cladding on the outside of masonry walls in Revit",
    "specials": "[module, ...] or null (every module that claims something): which Specialised modules run",
}
GENERAL_MERGED = ("levels", "slope_down", "layer_roles", "layer_heights")
LEGACY = ("model_type", "layer_map", "roof_layers")


# ---------- params ----------

def _strs(v, allow_empty=True) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v) and (allow_empty or bool(v))


def _box_ok(v) -> bool:
    return v is None or (isinstance(v, list) and len(v) == 4 and all(num(x) for x in v)
                         and v[0] < v[2] and v[1] < v[3])


def _check_general(key, v) -> str | None:
    from projectbuilder import special
    if key == "north_deg":
        return None if num(v) and -360 <= v <= 360 else "must be a number of degrees (-360 to 360)"
    if key == "site":
        ok = (isinstance(v, dict) and set(v) == {"lat", "lon", "tz"} and num(v["lat"]) and num(v["lon"])
              and -90 <= v["lat"] <= 90 and -180 <= v["lon"] <= 180 and isinstance(v["tz"], str) and v["tz"])
        return None if ok else "must be {lat -90..90, lon -180..180, tz name}"
    if key == "components":
        return None if isinstance(v, list) and all(x in COMPONENT_KINDS for x in v) else \
            f"must be a list of {COMPONENT_KINDS}"
    if key == "layer_roles":
        return roles.check_roles(v)
    if key == "wall_from":
        return None if v in elements.WALL_FROM else f"must be one of {elements.WALL_FROM}"
    if key == "layer_heights":
        return heights.check_layer_heights(v)
    if key == "levels":
        ok = isinstance(v, dict) and set(v) <= set(LEVEL_KEYS) and all(num(x) for x in v.values())
        return None if ok else f"must map some of {LEVEL_KEYS} to mm numbers"
    if key == "slope_down":
        ok = isinstance(v, dict) and all(isinstance(k, str) and x in COMPASS for k, x in v.items())
        return None if ok else f"must map roof ids to one of {COMPASS}"
    if key == "roof_offset":
        ok = v is None or (isinstance(v, list) and len(v) == 2 and all(num(x) for x in v))
        return None if ok else "must be [dx, dy] in mm or null"
    if key in ("ground_box", "plan_box"):
        return None if _box_ok(v) else "must be [x0, y0, x1, y1] with x0 < x1 and y0 < y1, or null"
    if key == "clad":
        ok = v is None or (isinstance(v, dict) and set(v) == {"name", "thickness"} and isinstance(v["name"], str)
                           and num(v["thickness"]) and v["thickness"] > 0)
        return None if ok else "must be {name, thickness mm > 0} or null"
    if key == "specials":
        ok = v is None or (_strs(v) and all(x in special.specials() for x in v))
        return None if ok else f"must be null or a list of {sorted(special.specials())}"
    return "unknown key"


def _check_legacy(key, v) -> str | None:
    if key == "model_type":
        return None if v in ("walls_roofs", "skylight") else "model types are gone: set layer_roles and specials"
    if key == "layer_map":
        ok = isinstance(v, dict) and set(v) <= {"wall", "glass", "stone", "wall_from"} and \
            all(_strs(v[k]) for k in ("wall", "glass", "stone") if k in v) and \
            v.get("wall_from", "hatch") in elements.WALL_FROM
        return None if ok else "needs wall, glass, stone (lists of layer names) and optional wall_from"
    if key == "roof_layers":
        return None if _strs(v, allow_empty=False) else "must be a non-empty list of layer names"
    return "unknown key"


def param_owner(key):
    """'general', 'legacy', a Special, or None."""
    from projectbuilder import special
    if key in COMMON_PARAMS or key in GENERAL_PARAMS:
        return "general"
    if key in LEGACY:
        return "legacy"
    return next((s for s in special.specials().values() if key in s.params), None)


def check_param(key, v) -> str | None:
    owner = param_owner(key)
    if owner is None:
        return "unknown key"
    if owner == "general":
        return _check_general(key, v)
    if owner == "legacy":
        return _check_legacy(key, v)
    return owner.check_param(key, v)


def param_schema() -> dict[str, str]:
    from projectbuilder import special
    out = {**COMMON_PARAMS, **GENERAL_PARAMS}
    for s in special.specials().values():
        out.update({k: f"{d} (special {s.name})" for k, d in s.params.items()})
    return out


def merged_keys() -> set[str]:
    from projectbuilder import special
    return set(GENERAL_MERGED) | {k for s in special.specials().values() for k in s.merged}


def translate_params(params: dict) -> dict:
    """Params from before the General engine (model types) in today's keys: layer_map and roof_layers become
    layer_roles (and wall_from), model_type skylight becomes specials [dome_glazing], model_type walls_roofs goes."""
    p = dict(params)
    if not any(k in p for k in LEGACY):
        return p
    given = roles.legacy_roles(p)
    replaced = set(given.values()) | {r for r in ("wall", "glass", "stone") if r in (p.get("layer_map") or {})}
    if "roof_layers" in p:
        replaced.add("roof")
    if replaced:      # the old keys named every layer of their role: they replace that role's layers
        kept = {k: v for k, v in (p.get("layer_roles") or {}).items() if v not in replaced}
        p["layer_roles"] = {**kept, **given}
    lm = p.pop("layer_map", None) or {}
    if lm.get("wall_from") and "wall_from" not in p:
        p["wall_from"] = lm["wall_from"]
    p.pop("roof_layers", None)
    if p.pop("model_type", None) == "skylight" and "specials" not in p:
        p["specials"] = ["dome_glazing"]
    return p


# ---------- reading ----------

def raw_drawing(ctx) -> dict:
    """read.read_drawing of the project's DXF, cached in drawing/raw.json while the DXF stays the same."""
    dxf = dxf_path(ctx)
    stamp = {"v": RAW_VERSION, "dxf_size": dxf.stat().st_size, "dxf_mtime": dxf.stat().st_mtime}
    p = drawing_dir(ctx) / "raw.json"
    cached = read_json(p)
    if cached and cached.get("stamp") == stamp:
        return cached["raw"]
    raw = read.read_drawing(dxf)
    p.write_text(json.dumps({"stamp": stamp, "raw": raw}), encoding="utf-8")
    return raw


def _roles(ctx, raw=None) -> dict:
    return roles.layer_roles((raw or raw_drawing(ctx))["outlines"], ctx.project.params)


def _box(ctx):
    b = ctx.project.params.get("ground_box")
    return tuple(b) if b else None


def _roofs_json(ctx) -> dict:
    return read_json(drawing_dir(ctx) / "roofs.json", {"roofs": []})


def clean_roofs(ctx, _=None) -> dict:
    """clean_roof on the roof layers: numbered roof outlines with pitch and notes, in drawing/roofs.json."""
    import clean_roof
    import ezdxf
    params = ctx.project.params
    north = params.get("north_deg", 0.0)
    rl = _roles(ctx)
    roof_layers = tuple(roles.layers_with(rl, "roof"))
    if not roof_layers:
        write_json(drawing_dir(ctx) / "roofs.json", {"roofs": []})
        return {"roofs": [], "note": "no layer has the roof role: set layer_roles"}
    doc = ezdxf.readfile(str(dxf_path(ctx)))
    found = clean_roof.clean(doc, north, roof_layers=roof_layers,
                             wall_layers=tuple(roles.layers_with(rl, "wall", "glass", "stone")))
    summary = clean_roof.roofs_summary(found, north)
    write_json(drawing_dir(ctx) / "roofs.json", summary)
    out = {"roofs": [{k: r[k] for k in ("id", "pitch_deg", "plan_area_m2", "preference", "notes")}
                     for r in summary["roofs"]]}
    try:     # the cleaned DXF is only a picture for people; clean_roof's purge can leave a dimstyle broken
        clean_roof.save_dxf(doc, drawing_dir(ctx) / "roofs_clean.dxf")
    except Exception as e:
        out["warning"] = f"roofs_clean.dxf not written ({type(e).__name__}: {e}); roofs.json is complete"
    return out


def roof_offset_fit(ctx, _=None) -> list[dict]:
    """Candidates: no shift, and every pairing of the roofs' and the footprint's bounding-box edges and centres
    (roof plans drawn on a separate sheet beside the ground plan). Best five, best first."""
    import arch_model as am
    from shapely.geometry import MultiPoint
    raw = raw_drawing(ctx)
    layers, _ = elements.arch_layers(raw, _roles(ctx, raw), ctx.project.params, set())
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


def list_specials(ctx, _=None) -> dict:
    """What each Specialised module would claim in this drawing, and the modules other projects use."""
    from projectbuilder import special
    raw = raw_drawing(ctx)
    model, _ = _general(ctx, raw)(set())
    claims, notes = special.find_claims(raw, model, {**ctx.project.params, "specials": None})
    return {"modules": {n: {"title": s.title, "params": sorted(s.params)} for n, s in special.specials().items()},
            "would_claim": {n: {"outlines": len(c["ids"]), "why": c["why"]} for n, c in claims.items()},
            "set": ctx.project.params.get("specials"), "notes": notes,
            "used_by_projects": special.used_by(ctx.project.root.parent)}


def extra_tools(ctx) -> list[Tool]:
    none = obj_schema()
    return [
        Tool("clean_roofs", "Find and number the roofs on the roof layers (clean_roof) and write roofs.json. "
             "build_model runs it when roofs.json is missing.", none, lambda inp: clean_roofs(ctx, inp)),
        Tool("roof_offset_fit", "For candidate roof shifts, the share of roof area over the building footprint, "
             "best first. Use it to choose roof_offset or to ask.", none, lambda inp: roof_offset_fit(ctx, inp)),
        Tool("list_specials", "The Specialised modules (what General cannot draw, like a glass dome), what each "
             "would claim in this drawing and why. Set specials to limit them.", none,
             lambda inp: list_specials(ctx, inp)),
    ]


# ---------- step 1 ----------

def _general(ctx, raw):
    import arch_model as am
    params = ctx.project.params
    dxf = dxf_path(ctx)
    rj = _roofs_json(ctx)
    labels = am.read_slab_labels(dxf, box_=_box(ctx), blocks="*")
    return lambda claimed: elements.build(raw, params, rj, labels, claimed)


def build(ctx) -> dict:
    from projectbuilder import special
    from projectbuilder.readplan import render_read
    raw = raw_drawing(ctx)
    d = drawing_dir(ctx)
    params = ctx.project.params
    if not (d / "roofs.json").is_file() and roles.layers_with(_roles(ctx, raw), "roof"):
        clean_roofs(ctx)
    model, contents = special.apply(raw, params, _general(ctx, raw))
    write_json(d / "model.json", model)
    write_json(d / "contents.json", contents)
    write_json(d / "specials.json", sorted(model["special"]))
    for old in d.glob("read_*.png"):
        old.unlink()
    plans = []
    own_walls = [w for w in model["walls"] if not w.get("special")]
    if own_walls or model["roofs"] or model.get("solids") or not model["special"]:
        missing = ([f"{r} (no drain direction)" for r in contents["roofs_without_drain"]]
                   + [f"{r} (no pitch)" for r in contents["roofs_without_pitch"]])
        render_read(model, d / "read.png", north_deg=params.get("north_deg") or 0.0, missing=missing)
        plans.append("drawing/read.png")
    elif (d / "read.png").is_file():
        (d / "read.png").unlink()
    for name, part in model["special"].items():
        s = special.get(name)
        if s.render:
            s.render(model, part, d / f"read_{name}.png")
            plans.append(f"drawing/read_{name}.png")
    return {**{k: v for k, v in contents.items() if k != "roles"}, "read_plans": plans,
            "unassigned": contents["unassigned"][:MAX_LIST]}


def bad_dimensions(dims) -> list[dict]:
    """Dimensions whose typed number differs from the drawn length, leaving out diameter and radius labels
    (D90, %%c90, R45), which show a size that is not the measured chord."""
    import verify_maitri as vm
    return vm.bad_dimensions([(m, t) for m, t in dims if not DIAMETER_RE.match(t or "")])


def verify(ctx) -> dict:
    """General's checks (dimensions, level labels, slab labels, walls against the drawn hatches, solids), then each
    Specialised module's own. Writes verify.json."""
    import arch_model as am
    import verify_maitri as vm
    from projectbuilder import special
    from shapely.affinity import translate
    d = drawing_dir(ctx)
    model = read_json(d / "model.json")
    if model is None:
        raise FileNotFoundError("no model.json yet: call build_model first")
    raw = raw_drawing(ctx)
    params = ctx.project.params
    dims = [tuple(x) for x in raw["dimensions"]]
    rep = {"dimensions": len(dims), "bad_dimensions": bad_dimensions(dims),
           "labels": vm.level_labels([t["text"] for t in raw["texts"]])}
    general_walls = [w for w in model["walls"] if not w.get("special")]
    layers, _ = elements.arch_layers(raw, _roles(ctx, raw), params, set())
    ox, oy = model["origin_in_drawing"]

    def moved(key):
        return [translate(p, -ox, -oy) for p in layers.get(key, [])]

    rep["walls"] = vm.area_overlap(moved(am.WALL_LAYER), [w for w in general_walls if w["kind"] == "wall"])
    rep["stone"] = vm.area_overlap(moved(am.STONE_LAYER), [w for w in general_walls if w["kind"] in ("wall", "stone")])
    problems, notes = vm.check_levels(rep["labels"], model)
    p2, n2 = vm.check_slab_labels(am.read_slab_labels(dxf_path(ctx), box_=_box(ctx), blocks="*"), model)
    problems += p2
    notes += n2
    if rep["bad_dimensions"]:
        problems.append(f"{len(rep['bad_dimensions'])} dimensions show a number that is not the drawn length")
    for k in ("walls", "stone"):
        if rep[k]["dwg_m2"] and rep[k]["overlap_pct"] < vm.MIN_WALL_OVERLAP_PCT:
            problems.append(f"{k}: model covers only {rep[k]['overlap_pct']}% of the DWG hatch")
    for s in model.get("solids", []):
        if s["top"] - s["base"] < SOLID_MIN_MM:
            problems.append(f"solid {s['id']} on {s['layer']}: top {s['top']} is not above base {s['base']}")
    rep["special"] = {}
    for name, part in model.get("special", {}).items():
        s = special.specials().get(name)
        if s is None:
            problems.append(f"special {name} is in model.json but no longer installed: build the model again")
            continue
        r = s.verify(raw, model, part, params)
        rep["special"][name] = {k: v for k, v in r.items() if k not in ("problems", "notes")}
        problems += [f"{name}: {p}" for p in r["problems"]]
        notes += r["notes"]
    rep["problems"], rep["notes"] = problems, notes
    write_json(d / "verify.json", rep)
    rep["bad_dimensions"] = rep["bad_dimensions"][:MAX_LIST]
    return rep


def contents_problems(contents: dict) -> list[str]:
    out = []
    specials = contents.get("specials") or {}
    if not (contents["has"]["roofs"] or contents["has"]["walls"] or contents["has"].get("solids") or specials):
        out.append("the drawing gave nothing to model: give layers a role (layer_roles; list_layers suggests "
                   "them) or add a Specialised module for what General cannot draw")
    for s in specials.values():
        out += s.get("problems", [])
    return out


def special_fix(unassigned: list) -> dict | None:
    """The leftovers table's "Write a special module" fix request: each leftover layer with its outline ids."""
    if not unassigned:
        return None
    lines = []
    for r in unassigned[:MAX_LIST]:
        ids = r.get("ids", [])
        more = f" and {len(ids) - MAX_LIST} more" if len(ids) > MAX_LIST else ""
        lines.append(f"- layer {r['layer']}: {r['outlines']} outlines, {r['area_m2']} m2 "
                     f"(ids {', '.join(ids[:MAX_LIST])}{more})")
    return {"label": "Write a special module",
            "text": ("Model these leftovers (layers no role names, not modelled now). If one is a wall, glass, stone, "
                     "roof or solid, set layer_roles instead. Otherwise write a new special module for it, as "
                     "'New special module' in your instructions says:\n" + "\n".join(lines))}


def gate_view(ctx, model: dict, contents: dict) -> dict:
    from projectbuilder import special
    tables = [{"title": "Levels (mm)", "columns": ["Level", "mm"], "rows": [[k, v] for k, v in model["levels"].items()]}]
    if model["roofs"] or not model.get("special"):
        tables.append({"title": "Roofs", "columns": ["Roof", "Pitch (deg)", "Drains", "Eave (mm)"],
                       "rows": [[r["id"], r["pitch_deg"], ctx.project.params.get("slope_down", {}).get(r["id"]),
                                 r["eave_mm"]] for r in model["roofs"]]})
    if contents.get("heights"):
        tables.append({"title": "Solid layers (mm)", "columns": ["Layer", "Base", "Top", "From"],
                       "rows": [[k, v["base"], v["top"], v["source"]] for k, v in contents["heights"].items()]})
    if contents.get("unassigned"):
        tables.append({"title": "Leftovers: layers no role names (not modelled)",
                       "columns": ["Layer", "Outlines", "Area (m2)", "Looks like"],
                       "rows": [[r["layer"], r["outlines"], r["area_m2"], r["suggest"] or ""]
                                for r in contents["unassigned"][:MAX_LIST]],
                       "fix": special_fix(contents["unassigned"])})
    notes = ([f"roof {r} has no drain direction, not modelled" for r in contents.get("roofs_without_drain", [])]
             + [f"roof {r} has no pitch, not modelled" for r in contents.get("roofs_without_pitch", [])]
             + [f"layer {k}: heights guessed (0 to {heights.DEFAULT_HEIGHT_MM:.0f}), no section or LEVEL labels"
                for k in contents.get("guessed", [])]
             + list(contents.get("notes", [])))
    metrics = {k: contents.get(k) for k in ("roofs", "walls", "glass", "stone", "walls_modelled", "glass_modelled",
                                            "stone_modelled", "solids", "has")}
    metrics["specials"] = sorted(model.get("special", {}))
    metrics["leftover_layers"] = len(contents.get("unassigned", []))
    for name, part in model.get("special", {}).items():
        s = special.specials().get(name)
        if s is None:
            continue
        g = s.gate(model, part)
        metrics.update({f"{name}.{k}": v for k, v in g["metrics"].items()})
        tables += g["tables"]
        notes += g["notes"]
    notes += special.promote_candidates(ctx.project.root.parent)
    return {"metrics": metrics, "tables": tables, "notes": notes}


# ---------- step 2: Revit ----------

def _clad_mm(ctx) -> float:
    clad = ctx.project.params.get("clad")
    return float(clad["thickness"]) if clad else 0.0


def build_revit(ctx, d) -> dict:
    from projectbuilder import export3d
    rv = revit(ctx)
    meshes = export3d.write_meshes(read_json(model_json(ctx)), d / "meshes.json")
    g = {"MODEL": str(model_json(ctx)), "DWG": str(ctx.project.input_dwg().resolve()),
         "RVT": str(d / "model.rvt"), "RESULT": str(d / "build.json"), "CHECKS": str(d),
         "CLAD": ctx.project.params.get("clad"), "MESHES": str(meshes)}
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
            "shapes": len(rb.get("shapes", [])), "linked": any(x.get("linked") for x in rb.get("link", []))}


def verify_revit(ctx, d) -> dict:
    import verify_maitri as vm
    rb = read_json(d / "readback.json")
    if rb is None:
        raise FileNotFoundError("no model/readback.json: call readback_revit first")
    model = read_json(model_json(ctx))
    rep = vm.check_revit(model, rb, clad_mm=_clad_mm(ctx))
    meshes = read_json(d / "meshes.json", {"meshes": []})["meshes"]
    want = {m["name"] for m in meshes}
    got = {s["name"] for s in rb.get("shapes", [])}
    if want - got:
        rep["problems"].append(f"{len(want - got)} of {len(want)} shapes (solids, special parts) are not in Revit, "
                               f"e.g. {sorted(want - got)[:3]}")
    rep["shapes"] = {"model": len(want), "revit": len(got & want)}
    (d / "revit_check.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return {"problems": rep["problems"][:30], "notes": rep["notes"],
            "walls": {"model": rep["walls"]["model"], "revit": rep["walls"]["revit"]}, "shapes": rep["shapes"]}

