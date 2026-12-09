"""TEMPLATE for a new Specialised module (not loaded: the leading underscore). Copy to special/<name>.py, rename
NAME and fill in claims and build. Write tests/projectbuilder/test_special_<name>.py from a small made-up DXF of
the shape (see general_helpers.py and skylight_helpers.py for how).

A Specialised module models only what General cannot: General already makes walls, glass, stone, pitched roofs,
slabs and solids (any closed outline pushed up from a base to a top, holes kept). If the leftover is one of those
with the wrong role, set layer_roles instead of writing a module.

raw (general.read.read_drawing): {"outlines": [{"id", "layer", "kind", "closed", "entity", "pts"}], "circles",
"texts": [{"text", "x", "y"}], "levels": [[value, x, y]], "pitches", "dimensions"}, all drawing mm.
model: General's model.json so far; model["origin_in_drawing"] is the drawing point at model (0, 0).
"""

from __future__ import annotations

from . import Special

NAME = "template"           # must equal the file name


def claims(raw: dict, model: dict, params: dict) -> dict | None:
    """The outline ids this module models (General then skips them), or None when the drawing has none."""
    ids = [o["id"] for o in raw["outlines"] if o["layer"] == "MY LAYER"]
    return {"ids": ids, "why": f"{len(ids)} outlines on MY LAYER"} if ids else None


def build(raw: dict, model: dict, claim: dict, params: dict) -> dict:
    """The part kept in model["special"][NAME], in model coordinates (drawing mm minus the model origin). Put plain
    walls in "walls" ({kind, start, end, thickness, base, top}): they are built like General's."""
    ox, oy = model["origin_in_drawing"]
    mine = [o for o in raw["outlines"] if o["id"] in claim["ids"]]
    return {"pieces": [{"id": o["id"], "outline": [[x - ox, y - oy] for x, y in o["pts"]]} for o in mine]}


def scene(model: dict, part: dict) -> list:
    """[(node name, trimesh mesh, rgba)] for the 3D files and Revit (DirectShape)."""
    from projectbuilder import export3d
    return [(f"{NAME}_{p['id']}", export3d._prism(p["outline"], lambda x, y, h: 3000.0 * h),
             (200, 200, 200, 255)) for p in part["pieces"]]


SPECIAL = Special(name=NAME, title="What this module draws", claims=claims, build=build, scene=scene)
