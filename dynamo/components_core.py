"""Plain-Python helpers for dynamo/components_revit.py (testable without Revit).

A panel (from projectbuilder/bipv/importer.py) is four corners in model mm, counter-clockwise seen from its
active side, plus a thickness. Revit gets it as one extrusion: the corner loop in feet, the unit normal and the
thickness in feet.
"""

import math

MM_PER_FT = 304.8
TAG = "BIPV-AUTO"
FLAT_TOL_MM = 1.0


def _sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def panel_profile(panel):
    """(loop [(x, y, z) ft] x4, unit normal (nx, ny, nz), thickness ft)."""
    c = [list(map(float, p)) for p in panel["corners"]]
    n = _cross(_sub(c[1], c[0]), _sub(c[3], c[0]))
    size = math.sqrt(_dot(n, n))
    if size < 1e-6:
        raise ValueError("panel %s has no area" % panel.get("id"))
    n = [x / size for x in n]
    for p in c:
        if abs(_dot(_sub(p, c[0]), n)) > FLAT_TOL_MM:
            raise ValueError("panel %s corners are not flat" % panel.get("id"))
    loop = [tuple(x / MM_PER_FT for x in p) for p in c]
    return loop, tuple(n), float(panel["thickness"]) / MM_PER_FT


def comment(panel):
    return "%s %s %gW %s" % (TAG, panel["kind"], float(panel["watt"]), panel["surface"])
