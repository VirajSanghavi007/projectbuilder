"""What each layer is to the engine.

    wall, glass, stone  walls and glazing pieces (centre lines with a thickness), like the Maitri house
    roof                roof outlines (numbered, given a pitch and a drain direction by clean_roof)
    solid               closed outlines pushed up from a base to a top (heights.py), holes kept
    ignore              annotation: dimensions, text, grids, title blocks, frames
    unassigned          a layer with outlines that no rule names: not modelled, listed at the gate so a person or
                        the agent gives it a role, or a Specialised module claims it

layer_roles: the project's layer_roles param first, then the older layer_map and roof_layers params, then the known
layer names (KNOWN, data learned from earlier drawings). Every other layer is unassigned (ignore when its name says
annotation). Words in a layer name are only a suggestion (suggest), never a role: on real sheets they are wrong too
often (Maitri's "Wall - Interior_Brick..." layers are a Revit export of the same walls, its "RoofSlabs" layers are
structure).
"""

from __future__ import annotations

ROLES = ("wall", "glass", "stone", "roof", "solid", "ignore", "unassigned")
NOT_SOLID_WORDS = ("dim", "text", "anno", "grid", "title", "border", "frame", "defpoints", "viewport")
WORDS = (                                  # first match wins
    ("ignore", NOT_SOLID_WORDS),
    ("roof", ("roof",)),
    ("glass", ("glass", "glaz")),
    ("stone", ("stone",)),
    ("wall", ("wall", "masonry")),
)
NOT_GLASS_WORDS = ("base", "sealant", "hatch")
# Layer names seen on earlier drawings whose role the words get wrong or miss (Maitri: the roof outlines sit on an
# elevation layer, the brick hatch is a duplicate of the wall hatch).
KNOWN = {"A Roof": "roof", "A Elevation 03": "roof", "A-wall-full": "wall", "A-Glass": "glass", "A-Stone": "stone",
         "A-Brick": "ignore"}


def by_words(layer: str) -> str:
    n = layer.lower()
    for role, words in WORDS:
        if any(w in n for w in words):
            if role == "glass" and any(w in n for w in NOT_GLASS_WORDS):
                continue
            return role
    return "unassigned"


def legacy_roles(params: dict) -> dict[str, str]:
    """layer_map {wall, glass, stone: [layer]} and roof_layers [layer], the params projects used before roles."""
    out = {}
    for role in ("wall", "glass", "stone"):
        for lay in (params.get("layer_map") or {}).get(role) or []:
            out[lay] = role
    for lay in params.get("roof_layers") or []:
        out[lay] = "roof"
    return out


def layer_roles(layers, params: dict) -> dict[str, str]:
    """{layer: role} for every layer name in layers (an iterable of names, or raw outlines)."""
    names = sorted({x["layer"] if isinstance(x, dict) else x for x in layers})
    given = {**legacy_roles(params), **(params.get("layer_roles") or {})}
    set_roles = set(given.values())
    known = {k: v for k, v in KNOWN.items() if v not in set_roles}   # a role the project names is the project's
    out = {}
    for n in names:
        r = given.get(n) or known.get(n)
        out[n] = r or ("ignore" if by_words(n) == "ignore" else "unassigned")
    return out


def suggest(layer: str) -> str | None:
    """The role the layer's name suggests (wall, glass, stone, roof), or None."""
    r = by_words(layer)
    return r if r in ("wall", "glass", "stone", "roof") else None


def layers_with(roles: dict[str, str], *wanted: str) -> list[str]:
    return sorted(k for k, v in roles.items() if v in wanted)


def check_roles(v) -> str | None:
    if not isinstance(v, dict) or not all(isinstance(k, str) and k for k in v):
        return "must map layer names to roles"
    bad = sorted({r for r in v.values() if r not in ROLES})
    return f"roles must be one of {ROLES} (got {bad})" if bad else None
