"""Shaded yield per panel: Honeybee-Radiance annual irradiance (Ladybug Tools) on the whole model, then pvlib.

    available()                                   -> True when the Ladybug venv and Radiance are installed
    fetch_epw(lat, lon, cache_dir)                -> PVGIS typical-year weather as an EPW file (cached per site)
    shade_mesh(model, panels)                     -> (vertices m, faces): every block, wall, roof, slab, special
                                                     part and panel, Z-up, the same geometry as model.glb
    panel_sensors(panels, spacing_m)              -> (sensors [x, y, z, nx, ny, nz] m, owner panel index per sensor)
    simulate(job_dir, model, panels, epw, ...)    -> (irradiance W/m2 [sensors, hours], hour of year [hours])
    panel_yields(panels, owner, irr, hours, wx)   -> one row per panel: kWh, kWh/kWp, shading loss, monthly
    surface_rows(panels, per_panel)               -> the yields.json rows (per surface, kind and orientation)

Radiance sees the model as drawn: neighbouring blocks on the plan, fins, overhangs and the panels themselves all
cast shade. Each panel's sensors sit on a grid over its sun side, lifted just clear of the panel. The recipe runs
in workflow/.venv-lbt (lbt_worker.py) because Ladybug pins numpy 2.1, which the shared venv cannot take.

kWh: the mean irradiance over a panel's sensors, hour by hour, through pvlib's SAPM cell temperature with the
insulated-back (building-integrated) parameters and PVWatts DC (-0.4 %/K), less 14 % system loss, the same loss
as the PVGIS call in sun.py. Shading loss compares that irradiance with the same panel in open sky
(pvlib, isotropic sky, from the same EPW); the two sky models differ by a few percent, so it is clipped at 0.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import httpx
import numpy as np

ROOT = Path(__file__).resolve().parents[1]          # workflow/

LBT_PYTHON = Path(os.environ.get("PB_LBT_PYTHON", ROOT / ".venv-lbt" / "Scripts" / "python.exe"))
RADIANCE = Path(os.environ.get("PB_RADIANCE", Path.home() / "ladybug_tools" / "radiance"))
WORKER = Path(__file__).with_name("lbt_worker.py")
TMY_URL = "https://re.jrc.ec.europa.eu/api/v5_3/tmy"
SOURCE = "Radiance"
QUALITY = {"draft": "-ab 1 -ad 1000 -lw 1e-3 -dr 0",          # minutes: for trying layouts
           "final": "-ab 2 -ad 5000 -lw 2e-05 -dr 0"}         # the recipe's own default: numbers for a client
LOSS = 0.14
GAMMA_PDC = -0.004
SENSOR_SPACING_M = 0.5
LIFT_MM = 20.0                    # sensors this far clear of the panel's sun face
TIMEOUT_S = 4 * 3600


def available() -> bool:
    return LBT_PYTHON.is_file() and (RADIANCE / "bin" / "rtrace.exe").is_file() and WORKER.is_file()


def _env() -> dict:
    env = dict(os.environ)
    env["RAYPATH"] = str(RADIANCE / "lib")
    env["PATH"] = str(RADIANCE / "bin") + os.pathsep + env.get("PATH", "")
    return env


# ---------- weather ----------

def fetch_epw(lat: float, lon: float, cache_dir: Path, get=httpx.get) -> Path:
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"pvgis_tmy_{lat:.3f}_{lon:.3f}.epw"
    if path.is_file():
        return path
    r = get(TMY_URL, params={"lat": lat, "lon": lon, "outputformat": "epw"}, timeout=60)
    r.raise_for_status()
    text = r.text
    lines = text.splitlines()
    if not lines or not lines[0].startswith("LOCATION") or len(lines) < 8760 + 8:
        raise ValueError(f"PVGIS did not return an EPW for {lat}, {lon}: {text[:120]!r}")
    tmp = path.with_suffix(".part")
    tmp.write_bytes(r.content)          # as sent: saved in text mode on Windows, PVGIS's CRLF became CR CR LF,
    tmp.replace(path)                   # a blank line after each header line that broke Ladybug's EPW parser
    return path


def read_weather(epw: Path):
    """Hourly frame (8760 rows, row i = hour i of the year) with ghi, dni, dhi, temp_air, wind_speed, month."""
    import pvlib
    data, meta = pvlib.iotools.read_epw(str(epw))
    w = data[["ghi", "dni", "dhi", "temp_air", "wind_speed"]].reset_index(drop=True).astype(float)
    w["month"] = data["month"].to_numpy()
    w = w.iloc[:8760].copy()
    w.attrs["tz"] = float(meta.get("TZ", 0.0))           # EPW hours are local standard time, UTC + tz
    return w


# ---------- geometry ----------

def shade_mesh(model: dict, panels) -> tuple[list, list]:
    from projectbuilder import export3d
    sc = export3d.model_scene(model, panels)
    if not sc.geometry:
        return [], []
    m = sc.to_mesh()                                       # transforms applied, one mesh
    v = np.asarray(m.vertices, dtype=float)
    zup = np.column_stack([v[:, 0], -v[:, 2], v[:, 1]])       # glTF (x, z, -y) back to model (x, y, z), m
    return np.round(zup, 4).tolist(), np.asarray(m.faces, dtype=int).tolist()


def _normal(c: np.ndarray) -> np.ndarray:
    n = np.cross(c[1] - c[0], c[3] - c[0])
    return n / (np.linalg.norm(n) or 1.0)


def panel_sensors(panels, spacing_m: float = SENSOR_SPACING_M) -> tuple[list, list]:
    """Cell centres of an nu x nv grid over each panel's four corners (bilinear, so skewed quads work), nu and nv
    from the edge lengths and spacing (at least 1, so a small panel still has its centre). m, Z-up."""
    sensors, owner = [], []
    for i, p in enumerate(panels):
        c = np.asarray(p["corners"], dtype=float)
        n = _normal(c)
        lift = n * (float(p.get("thickness", 0.0)) + LIFT_MM)
        nu = max(1, round(np.linalg.norm(c[1] - c[0]) / 1000.0 / spacing_m))
        nv = max(1, round(np.linalg.norm(c[3] - c[0]) / 1000.0 / spacing_m))
        for a in range(nu):
            s = (a + 0.5) / nu
            for b in range(nv):
                t = (b + 0.5) / nv
                q = (1 - s) * (1 - t) * c[0] + s * (1 - t) * c[1] + s * t * c[2] + (1 - s) * t * c[3] + lift
                sensors.append([*np.round(q / 1000.0, 4).tolist(), *np.round(n, 6).tolist()])
                owner.append(i)
    return sensors, owner


# ---------- the run ----------

def simulate(job_dir: Path, model: dict, panels, epw: Path, north_deg: float = 0.0, quality: str = "final",
             workers: int | None = None, runner=subprocess.run):
    if quality not in QUALITY:
        raise ValueError(f"quality must be one of {sorted(QUALITY)}")
    job_dir = Path(job_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    for f in ("irradiance.npy", "hours.npy", "done.json"):
        (job_dir / f).unlink(missing_ok=True)
    vertices, faces = shade_mesh(model, panels)
    sensors, owner = panel_sensors(panels)
    if not sensors:
        raise ValueError("no panels to simulate")
    job = {"epw": str(Path(epw).resolve()), "north": float(north_deg), "radiance_parameters": QUALITY[quality],
           "workers": workers or max(1, (os.cpu_count() or 2) - 2), "out": str(job_dir.resolve()),
           "mesh": {"vertices": vertices, "faces": faces}, "sensors": sensors}
    job_path = job_dir / "job.json"
    job_path.write_text(json.dumps(job), encoding="utf-8")
    (job_dir / "owner.json").write_text(json.dumps(owner), encoding="utf-8")
    p = runner([str(LBT_PYTHON), str(WORKER), str(job_path)], capture_output=True, text=True, env=_env(),
               timeout=TIMEOUT_S)
    (job_dir / "worker.log").write_text(f"exit {p.returncode}\n--- stdout\n{p.stdout}\n--- stderr\n{p.stderr}",
                                        encoding="utf-8")
    if p.returncode != 0 or not (job_dir / "done.json").is_file():
        lines = (p.stderr or p.stdout or "").strip().splitlines()
        tail = [x for x in lines if x.startswith("WORKER:")] or lines[-3:]   # the worker's own words first
        raise RuntimeError(f"Radiance run failed (exit {p.returncode}): {' | '.join(tail)}; "
                           f"see {job_dir / 'worker.log'}")
    irr = np.load(job_dir / "irradiance.npy")
    hours = np.load(job_dir / "hours.npy")
    if irr.shape != (len(sensors), len(hours)):
        raise RuntimeError(f"Radiance result has shape {irr.shape}, expected {len(sensors)} x {len(hours)}")
    return irr, hours, owner


# ---------- irradiance -> kWh ----------

def _open_sky_poa(tilt: float, azimuth: float, rows: np.ndarray, hours: np.ndarray, weather, lat, lon):
    import pandas as pd
    import pvlib
    tz = float(weather.attrs.get("tz", 0.0))
    times = pd.DatetimeIndex(pd.Timestamp("2026-01-01") + pd.to_timedelta(hours - tz, unit="h"), tz="UTC")
    sp = pvlib.solarposition.get_solarposition(times, lat, lon)
    w = weather.iloc[rows]
    poa = pvlib.irradiance.get_total_irradiance(tilt, azimuth, sp["apparent_zenith"].to_numpy(),
                                                sp["azimuth"].to_numpy(), w["dni"].to_numpy(),
                                                w["ghi"].to_numpy(), w["dhi"].to_numpy(), albedo=0.2)
    return np.nan_to_num(np.clip(np.asarray(poa["poa_global"], dtype=float), 0, None))


def panel_yields(panels, owner, irr: np.ndarray, hours: np.ndarray, weather, lat=None, lon=None,
                 open_sky=None) -> list[dict]:
    """Rows {id, surface, kind, kwp, kwh_year, kwh_per_kwp, irradiation_kwh_m2, shading_loss, monthly}.
    open_sky(panel, rows, hours) -> W/m2 per hour in open sky, for the shading loss; None skips it."""
    import pvlib
    params = pvlib.temperature.TEMPERATURE_MODEL_PARAMETERS["sapm"]["insulated_back_glass_polymer"]
    owner = np.asarray(owner)
    rows = np.clip(np.floor(hours).astype(int), 0, len(weather) - 1)
    temp = weather["temp_air"].to_numpy()[rows]
    wind = weather["wind_speed"].to_numpy()[rows]
    month = weather["month"].to_numpy()[rows]
    if open_sky is None and lat is not None:
        def open_sky(p, r, h):
            return _open_sky_poa(p["tilt_deg"], p["azimuth_deg"], r, h, weather, lat, lon)
    out = []
    for i, p in enumerate(panels):
        sel = owner == i
        poa = irr[sel].mean(axis=0).astype(float) if sel.any() else np.zeros(len(hours))
        cell = pvlib.temperature.sapm_cell(poa, temp, wind, **params)
        dc = pvlib.pvsystem.pvwatts_dc(poa, cell, float(p["watt"]), GAMMA_PDC)
        wh = np.clip(np.nan_to_num(dc), 0, None) * (1 - LOSS)
        kwp = float(p["watt"]) / 1000.0
        kwh = float(wh.sum()) / 1000.0
        insol = float(poa.sum()) / 1000.0
        loss = None
        if open_sky is not None:
            ref = float(np.sum(open_sky(p, rows, hours))) / 1000.0
            loss = round(min(1.0, max(0.0, 1.0 - insol / ref)), 4) if ref > 0 else None
        monthly = [round(float(wh[month == m].sum()) / 1000.0, 3) for m in range(1, 13)]
        out.append({"id": p["id"], "surface": p["surface"], "kind": p["kind"], "kwp": round(kwp, 4),
                    "kwh_year": round(kwh, 3), "kwh_per_kwp": round(kwh / kwp, 1) if kwp else 0.0,
                    "irradiation_kwh_m2": round(insol, 1), "shading_loss": loss, "monthly": monthly})
    return out


def surface_rows(panels, per_panel: list[dict]) -> list[dict]:
    """Same shape as sun.yields_per_surface rows, so costing and the gate need no change; plus shading_loss
    (mean over the group's panels)."""
    from collections import defaultdict
    by_id = {r["id"]: r for r in per_panel}
    groups = defaultdict(list)
    for p in panels:
        groups[(p["surface"], p["kind"], round(p["tilt_deg"], 1), round(p["azimuth_deg"], 1))].append(by_id[p["id"]])
    rows = []
    for (surface, kind, tilt, az), rs in groups.items():
        kwp = sum(r["kwp"] for r in rs)
        kwh = sum(r["kwh_year"] for r in rs)
        losses = [r["shading_loss"] for r in rs if r["shading_loss"] is not None]
        rows.append({"surface": surface, "kind": kind, "tilt": tilt, "azimuth": az, "panels": len(rs),
                     "kwp": round(kwp, 4), "kwh_year": round(kwh, 2),
                     "kwh_per_kwp": round(kwh / kwp, 1) if kwp else 0.0,
                     "monthly": [round(sum(r["monthly"][m] for r in rs), 3) for m in range(12)],
                     "shading_loss": round(sum(losses) / len(losses), 4) if losses else None,
                     "source": SOURCE})
    return rows


def _main() -> int:                     # python -m projectbuilder.radiance --check
    if not available():
        print(f"not available: need {LBT_PYTHON} and {RADIANCE / 'bin' / 'rtrace.exe'}")
        return 1
    p = subprocess.run([str(LBT_PYTHON), str(WORKER), "--check"], capture_output=True, text=True, env=_env(),
                       timeout=120)
    print(p.stdout.strip() or p.stderr.strip())
    return p.returncode


if __name__ == "__main__":
    raise SystemExit(_main())

