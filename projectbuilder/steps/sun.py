"""Step 4: sun path and generation.

The site (lat, lon, time zone) comes from the prompt or step 1's params, or the agent asks. The sun path goes to
sun/sunpath.json for the viewer's dome; yearly and monthly generation per surface and kind (PVGIS, clear-sky
fallback when offline) goes to sun/yields.json. Unshaded in this version.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from projectbuilder import sun
from projectbuilder.agent import Tool, obj_schema

from . import StepContext, StepSpec, empty_gate

STEP = "sun"
GET = httpx.get          # replaced in tests
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
UNSHADED = "unshaded: no self-shading from fins, overhangs or other blocks is taken off"


def _dir(ctx) -> Path:
    return ctx.project.step_dir(STEP)


def _read_json(p: Path, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default


def _site(ctx) -> dict:
    s = ctx.project.params.get("site")
    if not s:
        raise ValueError("no site yet: call set_site (ask the human if the prompt gives no location)")
    return s


def _panels(ctx) -> list:
    p = _read_json(ctx.project.step_dir("bipv") / "panels.json")
    if p is None:
        raise FileNotFoundError("no bipv/panels.json: step 3 comes first")
    return p


def check_site(lat, lon, tz) -> dict:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    if not (isinstance(lat, (int, float)) and -90 <= lat <= 90):
        raise ValueError("lat must be -90 to 90")
    if not (isinstance(lon, (int, float)) and -180 <= lon <= 180):
        raise ValueError("lon must be -180 to 180")
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValueError(f"unknown time zone {tz!r}: use an IANA name such as Asia/Kolkata") from None
    return {"lat": float(lat), "lon": float(lon), "tz": tz}


# ---------- tools ----------

def set_site(ctx, inp: dict) -> dict:
    site = check_site(inp.get("lat"), inp.get("lon"), inp.get("tz"))
    ctx.project.params["site"] = site
    ctx.project.save()
    return {"site": site}


def compute_sun_path(ctx, _=None) -> dict:
    s = _site(ctx)
    path = sun.sun_path(s["lat"], s["lon"], s["tz"])
    (_dir(ctx) / "sunpath.json").write_text(json.dumps(path), encoding="utf-8")
    noon = {d: max((p["el"] for p in pts), default=None) for d, pts in path["days"].items()}
    return {"days": len(path["days"]), "hours": len(path["hours"]), "highest_elevation": noon}


def compute_yields(ctx, _=None) -> dict:
    s = _site(ctx)
    rows = sun.yields_per_surface(_panels(ctx), [], s["lat"], s["lon"], _dir(ctx) / "pvgis_cache.json", get=GET)
    (_dir(ctx) / "yields.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return {"rows": len(rows), "kwh_year": round(sum(r["kwh_year"] for r in rows), 1),
            "sources": sorted({r["source"] for r in rows}),
            "weakest": sorted(({"surface": r["surface"], "kind": r["kind"], "kwh_per_kwp": r["kwh_per_kwp"]}
                               for r in rows), key=lambda r: r["kwh_per_kwp"])[:5]}


def tools(ctx: StepContext) -> list[Tool]:
    none = obj_schema()

    def t(name, desc, fn, schema=none):
        return Tool(name, desc, schema, lambda inp: fn(ctx, inp))

    return [
        t("set_site", "Set the site: latitude (-90..90), longitude (-180..180) and IANA time zone.", set_site,
          obj_schema(lat={"type": "number"}, lon={"type": "number"}, tz={"type": "string"})),
        t("compute_sun_path", "Sun positions for the equinoxes, solstices and each hour: writes sun/sunpath.json.",
          compute_sun_path),
        t("compute_yields", "Yearly and monthly kWh per surface and kind from PVGIS (clear-sky estimate when "
          "offline): writes sun/yields.json.", compute_yields),
    ]


# ---------- check and gate ----------

def check(ctx: StepContext) -> list[str]:
    d = _dir(ctx)
    problems = []
    if not ctx.project.params.get("site"):
        problems.append("no site set: call set_site")
    if not (d / "sunpath.json").is_file():
        problems.append("no sunpath.json: run compute_sun_path")
    rows = _read_json(d / "yields.json")
    if rows is None:
        return problems + ["no yields.json: run compute_yields"]
    have = {r["surface"] for r in rows}
    pj = ctx.project.step_dir("bipv") / "panels.json"
    if pj.is_file() and (d / "yields.json").stat().st_mtime < pj.stat().st_mtime:
        problems.append("yields.json is older than bipv/panels.json: run compute_yields again")
    panels = _read_json(pj, [])
    missing = sorted({p["surface"] for p in panels} - have)
    problems += [f"surface {s} has panels but no yield row: run compute_yields again" for s in missing]
    return problems


def gate(ctx: StepContext) -> dict:
    d = _dir(ctx)
    g = empty_gate(ctx.project.step(STEP).get("summary", ""))
    rows = _read_json(d / "yields.json", [])
    monthly = [sum(r["monthly"][i] for r in rows) for i in range(12)]
    g["metrics"] = {"kwh_year": round(sum(r["kwh_year"] for r in rows), 1),
                    "kwp": round(sum(r["kwp"] for r in rows), 3), "site": ctx.project.params.get("site")}
    g["tables"] = [
        {"title": "Monthly kWh (all surfaces)", "columns": ["Month", "kWh"],
         "rows": [[m, round(v, 1)] for m, v in zip(MONTHS, monthly)]},
        {"title": "Per surface (weakest first)",
         "columns": ["Surface", "Kind", "Tilt", "Azimuth", "Panels", "kWp", "kWh/yr", "kWh/kWp", "Source"],
         "rows": [[r["surface"], r["kind"], r["tilt"], r["azimuth"], r["panels"], r["kwp"], r["kwh_year"],
                   r["kwh_per_kwp"], r["source"]] for r in sorted(rows, key=lambda r: r["kwh_per_kwp"])]}]
    g["charts"] = ([{"type": "bar", "title": "Monthly kWh (all surfaces)", "unit": "kWh", "labels": list(MONTHS),
                     "values": [round(v, 1) for v in monthly]}] if rows else [])
    g["notes"].append(UNSHADED)
    est = sum(r["source"] == sun.CLEAR_SKY for r in rows)
    if est:
        g["notes"].append(f"{est} rows are a clear-sky estimate (PVGIS was not reachable): real yields are lower")
    bipv_glb = ctx.project.step_dir("bipv") / "model.glb"
    g["glb"] = "bipv/model.glb" if bipv_glb.is_file() else None
    g["sunpath"] = f"{STEP}/sunpath.json" if (d / "sunpath.json").is_file() else None
    g["yields"] = f"{STEP}/yields.json" if (d / "yields.json").is_file() else None
    return g


SPEC = StepSpec(name=STEP, title="Sun path + generation", tools=tools, check=check, gate=gate)
