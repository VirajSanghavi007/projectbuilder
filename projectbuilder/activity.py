"""What a step is doing, in plain words, for the page: its latest run's log as short lines, what it is waiting on
now, and what the whole project has cost so far.

Reads log/<step>.jsonl (written by Project.log_event) and log/usage.jsonl (one line per model call). A run starts at
the last "status" line with mode "run" or "fix"; logs written before those lines existed count as one run.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

# What each tool does, as the reviewer would say it. Tools not listed show their name with spaces.
TOOL_LABELS = {
    "dwg_to_dxf": "converting the DWG to DXF",
    "list_layers": "listing the drawing's layers",
    "read_labels": "reading the levels and labels",
    "detect_model_type": "working out what kind of model this is",
    "set_params": "saving the settings it chose",
    "clean_roofs": "cleaning the roof outlines",
    "render_plan": "drawing the plan picture",
    "verify_drawing": "checking the cleaned drawing",
    "roof_offset_fit": "fitting the roof outline",
    "skylight_scan": "finding the skylight's plan and section",
    "build_model": "building the 3D model",
    "build_revit": "building the Revit model",
    "apply_revit": "applying changes in Revit",
    "readback_revit": "reading the model back from Revit",
    "verify_revit": "checking the Revit model",
    "list_inputs": "looking at the uploaded files",
    "import_components": "importing the BIPV components",
    "set_components": "saving the BIPV components",
    "list_surfaces": "listing the roof and wall surfaces",
    "set_site": "setting the site location",
    "compute_sun_path": "working out the sun path",
    "compute_yields": "working out the energy yield",
    "set_rates_file": "choosing the rates sheet",
    "build_costing": "working out the cost",
    "ask_human": "asking you a question",
    "finish_step": "writing up the result",
    "list_files": "looking through the scripts",
    "read_file": "reading a script",
    "write_file": "editing a script",
    "replace_in_file": "editing a script",
    "run_tests": "running the tests",
}
STATUS_TEXT = {
    "at_gate": "Finished: ready for your review",
    "waiting_human": "Stopped: it has a question for you",
    "failed": "Failed",
    "cancelled": "Cancelled by you",
    "approved": "Approved",
}
RUN_MODES = ("run", "fix")
TEXT_MAX = 300


def _first_up(s: str) -> str:
    return s[:1].upper() + s[1:]


def label(tool: str) -> str:
    return TOOL_LABELS.get(tool, tool.replace("_", " "))


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue          # a half-written last line while the step is still logging
    return out


def _seconds(a: str, b: str) -> float | None:
    try:
        return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()
    except (TypeError, ValueError):
        return None


def _duration(s: float | None) -> str:
    if s is None:
        return ""
    s = round(s)
    return f"{s} s" if s < 60 else f"{s // 60} min {s % 60} s"


def latest_run(events: list[dict]) -> list[dict]:
    start = 0
    for i, e in enumerate(events):
        if e.get("kind") == "status" and (e.get("data") or {}).get("mode") in RUN_MODES:
            start = i
    return events[start:]


def describe(events: list[dict]) -> tuple[list[dict], dict | None]:
    """Plain lines for one run, and the tool it is still waiting on (None when nothing is open)."""
    lines: list[dict] = []
    open_tool: dict | None = None
    for e in events:
        kind, data, t = e.get("kind"), e.get("data") or {}, e.get("t")
        if kind == "status":
            st = data.get("status")
            if st == "running":
                text = "Fixing the step" if data.get("mode") == "fix" else (
                    "Carrying on with your answer" if data.get("mode") == "answer" else "Started")
            else:
                text = STATUS_TEXT.get(st, _first_up(str(st).replace("_", " ")))
            lines.append({"t": t, "kind": "status", "text": text})
            if st != "running":
                open_tool = None
        elif kind == "tool":
            open_tool = {"t": t, "name": data.get("name", ""), "label": label(data.get("name", ""))}
            lines.append({"t": t, "kind": "tool", "text": _first_up(open_tool["label"])})
        elif kind in ("tool_result", "tool_error"):
            name = data.get("name", "")
            took = _seconds(open_tool["t"], t) if open_tool and open_tool["name"] == name else None
            if kind == "tool_result":
                text = f"Done: {label(name)}" + (f" ({_duration(took)})" if took is not None else "")
            else:
                text = f"Problem while {label(name)}: {str(data.get('error', ''))[:TEXT_MAX]}"
            lines.append({"t": t, "kind": kind, "text": text})
            open_tool = None
        elif kind == "text" and str(data.get("text", "")).strip():
            s = " ".join(str(data["text"]).split())
            lines.append({"t": t, "kind": "text", "text": s if len(s) <= TEXT_MAX else s[:TEXT_MAX - 3] + "..."})
    return lines, open_tool


def total_cost(log_dir: Path) -> float:
    return sum(u.get("cost_usd") or 0.0 for u in _read_jsonl(log_dir / "usage.jsonl"))


def activity(project_root: Path, step: str) -> dict:
    log_dir = Path(project_root) / "log"
    events = latest_run(_read_jsonl(log_dir / f"{step}.jsonl"))
    lines, open_tool = describe(events)
    run_cost = sum((e.get("data") or {}).get("cost_usd") or 0.0 for e in events if e.get("kind") == "usage")
    return {"step": step, "lines": lines, "waiting_on": open_tool,
            "last_t": events[-1]["t"] if events else None,
            "run_cost_usd": run_cost, "project_cost_usd": total_cost(log_dir)}
