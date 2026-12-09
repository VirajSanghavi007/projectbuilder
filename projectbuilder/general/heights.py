"""Base and top (mm) of each solid layer, and where each number came from.

For every layer, each of base and top takes the first of:
  param    the project's layer_heights {layer: {base?, top?}}
  section  the layer's lowest and highest drawing y in the views beside the plan (sections, elevations), turned
           into levels with the LEVEL +NNNNMM labels (level_fit); needs labels and the layer drawn in such a view
  labels   the lowest LEVEL label at or above 0 as the base, the next one up as the top (only one label: the top is
           DEFAULT_HEIGHT_MM above it)
  default  0 to DEFAULT_HEIGHT_MM; the gate lists these layers as guessed
"""

from __future__ import annotations

from . import read

DEFAULT_HEIGHT_MM = 3000.0
KEYS = ("base", "top")


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_layer_heights(v) -> str | None:
    if not isinstance(v, dict) or not all(isinstance(k, str) and k for k in v):
        return "must map layer names to {base?, top?} in mm"
    for lay, h in v.items():
        if not isinstance(h, dict) or not set(h) <= set(KEYS) or not all(_num(x) for x in h.values()):
            return f"{lay}: needs base and or top as mm numbers"
    return None


def _from_labels(levels) -> dict | None:
    above = sorted({v for v, _, _ in levels if v >= 0})
    if not above:
        return None
    base = above[0]
    return {"base": base, "top": above[1] if len(above) > 1 else base + DEFAULT_HEIGHT_MM}


def _section_extents(raw: dict, plan_box) -> dict[str, tuple[float, float]]:
    """{layer: (min level, max level)} over the outlines outside the plan, when the labels allow it."""
    fit = read.level_fit(raw.get("levels") or [])
    if fit is None:
        return {}
    outlines = raw.get("outlines") or []
    v = read.views(outlines, plan_box)
    others = {i for ids in v["others"] for i in ids}
    out: dict[str, tuple[float, float]] = {}
    for o in outlines:
        if o["id"] not in others:
            continue
        ys = [p[1] - fit["y0"] for p in o["pts"]]
        lo, hi = out.get(o["layer"], (min(ys), max(ys)))
        out[o["layer"]] = (min(lo, *ys), max(hi, *ys))
    return out


def heights(raw: dict, layers, params: dict) -> dict[str, dict]:
    """{layer: {"base", "top", "source"}} for every layer name in layers. source is the rule that gave the top
    (or the base, when only the base came from a param)."""
    given = params.get("layer_heights") or {}
    extents = _section_extents(raw, params.get("plan_box"))
    labels = _from_labels(raw.get("levels") or [])
    out = {}
    for lay in layers:
        cands = []
        if lay in given:
            cands.append(("param", {k: float(x) for k, x in given[lay].items()}))
        if lay in extents:
            lo, hi = extents[lay]
            cands.append(("section", {"base": round(lo, 1), "top": round(hi, 1)}))
        if labels:
            cands.append(("labels", {k: float(x) for k, x in labels.items()}))
        cands.append(("default", {"base": 0.0, "top": DEFAULT_HEIGHT_MM}))
        h, src = {}, None
        for name, c in cands:
            for k in KEYS:
                if k not in h and k in c:
                    h[k] = c[k]
                    src = src or name
        out[lay] = {"base": h["base"], "top": h["top"], "source": src}
    return out
