"""Step 1: read and clean the drawing.

DWG -> DXF, layers (with the role each has and the role its name suggests) and labels listed, project parameters
set (validated by General or the Specialised module that owns each key), and the General engine
(projectbuilder/general/engine.py) writes model.json, contents.json and the read plans: General models every
common shape, Specialised modules (projectbuilder/special) add what it cannot draw. verify checks the model
against the drawing, and the drawing itself is rendered to plan.png. Every output goes in
projects/<name>/drawing/. The agent never writes geometry: it only picks parameters, and set_params rejects
anything the engine does not accept.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from projectbuilder.agent import Tool, obj_schema
from projectbuilder.general import engine, roles
from projectbuilder.general.files import MAX_LIST, read_json, texts, write_json

from . import StepContext, StepSpec, empty_gate

STEP = "drawing"


# ---------- params ----------

def validate_params(raw: dict) -> tuple[dict, dict]:
    """(good, rejected {key: reason}). Keys are General's and every Specialised module's, each checked by its
    owner; keys from before the General engine (model_type, layer_map, roof_layers) are accepted and translated."""
    good, bad = {}, {}
    for k, v in raw.items():
        why = engine.check_param(k, v)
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
    """Every layer's counts, its role now and the role its name suggests; also saved as layers.json."""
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
            txt = " ".join(texts([e])[0].split())[:80]
            if txt and txt not in r["sample_texts"]:
                r["sample_texts"].append(txt)
    role_of = roles.layer_roles(rows, ctx.project.params)
    for r in rows.values():
        r["role"] = role_of[r["layer"]]
        r["suggest"] = roles.suggest(r["layer"])
    out = sorted(rows.values(), key=lambda r: (-r["entities"], r["layer"]))
    write_json(_dir(ctx) / "layers.json", out)
    return out


def read_labels(ctx: StepContext, _=None) -> dict:
    import arch_model as am
    import clean_roof
    import ezdxf
    import verify_maitri as vm
    dxf = _dxf(ctx)
    doc = ezdxf.readfile(str(dxf))
    txt = texts(am._walk(doc.modelspace(), "*"))
    b = ctx.project.params.get("ground_box")
    slabs = am.read_slab_labels(dxf, box_=tuple(b) if b else None, blocks="*")
    notes = clean_roof.find_notes(doc.modelspace())
    return {"levels": vm.level_labels(txt),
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
    merged = engine.merged_keys()
    for k, v in good.items():
        p[k] = {**(p.get(k) or {}), **v} if k in merged else v
    ctx.project.state["params"] = p = engine.translate_params(p)
    ctx.project.save()
    return {"accepted": sorted(good), "rejected": bad, "params": p}


def build_model(ctx: StepContext, _=None) -> dict:
    return engine.build(ctx)


def verify_drawing(ctx: StepContext, _=None) -> dict:
    model = read_json(_dir(ctx) / "model.json")
    if model is None:
        raise FileNotFoundError("no model.json yet: call build_model first")
    return engine.verify(ctx)


def render_plan(ctx: StepContext, _=None) -> dict:
    import render_preview
    b = ctx.project.params.get("ground_box")
    view = (b[0], b[2], b[1], b[3]) if b else None
    png = render_preview.render(_dxf(ctx), _dir(ctx) / "plan.png", view=view, dpi=100)
    return {"png": str(png)}


def tools(ctx: StepContext) -> list[Tool]:
    none = obj_schema()

    def t(name, desc, fn, schema=none):
        return Tool(name, desc, schema, lambda inp: fn(ctx, inp))

    core = [
        t("dwg_to_dxf", "Convert the project's DWG to drawing/drawing.dxf (AutoCAD). Call first.", dwg_to_dxf),
        t("list_layers", "Every layer with entity, closed-polyline and hatch counts, three sample texts, its "
          "role now (layer_roles) and the role its name suggests.", list_layers),
        t("read_labels", "Level labels (TOC, B.O. SLAB, Roof angle), SLAB LVL labels with positions, and the "
          "roof notes.", read_labels),
        t("set_params", "Set project parameters from a JSON object. Keys: " + json.dumps(engine.param_schema())
          + ". " + ", ".join(sorted(engine.merged_keys())) + " add to what is set. Returns the rejected keys "
          "with reasons.", set_params, obj_schema(params_json={"type": "string"})),
        t("build_model", "Build the model with the General engine and the Specialised modules that claim "
          "something, with the current params; write model.json and the read plans. Reports what the drawing has, "
          "what is still missing, and the leftover layers no role names.", build_model),
        t("verify_drawing", "Check the model against the drawing (General's checks and each Specialised "
          "module's).", verify_drawing),
        t("render_plan", "Render the drawing (ground_box if set) to drawing/plan.png for the reviewer.",
          render_plan),
    ]
    return core + engine.extra_tools(ctx)


# ---------- check and gate ----------

def check(ctx: StepContext) -> list[str]:
    d = _dir(ctx)
    contents = read_json(d / "contents.json")
    model = read_json(d / "model.json")
    if model is None or contents is None:
        return ["model.json missing: run build_model"]
    problems = list(engine.contents_problems(contents))
    verify = read_json(d / "verify.json")
    if verify is None:
        problems.append("verify_drawing has not run")
    elif (d / "verify.json").stat().st_mtime < (d / "model.json").stat().st_mtime:
        problems.append("verify_drawing is older than model.json: run it again")
    else:
        problems += verify["problems"]
    return problems


def gate_images(d: Path) -> list[str]:
    """What was read first (General's read.png, then each Specialised module's read_<module>.png), shown in the
    centre; the drawing itself (plan.png) after them."""
    names = ["read.png"] + sorted(p.name for p in d.glob("read_*.png")) + ["plan.png"]
    return [f"{STEP}/{n}" for n in names if (d / n).is_file()]


def gate(ctx: StepContext) -> dict:
    d = _dir(ctx)
    summary = ctx.project.step(STEP).get("summary", "")
    model, contents = read_json(d / "model.json"), read_json(d / "contents.json")
    if model is None or contents is None:
        return empty_gate(summary)
    verify = read_json(d / "verify.json", {"problems": [], "notes": []})
    view = engine.gate_view(ctx, model, contents)
    g = empty_gate(summary)
    g["metrics"] = view["metrics"]
    g["images"] = gate_images(d)
    g["tables"] = view["tables"]
    g["notes"] = [f"problem: {p}" for p in verify["problems"]] + verify["notes"] + view["notes"]
    return g


SPEC = StepSpec(name=STEP, title="Read + clean drawing", tools=tools, check=check, gate=gate)
