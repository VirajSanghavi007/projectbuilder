"""Step 4: sun path and generation.

The site (lat, lon, time zone) comes from the prompt or step 1's params, or the agent asks. The sun path goes to
sun/sunpath.json for the viewer's dome. Generation is shaded when Ladybug Tools + Radiance are installed: the
Honeybee annual-irradiance recipe on the whole model (neighbouring blocks, fins, overhangs, the panels), then
pvlib, per panel (sun/panel_yields.json) and per surface (sun/yields.json). Without Radiance, or when the run
fails, it falls back to PVGIS (clear sky offline), unshaded, and the gate says so.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx

from projectbuilder import radiance, sun
from projectbuilder.agent import Tool, obj_schema

from . import StepContext, StepSpec, empty_gate

STEP = "sun"
GET = httpx.get          # replaced in tests
RADIANCE_OK = radiance.available      # replaced in tests
SIMULATE = radiance.simulate          # replaced in tests
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
UNSHADED = "unshaded: no self-shading from fins, overhangs or other blocks is taken off"
SHADED = ("shaded: Honeybee-Radiance annual irradiance (Ladybug Tools) on the whole model, neighbouring blocks, "
          "fins, overhangs and the panels included; kWh from pvlib with a building-integrated temperature model")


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


def _model(ctx) -> dict:
    m = _read_json(ctx.project.step_dir("drawing") / "model.json")
    if m is None:
        raise FileNotFoundError("no drawing/model.json: step 1 comes first")
    return m


def _shaded(ctx, s, panels, quality) -> tuple[list, list]:
    d = _dir(ctx)
    epw = radiance.fetch_epw(s["lat"], s["lon"], d / "weather", get=GET)
    north = ctx.project.params.get("north_deg", 0.0)
    irr, hours, owner = SIMULATE(d / "radiance", _model(ctx), panels, epw, north_deg=north, quality=quality)
    per = radiance.panel_yields(panels, owner, irr, hours, radiance.read_weather(epw), s["lat"], s["lon"])
    return radiance.surface_rows(panels, per), per


def compute_yields(ctx, inp=None) -> dict:
    s = _site(ctx)
    panels = _panels(ctx)
    quality = (inp or {}).get("quality") or "final"
    d = _dir(ctx)
    note = None
    rows = per = None
    if RADIANCE_OK():
        try:
            rows, per = _shaded(ctx, s, panels, quality)
        except (OSError, RuntimeError, ValueError, httpx.HTTPError, subprocess.TimeoutExpired) as e:
            note = f"Radiance failed, fell back to unshaded PVGIS: {e}"
    else:
        note = "Ladybug Tools / Radiance not installed: unshaded PVGIS numbers"
    if rows is None:
        rows = sun.yields_per_surface(panels, [], s["lat"], s["lon"], d / "pvgis_cache.json", get=GET)
        (d / "panel_yields.json").unlink(missing_ok=True)
    else:
        (d / "panel_yields.json").write_text(json.dumps(per, indent=1), encoding="utf-8")
    (d / "yields.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    out = {"rows": len(rows), "kwh_year": round(sum(r["kwh_year"] for r in rows), 1),
           "sources": sorted({r["source"] for r in rows}),
           "weakest": sorted(({"surface": r["surface"], "kind": r["kind"], "kwh_per_kwp": r["kwh_per_kwp"]}
                              for r in rows), key=lambda r: r["kwh_per_kwp"])[:5]}
    if per:
        out["most_shaded"] = sorted(({"id": r["id"], "surface": r["surface"], "shading_loss": r["shading_loss"]}
                                     for r in per if r["shading_loss"] is not None),
                                    key=lambda r: -r["shading_loss"])[:5]
    if note:
        out["note"] = note
    return out


def tools(ctx: StepContext) -> list[Tool]:
    none = obj_schema()

    def t(name, desc, fn, schema=none):
        return Tool(name, desc, schema, lambda inp: fn(ctx, inp))

    return [
        t("set_site", "Set the site: latitude (-90..90), longitude (-180..180) and IANA time zone.", set_site,
          obj_schema(lat={"type": "number"}, lon={"type": "number"}, tz={"type": "string"})),
        t("compute_sun_path", "Sun positions for the equinoxes, solstices and each hour: writes sun/sunpath.json.",
          compute_sun_path),
        t("compute_yields", "Yearly and monthly kWh per panel and per surface. Shaded (Honeybee-Radiance annual "
          "irradiance on the whole model, then pvlib) when Radiance is installed, else unshaded PVGIS (clear-sky "
          "estimate when offline). quality: 'final' (default, the recipe's own settings, for client numbers) or "
          "'draft' (faster, for trying layouts). Writes sun/yields.json and sun/panel_yields.json.", compute_yields,
          obj_schema(quality={"type": "string", "enum": sorted(radiance.QUALITY)})),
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


def _pct(x) -> str:
    return "" if x is None else f"{100 * x:.1f}%"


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
         "columns": ["Surface", "Kind", "Tilt", "Azimuth", "Panels", "kWp", "kWh/yr", "kWh/kWp", "Shading loss",
                     "Source"],
         "rows": [[r["surface"], r["kind"], r["tilt"], r["azimuth"], r["panels"], r["kwp"], r["kwh_year"],
                   r["kwh_per_kwp"], _pct(r.get("shading_loss")), r["source"]]
                  for r in sorted(rows, key=lambda r: r["kwh_per_kwp"])]}]
    g["charts"] = ([{"type": "bar", "title": "Monthly kWh (all surfaces)", "unit": "kWh", "labels": list(MONTHS),
                     "values": [round(v, 1) for v in monthly]}] if rows else [])
    shaded = bool(rows) and all(r["source"] == radiance.SOURCE for r in rows)
    g["notes"].append(SHADED if shaded else UNSHADED)
    est = sum(r["source"] == sun.CLEAR_SKY for r in rows)
    if est:
        g["notes"].append(f"{est} rows are a clear-sky estimate (PVGIS was not reachable): real yields are lower")
    bipv_glb = ctx.project.step_dir("bipv") / "model.glb"
    g["glb"] = "bipv/model.glb" if bipv_glb.is_file() else None
    g["sunpath"] = f"{STEP}/sunpath.json" if (d / "sunpath.json").is_file() else None
    g["yields"] = f"{STEP}/yields.json" if (d / "yields.json").is_file() else None
    g["panel_yields"] = f"{STEP}/panel_yields.json" if (d / "panel_yields.json").is_file() else None
    return g


SPEC = StepSpec(name=STEP, title="Sun path + generation", tools=tools, check=check, gate=gate)
