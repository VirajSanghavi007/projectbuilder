"""A small made-up drawing for the General engine tests:

    plan     WALLS hatch: outer 10000 x 8000 at the origin with an island 9600 x 7600 (200 mm walls);
             SLAB closed 10000 x 8000; ROOF closed 10600 x 8600 centred on it with "PITCH 20°" inside;
             PLANTER closed 2000 x 1000 at (11000, 0) beside the house
    section  at x 20000: WALLS rectangle from level 0 to +3000, ROOF from +3000 to +4800
    labels   LEVEL 0.00MM and LEVEL +3000MM, with level 0 at drawing y = Y0
    border   TITLE-BORDER, a closed frame around everything (annotation)
"""

from __future__ import annotations

import ezdxf

Y0 = 100.0
SECTION_X = 20000.0


def rect(x0, y0, w, h):
    return [(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)]


def make_doc(labels=True, section=True, pitch_note=True, annotation=True):
    doc = ezdxf.new("R2018")
    for lay in ("WALLS", "SLAB", "ROOF", "PLANTER", "TITLE-BORDER", "NOTES"):
        doc.layers.add(lay)
    msp = doc.modelspace()
    h = msp.add_hatch(dxfattribs={"layer": "WALLS"})
    h.paths.add_polyline_path(rect(0, 0, 10000, 8000), is_closed=True, flags=1)
    h.paths.add_polyline_path(rect(200, 200, 9600, 7600), is_closed=True, flags=16)
    msp.add_lwpolyline(rect(0, 0, 10000, 8000), close=True, dxfattribs={"layer": "SLAB"})
    msp.add_lwpolyline(rect(-300, -300, 10600, 8600), close=True, dxfattribs={"layer": "ROOF"})
    msp.add_lwpolyline(rect(11000, 0, 2000, 1000), close=True, dxfattribs={"layer": "PLANTER"})
    if pitch_note:
        msp.add_text("PITCH 20°", dxfattribs={"layer": "NOTES", "insert": (5000, 4000)})
    if section:
        msp.add_lwpolyline(rect(SECTION_X, Y0, 10000, 3000), close=True, dxfattribs={"layer": "WALLS"})
        msp.add_lwpolyline([(SECTION_X - 300, Y0 + 3000), (SECTION_X + 10300, Y0 + 3000),
                            (SECTION_X + 5000, Y0 + 4800)], close=True, dxfattribs={"layer": "ROOF"})
    if labels:
        msp.add_text("LEVEL 0.00MM", dxfattribs={"layer": "NOTES", "insert": (SECTION_X + 11000, Y0)})
        msp.add_text("LEVEL +3000MM", dxfattribs={"layer": "NOTES", "insert": (SECTION_X + 11000, Y0 + 3000)})
    if annotation:
        msp.add_lwpolyline(rect(-5000, -5000, 45000, 20000), close=True, dxfattribs={"layer": "TITLE-BORDER"})
    return doc


def make_dxf(path, **kw):
    make_doc(**kw).saveas(path)
    return path
