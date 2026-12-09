"""Helpers shared by the model types: the step folders and JSON files."""

from __future__ import annotations

import json
from pathlib import Path

MAX_LIST = 30


def num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def drawing_dir(ctx) -> Path:
    return ctx.project.step_dir("drawing")


def dxf_path(ctx) -> Path:
    p = drawing_dir(ctx) / "drawing.dxf"
    if not p.is_file():
        raise FileNotFoundError("no drawing.dxf yet: call dwg_to_dxf first")
    return p


def read_json(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def write_json(p: Path, data) -> None:
    p.write_text(json.dumps(data, indent=1), encoding="utf-8")


def model_json(ctx) -> Path:
    p = drawing_dir(ctx) / "model.json"
    if not p.is_file():
        raise FileNotFoundError("no drawing/model.json: step 1 must build the model first")
    return p


def texts(ents) -> list[str]:
    return [e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text for e in ents if e.dxftype() in ("TEXT", "MTEXT")]


def failed_steps(build: dict) -> list[dict]:
    return [{"step": k, "error": v[:1500]} for k, v in build.items()
            if isinstance(v, str) and v.startswith("ERROR")]


def revit(ctx):
    from projectbuilder.steps.model import NO_REVIT
    if ctx.revit is None:
        raise RuntimeError(NO_REVIT)
    return ctx.revit
