"""Costing sheet: quantities per component kind, surface and price key, with rates from a rates file.

    rows = quantities(panels, yields)
    write_costing(rows, out / "costing.xlsx", rates=DEFAULT_RATES)

The rates file format is in docs/formats/rates.md. The shipped rates/rates.json is a PLACEHOLDER: the right
shape, no prices (every rate null), until Viraj's costing sheets replace it. Amount cells are formulas, so a
rate typed into the sheet by hand fills the amount too.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RATES = ROOT / "rates" / "rates.json"
UNITS = ("each", "m2", "kWp")
COLUMNS = ["Kind", "Surface", "Name", "Price key", "Count", "Area (m2)", "kWp", "kWh/yr", "Placeholder", "Unit",
           "Rate", "Amount", "Currency"]
QTY_COLUMN = {"each": "Count", "m2": "Area (m2)", "kWp": "kWp"}
PRICES_LATER = "Prices: to come from the costing sheets"


def quantities(panels: list[dict], yields: list[dict]) -> list[dict]:
    """One row per (kind, surface, price key). kWh/yr comes from the step 4 rows of that surface and kind,
    shared between price keys by their kWp."""
    groups = defaultdict(list)
    for p in panels:
        groups[(p["kind"], p["surface"], p["price_key"])].append(p)
    kwh = defaultdict(float)
    for y in yields:
        kwh[(y["kind"], y["surface"])] += y["kwh_year"]
    kwp_sk = defaultdict(float)
    for p in panels:
        kwp_sk[(p["kind"], p["surface"])] += p["watt"] / 1000
    rows = []
    for (kind, surface, key), ps in sorted(groups.items()):
        kwp = sum(p["watt"] for p in ps) / 1000
        share = kwp / kwp_sk[(kind, surface)] if kwp_sk[(kind, surface)] else 0.0
        rows.append({"kind": kind, "surface": surface, "name": ps[0].get("name", ""), "price_key": key,
                     "count": len(ps), "area_m2": round(sum(p["area_m2"] for p in ps), 3), "kwp": round(kwp, 4),
                     "kwh_year": round(kwh[(kind, surface)] * share, 2),
                     "placeholder": any(p.get("placeholder") for p in ps)})
    return rows


def load_rates(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"rates file is not valid JSON: {e}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("rates"), dict):
        raise ValueError('rates file needs a "rates" object: {price key: {rate, unit}}')
    for k, v in doc["rates"].items():
        if not isinstance(v, dict) or v.get("unit") not in UNITS:
            raise ValueError(f"rates[{k!r}]: unit must be one of {', '.join(UNITS)}")
        r = v.get("rate")
        if r is not None and not (isinstance(r, (int, float)) and not isinstance(r, bool) and math.isfinite(r)
                                  and r >= 0):
            raise ValueError(f"rates[{k!r}]: rate must be a number of 0 or more, or null")
    return {"placeholder": bool(doc.get("placeholder", False)), "currency": str(doc.get("currency", "")),
            "note": str(doc.get("note", "")), "rates": doc["rates"]}


def rate_for(rates: dict, price_key: str, kind: str) -> dict | None:
    return rates["rates"].get(price_key) or rates["rates"].get(f"{kind}:*")


def write_costing(rows: list[dict], out: Path, rates: Path | None = None) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    r = load_rates(rates) if rates else {"placeholder": True, "currency": "", "note": "", "rates": {}}
    wb = Workbook()
    ws = wb.active
    ws.title = "Quantities"
    ws.append(COLUMNS)
    col = {c: i + 1 for i, c in enumerate(COLUMNS)}
    for i, row in enumerate(rows, start=2):
        rt = rate_for(r, row["price_key"], row["kind"]) or {}
        unit = rt.get("unit", "each")
        ws.append([row["kind"], row["surface"], row["name"], row["price_key"], row["count"], row["area_m2"],
                   row["kwp"], row["kwh_year"], "yes" if row["placeholder"] else "", unit, rt.get("rate"), None,
                   r["currency"]])
        qty = ws.cell(i, col[QTY_COLUMN[unit]]).coordinate
        rate = ws.cell(i, col["Rate"]).coordinate
        ws.cell(i, col["Amount"]).value = f'=IF({rate}="","",{qty}*{rate})'
    for c in ws[1]:
        c.font = Font(bold=True)
    last = len(rows) + 1

    sm = wb.create_sheet("Summary")
    sm.append(["Kind", "Count", "Area (m2)", "kWp", "kWh/yr", "Amount"])
    kinds = defaultdict(lambda: [0, 0.0, 0.0, 0.0])
    for row in rows:
        k = kinds[row["kind"]]
        k[0] += row["count"]
        k[1] += row["area_m2"]
        k[2] += row["kwp"]
        k[3] += row["kwh_year"]
    amt = ws.cell(1, col["Amount"]).column_letter
    kind_col = ws.cell(1, col["Kind"]).column_letter
    for i, (kind, (n, a, w, e)) in enumerate(sorted(kinds.items()), start=2):
        sm.append([kind, n, round(a, 3), round(w, 4), round(e, 2),
                   f"=SUMIF(Quantities!{kind_col}2:{kind_col}{last},A{i},Quantities!{amt}2:{amt}{last})"])
    tot = [sum(v[j] for v in kinds.values()) for j in range(4)]
    sm.append(["Total", tot[0], round(tot[1], 3), round(tot[2], 4), round(tot[3], 2),
               f"=SUM(Quantities!{amt}2:{amt}{last})"])
    for c in sm[1]:
        c.font = Font(bold=True)

    nt = wb.create_sheet("Notes")
    notes = [PRICES_LATER]
    if r["placeholder"]:
        notes.append("Rates: placeholder, not real prices (rates file marked placeholder or none given)")
    if r["note"]:
        notes.append(f"Rates file note: {r['note']}")
    ph = [row for row in rows if row["placeholder"]]
    if ph:
        notes.append("Placeholder panel specs (watts and sizes are not a real product):")
        notes += [f"  placeholder spec: {row['kind']} {row['name']} on {row['surface']}, {row['count']} panels" for row in ph]
    notes.append("Quantities come from the imported BIPV components; kWh/yr from step 4 (unshaded).")
    for n in notes:
        nt.append([n])
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return out
