"""Step 1: read and clean the drawing.

DWG -> DXF, layers and labels listed, the model type chosen (projectbuilder/modeltypes: walls_roofs for houses
today), project parameters set (validated by the type that owns each key), and the type's builder
writes model.json, contents.json and the read plan (read.png); its verify checks the model against the drawing,
and the drawing itself is rendered to plan.png. Every output goes in projects/<name>/drawing/. The agent never
writes geometry: it only picks parameters, and set_params rejects anything a type does not accept.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from projectbuilder import modeltypes
from projectbuilder.agent import Tool, obj_schema
from projectbuilder.modeltypes._common import MAX_LIST, read_json, texts, write_json

from . import StepContext, StepSpec, empty_gate

STEP = "drawing"


# ---------- params ----------

def validate_params(raw: dict) -> tuple[dict, dict]:
    """(good, rejected {key: reason}). Keys are step 1's own (model_type, north_deg, site, components) and those
    of every model type, each checked by the type that owns it."""
    good, bad = {}, {}
    for k, v in raw.items():
        why = modeltypes.check_param(k, v)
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


def model_type(ctx: StepContext):
    """The project's model_type param, else the best detect score on the saved layer list, else walls_roofs."""
    return modeltypes.choose(ctx.project.params, read_json(_dir(ctx) / "layers.json"))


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
    """Every layer's counts; also saved as layers.json for detect_model_type."""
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
    out = sorted(rows.values(), key=lambda r: (-r["entities"], r["layer"]))
    write_json(_dir(ctx) / "layers.json", out)
    return out


def detect_model_type(ctx: StepContext, _=None) -> dict:
    """Each model type's score for this drawing (from list_layers), best first, and the one build_model uses."""
    rows = read_json(_dir(ctx) / "layers.json")
    if rows is None:
        rows = list_layers(ctx)
    return {"ranked": modeltypes.detect_all(rows), "chosen": model_type(ctx).name,
            "set": ctx.project.params.get("model_type"),
            "params": {t: sorted(modeltypes.get(t).params) for t in modeltypes.types()}}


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
    merged = modeltypes.merged_keys()
    for k, v in good.items():
        p[k] = {**(p.get(k) or {}), **v} if k in merged else v
    ctx.project.save()
    return {"accepted": sorted(good), "rejected": bad, "params": p}


def build_model(ctx: StepContext, _=None) -> dict:
    return model_type(ctx).build(ctx)


def verify_drawing(ctx: StepContext, _=None) -> dict:
    model = read_json(_dir(ctx) / "model.json")
    if model is None:
        raise FileNotFoundError("no model.json yet: call build_model first")
    return modeltypes.for_model(model).verify(ctx)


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
        t("list_layers", "Every layer with entity, closed-polyline and hatch counts and three sample texts.",
          list_layers),
        t("detect_model_type", "Rank the model types (walls_roofs, skylight) for this drawing, with "
          "reasons and each type's parameter keys. Set model_type with set_params.", detect_model_type),
        t("read_labels", "Level labels (TOC, B.O. SLAB, Roof angle), SLAB LVL labels with positions, and the "
          "roof notes.", read_labels),
        t("set_params", "Set project parameters from a JSON object. Keys: " + json.dumps(modeltypes.param_schema())
          + ". " + ", ".join(sorted(modeltypes.merged_keys())) + " add to what is set. Returns the rejected keys "
          "with reasons.", set_params, obj_schema(params_json={"type": "string"})),
        t("build_model", "Build the model of the chosen model type from the drawing with the current params and "
          "write model.json and the read plan. Reports what the drawing has and what is still missing.",
          build_model),
        t("verify_drawing", "Check the model against the drawing (the model type's own checks).", verify_drawing),
        t("render_plan", "Render the drawing (ground_box if set) to drawing/plan.png for the reviewer.",
          render_plan),
    ]
    return core + [x for mt in modeltypes.types().values() for x in mt.extra_tools(ctx)]


# ---------- check and gate ----------

def check(ctx: StepContext) -> list[str]:
    d = _dir(ctx)
    contents = read_json(d / "contents.json")
    model = read_json(d / "model.json")
    if model is None or contents is None:
        return ["model.json missing: run build_model"]
    problems = list(modeltypes.for_model(model).contents_problems(contents))
    verify = read_json(d / "verify.json")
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
    model, contents = read_json(d / "model.json"), read_json(d / "contents.json")
    if model is None or contents is None:
        return empty_gate(summary)
    verify = read_json(d / "verify.json", {"problems": [], "notes": []})
    mt = modeltypes.for_model(model)
    view = mt.gate_view(ctx, model, contents)
    g = empty_gate(summary)
    g["metrics"] = {"model_type": mt.name, **view["metrics"]}
    g["images"] = gate_images(d)
    g["tables"] = view["tables"]
    g["notes"] = [f"problem: {p}" for p in verify["problems"]] + verify["notes"] + view["notes"]
    return g


SPEC = StepSpec(name=STEP, title="Read + clean drawing", tools=tools, check=check, gate=gate)
