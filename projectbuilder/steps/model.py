"""Step 2: the 3D model.

Revit build from step 1's model.json (dynamo/maitri_revit.py, headless through RevitRunner), readback of the
saved .rvt (dynamo/maitri_readback.py), the readback compared with the model (verify_maitri.check_revit), and the
same model exported as .glb / .obj / .dae (export3d). Outputs go in projects/<name>/model/. Without Revit
(ctx.revit is None) only the exports are made and the gate says so.
"""

from __future__ import annotations

import json
from pathlib import Path

from projectbuilder.agent import Tool, obj_schema

from . import ROOT, StepContext, StepSpec, empty_gate

STEP = "model"
BUILD_SCRIPT = ROOT / "dynamo" / "maitri_revit.py"
READBACK_SCRIPT = ROOT / "dynamo" / "maitri_readback.py"
NO_REVIT = "Revit is not available on this machine (pyRevit missing): only the .glb, .obj and .dae are made"


def _dir(ctx: StepContext) -> Path:
    return ctx.project.step_dir(STEP)


def _read_json(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _model_path(ctx: StepContext) -> Path:
    p = ctx.project.step_dir("drawing") / "model.json"
    if not p.is_file():
        raise FileNotFoundError("no drawing/model.json: step 1 must build the model first")
    return p


def _clad_mm(ctx) -> float:
    clad = ctx.project.params.get("clad")
    return float(clad["thickness"]) if clad else 0.0


def _revit(ctx):
    if ctx.revit is None:
        raise RuntimeError(NO_REVIT)
    return ctx.revit


def failed_steps(build: dict) -> list[dict]:
    return [{"step": k, "error": v[:1500]} for k, v in build.items()
            if isinstance(v, str) and v.startswith("ERROR")]


# ---------- tools ----------

def build_revit(ctx: StepContext, _=None) -> dict:
    rv = _revit(ctx)
    d = _dir(ctx)
    g = {"MODEL": str(_model_path(ctx)), "DWG": str(ctx.project.input_dwg().resolve()),
         "RVT": str(d / "model.rvt"), "RESULT": str(d / "build.json"), "CHECKS": str(d),
         "CLAD": ctx.project.params.get("clad")}
    build = rv.run(BUILD_SCRIPT, g, d / "build.json")
    return {"failed_steps": failed_steps(build), "counts": build.get("counts"),
            "revit_fixes": build.get("revit_fixes"), "rvt": g["RVT"]}


def readback_revit(ctx: StepContext, _=None) -> dict:
    rv = _revit(ctx)
    d = _dir(ctx)
    if not (d / "model.rvt").is_file():
        raise FileNotFoundError("no model/model.rvt: call build_revit first")
    rb = rv.run(READBACK_SCRIPT, {"RVT": str(d / "model.rvt"), "OUT": str(d / "readback.json")},
                d / "readback.json")
    if "error" in rb:
        raise RuntimeError("readback failed in Revit:\n" + str(rb["error"])[-1500:])
    return {"walls": len(rb["walls"]), "floors": len(rb["floors"]), "roofs": len(rb["roofs"]),
            "linked": any(x.get("linked") for x in rb.get("link", []))}


def verify_revit(ctx: StepContext, _=None) -> dict:
    import verify_maitri as vm
    d = _dir(ctx)
    rb = _read_json(d / "readback.json")
    if rb is None:
        raise FileNotFoundError("no model/readback.json: call readback_revit first")
    model = _read_json(_model_path(ctx))
    rep = vm.check_revit(model, rb, clad_mm=_clad_mm(ctx))
    (d / "revit_check.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return {"problems": rep["problems"][:30], "notes": rep["notes"],
            "walls": {"model": rep["walls"]["model"], "revit": rep["walls"]["revit"]}}


def export_3d(ctx: StepContext, _=None) -> dict:
    from projectbuilder import export3d
    files = export3d.export_all(_read_json(_model_path(ctx)), [], _dir(ctx))
    return {"files": {k: str(v) for k, v in files.items()}}


def tools(ctx: StepContext) -> list[Tool]:
    none = obj_schema()

    def t(name, desc, fn):
        return Tool(name, desc, none, lambda inp: fn(ctx, inp))

    return [
        t("build_revit", "Build model/model.rvt in Revit from step 1's model.json (2 to 5 minutes). Returns "
          "the Revit steps that failed, with their error.", build_revit),
        t("readback_revit", "Read walls, floors, roofs and the DWG link back out of model.rvt.", readback_revit),
        t("verify_revit", "Compare the readback with model.json: wall ends, widths, heights, slabs, roofs, link.",
          verify_revit),
        t("export_3d", "Write model.glb (viewer, Blender), model.obj and model.dae (SketchUp).", export_3d),
    ]


# ---------- check and gate ----------

def _newer(a: Path, b: Path) -> bool:
    return a.is_file() and b.is_file() and a.stat().st_mtime >= b.stat().st_mtime


def check(ctx: StepContext) -> list[str]:
    d = _dir(ctx)
    problems = []
    if not (d / "model.glb").is_file():
        problems.append("model.glb missing: run export_3d")
    if ctx.revit is None:
        return problems
    if not (d / "model.rvt").is_file():
        return problems + ["model.rvt missing: run build_revit"]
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
    if ctx.revit is None:
        g["notes"].append(NO_REVIT)
    g["notes"] += [f"export: {STEP}/{n}" for n in ("model.glb", "model.obj", "model.dae") if (d / n).is_file()]
    return g


SPEC = StepSpec(name=STEP, title="3D model", tools=tools, check=check, gate=gate)
