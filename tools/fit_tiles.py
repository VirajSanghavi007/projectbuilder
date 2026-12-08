"""Fit BIPV roof tiles on one roof from roofs.json (made by clean_roof.py).

Tiles are laid in rows parallel to the eave (the roof edge facing downslope), long side along
the eave, working in true sloped distances (plan depth / cos(pitch)). Only whole tiles that sit
fully inside the roof minus an edge margin are kept. Each row laps over the row below by
overlap_mm (head lap up the slope, like shingles); side by side along the eave tiles butt with no
overlap. So rows step by the tile depth minus the overlap; tiles are still drawn at full size.
Output: the cleaned drawing plus a BIPV-TILE layer (tiles drawn in plan), a JSON summary, and
optionally a DWG.

    python tools/fit_tiles.py data/clean/roofs.json R1 "data/clean/Sample roof clean.dxf"
        "data/clean/R1 tiles.dxf" --json "data/clean/R1 tiles.json" [--dwg ...]
        [--tile 1200 420] [--watt 100] [--margin 300] [--gap 0] [--overlap 10]
        [--thickness 9] [--lift 11.6] [--downslope 180]
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from pathlib import Path

import ezdxf
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

import clean_roof as cr

OUT_TILE = "BIPV-TILE"
OUT_EAVE = "BIPV-EAVE"
EAVE_TOL_DEG = 2.0  # edges facing within this of the best count as the same direction
OVERLAP_MM = 10.0   # each row laps over the row below by this much (up the slope only)
THICKNESS_MM = 9.0  # tile thickness, passed on to the Revit build
LIFT_MM = 11.6      # lower (eave-side) edge raised this far on its clip; upper edge on the roof


def check_spacing(tile, gap: float, overlap: float) -> None:
    """Gap and overlap are opposite things: at most one of them may be set, and the overlap
    (up the slope) must be smaller than the tile's up-slope size."""
    if gap < 0 or overlap < 0:
        raise ValueError("gap and overlap must not be negative")
    if gap > 0 and overlap > 0:
        raise ValueError(f"gap {gap:g} mm and overlap {overlap:g} mm both set: use one")
    if overlap >= tile[1]:
        raise ValueError(f"overlap {overlap:g} mm must be smaller than the tile's up-slope "
                         f"size {tile[1]:g} mm")


@dataclass
class Frame:
    """Roof-plane coordinates: s along the eave, t up the slope in true (sloped) mm."""
    ax: float
    ay: float
    ux: float
    uy: float
    cos_p: float

    def to_local(self, x, y):
        dx, dy = x - self.ax, y - self.ay
        s = dx * self.ux + dy * self.uy
        t = (-dx * self.uy + dy * self.ux) / self.cos_p
        return s, t

    def to_plan(self, s, t):
        t_plan = t * self.cos_p
        return (self.ax + s * self.ux - t_plan * self.uy,
                self.ay + s * self.uy + t_plan * self.ux)


def bearing_diff(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def eave_frame(outline: list, pitch_deg: float, downslope_deg: float,
               north_deg: float = 0.0) -> tuple[Frame, dict]:
    """Pick the eave: among edges facing within EAVE_TOL_DEG of the edge closest to
    downslope_deg, the longest (so a short notch never beats the main edge)."""
    poly = Polygon(outline)
    ring = list(poly.exterior.coords)
    if not poly.exterior.is_ccw:
        ring = ring[::-1]
    edges = []
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < 1:
            continue
        faces = (math.degrees(math.atan2(dy, -dx)) + north_deg) % 360
        edges.append((bearing_diff(faces, downslope_deg),
                      (x1, y1, dx / length, dy / length, length, faces, x2, y2)))
    closest = min(d for d, _ in edges)
    near = [e for d, e in edges if d <= closest + EAVE_TOL_DEG]
    x1, y1, ux, uy, length, faces, x2, y2 = max(near, key=lambda e: e[4])
    frame = Frame(x1, y1, ux, uy, math.cos(math.radians(pitch_deg)))
    return frame, {"eave_length_m": round(length / 1000, 2), "eave_faces_deg": round(faces, 1),
                   "eave_faces": cr.compass(faces),
                   "eave_mm": [[round(x1, 1), round(y1, 1)], [round(x2, 1), round(y2, 1)]]}


def fit(outline: list, pitch_deg: float, tile=(1200.0, 420.0), margin=300.0, gap=0.0,
        downslope_deg=180.0, north_deg=0.0, keepout=None, overlap=OVERLAP_MM) -> dict:
    """Return the frame, eave info and the list of tile rectangles in local (s, t) coords.
    keepout: plan outlines (other roofs, tanks...) to keep clear of, with the same margin.
    Along the eave tiles step by width + gap; rows step up by depth + gap - overlap.
    Each rectangle is the full tile."""
    check_spacing(tile, gap, overlap)
    frame, eave = eave_frame(outline, pitch_deg, downslope_deg, north_deg)
    local = Polygon([frame.to_local(x, y) for x, y in outline])
    usable = local.buffer(-margin, join_style=2) if margin > 0 else local
    for zone in keepout or []:
        z = Polygon([frame.to_local(x, y) for x, y in zone])
        usable = usable.difference(z.buffer(margin, join_style=2) if margin > 0 else z)
    w, h = tile
    tiles = []
    if not usable.is_empty:
        minx, miny, maxx, maxy = usable.bounds
        pitch_s, pitch_t = w + gap, h + gap - overlap   # rows lap, columns butt
        ncols = max(int((maxx - minx + gap) // pitch_s), 0)
        s0 = minx + ((maxx - minx) - (ncols * pitch_s - gap)) / 2
        t = miny
        eps = 1e-6
        while t + h <= maxy + eps:
            s = s0
            while s + w <= maxx + eps:
                b = box(s, t, s + w, t + h)
                if usable.buffer(eps).contains(b):
                    tiles.append((s, t, s + w, t + h))
                s += pitch_s
            t += pitch_t
    return {"frame": frame, "eave": eave, "tiles": tiles, "usable_m2": usable.area / 1e6,
            "roof_sloped_m2": local.area / 1e6, "overlap_mm": overlap,
            "exposed_m2": covered_m2(tiles)}


def covered_m2(tiles: list) -> float:
    """Roof area the tiles cover, each overlap counted once (sloped m2; 0 for no tiles)."""
    return unary_union([box(*t) for t in tiles]).area / 1e6


def summary(roof: dict, res: dict, tile, watt: float, margin: float, gap: float,
            downslope_deg: float, thickness: float = THICKNESS_MM,
            lift: float = LIFT_MM) -> dict:
    n = len(res["tiles"])
    tile_area = tile[0] * tile[1] / 1e6
    exposed = res.get("exposed_m2", n * tile_area)
    rows = sorted({round(t[1], 3) for t in res["tiles"]})
    return {
        "roof": roof["id"], "preference": roof.get("preference", ""),
        "pitch_deg": roof["pitch_deg"], "downslope_deg": downslope_deg,
        "tile_mm": list(tile), "tile_watt": watt, "edge_margin_mm": margin, "gap_mm": gap,
        "overlap_mm": res.get("overlap_mm", 0.0), "tile_thickness_mm": thickness,
        "tile_lift_mm": lift,
        **res["eave"],
        "tiles": n, "rows": len(rows),
        "max_per_row": max((sum(1 for t in res["tiles"] if round(t[1], 3) == r) for r in rows),
                           default=0),
        "kwp": round(n * watt / 1000, 2),
        "tile_area_m2": round(n * tile_area, 2),
        "exposed_area_m2": round(exposed, 2),
        "roof_sloped_m2": round(res["roof_sloped_m2"], 2),
        "coverage_pct": round(100 * exposed / res["roof_sloped_m2"], 1)
        if res["roof_sloped_m2"] else 0.0,
    }


def layout(outline: list, res: dict) -> dict:
    """Everything the Revit step needs, in plan mm: roof outline, eave, frame and each tile
    (centre, corners, and the true distance up the slope from the eave to its centre)."""
    f = res["frame"]
    tiles = []
    for s1, t1, s2, t2 in res["tiles"]:
        corners = [f.to_plan(s1, t1), f.to_plan(s2, t1), f.to_plan(s2, t2), f.to_plan(s1, t2)]
        cx, cy = f.to_plan((s1 + s2) / 2, (t1 + t2) / 2)
        tiles.append({"centre_mm": [round(cx, 1), round(cy, 1)],
                      "corners_mm": [[round(x, 1), round(y, 1)] for x, y in corners],
                      "upslope_mm": round((t1 + t2) / 2, 1)})
    return {"outline_mm": [[float(x), float(y)] for x, y in outline],
            "along_eave": [round(f.ux, 9), round(f.uy, 9)],
            "tiles": tiles}


def draw(doc, res: dict, label: str) -> None:
    msp = doc.modelspace()
    for name, color in ((OUT_TILE, 5), (OUT_EAVE, 6)):
        if name not in doc.layers:
            doc.layers.add(name, color=color)
    f = res["frame"]
    for s1, t1, s2, t2 in res["tiles"]:
        pts = [f.to_plan(s1, t1), f.to_plan(s2, t1), f.to_plan(s2, t2), f.to_plan(s1, t2)]
        msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": OUT_TILE})
    length = res["eave"]["eave_length_m"] * 1000
    msp.add_line(f.to_plan(0, 0), f.to_plan(length, 0), dxfattribs={"layer": OUT_EAVE})
    if res["tiles"]:
        xs = [p for t in res["tiles"] for p in (t[0], t[2])]
        ts = [p for t in res["tiles"] for p in (t[1], t[3])]
        x, y = f.to_plan(min(xs), max(ts) + 1200)
        msp.add_mtext(label, dxfattribs={"layer": OUT_TILE, "char_height": 250,
                                         "insert": (x, y), "attachment_point": 7})


def keepout_roofs(roofs: list, roof_id: str, min_overlap_m2: float = 0.01) -> list:
    """Smaller roofs that overlap this one: raised blocks (stair heads, tank rooms) standing on
    it, so no tiles go under them."""
    me = next(r for r in roofs if r["id"] == roof_id)
    mine = Polygon(me["outline_mm"])
    out = []
    for r in roofs:
        if r["id"] == roof_id:
            continue
        other = Polygon(r["outline_mm"])
        if other.area < mine.area and other.intersection(mine).area / 1e6 >= min_overlap_m2:
            out.append(r)
    return out


def run(roofs_json: Path, roof_id: str, base_dxf: Path, out_dxf: Path,
        json_path: Path | None = None, dwg: Path | None = None, tile=(1200.0, 420.0),
        watt=100.0, margin=300.0, gap=0.0, downslope_deg=180.0, pitch_deg=None,
        overlap=OVERLAP_MM, thickness=THICKNESS_MM, lift=LIFT_MM) -> dict:
    data = json.loads(Path(roofs_json).read_text(encoding="utf-8"))
    roof = next((r for r in data["roofs"] if r["id"] == roof_id), None)
    if roof is None:
        raise SystemExit(f"{roof_id} not in {roofs_json}")
    pitch = pitch_deg if pitch_deg is not None else roof["pitch_deg"]
    if pitch is None:
        raise SystemExit(f"{roof_id} has no pitch in the drawing; pass --pitch")
    roof = {**roof, "pitch_deg": pitch}
    zones = keepout_roofs(data["roofs"], roof_id)
    res = fit(roof["outline_mm"], pitch, tile, margin, gap, downslope_deg,
              data.get("north_deg_from_drawing_up", 0.0), [z["outline_mm"] for z in zones],
              overlap)
    s = summary(roof, res, tile, watt, margin, gap, downslope_deg, thickness, lift)
    s["keepout_roofs"] = [z["id"] for z in zones]
    doc = ezdxf.readfile(base_dxf)
    draw(doc, res, f'{roof_id}: {s["tiles"]} tiles {tile[0]:g}x{tile[1]:g}\\P'
                   f'{s["kwp"]:g} kWp at {watt:g} W/tile')
    Path(out_dxf).parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(out_dxf)
    if json_path:
        full = {**s, "layout": layout(roof["outline_mm"], res)}
        Path(json_path).write_text(json.dumps(full, indent=2), encoding="utf-8")
    if dwg:
        cr.dxf_to_dwg(Path(out_dxf), Path(dwg))
    return s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("roofs_json", type=Path)
    ap.add_argument("roof_id")
    ap.add_argument("base_dxf", type=Path, help="cleaned drawing to draw the tiles on")
    ap.add_argument("out", type=Path)
    ap.add_argument("--json", type=Path)
    ap.add_argument("--dwg", type=Path)
    ap.add_argument("--tile", type=float, nargs=2, default=(1200.0, 420.0),
                    metavar=("ALONG_EAVE", "UP_SLOPE"))
    ap.add_argument("--watt", type=float, default=100.0, help="Wp per tile")
    ap.add_argument("--margin", type=float, default=300.0, help="clear edge band, mm")
    ap.add_argument("--gap", type=float, default=0.0, help="gap between tiles, mm")
    ap.add_argument("--overlap", type=float, default=OVERLAP_MM,
                    help="how much each row laps over the row below (up the slope), mm")
    ap.add_argument("--thickness", type=float, default=THICKNESS_MM,
                    help="tile thickness for the Revit build, mm")
    ap.add_argument("--lift", type=float, default=LIFT_MM,
                    help="how far each tile's lower edge sits above the roof (Revit build), mm")
    ap.add_argument("--downslope", type=float, default=180.0,
                    help="compass bearing the roof slopes down towards (180 = south)")
    ap.add_argument("--pitch", type=float, help="override the roof pitch, degrees")
    a = ap.parse_args(argv)
    s = run(a.roofs_json, a.roof_id, a.base_dxf, a.out, a.json, a.dwg, tuple(a.tile), a.watt,
            a.margin, a.gap, a.downslope, a.pitch, a.overlap, a.thickness, a.lift)
    print(json.dumps(s, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
