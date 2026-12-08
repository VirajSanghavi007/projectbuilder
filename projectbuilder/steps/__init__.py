"""Pipeline steps. Each step module defines one StepSpec: its brief, tools, checks and gate view.

    SPECS["drawing"].tools(ctx)  -> the agent's tools for the step
    SPECS["drawing"].check(ctx)  -> problems ([] = OK)
    SPECS["drawing"].gate(ctx)   -> what the review page shows
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
for _d in (ROOT / "tools", ROOT / "dynamo"):          # the existing drawing and Revit tools
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))


def _no_event(kind: str, data: dict) -> None:
    pass


@dataclass
class StepContext:
    project: Any                       # projectbuilder.project.Project
    revit: Any = None                  # RevitRunner (step 2 on), None for steps that need no Revit
    on_event: Callable[[str, dict], None] = field(default=_no_event)


@dataclass
class StepSpec:
    name: str
    title: str
    tools: Callable[[StepContext], list]
    check: Callable[[StepContext], list]
    gate: Callable[[StepContext], dict]

    def brief(self) -> str:
        return (PROMPTS / f"{self.name}.md").read_text(encoding="utf-8")


def empty_gate(summary: str = "") -> dict:
    return {"summary": summary, "metrics": {}, "images": [], "glb": None, "tables": [], "charts": [], "notes": []}


from . import bipv, costing, drawing, model, sun  # noqa: E402  (registers after the classes it uses exist)

SPECS: dict[str, StepSpec] = {m.SPEC.name: m.SPEC for m in (drawing, model, bipv, sun, costing)}
