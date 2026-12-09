"""Step 5: the costing sheet (costing/costing.xlsx).

Quantities per component kind, surface and price key from the imported panels and step 4's yields; rates from
the project's rates file (set_rates_file, inside the project folder) or the shipped placeholder rates/rates.json.
"""

from __future__ import annotations

import json
from pathlib import Path

from projectbuilder import costing
from projectbuilder.agent import Tool, obj_schema

from . import StepContext, StepSpec, empty_gate

STEP = "costing"


def _dir(ctx) -> Path:
    return ctx.project.step_dir(STEP)


def _read_json(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _rates_path(ctx) -> Path:
    rel = ctx.project.params.get("rates_file")
    return ctx.project.root / rel if rel else costing.DEFAULT_RATES


def build_costing(ctx, _=None) -> dict:
    panels = _read_json(ctx.project.step_dir("bipv") / "panels.json")
    if panels is None:
        raise FileNotFoundError("no bipv/panels.json: step 3 comes first")
    yields = _read_json(ctx.project.step_dir("sun") / "yields.json", [])
    rows = costing.quantities(panels, yields)
    rp = _rates_path(ctx)
    costing.write_costing(rows, _dir(ctx) / "costing.xlsx", rates=rp)
    (_dir(ctx) / "costing.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    r = costing.load_rates(rp)
    priced = sum(1 for row in rows if (costing.rate_for(r, row["price_key"], row["kind"]) or {}).get("rate")
                 is not None)
    return {"rows": len(rows), "priced_rows": priced, "rates_file": str(rp), "rates_placeholder": r["placeholder"],
            "no_yield_rows": sum(1 for row in rows if not row["kwh_year"])}


def set_rates_file(ctx, inp: dict) -> dict:
    root = ctx.project.root.resolve()
    p = (root / str(inp.get("path", ""))).resolve()
    if root not in p.parents:
        raise ValueError("the rates file must be inside the project folder (for example input/rates.json)")
    if not p.is_file():
        raise FileNotFoundError(f"{p.relative_to(root)} not found in the project folder")
    r = costing.load_rates(p)
    ctx.project.params["rates_file"] = p.relative_to(root).as_posix()
    ctx.project.save()
    return {"rates": len(r["rates"]), "placeholder": r["placeholder"], "currency": r["currency"]}


def tools(ctx: StepContext) -> list[Tool]:
    def t(name, desc, fn, schema=None):
        return Tool(name, desc, schema or obj_schema(), lambda inp: fn(ctx, inp))

    return [
        t("build_costing", "Write costing/costing.xlsx: quantities per kind, surface and price key, rates from "
          "the rates file, amounts as formulas.", build_costing),
        t("set_rates_file", "Use a rates file inside the project folder (path relative to it, e.g. "
          "input/rates.json; format docs/formats/rates.md) instead of the shipped placeholder.",
          set_rates_file, obj_schema(path={"type": "string"})),
    ]


def check(ctx: StepContext) -> list[str]:
    d = _dir(ctx)
    if not (d / "costing.xlsx").is_file():
        return ["no costing.xlsx: run build_costing"]
    rows = _read_json(d / "costing.json", [])
    problems = [] if rows else ["the costing sheet has no rows: no panels were imported in step 3"]
    t = (d / "costing.xlsx").stat().st_mtime
    for rel in ("sun/yields.json", "bipv/panels.json"):
        up = ctx.project.root / rel
        if up.is_file() and t < up.stat().st_mtime:
            problems.append(f"costing.xlsx is older than {rel}: run build_costing again")
    return problems


def gate(ctx: StepContext) -> dict:
    d = _dir(ctx)
    g = empty_gate(ctx.project.step(STEP).get("summary", ""))
    rows = _read_json(d / "costing.json", [])
    g["tables"] = [{"title": "Quantities", "columns": ["Kind", "Surface", "Name", "Price key", "Count", "Area (m2)",
                                                      "kWp", "kWh/yr", "Placeholder"],
                    "rows": [[r["kind"], r["surface"], r["name"], r["price_key"], r["count"], r["area_m2"], r["kwp"],
                              r["kwh_year"], r["placeholder"]] for r in rows]}]
    g["metrics"] = {"rows": len(rows), "panels": sum(r["count"] for r in rows),
                    "kwp": round(sum(r["kwp"] for r in rows), 4), "kwh_year": round(sum(r["kwh_year"] for r in rows), 1)}
    g["files"] = [f"{STEP}/costing.xlsx"] if (d / "costing.xlsx").is_file() else []
    try:
        r = costing.load_rates(_rates_path(ctx))
        if r["placeholder"]:
            g["notes"].append("rates are a placeholder: no real prices yet (Viraj's costing sheets will replace it)")
    except (OSError, ValueError) as e:
        g["notes"].append(f"rates file problem: {e}")
    if any(r["placeholder"] for r in rows):
        g["notes"].append("some panel specs are placeholders: not a real product")
    return g


SPEC = StepSpec(name=STEP, title="Costing sheet", tools=tools, check=check, gate=gate)
