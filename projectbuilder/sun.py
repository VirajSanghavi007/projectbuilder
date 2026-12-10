"""Sun path and yearly generation.

    sun_path(lat, lon, tz)                       -> day curves (equinoxes, solstices) and hour curves (analemmas)
    pvgis_yield(lat, lon, tilt, azimuth, kwp)    -> PVGIS PVcalc (free EU JRC API), kWh per year and month
    clearsky_yield(lat, lon, tilt, azimuth, kwp) -> pvlib clear-sky estimate, the offline fallback
    yields_per_surface(panels, surfaces, ...)    -> one row per (surface, kind, panel orientation)

Azimuth is degrees from north, clockwise (PVGIS "aspect" is 0 = south, -90 = east, 90 = west). PVGIS is asked for
building-integrated mounting (no air behind the module, so it runs hotter and makes less) with the terrain horizon
on. Generation is unshaded: no self-shading from fins, overhangs or other blocks.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

import httpx

PVGIS_URL = "https://re.jrc.ec.europa.eu/api/v5_3/PVcalc"
CLEAR_SKY = "clear-sky estimate"
MOUNTING = "building"        # PVGIS mountingplace: "building" (BIPV, hotter) or "free" (open rack)
DAYS = {"Mar 21": "03-21", "Jun 21": "06-21", "Sep 21": "09-21", "Dec 21": "12-21"}


def _positions(times, lat, lon):
    import pvlib
    return pvlib.solarposition.get_solarposition(times, lat, lon)


def _points(sp) -> list[dict]:
    return [{"t": t.isoformat(), "az": round(float(a), 2), "el": round(float(e), 2)}
            for t, a, e in zip(sp.index, sp["azimuth"], sp["apparent_elevation"]) if e > 0]


def sun_path(lat: float, lon: float, tz: str, year: int = 2026) -> dict:
    import pandas as pd
    days = {}
    for name, md in DAYS.items():
        times = pd.date_range(f"{year}-{md} 00:00", f"{year}-{md} 23:45", freq="15min", tz=tz)
        days[name] = _points(_positions(times, lat, lon))
    hours = {}
    for h in range(24):
        times = pd.DatetimeIndex([pd.Timestamp(f"{year}-{m:02d}-21 {h:02d}:00", tz=tz) for m in range(1, 13)])
        pts = _points(_positions(times, lat, lon))
        if pts:
            hours[f"{h:02d}"] = pts
    return {"lat": lat, "lon": lon, "tz": tz, "days": days, "hours": hours}


def _aspect(azimuth: float) -> float:
    a = (azimuth - 180.0) % 360.0
    return a - 360.0 if a > 180.0 else a


def pvgis_yield(lat, lon, tilt, azimuth, kwp, loss=14.0, get=httpx.get) -> dict:
    params = {"lat": lat, "lon": lon, "peakpower": kwp, "loss": loss, "angle": tilt,
              "aspect": _aspect(azimuth), "mountingplace": MOUNTING, "usehorizon": 1, "outputformat": "json"}
    r = get(PVGIS_URL, params=params, timeout=30)
    r.raise_for_status()
    out = r.json()["outputs"]
    return {"kwh_year": float(out["totals"]["fixed"]["E_y"]),
            "monthly": [float(m["E_m"]) for m in sorted(out["monthly"]["fixed"], key=lambda m: m["month"])],
            "source": "PVGIS"}


def clearsky_yield(lat, lon, tilt, azimuth, kwp, pr=0.8, year=2026) -> dict:
    import pandas as pd
    import pvlib
    times = pd.date_range(f"{year}-01-01", f"{year}-12-31 23:00", freq="1h", tz="UTC")
    loc = pvlib.location.Location(lat, lon)
    cs = loc.get_clearsky(times, model="ineichen")
    sp = loc.get_solarposition(times)
    poa = pvlib.irradiance.get_total_irradiance(tilt, azimuth, sp["apparent_zenith"], sp["azimuth"],
                                                cs["dni"], cs["ghi"], cs["dhi"])["poa_global"].fillna(0).clip(lower=0)
    monthly_kwh_m2 = poa.groupby(poa.index.month).sum() / 1000.0
    monthly = [float(monthly_kwh_m2.get(m, 0.0)) * kwp * pr for m in range(1, 13)]
    return {"kwh_year": sum(monthly), "monthly": monthly, "source": CLEAR_SKY}


def _key(lat, lon, tilt, az) -> str:
    # the mounting is in the key so yields cached under another mounting are never reused
    return f"{round(lat, 2)},{round(lon, 2)},{round(tilt, 1)},{round(az, 1) % 360},{MOUNTING}"


def yields_per_surface(panels, surfaces, lat, lon, cache_path: Path, get=httpx.get) -> list[dict]:
    """Rows {surface, kind, tilt, azimuth, panels, kwp, kwh_year, kwh_per_kwp, monthly, source}. PVGIS is asked
    per 1 kWp and orientation (cached in cache_path); a failed call falls back to clear sky (never cached)."""
    cache_path = Path(cache_path)
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {}
    groups = defaultdict(list)
    for p in panels:
        groups[(p["surface"], p["kind"], round(p["tilt_deg"], 1), round(p["azimuth_deg"], 1))].append(p)
    rows = []
    for (surface, kind, tilt, az), ps in groups.items():
        key = _key(lat, lon, tilt, az)
        per = cache.get(key)
        if per is None:
            try:
                per = pvgis_yield(lat, lon, tilt, az, 1.0, get=get)
                cache[key] = per
            except (httpx.HTTPError, KeyError, TypeError, ValueError):
                per = clearsky_yield(lat, lon, tilt, az, 1.0)
        kwp = sum(p["watt"] for p in ps) / 1000.0
        rows.append({"surface": surface, "kind": kind, "tilt": tilt, "azimuth": az, "panels": len(ps),
                     "kwp": round(kwp, 4), "kwh_year": round(per["kwh_year"] * kwp, 2),
                     "kwh_per_kwp": round(per["kwh_year"], 1), "monthly": [round(m * kwp, 3) for m in per["monthly"]],
                     "source": per["source"]})
    cache_path.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    return rows
