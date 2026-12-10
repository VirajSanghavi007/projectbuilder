"""Check the Maitri measurements: DWG against itself and the model, and the built Revit file against the model.

    python tools/verify_maitri.py dwg   <maitri.dxf> data/clean/maitri_model.json revit/checks/maitri_verify_dwg.json
    python tools/verify_maitri.py revit data/clean/maitri_model.json revit/checks/maitri_readback.json \
        revit/checks/maitri_verify_revit.json

The "revit" check reads the file that dynamo/maitri_readback.py writes from Maitri.rvt (run through pyRevit).
Both commands print the problems found and return 1 if there are any.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path

from shapely.affinity import translate
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

JOIN_SLACK_MM = 5.0     # Revit moves a joined wall end to the other wall's centre line (half its thickness)
EXACT_MM = 0.5
MIN_WALL_OVERLAP_PCT = 95.0
MIN_SLAB_OVERLAP_PCT = 99.9
CLAD_MM = 20.0


# ---------- DWG side ----------

def override_value(text: str | None) -> float | None:
    """Number a dimension's typed-over text shows, or None when it shows the real length ('' or '<>')."""
    if not text or "<>" in text:
        return None
    plain = re.sub(r"\\[A-Za-z][^;]*;|[{}]|\\P", " ", text)
    m = re.search(r"-?\d+(?:\.\d+)?", plain)
    return float(m.group()) if m else None


def bad_dimensions(dims: list[tuple[float, str]], tol=1.0) -> list[dict]:
    """Dimensions whose written number differs from the drawn length."""
    out = []
    for measured, text in dims:
        v = override_value(text)
        if v is not None and abs(v - measured) > tol:
            out.append({"measured": round(measured, 1), "text": text, "shows": v})
    return out


def read_dimensions(doc, depth_max=2) -> list[tuple[float, str]]:
    dims = []

    def walk(entities, depth):
        for e in entities:
            t = e.dxftype()
            if t == "DIMENSION":
                try:
                    meas = float(e.get_measurement())
                except (TypeError, ValueError, AttributeError):
                    continue
                dims.append((meas, (e.dxf.get("text", "") or "").strip()))
            elif t == "INSERT" and depth < depth_max:
                try:
                    walk(e.virtual_entities(), depth + 1)
                except Exception:   # broken blocks: skip, the rest still counts
                    pass

    walk(doc.modelspace(), 0)
    return dims


def level_labels(texts: list[str]) -> dict:
    """TOC (top of concrete) values, 'B.O. SLAB' values and roof angles written on the drawing."""
    toc, bos, ang = Counter(), Counter(), Counter()
    for t in texts:
        for v in re.findall(r"TOC\s*([+-]?\d+)\s*mm", t):
            toc[int(v)] += 1
        for v in re.findall(r"([+-]?\d+)\s*B\.?\s*O\.?\s*SLAB", t, flags=re.I):
            bos[int(v)] += 1
        for v in re.findall(r"Roof angle\s*(\d+(?:\.\d+)?)\s*degrees", t, flags=re.I):
            ang[float(v)] += 1
    return {"toc": dict(toc), "bottom_of_slab": dict(bos), "roof_angle": dict(ang)}


def check_levels(labels: dict, model: dict) -> tuple[list[str], list[str]]:
    """(problems, notes): the model's slab, roof base and pitch against the drawing's labels."""
    problems, notes = [], []
    toc = labels["toc"]
    slab = model["levels"].get("Slab top")
    if toc and slab is not None:
        main = max(toc, key=toc.get)
        if main != slab:
            problems.append(f"slab top {slab} but most rooms say TOC {main:+d}")
        others = sorted(v for v in toc if v != main)
        if others:
            notes.append("section TOC levels with no plan to model them from (no basement plan exists): %s"
                         % ", ".join("%+d" % v for v in others))
    for r in model["roofs"]:
        if labels["bottom_of_slab"] and r["eave_mm"] not in labels["bottom_of_slab"]:
            problems.append(f"roof {r['id']} base {r['eave_mm']} not in drawing's B.O. SLAB {sorted(labels['bottom_of_slab'])}")
        if labels["roof_angle"] and r["pitch_deg"] not in labels["roof_angle"]:
            problems.append(f"roof {r['id']} pitch {r['pitch_deg']} not in drawing's {sorted(labels['roof_angle'])}")
    return problems, notes


def check_slab_labels(labels: list[tuple], model: dict) -> tuple[list[str], list[str]]:
    """(problems, notes): each model floor against the ground plan's SLAB LVL labels inside it."""
    ox, oy = model["origin_in_drawing"]
    pts = [(Point(x - ox, y - oy), v) for x, y, v in labels]
    problems, notes, loose = [], [], []
    for f in model["floors"]:
        poly = Polygon(f["outline"])
        inside = Counter(v for p, v in pts if poly.contains(p))
        if inside:
            want = max(inside, key=lambda v: (inside[v], -abs(v - f["top"])))
            if abs(want - f["top"]) > EXACT_MM:
                problems.append(f"floor {f['id']} top {f['top']}, plan says SLAB LVL {want:+d}")
            loose += [f"{v:+d} inside {f['id']}" for v in sorted(inside) if v != want]
    floor_polys = [Polygon(f["outline"]) for f in model["floors"]]
    loose += [f"{v:+d} outside the slabs" for p, v in pts if not any(fp.contains(p) for fp in floor_polys)]
    if loose:
        notes.append("plan slab levels not modelled: " + ", ".join(loose))
    return problems, notes


def wall_rect(w: dict):
    return LineString([w["start"], w["end"]]).buffer(w["thickness"] / 2, cap_style=2, join_style=2)


def area_overlap(dwg: list, walls: list[dict]) -> dict:
    a = unary_union(dwg).buffer(0) if dwg else Polygon()
    b = unary_union([wall_rect(w) for w in walls]) if walls else Polygon()
    i = a.intersection(b).area
    return {"dwg_m2": round(a.area / 1e6, 2), "model_m2": round(b.area / 1e6, 2),
            "overlap_pct": round(100 * i / a.area, 1) if a.area else 0.0,
            "model_extra_m2": round((b.area - i) / 1e6, 2), "dwg_missed_m2": round((a.area - i) / 1e6, 2)}


def check_dwg(dxf: Path, model: dict) -> dict:
    import ezdxf
    import arch_model as am
    doc = ezdxf.readfile(str(dxf))
    dims = read_dimensions(doc)
    texts = [e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text for e in doc.modelspace().query("TEXT MTEXT")]
    layers = am.read_layers(dxf)
    ox, oy = model["origin_in_drawing"]

    def moved(layer):
        return [translate(p, -ox, -oy) for p in layers.get(layer, [])]

    rep = {"dimensions": len(dims), "bad_dimensions": bad_dimensions(dims),
           "labels": level_labels(texts),
           "walls": area_overlap(moved(am.WALL_LAYER), [w for w in model["walls"] if w["kind"] == "wall"]),
           # stone outlines that a wall hatch also covers are built as that wall
           "stone": area_overlap(moved(am.STONE_LAYER), [w for w in model["walls"] if w["kind"] in ("wall", "stone")])}
    problems, notes = check_levels(rep["labels"], model)
    p2, n2 = check_slab_labels(am.read_slab_labels(dxf), model)
    problems += p2
    notes += n2
    if rep["bad_dimensions"]:
        problems.append(f"{len(rep['bad_dimensions'])} dimensions show a number that is not the drawn length")
    for k in ("walls", "stone"):
        if rep[k]["dwg_m2"] and rep[k]["overlap_pct"] < MIN_WALL_OVERLAP_PCT:
            problems.append(f"{k}: model covers only {rep[k]['overlap_pct']}% of the DWG hatch")
    rep["problems"], rep["notes"] = problems, notes
    return rep


# ---------- Revit side ----------

def _d(p, q):
    return math.hypot(p[0] - q[0], p[1] - q[1])


def end_error(m: dict, r: dict) -> float:
    """Worst endpoint distance between two segments, trying both directions."""
    return min(max(_d(m["start"], r["start"]), _d(m["end"], r["end"])),
               max(_d(m["start"], r["end"]), _d(m["end"], r["start"])))


def _mismatch(m: dict, r: dict, clad_mm=CLAD_MM) -> float:
    """How far a Revit wall's width and (unattached) top are from a model wall's."""
    want_w = m["thickness"] + (clad_mm if "cladding" in r.get("type", "") else 0.0)
    top = 0.0 if r["attached"] else abs(r["base"] + r["height"] - m["top"])
    return abs(r["width"] - want_w) + top


def match_walls(model_walls: list[dict], rvt_walls: list[dict]) -> list[tuple[int, int, float]]:
    """Greedy: closest Revit wall per model wall, best pairs first, each Revit wall used once.
    Ties are broken by width and top so a wall and a stone wall on the same line pair up right."""
    pairs = sorted((end_error(m, r) + 0.001 * _mismatch(m, r), i, j)
                   for i, m in enumerate(model_walls) for j, r in enumerate(rvt_walls))
    used_m, used_r, out = set(), set(), []
    for e, i, j in pairs:
        if i in used_m or j in used_r:
            continue
        used_m.add(i); used_r.add(j)
        out.append((i, j, round(end_error(model_walls[i], rvt_walls[j]), 2)))
    return sorted(out)


def poly_overlap(model_outline, rvt_polys) -> dict:
    pm = Polygon(model_outline)
    if not rvt_polys:
        return {"model_m2": round(pm.area / 1e6, 2), "revit_m2": 0.0, "overlap_pct": 0.0}
    best = max((Polygon(p) for p in rvt_polys), key=lambda p: p.intersection(pm).area)
    return {"model_m2": round(pm.area / 1e6, 2), "revit_m2": round(best.area / 1e6, 2),
            "overlap_pct": round(100 * best.intersection(pm).area / pm.area, 2) if pm.area else 0.0}


def check_revit(model: dict, rb: dict, clad_mm=CLAD_MM) -> dict:
    mw, rw = model["walls"], rb["walls"]
    problems, notes = [], []
    if len(mw) != len(rw):
        problems.append(f"walls: model {len(mw)}, Revit {len(rw)}")
    half_max = max((w["thickness"] for w in mw), default=0) / 2
    rows, joined = [], 0
    for i, j, err in match_walls(mw, rw):
        m, r = mw[i], rw[j]
        clad = "cladding" in r.get("type", "")
        want_w = m["thickness"] + (clad_mm if clad else 0.0)
        top = r["base"] + r["height"]
        row = {"i": i, "kind": m["kind"], "end_err": err, "width": round(r["width"], 1), "want_width": want_w,
               "base": round(r["base"], 1), "top": round(top, 1), "attached": bool(r["attached"])}
        rows.append(row)
        if err > EXACT_MM:
            joined += 1
        if err > half_max + JOIN_SLACK_MM:
            problems.append(f"wall {i}: ends {err} mm from the drawing (more than a wall join)")
        if abs(r["width"] - want_w) > EXACT_MM:
            problems.append(f"wall {i}: width {r['width']:.1f}, drawing {want_w}")
        if abs(r["base"] - m["base"]) > EXACT_MM:
            problems.append(f"wall {i}: base {r['base']:.1f}, drawing {m['base']}")
        if not r["attached"] and abs(top - m["top"]) > EXACT_MM:
            problems.append(f"wall {i}: top {top:.1f}, drawing {m['top']}")
        if r["attached"] and r["bb_top"] < m["top"] - EXACT_MM:
            problems.append(f"wall {i}: attached top {r['bb_top']:.1f} below the roof underside {m['top']}")
    if joined:
        notes.append(f"{joined} wall ends moved by Revit wall joins (at most half the other wall's thickness)")
    floors = {}
    for f in model["floors"]:
        floors[f["id"]] = poly_overlap(f["outline"], [x["pts"] for x in rb["floors"]])
        if floors[f["id"]]["overlap_pct"] < MIN_SLAB_OVERLAP_PCT:
            problems.append(f"floor {f['id']}: {floors[f['id']]['overlap_pct']}% of the outline")
        best = max(rb["floors"], key=lambda x: Polygon(x["pts"]).intersection(Polygon(f["outline"])).area,
                   default=None)
        if best is not None and abs(best["top"] - f["top"]) > EXACT_MM:
            problems.append(f"floor {f['id']}: top {best['top']:.1f}, drawing {f['top']}")
    if len(rb["floors"]) != len(model["floors"]):
        problems.append(f"floors: model {len(model['floors'])}, Revit {len(rb['floors'])}")
    roofs = {}
    for r in model["roofs"]:
        roofs[r["id"]] = poly_overlap(r["outline"], [x["pts"] for x in rb["roofs"]])
        if roofs[r["id"]]["overlap_pct"] < MIN_SLAB_OVERLAP_PCT:
            problems.append(f"roof {r['id']}: {roofs[r['id']]['overlap_pct']}% of the outline")
    pitches = {r["pitch_deg"] for r in model["roofs"]}
    eaves = {r["eave_mm"] for r in model["roofs"]}
    thick = {r["thickness"] for r in model["roofs"]}
    for x in rb["roofs"]:
        if not x["slopes_deg"] or any(min(abs(s - p) for p in pitches) > 0.01 for s in x["slopes_deg"]):
            problems.append(f"a roof slopes {x['slopes_deg']}, drawing {sorted(pitches)}")
        if min(abs(x["offset"] - e) for e in eaves) > EXACT_MM:
            problems.append(f"a roof starts at {x['offset']:.1f}, drawing {sorted(eaves)}")
        if min(abs(x["thick"] - t) for t in thick) > EXACT_MM:
            problems.append(f"a roof is {x['thick']:.1f} thick, drawing {sorted(thick)}")
    if not any(l.get("linked") for l in rb.get("link", [])):
        problems.append("DWG is not linked")
    return {"walls": {"model": len(mw), "revit": len(rw), "rows": rows}, "floors": floors, "roofs": roofs,
            "problems": problems, "notes": notes}


# ---------- CLI ----------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dwg"); d.add_argument("dxf", type=Path); d.add_argument("model", type=Path)
    d.add_argument("out", type=Path)
    r = sub.add_parser("revit"); r.add_argument("model", type=Path); r.add_argument("readback", type=Path)
    r.add_argument("out", type=Path)
    a = ap.parse_args(argv)
    model = json.loads(a.model.read_text())
    if a.cmd == "dwg":
        rep = check_dwg(a.dxf, model)
    else:
        rb = json.loads(a.readback.read_text())
        if "error" in rb:
            print("readback failed:\n" + rb["error"])
            return 2
        rep = check_revit(model, rb)
    a.out.write_text(json.dumps(rep, indent=1))
    for n in rep["notes"]:
        print("note:", n)
    for p in rep["problems"]:
        print("PROBLEM:", p)
    print(f"{a.cmd}: {len(rep['problems'])} problems -> {a.out}")
    return 1 if rep["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
