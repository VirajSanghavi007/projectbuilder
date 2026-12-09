"""A small made-up dome skylight drawing for the skylight tests, with every feature the Yugee sheet has:

    plan      4 x 4 glass panes (970 mm, pitch 1000) on layer GLASS around (5000, 5000), the two diagonal panes of
              each corner drawn as open triangles, a round opening of radius 700 mm, and a frame outline
    elevation the same dome drawn on layer -glass inside a block (as the Yugee sheet does), centred at x = 20000,
              as 4 bays per side; its top follows spring + rise * (1 - u^2) with rise 1000 mm (u = r / 2000)
    labels    LEVEL 0.00MM, LEVEL +1000MM (curb base), LEVEL +1500MM (curb top), drawn with level 0 at y = 100
    dims      one dimension whose text "D90" is not its length, one that is right
Expected model: size 3970 x 3970 (pane edge to pane edge), spring +2000, crown +3000, 20 panes (12 squares and
8 triangles), the 6 at the centre cut by the opening.
"""

from __future__ import annotations

import ezdxf

PLAN_CENTRE = (5000.0, 5000.0)
ELEV_CENTRE_X = 20000.0
Y0 = 100.0                      # drawing y of level 0
SPRING, RISE = 2000.0, 1000.0   # levels, mm
BASE, CURB_TOP = 1000.0, 1500.0
PITCH, PANE, HALF = 1000.0, 970.0, 2000.0
OCULUS_R = 700.0


def profile_top(r: float) -> float:
    """Drawing y of the dome's top at distance r from the centre line."""
    return Y0 + SPRING + RISE * (1 - (r / HALF) ** 2)


def make_doc(frame=True, diagonals=True, labels=True, section=True, circle=True):
    doc = ezdxf.new("R2018")
    for lay in ("GLASS", "-glass", "level", "0_STEEL", "IK-DIM"):
        doc.layers.add(lay)
    msp = doc.modelspace()
    cx, cy = PLAN_CENTRE
    for i in range(4):
        for j in range(4):
            x0 = cx - 2000 + i * PITCH + (PITCH - PANE) / 2
            y0 = cy - 2000 + j * PITCH + (PITCH - PANE) / 2
            pts = [(x0, y0), (x0 + PANE, y0), (x0 + PANE, y0 + PANE), (x0, y0 + PANE)]
            if diagonals and i == j:      # a diagonal pane: two open triangles
                msp.add_lwpolyline([pts[0], pts[1], pts[2]], dxfattribs={"layer": "GLASS"})
                msp.add_lwpolyline([pts[0], pts[2], pts[3]], dxfattribs={"layer": "GLASS"})
            else:
                msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": "GLASS"})
    if frame:
        msp.add_lwpolyline([(cx - 2030, cy - 2030), (cx + 2030, cy - 2030), (cx + 2030, cy + 2030),
                            (cx - 2030, cy + 2030)], close=True, dxfattribs={"layer": "GLASS"})
    if circle:
        msp.add_circle((cx, cy), OCULUS_R, dxfattribs={"layer": "GLASS"})
    msp.add_lwpolyline([(0, 0), (500, 0), (500, 500), (0, 500)], close=True, dxfattribs={"layer": "0_STEEL"})
    if section:
        blk = doc.blocks.new("ELEV")
        for side in (-1, 1):
            for k in range(4):
                r0, r1 = k * 500.0, (k + 1) * 500.0
                x0, x1 = ELEV_CENTRE_X + side * r0, ELEV_CENTRE_X + side * r1
                blk.add_lwpolyline([(x0, profile_top(r0) - 100), (x0, profile_top(r0)), (x1, profile_top(r1)),
                                    (x1, profile_top(r1) - 100)], close=True, dxfattribs={"layer": "-glass"})
        msp.add_blockref("ELEV", (0, 0))
    if labels:
        for text, y in (("LEVEL 0.00MM", Y0), ("LEVEL +1000MM", Y0 + BASE), ("LEVEL +1500MM", Y0 + CURB_TOP)):
            msp.add_text(text, dxfattribs={"layer": "level", "insert": (30000, y), "height": 50})
    msp.add_linear_dim(base=(0, -300), p1=(0, 0), p2=(45, 0), text="D90", dxfattribs={"layer": "IK-DIM"}).render()
    msp.add_linear_dim(base=(0, -600), p1=(0, 0), p2=(450, 0), dxfattribs={"layer": "IK-DIM"}).render()
    return doc


def make_dxf(path, **kw):
    make_doc(**kw).saveas(path)
    return path
