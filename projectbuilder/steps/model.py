"""Step 2: the 3D model.

Revit build from step 1's model.json, readback of the saved .rvt and the readback compared with the model, each
done by the model's type (projectbuilder/modeltypes: walls_roofs runs dynamo/maitri_revit.py and
maitri_readback.py and verify_maitri.check_revit), and the same model exported as .glb / .obj / .dae (export3d,
from the type's scene). Outputs go in projects/<name>/model/. Without Revit
(ctx.revit is None) only the exports are made and the gate says so.
"""

from __future__ import annotations

import json
from pathlib import Path

from projectbuilder import modeltypes
from projectbuilder.agent import Tool, obj_schema
from projectbuilder.revit_job import error_report

from . import StepContext, StepSpec, empty_gate

STEP = "model"
NO_REVIT = "Revit is not available on this machine (pyRevit missing): only the .glb, .obj and .dae are made"


def _dir(ctx: StepContext) -> Path:
    return ctx.project.step_dir(STEP)


def _read_json(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _model(ctx: StepContext) -> dict:
    p = ctx.project.step_dir("drawing") / "model.json"
    if not p.is_file():
        raise FileNotFoundError("no drawing/model.json: step 1 must build the model first")
    return _read_json(p)


def has_revit_build(ctx: StepContext) -> bool:
    """False when the project's model type makes no Revit model (skylight): only the exports are checked."""
    try:
        return modeltypes.for_model(_model(ctx)).extra.get("revit", True)
    except FileNotFoundError:
        return True


def failed_steps(build: dict) -> list[dict]:
    from projectbuilder.modeltypes._common import failed_steps as fs
    return fs(build)


# ---------- tools: each runs the model type's own code (walls_roofs: maitri_revit.py, ...) ----------

def build_revit(ctx: StepContext, _=None) -> dict:
    return modeltypes.for_model(_model(ctx)).build_revit(ctx, _dir(ctx))


def readback_revit(ctx: StepContext, _=None) -> dict:
    return modeltypes.for_model(_model(ctx)).readback_revit(ctx, _dir(ctx))


def verify_revit(ctx: StepContext, _=None) -> dict:
    return modeltypes.for_model(_model(ctx)).verify_revit(ctx, _dir(ctx))


def export_3d(ctx: StepContext, _=None) -> dict:
    from projectbuilder import export3d
    files = export3d.export_all(_model(ctx), [], _dir(ctx))
    return {"files": {k: str(v) for k, v in files.items()}}


def tools(ctx: StepContext) -> list[Tool]:
    none = obj_schema()

    def t(name, desc, fn):
        return Tool(name, desc, none, lambda inp: fn(ctx, inp))

    return [
        t("build_revit", "Build model/model.rvt in Revit from step 1's model.json (2 to 5 minutes). Returns "
          "the Revit steps that failed, with their error.", build_revit),
        t("readback_revit", "Read the model's elements back out of model.rvt (walls_roofs: walls, floors, roofs "
          "and the DWG link).", readback_revit),
        t("verify_revit", "Compare the readback with model.json (walls_roofs: wall ends, widths, heights, slabs, "
          "roofs, link).", verify_revit),
        t("export_3d", "Write model.glb (viewer, Blender), model.obj and model.dae (SketchUp).", export_3d),
    ]


# ---------- check and gate ----------

def _newer(a: Path, b: Path) -> bool:
    return a.is_file() and b.is_file() and a.stat().st_mtime >= b.stat().st_mtime


def _older(a: Path, b: Path) -> bool:
    """a was written before its input b (an earlier run's file)."""
    return a.is_file() and b.is_file() and a.stat().st_mtime < b.stat().st_mtime


def check(ctx: StepContext) -> list[str]:
    d = _dir(ctx)
    problems = []
    upstream = ctx.project.step_dir("drawing") / "model.json"
    if not (d / "model.glb").is_file():
        problems.append("model.glb missing: run export_3d")
    elif _older(d / "model.glb", upstream):
        problems.append("model.glb is older than drawing/model.json: run export_3d again")
    if ctx.revit is None or not has_revit_build(ctx):
        return problems
    problems += error_report(d)[0]
    if not (d / "model.rvt").is_file():
        return problems + ["model.rvt missing: run build_revit"]
    if _older(d / "model.rvt", upstream):
        problems.append("model.rvt is older than drawing/model.json: run build_revit again")
    build = _read_json(d / "build.json", {})
    problems += [f"Revit step {f['step']} failed: {f['error'][-300:]}" for f in failed_steps(build)]
    rep = _read_json(d / "revit_check.json")
    if rep is None:
        problems.append("verify_revit has not run")
    elif not _newer(d / "revit_check.json", d / "model.rvt"):
        problems.append("verify_revit is older than model.rvt: run readback_revit and verify_revit again")
    else:
        problems += rep["problems"]
    return problems


def gate(ctx: StepContext) -> dict:
    d = _dir(ctx)
    g = empty_gate(ctx.project.step(STEP).get("summary", ""))
    build = _read_json(d / "build.json", {})
    rep = _read_json(d / "revit_check.json")
    g["metrics"] = {"revit": build.get("counts"), "readback_problems": len(rep["problems"]) if rep else None,
                    "failed_revit_steps": [f["step"] for f in failed_steps(build)]}
    g["images"] = [f"{STEP}/{p.name}" for p in sorted(d.glob("*.png"))]
    g["glb"] = f"{STEP}/model.glb" if (d / "model.glb").is_file() else None
    if rep:
        g["tables"] = [{"title": "Revit check problems", "columns": ["Problem"],
                        "rows": [[p] for p in rep["problems"]]}]
        g["notes"] += rep["notes"]
    g["notes"] += error_report(d)[1]
    if not has_revit_build(ctx):
        g["notes"].append(modeltypes.for_model(_model(ctx)).extra.get("revit_note", NO_REVIT))
    elif ctx.revit is None:
        g["notes"].append(NO_REVIT)
    g["notes"] += [f"export: {STEP}/{n}" for n in ("model.glb", "model.obj", "model.dae") if (d / n).is_file()]
    return g


SPEC = StepSpec(name=STEP, title="3D model", tools=tools, check=check, gate=gate)
