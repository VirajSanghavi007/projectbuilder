"""Step 3: BIPV import.

Viraj's partner places the BIPV components in the 2D preprocessing step; this step only imports them onto the
step 2 model (projectbuilder/bipv/importer.py, the only reader of the file format), puts them into the .rvt as
DirectShapes (dynamo/components_revit.py) and into the .glb. Outputs go in projects/<name>/bipv/.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from projectbuilder.agent import Tool, obj_schema
from projectbuilder.revit_job import error_report, run_fresh

from . import ROOT, StepContext, StepSpec, empty_gate

STEP = "bipv"
REVIT_SCRIPT = ROOT / "dynamo" / "components_revit.py"
NO_REVIT = "Revit is not available on this machine: panels are in the .glb only, no bipv.rvt"
MAX_LIST = 30


def _dir(ctx: StepContext) -> Path:
    return ctx.project.step_dir(STEP)


def _read_json(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _write_json(p: Path, data) -> None:
    p.write_text(json.dumps(data, indent=1), encoding="utf-8")


def _model(ctx) -> dict:
    p = ctx.project.step_dir("drawing") / "model.json"
    if not p.is_file():
        raise FileNotFoundError("no drawing/model.json: steps 1 and 2 come first")
    return _read_json(p)


def _surfaces(ctx):
    from projectbuilder.bipv.surfaces import surfaces_from_model
    return surfaces_from_model(_model(ctx), ctx.project.params.get("north_deg", 0.0))


def _input_file(ctx, name: str) -> Path:
    inp = (ctx.project.root / "input").resolve()
    if not isinstance(name, str) or Path(name).name != name or not name.lower().endswith(".json"):
        raise ValueError("file must be the name of a .json file in the project's input folder")
    p = (inp / name).resolve()
    if p.parent != inp:
        raise ValueError("file must be in the project's input folder")
    if not p.is_file():
        raise FileNotFoundError(f"input/{name} not found: call list_inputs, or ask the human to add the file")
    return p


def _panels(ctx) -> list | None:
    return _read_json(_dir(ctx) / "panels.json")


# ---------- tools ----------

def list_surfaces(ctx: StepContext, _=None) -> list[dict]:
    groups = defaultdict(list)
    for s in _surfaces(ctx):
        groups[s.kind].append(s)
    return [{"kind": k, "count": len(v), "area_m2": round(sum(s.area_m2 for s in v), 2),
             "surfaces": [{"id": s.id, "area_m2": s.area_m2, "tilt": s.tilt_deg, "azimuth": s.azimuth_deg}
                          for s in v][:MAX_LIST]} for k, v in groups.items()]


def list_inputs(ctx: StepContext, _=None) -> dict:
    return {"json_files": sorted(p.name for p in (ctx.project.root / "input").glob("*.json"))}


def import_components(ctx: StepContext, inp: dict) -> dict:
    from projectbuilder.bipv import importer
    path = _input_file(ctx, inp.get("file"))
    kinds = ctx.project.params.get("components") or None
    res = importer.load(path, _model(ctx), kinds=kinds, north_deg=ctx.project.params.get("north_deg", 0.0))
    d = _dir(ctx)
    _write_json(d / "panels.json", res.panels)
    counts = defaultdict(int)
    for p in res.panels:
        counts[p["kind"]] += 1
    _write_json(d / "import.json", {"file": path.name, "counts": dict(counts), "rejected": res.rejected,
                                    "notes": res.notes})
    return {"counts": dict(counts), "rejected": res.rejected[:MAX_LIST], "rejected_total": len(res.rejected),
            "notes": res.notes}


def set_components(ctx: StepContext, inp: dict) -> dict:
    from projectbuilder.bipv import HOST_KIND, KINDS
    have = {s.kind for s in _surfaces(ctx)}
    accepted, rejected = [], {}
    for k in inp.get("kinds") or []:
        if k not in KINDS:
            rejected[k] = f"unknown kind: use one of {', '.join(KINDS)}"
        elif HOST_KIND[k] not in have:
            rejected[k] = {"roof": "no roof", "wall": "no outside wall", "slab": "no floor slab"}[HOST_KIND[k]] \
                + " in the model to host it"
        elif k not in accepted:
            accepted.append(k)
    ctx.project.params["components"] = accepted
    ctx.project.save()
    return {"accepted": accepted, "rejected": rejected, "next": "call import_components again"}


def _revit(ctx):
    if ctx.revit is None:
        raise RuntimeError(NO_REVIT)
    return ctx.revit


def apply_revit(ctx: StepContext, _=None) -> dict:
    rv = _revit(ctx)
    d = _dir(ctx)
    if _panels(ctx) is None:
        raise FileNotFoundError("no bipv/panels.json: call import_components first")
    rvt_in = ctx.project.step_dir("model") / "model.rvt"
    if not rvt_in.is_file():
        raise FileNotFoundError("no model/model.rvt: step 2 must build the Revit model first")
    out = run_fresh(rv, "apply_revit", REVIT_SCRIPT,
                    {"RVT_IN": str(rvt_in), "RVT_OUT": str(d / "bipv.rvt"), "PANELS": str(d / "panels.json"),
                     "RESULT": str(d / "revit.json")}, d / "revit.json", d, ("bipv.rvt", "revit.json"))
    if "error" in out:
        raise RuntimeError("components_revit.py failed in Revit:\n" + str(out["error"])[-1500:])
    return {k: out.get(k) for k in ("placed", "in_model", "removed", "errors")}


def export_3d(ctx: StepContext, _=None) -> dict:
    from projectbuilder import export3d
    files = export3d.export_all(_model(ctx), _panels(ctx) or [], _dir(ctx))
    return {"files": {k: str(v) for k, v in files.items()}}


def tools(ctx: StepContext) -> list[Tool]:
    none = obj_schema()

    def t(name, desc, fn, schema=none):
        return Tool(name, desc, schema, lambda inp: fn(ctx, inp))

    return [
        t("list_surfaces", "The model's host surfaces per kind (roof, outside wall, slab): count, area, tilt, "
          "azimuth.", list_surfaces),
        t("list_inputs", "The .json files in the project's input folder (the partner's components file).",
          list_inputs),
        t("import_components", "Import the partner's placed components from a .json file in input/ onto the "
          "model. Writes panels.json; returns counts per kind, rejected components with reasons, and notes.",
          import_components, obj_schema(file={"type": "string"})),
        t("set_components", "Choose which component kinds this project uses (roof_tiles, spandrel, facade, "
          "railing, floor, fins, louvers). Kinds whose host is not in the model are rejected.",
          set_components, obj_schema(kinds={"type": "array", "items": {"type": "string"}})),
        t("apply_revit", "Put the imported panels into a copy of step 2's model.rvt as DirectShapes "
          "(bipv/bipv.rvt) and count them back.", apply_revit),
        t("export_3d", "Write bipv/model.glb, .obj and .dae with the panels.", export_3d),
    ]


# ---------- check and gate ----------

def _newer(a: Path, b: Path) -> bool:
    return a.is_file() and b.is_file() and a.stat().st_mtime >= b.stat().st_mtime


def _older(a: Path, b: Path) -> bool:
    """a was written before its input b (an earlier run's file)."""
    return a.is_file() and b.is_file() and a.stat().st_mtime < b.stat().st_mtime


def check(ctx: StepContext) -> list[str]:
    d = _dir(ctx)
    panels = _panels(ctx)
    if panels is None:
        return ["no panels.json: run import_components"]
    problems = [] if panels else ["no panels were imported"]
    rep = _read_json(d / "import.json", {"rejected": []})
    problems += [f"component {r['id']} rejected: {r['reason']}" for r in rep["rejected"]]
    if _older(d / "panels.json", ctx.project.step_dir("drawing") / "model.json"):
        problems.append("panels.json is older than drawing/model.json: run import_components again")
    if not (d / "model.glb").is_file():
        problems.append("model.glb missing: run export_3d")
    elif _older(d / "model.glb", d / "panels.json"):
        problems.append("model.glb is older than panels.json: run export_3d again")
    if ctx.revit is None:
        return problems
    problems += error_report(d)[0]
    if not (d / "bipv.rvt").is_file():
        return problems + ["bipv.rvt missing: run apply_revit"]
    rv = _read_json(d / "revit.json", {})
    if not _newer(d / "revit.json", d / "panels.json"):
        problems.append("the Revit model is older than panels.json: run apply_revit again")
    elif rv.get("in_model") != len(panels):
        problems.append(f"Revit has {rv.get('in_model')} BIPV elements but there are {len(panels)} panels")
    problems += [f"panel {e['panel']} not placed in Revit: {e['error']}" for e in rv.get("errors", [])]
    return problems


def gate(ctx: StepContext) -> dict:
    d = _dir(ctx)
    g = empty_gate(ctx.project.step(STEP).get("summary", ""))
    panels = _panels(ctx) or []
    rows = defaultdict(lambda: [0, 0.0, 0.0])
    for p in panels:
        r = rows[(p["kind"], p["surface"], p["placeholder"])]
        r[0] += 1
        r[1] += p["area_m2"]
        r[2] += p["watt"] / 1000
    g["tables"].append({"title": "Panels per kind and surface",
                        "columns": ["Kind", "Surface", "Panels", "Area (m2)", "kWp", "Placeholder"],
                        "rows": [[k, s, n, round(a, 2), round(w, 3), ph]
                                 for (k, s, ph), (n, a, w) in sorted(rows.items())]})
    rep = _read_json(d / "import.json", {"rejected": [], "notes": [], "file": None})
    if rep["rejected"]:
        g["tables"].append({"title": "Rejected components", "columns": ["Id", "Type", "Reason"],
                            "rows": [[r["id"], r["type"], r["reason"]] for r in rep["rejected"]]})
    rv = _read_json(d / "revit.json", {})
    g["metrics"] = {"panels": len(panels), "kwp": round(sum(p["watt"] for p in panels) / 1000, 3),
                    "rejected": len(rep["rejected"]), "revit_elements": rv.get("in_model"),
                    "file": rep.get("file")}
    g["glb"] = f"{STEP}/model.glb" if (d / "model.glb").is_file() else None
    g["notes"] += rep.get("notes", [])
    n_ph = sum(p["placeholder"] for p in panels)
    if n_ph:
        g["notes"].append(f"{n_ph} panels use placeholder specs: their watts and sizes are not a real product")
    g["notes"] += error_report(d)[1]
    if ctx.revit is None:
        g["notes"].append(NO_REVIT)
    return g


SPEC = StepSpec(name=STEP, title="BIPV application", tools=tools, check=check, gate=gate)
