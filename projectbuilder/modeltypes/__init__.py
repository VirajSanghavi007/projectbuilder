"""Model types: one module per kind of drawing (today walls_roofs: houses with walls,
roofs and slabs).

    types()                       -> {name: ModelType}, every module in this folder that defines TYPE
    choose(params, layer_rows)    -> the project's model_type, else the best detect score, else walls_roofs
    for_model(model)              -> the type that made a model.json (its "type" key; none = walls_roofs)

A type drives step 1 (build: model.json, contents.json and the read plan; verify; contents_problems; gate_view;
extra_tools for the agent) and step 2 (scene for the glb, obj and dae; build_revit, readback_revit and
verify_revit). Adding a type means adding one module here; nothing else lists it. Modules whose name starts
with "_" are helpers, not types.
"""

from __future__ import annotations

import importlib
import pkgutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
for _d in (ROOT / "tools", ROOT / "dynamo"):          # the existing drawing and Revit tools
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))

DEFAULT = "walls_roofs"
COMPONENT_KINDS = ("roof_tiles", "spandrel", "facade", "railing", "floor", "fins", "louvers")
COMMON_PARAMS = {        # step 1's own keys, the same for every type
    "model_type": "name of the model type (detect_model_type ranks them)",
    "north_deg": "number, degrees from drawing up to north",
    "site": "{lat, lon, tz}",
    "components": f"[{', '.join(COMPONENT_KINDS)}]",
}


@dataclass(frozen=True)
class ModelType:
    name: str
    title: str
    params: dict                                    # key -> description shown to the agent
    merged: tuple                                   # keys set per sub-key, so separate answers add up
    check_param: Callable[[str, Any], str | None]   # None when valid, else the reason
    detect: Callable[[list], dict]                  # list_layers rows -> {"score": 0..1, "why": [str]}
    extra_tools: Callable[[Any], list]              # step 1 tools only this type needs
    build: Callable[[Any], dict]                    # step 1: model.json, contents.json, read.png -> contents
    verify: Callable[[Any], dict]                   # step 1: verify.json -> {"problems", "notes", ...}
    contents_problems: Callable[[dict], list]       # what makes step 1's result unusable
    gate_view: Callable[[Any, dict, dict], dict]    # (ctx, model, contents) -> metrics, tables, notes
    scene: Callable[[dict, list], Any]              # (model, panels) -> trimesh.Scene
    build_revit: Callable[[Any, Path], dict]        # (ctx, step dir) -> {failed_steps, counts, ...}
    readback_revit: Callable[[Any, Path], dict]
    verify_revit: Callable[[Any, Path], dict]
    extra: dict = field(default_factory=dict)


def load_types(folder: Path | None = None, package: str = __name__) -> dict[str, ModelType]:
    """Every public module in folder must define TYPE, a ModelType named like the module."""
    folder = Path(folder) if folder else Path(__file__).resolve().parent
    out = {}
    for info in sorted(pkgutil.iter_modules([str(folder)]), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{package}.{info.name}")
        t = getattr(mod, "TYPE", None)
        if not isinstance(t, ModelType) or t.name != info.name:
            raise TypeError(f"model type module {info.name} must define TYPE = ModelType(name={info.name!r}, ...)")
        out[t.name] = t
    return out


_TYPES: dict[str, ModelType] = {}


def types() -> dict[str, ModelType]:
    if not _TYPES:
        _TYPES.update(load_types())
    return _TYPES


def get(name: str) -> ModelType:
    t = types().get(name)
    if t is None:
        raise ValueError(f"unknown model type {name!r}; known: {sorted(types())}")
    return t


def for_model(model: dict) -> ModelType:
    return get(model.get("type") or DEFAULT)


def detect_all(layer_rows) -> list[dict]:
    """Every type's detect on list_layers rows, best first."""
    out = []
    for t in types().values():
        d = t.detect(layer_rows or [])
        out.append({"type": t.name, "title": t.title, "score": round(min(1.0, max(0.0, d["score"])), 3),
                    "why": d["why"]})
    return sorted(out, key=lambda r: (-r["score"], r["type"] != DEFAULT, r["type"]))


def choose(params: dict, layer_rows=None) -> ModelType:
    if params.get("model_type"):
        return get(params["model_type"])
    if layer_rows:
        best = detect_all(layer_rows)[0]
        if best["score"] > 0:
            return get(best["type"])
    return get(DEFAULT)


def _check_common(key, v) -> str | None:
    num = isinstance(v, (int, float)) and not isinstance(v, bool)
    if key == "model_type":
        return None if v in types() else f"must be one of {sorted(types())}"
    if key == "north_deg":
        return None if num and -360 <= v <= 360 else "must be a number of degrees (-360 to 360)"
    if key == "site":
        ok = (isinstance(v, dict) and set(v) == {"lat", "lon", "tz"}
              and all(isinstance(v[k], (int, float)) and not isinstance(v[k], bool) for k in ("lat", "lon"))
              and -90 <= v["lat"] <= 90 and -180 <= v["lon"] <= 180 and isinstance(v["tz"], str) and v["tz"])
        return None if ok else "must be {lat -90..90, lon -180..180, tz name}"
    if key == "components":
        ok = isinstance(v, list) and all(x in COMPONENT_KINDS for x in v)
        return None if ok else f"must be a list of {COMPONENT_KINDS}"
    return "unknown key"


def check_param(key: str, v) -> str | None:
    if key in COMMON_PARAMS:
        return _check_common(key, v)
    for t in types().values():
        if key in t.params:
            return t.check_param(key, v)
    return "unknown key"


def param_schema() -> dict[str, str]:
    out = dict(COMMON_PARAMS)
    for t in types().values():
        out.update({k: f"{d} ({t.name} only)" for k, d in t.params.items()})
    return out


def merged_keys() -> set[str]:
    return {k for t in types().values() for k in t.merged}
