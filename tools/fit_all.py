"""Fit tiles on every roof of a project, applying the corrections sheet.

    python tools/fit_all.py data/clean/roofs.json "data/clean/Sample roof clean.dxf" data/clean
        --project "Sample roof" [--corrections corrections/corrections.xlsx] [--dwg]

For each roof in roofs.json: settings come from the corrections sheet (this roof > this project
> all projects > default), the roof is fitted (fit_tiles.run), and "<roof> tiles.json/.dxf" are
written. Then "All roofs tiles.dxf" (+ .dwg with --dwg) holds every roof, fit_report.json says
which value was used for each setting and where it came from, and the sheet is updated with the
values used so a reviewer can correct them. Roofs whose count differs from expected_tiles, or that
were skipped, are listed under "review".
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path

import clean_roof as cr
import corrections as corr
import fit_tiles as ft

DEFAULT_SHEET = Path(__file__).resolve().parents[1] / "corrections" / "corrections.xlsx"


def fit_project(roofs_json: Path, base_dxf: Path, out_dir: Path, project: str,
                sheet: Path = DEFAULT_SHEET, dwg: bool = False) -> dict:
    roofs_json, base_dxf, out_dir = Path(roofs_json), Path(base_dxf), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data = json.loads(roofs_json.read_text(encoding="utf-8"))
    rows = corr.read_rows(sheet)
    report = {"project": project, "sheet": str(sheet), "roofs": [], "review": [],
              "sheet_warnings": [], "total_tiles": 0, "total_kwp": 0.0}
    used_all = {}
    seen_warnings = set()
    with tempfile.TemporaryDirectory() as td:
        combined = Path(td) / "all.dxf"
        shutil.copyfile(base_dxf, combined)
        for roof in data["roofs"]:
            rid = roof["id"]
            values, sources, warns = corr.resolve(rows, project, rid)
            for w in warns:
                if w not in seen_warnings:
                    seen_warnings.add(w)
                    report["sheet_warnings"].append(w)
            pitch = values["pitch_deg"] if values["pitch_deg"] is not None else roof["pitch_deg"]
            if values["pitch_deg"] is None:
                sources["pitch_deg"] = "drawing" if roof["pitch_deg"] is not None else "missing"
            used = {**values, "pitch_deg": pitch}
            entry = {"roof": rid, "settings": used, "sources": sources, "tiles": 0, "kwp": 0.0,
                     "status": "fitted"}
            bad = corr.combination_errors(values)
            if not values["include"]:
                entry["status"] = "skipped: include = no"
            elif bad:
                entry["status"] = "skipped: " + "; ".join(bad)
            elif pitch is None:
                entry["status"] = "skipped: no pitch (add a pitch_deg correction)"
            if entry["status"] != "fitted":
                report["review"].append(f"{rid}: {entry['status']}")
            else:
                tile = (values["tile_along_eave_mm"], values["tile_up_slope_mm"])
                kw = dict(tile=tile, watt=values["tile_watt"], margin=values["margin_mm"],
                          gap=values["gap_mm"], downslope_deg=values["downslope_deg"],
                          pitch_deg=pitch, overlap=values["overlap_mm"],
                          thickness=values["tile_thickness_mm"],
                          lift=values["tile_lift_mm"])
                s = ft.run(roofs_json, rid, base_dxf, out_dir / f"{rid} tiles.dxf",
                           out_dir / f"{rid} tiles.json", **kw)
                nxt = Path(td) / "next.dxf"
                ft.run(roofs_json, rid, combined, nxt, **kw)
                shutil.move(nxt, combined)
                entry.update(tiles=s["tiles"], kwp=s["kwp"], eave_faces=s["eave_faces"],
                             eave_length_m=s["eave_length_m"])
                report["total_tiles"] += s["tiles"]
                report["total_kwp"] = round(report["total_kwp"] + s["kwp"], 2)
            exp = values["expected_tiles"]
            if exp is not None and exp != entry["tiles"]:
                entry["expected_tiles"] = exp
                report["review"].append(f"{rid}: {entry['tiles']} tiles but expected {exp} "
                                        f"({sources['expected_tiles']})")
            report["roofs"].append(entry)
            used_all[rid] = {k: v for k, v in used.items() if k not in corr.CHECK_ONLY}
            used_all[rid]["expected_tiles"] = exp
        all_dxf = out_dir / "All roofs tiles.dxf"
        shutil.copyfile(combined, all_dxf)
    if dwg:
        cr.dxf_to_dwg(all_dxf, out_dir / "All roofs tiles.dwg")
    report["rows_added_to_sheet"] = corr.update_sheet(sheet, project, used_all)
    report["review"] += [f"sheet: {w}" for w in report["sheet_warnings"]]
    (out_dir / "fit_report.json").write_text(json.dumps(report, indent=2, default=str),
                                              encoding="utf-8")
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("roofs_json", type=Path)
    ap.add_argument("base_dxf", type=Path)
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--project", required=True, help="project name used in the sheet")
    ap.add_argument("--corrections", type=Path, default=DEFAULT_SHEET)
    ap.add_argument("--dwg", action="store_true", help="also save All roofs tiles.dwg")
    a = ap.parse_args(argv)
    r = fit_project(a.roofs_json, a.base_dxf, a.out_dir, a.project, a.corrections, a.dwg)
    for e in r["roofs"]:
        changed = [f"{k}={e['settings'][k]} ({src})" for k, src in e["sources"].items()
                   if src not in ("default", "drawing")]
        print(f"{e['roof']:4s} {e['status']:10s} {e['tiles']:4d} tiles {e['kwp']:6.2f} kWp"
              + (f"   corrected: {', '.join(changed)}" if changed else ""))
    print(f"total {r['total_tiles']} tiles, {r['total_kwp']} kWp")
    for line in r["review"]:
        print("REVIEW:", line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
