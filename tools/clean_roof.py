"""Clean an AutoCAD roof plan for Revit linking and BIPV panel fitting.

Takes a DWG or DXF roof plan and writes a cleaned copy that keeps only:
  * every roof as one closed outline on layer BIPV-ROOF, with a label (id, preference, pitch, area)
  * the roof notes (pitch, preference, BIPV tile notes) and their leaders on BIPV-NOTES
  * wall layers (as drawn) and the site boundary / road (pulled out of blocks if needed)
Units are set to millimetres. A roofs.json summary (outline, area, pitch, preference, edge
directions) is written for the panel-fitting step.

    python tools/clean_roof.py "data/Sample roof.dwg" "data/clean/Sample roof clean.dxf"
        [--json roofs.json] [--dwg out.dwg] [--north 0]

DWG in or out needs AutoCAD's accoreconsole.exe (AutoCAD 2027 by default, or set ACCORECONSOLE).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import ezdxf
from ezdxf import bbox, path as ezpath
from ezdxf.entities import factory
from shapely.geometry import Point, Polygon

ACCORECONSOLE = os.environ.get(
    "ACCORECONSOLE", r"C:\Program Files\Autodesk\AutoCAD 2027\accoreconsole.exe"
)

ROOF_LAYERS = ("A Roof", "A Elevation 03")
WALL_LAYERS = ("A-wall-full", "A-Brick", "A-Stone", "A-Glass")
SITE_LAYERS = ("Site Boundary", "Site Road")
NOTE_KEYWORDS = ("roof angle", "bipv", "preferred", "solar")

OUT_ROOF = "BIPV-ROOF"
OUT_LABEL = "BIPV-ROOF-LABEL"
OUT_NOTES = "BIPV-NOTES"
OUT_PART = "BIPV-ROOF-PART"

MIN_ROOF_AREA_M2 = 5.0
TOL_MM = 100.0
OVERLAP_DROP = 0.9  # drop an outline when this share of it lies inside a bigger kept one
LEADER_REACH_MM = 2500.0
FRAME_MAX_AREA_M2 = 25.0


@dataclass
class Roof:
    poly: Polygon
    source: str
    id: str = ""
    pitch_deg: float | None = None
    preference: str = ""
    notes: list[str] = field(default_factory=list)
    parts: list[Polygon] = field(default_factory=list)

    @property
    def plan_area_m2(self) -> float:
        return self.poly.area / 1e6

    @property
    def sloped_area_m2(self) -> float:
        if self.pitch_deg is None:
            return self.plan_area_m2
        return self.plan_area_m2 / math.cos(math.radians(self.pitch_deg))


@dataclass
class Note:
    text: str
    anchor: tuple[float, float]
    entity: object
    leader: object | None = None


# ---------------------------------------------------------------- geometry

def _polygon(points) -> Polygon | None:
    pts = [(float(p[0]), float(p[1])) for p in points]
    if len(pts) > 1 and math.dist(pts[0], pts[-1]) < 1e-6:
        pts = pts[:-1]
    if len(pts) < 3:
        return None
    poly = Polygon(pts)
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty or poly.geom_type != "Polygon":
        return None
    return poly


def outline_candidates(msp, layers=ROOF_LAYERS, tol=TOL_MM) -> list[Roof]:
    """Closed outlines on the roof layers: hatch boundaries, closed polylines, and open
    polylines whose ends meet within tol."""
    out: list[Roof] = []
    for e in msp:
        if e.dxf.layer not in layers:
            continue
        kind = e.dxftype()
        if kind == "HATCH":
            for p in ezpath.from_hatch(e):
                poly = _polygon([(v.x, v.y) for v in p.flattening(10)])
                if poly is not None:
                    out.append(Roof(poly, f"HATCH/{e.dxf.layer}"))
        elif kind == "LWPOLYLINE":
            pts = [(x, y) for x, y, *_ in e.get_points()]
            if not pts:
                continue
            if e.closed or math.dist(pts[0], pts[-1]) <= tol:
                poly = _polygon(pts)
                if poly is not None:
                    out.append(Roof(poly, f"LWPOLYLINE/{e.dxf.layer}"))
    return out


def dedupe_roofs(cands: list[Roof], min_area_m2=MIN_ROOF_AREA_M2, tol=TOL_MM,
                 overlap=OVERLAP_DROP) -> list[Roof]:
    """Biggest first; drop outlines under min_area and any outline lying inside one already kept
    (at least `overlap` of its area, after growing the kept one by tol): duplicates, inner
    parapet lines, partial hatches."""
    kept: list[Roof] = []
    for r in sorted(cands, key=lambda r: r.poly.area, reverse=True):
        if r.plan_area_m2 < min_area_m2:
            continue
        if any(k.poly.buffer(tol).intersection(r.poly).area >= overlap * r.poly.area
               for k in kept):
            continue
        kept.append(r)
    return kept


# ---------------------------------------------------------------- notes

def parse_pitch(text: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:deg|degrees?|°)", text, re.I)
    return float(m.group(1)) if m else None


def parse_preference(text: str) -> str:
    t = text.upper()
    if "LEAST PREFERRED" in t:
        return "LEAST PREFERRED"
    if "MOST PREFERRED" in t:
        return "MOST PREFERRED"
    return ""


def _text(e) -> str:
    return e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text


def find_notes(msp, keywords=NOTE_KEYWORDS, reach=LEADER_REACH_MM) -> list[Note]:
    """Roof notes; each is anchored at the arrow tip of the leader whose tail ends nearest the
    text (within reach), else at the text's insert point."""
    leaders = list(msp.query("LEADER"))
    notes: list[Note] = []
    used: set[int] = set()
    for e in msp.query("MTEXT TEXT"):
        txt = _text(e)
        if not any(k in txt.lower() for k in keywords):
            continue
        ins = (e.dxf.insert.x, e.dxf.insert.y)
        best, best_d = None, reach
        for i, ld in enumerate(leaders):
            if i in used:
                continue
            verts = list(ld.vertices)
            if len(verts) < 2:
                continue
            d = math.dist((verts[-1][0], verts[-1][1]), ins)
            if d <= best_d:
                best, best_d = i, d
        if best is not None:
            used.add(best)
            tip = list(leaders[best].vertices)[0]
            notes.append(Note(" ".join(txt.split()), (tip[0], tip[1]), e, leaders[best]))
        else:
            notes.append(Note(" ".join(txt.split()), ins, e))
    return notes


def assign_notes(roofs: list[Roof], notes: list[Note]) -> None:
    for n in notes:
        pt = Point(n.anchor)
        hit = next((r for r in roofs if r.poly.contains(pt)), None)
        if hit is None:
            hit = min(roofs, key=lambda r: r.poly.distance(pt), default=None)
        if hit is None:
            continue
        hit.notes.append(n.text)
        p = parse_pitch(n.text)
        if p is not None and hit.pitch_deg is None:
            hit.pitch_deg = p
        pref = parse_preference(n.text)
        if pref and not hit.preference:
            hit.preference = pref


def number_roofs(roofs: list[Roof]) -> list[Roof]:
    """R1.. : MOST PREFERRED first, unrated by area, LEAST PREFERRED last."""
    rank = {"MOST PREFERRED": 0, "": 1, "LEAST PREFERRED": 2}
    ordered = sorted(roofs, key=lambda r: (rank[r.preference], -r.poly.area))
    for i, r in enumerate(ordered, 1):
        r.id = f"R{i}"
    return ordered


def edge_bearings(poly: Polygon, north_deg: float = 0.0) -> list[dict]:
    """For each edge: length and the compass bearing its outward side faces (0 = N, 90 = E).
    north_deg is the angle of true north measured anticlockwise from drawing +Y."""
    ring = list(poly.exterior.coords)
    if not poly.exterior.is_ccw:
        ring = ring[::-1]
    out = []
    for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < 1:
            continue
        nx, ny = dy, -dx  # outward normal of a CCW ring
        bearing = (math.degrees(math.atan2(nx, ny)) + north_deg) % 360
        out.append({"length_m": round(length / 1000, 2), "faces_deg": round(bearing, 1),
                    "faces": compass(bearing)})
    return out


def compass(deg: float) -> str:
    names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return names[int(((deg % 360) + 22.5) // 45) % 8]


# ---------------------------------------------------------------- cleaning

def _ensure_layer(doc, name, color):
    if name not in doc.layers:
        doc.layers.add(name, color=color)


def _text_centre(e) -> Point:
    b = bbox.extents([e])
    if b.has_data:
        return Point(b.center.x, b.center.y)
    return Point(e.dxf.insert.x, e.dxf.insert.y)


def note_frames(msp, notes: list[Note], skip_layers=ROOF_LAYERS) -> list:
    """For each note, the smallest closed polyline (under FRAME_MAX_AREA_M2, not on a roof
    layer) drawn around its text."""
    boxes = []
    for e in msp.query("LWPOLYLINE"):
        if e.dxf.layer in skip_layers:
            continue
        pts = [(x, y) for x, y, *_ in e.get_points()]
        if not pts or not (e.closed or math.dist(pts[0], pts[-1]) <= TOL_MM):
            continue
        poly = _polygon(pts)
        if poly is not None and poly.area / 1e6 <= FRAME_MAX_AREA_M2:
            boxes.append((poly, e))
    frames = []
    for n in notes:
        c = _text_centre(n.entity)
        ins = Point(n.entity.dxf.insert.x, n.entity.dxf.insert.y)
        hits = [(poly.area, e) for poly, e in boxes if poly.contains(c) or poly.contains(ins)]
        if hits:
            e = min(hits, key=lambda h: h[0])[1]
            if all(e is not f for f in frames):
                frames.append(e)
    return frames


ARROW_SLOTS = ("dimblk", "dimblk1", "dimblk2", "dimldrblk")


def repair_arrow_blocks(doc) -> list[str]:
    """Define every arrowhead block a dimension style names but the drawing lacks (AutoCAD builds them on the fly;
    ezdxf will not write the file without them: Block "_OBLIQUE" does not exist). Returns the names it added."""
    from ezdxf.render.arrows import ARROWS
    added: list[str] = []
    for style in doc.dimstyles:
        for slot in ARROW_SLOTS:
            name = style.dxf.get(slot, "")
            if not name or name in doc.blocks or name in added:
                continue
            if ARROWS.is_acad_arrow(ARROWS.arrow_name(name)):     # ezdxf names "_OBLIQUE" as "OBLIQUE"
                ARROWS.create_block(doc.blocks, ARROWS.arrow_name(name))
            else:
                doc.blocks.new(name)       # a custom arrow the drawing no longer defines: an empty stand-in
            added.append(name)
    return added


def save_dxf(doc, path) -> Path:
    """doc.saveas after repair_arrow_blocks, so a dimension style cannot stop the save."""
    repair_arrow_blocks(doc)
    doc.saveas(path)
    return Path(path)


def inserted_block_names(doc) -> set[str]:
    """Every block placed by an INSERT anywhere (model space or inside other blocks)."""
    names = {e.dxf.name for e in doc.modelspace().query("INSERT")}
    for blk in doc.blocks:
        names |= {e.dxf.name for e in blk if e.dxftype() == "INSERT"}
    return names


def _purge(doc, candidates: set[str]) -> None:
    """Delete blocks in candidates (blocks that were inserted before cleaning) that nothing
    inserts any more, then layers nothing uses. Blocks never placed by INSERT (arrowheads,
    dimension blocks) are left alone."""
    msp = doc.modelspace()
    used_layers = {"0", "Defpoints"} | {e.dxf.layer for e in msp}
    used_blocks: set[str] = set()
    todo = [e.dxf.name for e in msp.query("INSERT")]
    while todo:
        name = todo.pop()
        if name in used_blocks or name not in doc.blocks:
            continue
        used_blocks.add(name)
        blk = doc.blocks[name]
        for e in blk:
            used_layers.add(e.dxf.layer)
            if e.dxftype() == "INSERT":
                todo.append(e.dxf.name)
    for blk in list(doc.blocks):
        n = blk.name
        if blk.is_any_layout or n not in candidates:
            continue
        if n not in used_blocks:
            try:
                doc.blocks.delete_block(n, safe=False)
            except Exception:
                pass
    for blk in doc.blocks:
        for e in blk:
            used_layers.add(e.dxf.layer)
    for layer in list(doc.layers):
        if layer.dxf.name not in used_layers:
            try:
                doc.layers.remove(layer.dxf.name)
            except Exception:
                pass


def roof_parts(cands: list[Roof], kept: list[Roof], min_area_m2=MIN_ROOF_AREA_M2,
               tol=TOL_MM, overlap=OVERLAP_DROP, same=0.95) -> None:
    """Attach to each kept roof the outlines drawn inside it that are real sub-areas (between
    min_area and `same` of its area), e.g. two halves of a roof drawn separately."""
    for r in sorted(cands, key=lambda r: r.poly.area, reverse=True):
        if r.plan_area_m2 < min_area_m2 or any(r is k for k in kept):
            continue
        for k in kept:
            grown = k.poly.buffer(tol)
            if grown.intersection(r.poly).area < overlap * r.poly.area:
                continue
            if r.poly.area >= same * k.poly.area:
                break
            if any(p.buffer(tol).intersection(r.poly).area >= overlap * r.poly.area
                   and r.poly.area >= same * p.area for p in k.parts):
                break
            k.parts.append(r.poly)
            break


def clean(doc, north_deg: float = 0.0, roof_layers=ROOF_LAYERS, wall_layers=WALL_LAYERS,
          site_layers=SITE_LAYERS) -> list[Roof]:
    """Clean doc in place; return the numbered roofs."""
    msp = doc.modelspace()
    inserted = inserted_block_names(doc)
    cands = outline_candidates(msp, roof_layers)
    roofs = dedupe_roofs(cands)
    roof_parts(cands, roofs)
    notes = find_notes(msp)
    assign_notes(roofs, notes)
    roofs = number_roofs(roofs)

    keep_ids = {id(n.entity) for n in notes} | {id(n.leader) for n in notes if n.leader}
    frames = note_frames(msp, notes, roof_layers)
    keep_ids |= {id(f) for f in frames}

    pulled = []  # site and wall geometry that only exists inside blocks
    for e in msp:
        if e.dxf.layer in site_layers and e.dxftype() != "INSERT":
            keep_ids.add(id(e))
        elif e.dxftype() == "INSERT":
            try:
                pulled += [v for v in e.virtual_entities() if v.dxftype() != "INSERT"
                           and v.dxf.layer in (*site_layers, *wall_layers)]
            except Exception:
                pass

    for e in list(msp):
        keep = id(e) in keep_ids or (e.dxf.layer in wall_layers and e.dxftype() != "INSERT")
        if not keep:
            msp.delete_entity(e)

    _ensure_layer(doc, OUT_ROOF, 1)
    _ensure_layer(doc, OUT_LABEL, 7)
    _ensure_layer(doc, OUT_NOTES, 2)
    for n in notes:
        n.entity.dxf.layer = OUT_NOTES
        if n.leader is not None:
            n.leader.dxf.layer = OUT_NOTES
    _ensure_layer(doc, OUT_PART, 3)
    for f in frames:
        f.dxf.layer = OUT_NOTES
    for v in pulled:
        factory.bind(v, doc)
        msp.add_entity(v)

    for r in roofs:
        msp.add_lwpolyline(list(r.poly.exterior.coords)[:-1], close=True,
                           dxfattribs={"layer": OUT_ROOF})
        for part in r.parts:
            msp.add_lwpolyline(list(part.exterior.coords)[:-1], close=True,
                               dxfattribs={"layer": OUT_PART})
        c = r.poly.representative_point()
        bits = [r.id]
        if r.preference:
            bits.append(r.preference)
        if r.pitch_deg is not None:
            bits.append(f"{r.pitch_deg:g} deg")
        bits.append(f"{r.plan_area_m2:.1f} m2 plan")
        msp.add_mtext("\\P".join(bits), dxfattribs={
            "layer": OUT_LABEL, "char_height": 300, "insert": (c.x, c.y),
            "attachment_point": 5})

    doc.header["$INSUNITS"] = 4   # millimetres
    doc.header["$MEASUREMENT"] = 1
    doc.header["$LUNITS"] = 2
    doc.header["$NORTHDIRECTION"] = math.radians(north_deg)
    _purge(doc, inserted)
    return roofs


def roofs_summary(roofs: list[Roof], north_deg: float = 0.0) -> dict:
    return {
        "units": "mm",
        "north_deg_from_drawing_up": north_deg,
        "roofs": [{
            "id": r.id,
            "preference": r.preference,
            "pitch_deg": r.pitch_deg,
            "plan_area_m2": round(r.plan_area_m2, 2),
            "sloped_area_m2": round(r.sloped_area_m2, 2),
            "notes": r.notes,
            "parts_plan_area_m2": [round(p.area / 1e6, 2) for p in r.parts],
            "source": r.source,
            "outline_mm": [[round(x, 1), round(y, 1)] for x, y in list(r.poly.exterior.coords)[:-1]],
            "edges": edge_bearings(r.poly, north_deg),
        } for r in roofs],
    }


# ---------------------------------------------------------------- AutoCAD conversion

def _run_accore(drawing: Path, script_lines: list[str], timeout=300) -> None:
    exe = Path(ACCORECONSOLE)
    if not exe.exists():
        raise FileNotFoundError(f"accoreconsole not found: {exe} (set ACCORECONSOLE)")
    with tempfile.TemporaryDirectory() as td:
        scr = Path(td) / "run.scr"
        scr.write_text("\n".join(script_lines) + "\n", encoding="utf-8")
        subprocess.run([str(exe), "/i", str(drawing), "/s", str(scr), "/l", "en-US"],
                       cwd=td, capture_output=True, timeout=timeout, check=False)


def dwg_to_dxf(dwg: Path, dxf: Path) -> Path:
    dxf = Path(dxf).resolve()
    dxf.unlink(missing_ok=True)
    _run_accore(Path(dwg).resolve(),
                ["FILEDIA 0", f'_.DXFOUT "{dxf.as_posix()}"', "16", "_.QUIT", "Y"])
    if not dxf.exists():
        raise RuntimeError(f"AutoCAD did not write {dxf}")
    return dxf


def dxf_to_dwg(dxf: Path, dwg: Path) -> Path:
    dwg = Path(dwg).resolve()
    dwg.unlink(missing_ok=True)
    _run_accore(Path(dxf).resolve(),
                ["FILEDIA 0", f'_.SAVEAS 2018 "{dwg.as_posix()}"', "_.QUIT", "Y"])
    if not dwg.exists():
        raise RuntimeError(f"AutoCAD did not write {dwg}")
    return dwg


# ---------------------------------------------------------------- CLI

def run(src: Path, out_dxf: Path, json_path: Path | None = None, dwg: Path | None = None,
        north_deg: float = 0.0) -> dict:
    src, out_dxf = Path(src), Path(out_dxf)
    out_dxf.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        dxf_in = dwg_to_dxf(src, Path(td) / "in.dxf") if src.suffix.lower() == ".dwg" else src
        doc = ezdxf.readfile(dxf_in)
    roofs = clean(doc, north_deg)
    save_dxf(doc, out_dxf)
    summary = roofs_summary(roofs, north_deg)
    if json_path:
        Path(json_path).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if dwg:
        dxf_to_dwg(out_dxf, Path(dwg))
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("src", type=Path, help="input .dwg or .dxf")
    ap.add_argument("out", type=Path, help="output .dxf")
    ap.add_argument("--json", type=Path, help="write the roof summary here")
    ap.add_argument("--dwg", type=Path, help="also save a DWG (needs AutoCAD)")
    ap.add_argument("--north", type=float, default=0.0,
                    help="true north, degrees anticlockwise from drawing up (default 0)")
    a = ap.parse_args(argv)
    s = run(a.src, a.out, a.json, a.dwg, a.north)
    for r in s["roofs"]:
        print(f'{r["id"]:4s} {r["preference"] or "-":16s} pitch {r["pitch_deg"]}  '
              f'plan {r["plan_area_m2"]} m2  sloped {r["sloped_area_m2"]} m2')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
