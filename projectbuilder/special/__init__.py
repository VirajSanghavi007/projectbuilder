"""Specialised modules: what the General engine cannot draw.

Each public module in this folder defines SPECIAL, a Special named like the module. On every build:

  1. General builds once with nothing claimed.
  2. Each module's claims(raw, model, params) looks at the raw drawing (and General's first model) and returns the
     outline ids it will model itself, with why, or None. params["specials"], when set, limits which modules run.
  3. General builds again without the claimed outlines.
  4. Each claiming module's build(raw, model, claim, params) returns its part: a dict kept in model["special"][name].
     A part may carry "walls" (plain walls, appended to model["walls"] with "special": name, so Revit and the
     scene make them like any other) and "origin_in_drawing" (taken as the model's origin when General found nothing of its own).

A module that raises is dropped with a note; General's model still saves. New modules start from _template.py
(the fix agent copies it for leftovers no module claims); a module used by PROMOTE_AT or more projects is shown as a
candidate to move into General.
"""

from __future__ import annotations

import importlib
import pkgutil
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

PROMOTE_AT = 2


def _none(*_a, **_k):
    return None


def _no_problems(*_a, **_k):
    return {"problems": [], "notes": []}


def _no_gate(*_a, **_k):
    return {"metrics": {}, "tables": [], "notes": []}


def _no_scene(*_a, **_k):
    return []


@dataclass(frozen=True)
class Special:
    name: str
    title: str
    claims: Callable[[dict, dict, dict], dict | None]      # (raw, model, params) -> {"ids", "why"} or None
    build: Callable[[dict, dict, dict, dict], dict]         # (raw, model, claim, params) -> part
    params: dict = field(default_factory=dict)              # key -> description shown to the agent
    merged: tuple = ()                                      # dict keys whose answers add up
    check_param: Callable[[str, Any], str | None] = _none
    verify: Callable[[dict, dict, dict, dict], dict] = _no_problems   # (raw, model, part, params)
    gate: Callable[[dict, dict], dict] = _no_gate                     # (model, part) -> metrics, tables, notes
    scene: Callable[[dict, dict], list] = _no_scene                   # (model, part) -> [(name, mesh, rgba)]
    render: Callable[[dict, dict, Path], Any] | None = None           # (model, part, png): its own read plan
    problems: Callable[[dict], list] = lambda part: []                # what makes the part unusable


def load_specials(folder: Path | None = None, package: str = __name__) -> dict[str, Special]:
    folder = Path(folder) if folder else Path(__file__).resolve().parent
    out = {}
    for info in sorted(pkgutil.iter_modules([str(folder)]), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{package}.{info.name}")
        s = getattr(mod, "SPECIAL", None)
        if not isinstance(s, Special) or s.name != info.name:
            raise TypeError(f"special module {info.name} must define SPECIAL = Special(name={info.name!r}, ...)")
        out[s.name] = s
    return out


FOLDER = Path(__file__).resolve().parent
PACKAGE = __name__
_SPECIALS: dict[str, Special] = {}
_STAMP: list = []           # the folder's (file, mtime, size) when _SPECIALS was loaded


def _stamp() -> tuple:
    return tuple(sorted((f.name, f.stat().st_mtime_ns, f.stat().st_size) for f in Path(FOLDER).glob("*.py")))


def specials() -> dict[str, Special]:
    """The loaded modules. A module added, edited or removed in the folder (a fix agent's new module, or its revert)
    is seen on the next call: no registration and no restart."""
    if not _SPECIALS or (_STAMP and _STAMP != [_stamp()]):
        return reload()
    return _SPECIALS


def reload() -> dict[str, Special]:
    """Forget the loaded modules and load the folder again."""
    import sys
    for k in [k for k in sys.modules if k.startswith(PACKAGE + ".")]:
        del sys.modules[k]
    _SPECIALS.clear()
    importlib.invalidate_caches()
    _STAMP[:] = [_stamp()]
    _SPECIALS.update(load_specials(FOLDER, PACKAGE))
    return _SPECIALS


def get(name: str) -> Special:
    s = specials().get(name)
    if s is None:
        raise ValueError(f"unknown special module {name!r}; known: {sorted(specials())}")
    return s


def _short(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"


def find_claims(raw: dict, model: dict, params: dict) -> tuple[dict, list[str]]:
    """({name: claim}, notes) of the modules that claim something in this drawing."""
    wanted = params.get("specials")
    claims, notes = {}, []
    for name, s in specials().items():
        if wanted is not None and name not in wanted:
            continue
        try:
            c = s.claims(raw, model, params)
        except Exception as e:
            notes.append(f"special {name} failed to look at the drawing ({_short(e)}); left out")
            continue
        if c and c.get("ids"):
            claims[name] = {"ids": set(c["ids"]), "why": c.get("why", "")}
    return claims, notes


def apply(raw: dict, params: dict, general_build: Callable[[set], tuple]) -> tuple[dict, dict]:
    """General, then the Specialised modules on what they claim. general_build(claimed ids) -> (model, contents)."""
    first, _ = general_build(set())
    claims, notes = find_claims(raw, first, params)
    claimed = set().union(*(c["ids"] for c in claims.values())) if claims else set()
    model, contents = general_build(claimed) if claimed else (first, _)
    empty = not (model["walls"] or model["roofs"] or model["floors"] or model.get("solids"))
    contents["specials"] = {}
    for name, c in claims.items():
        s = get(name)
        try:
            part = dict(s.build(raw, model, c, params))
        except Exception:
            notes.append(f"special {name} failed to build ({traceback.format_exc(limit=1).strip().splitlines()[-1]}); "
                         "its outlines are not modelled")
            continue
        walls = [{**w, "special": name} for w in part.pop("walls", [])]
        origin = part.pop("origin_in_drawing", None)
        if empty and origin is not None and not model["walls"]:
            model["origin_in_drawing"] = list(origin)
            contents["origin"] = list(origin)
        model["walls"] = model["walls"] + walls
        model["special"][name] = part
        contents["specials"][name] = {"claimed": len(c["ids"]), "why": c["why"], "walls": len(walls),
                                      "problems": list(s.problems(part))}
    add_levels(model, empty and not params.get("levels"))
    contents["levels"] = model["levels"]
    contents["notes"] = list(contents.get("notes", [])) + notes
    return model, contents


def add_levels(model: dict, only_specials: bool) -> None:
    """Each module's part["levels"] {key: mm} become Revit levels ("curb_top" -> "Curb top"; a name General or
    another module already uses gets the module's name in front). When General built nothing and no levels were
    set by hand, its default levels only mislabel the model, so just EGL (the datum everything hangs from) stays."""
    added = {}
    for name, part in model["special"].items():
        for k, v in (part.get("levels") or {}).items():
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            label = str(k).replace("_", " ").capitalize()
            if label in model["levels"] or label in added:
                label = f"{name} {label}"
            added[label] = float(v)
    if not added:
        return
    if only_specials:
        model["levels"] = {"EGL": float(model["levels"].get("EGL", 0.0))}
    model["levels"].update(added)


def used_by(projects_root: Path) -> dict[str, list[str]]:
    """{module: [project names]} from every project's drawing/specials.json."""
    import json
    out: dict[str, list[str]] = {}
    for f in sorted(Path(projects_root).glob("*/drawing/specials.json")):
        try:
            names = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for n in names:
            out.setdefault(n, []).append(f.parent.parent.name)
    return out


def promote_candidates(projects_root: Path) -> list[str]:
    return [f"special {n} is used by {len(ps)} projects ({', '.join(ps)}): a candidate to move into General"
            for n, ps in sorted(used_by(projects_root).items()) if len(ps) >= PROMOTE_AT]
