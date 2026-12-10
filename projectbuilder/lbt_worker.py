"""Runs inside workflow/.venv-lbt (Ladybug Tools), never imported by ProjectBuilder: its numpy pin clashes with the
shared venv. projectbuilder/radiance.py writes job.json, starts this script and reads what it leaves behind.

    python lbt_worker.py --check            -> prints the Ladybug and Radiance versions it will use, exits 0
    python lbt_worker.py <job.json>         -> runs the Honeybee annual-irradiance recipe, writes into job["out"]:
        irradiance.npy   float32 [sensors, sun-up hours], W/m2 on each sensor (total: sun + sky + bounces)
        hours.npy        float64 [sun-up hours], hour of the year at the middle of each hour (7.5 = 1 Jan 07:30)
        done.json        {"seconds", "sensors", "hours", "parameters"}

job.json: {"epw", "north", "radiance_parameters", "workers", "out",
           "mesh": {"vertices": [[x, y, z] m, Z-up], "faces": [[i, j, k]]},   everything that casts shade
           "sensors": [[x, y, z, nx, ny, nz]]}                                  m, Z-up, unit normals

The recipe's own run.py raises "can't subtract offset-naive and offset-aware datetimes" while writing its status
after every task has finished, so success is judged by the result files, never by its exit code.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

GRID = "panels"


def check() -> int:
    import honeybee_radiance
    import lbt_recipes
    from honeybee_radiance.config import folders
    print(json.dumps({"python": sys.executable, "radiance_bin": folders.radbin_path,
                      "radiance_version": folders.radiance_version,
                      "honeybee_radiance": getattr(honeybee_radiance, "__version__", "?"),
                      "lbt_recipes": str(Path(lbt_recipes.__file__).parent)}))
    return 0 if folders.radbin_path else 1


def build_model(job: dict):
    from honeybee.model import Model
    from honeybee.shademesh import ShadeMesh
    from honeybee_radiance.sensor import Sensor
    from honeybee_radiance.sensorgrid import SensorGrid
    from ladybug_geometry.geometry3d import Mesh3D, Point3D

    m = job["mesh"]
    shades = []
    if m["faces"]:
        mesh = Mesh3D([Point3D(*v) for v in m["vertices"]], [tuple(f) for f in m["faces"]])
        shades.append(ShadeMesh("context", mesh, is_detached=True))
    model = Model("projectbuilder", shade_meshes=shades, units="Meters", tolerance=0.001)
    model.properties.radiance.sensor_grids = [
        SensorGrid(GRID, [Sensor(tuple(s[:3]), tuple(s[3:])) for s in job["sensors"]])]
    return model


def wait_for(paths, timeout_s: float = 120.0, poll_s: float = 1.0) -> bool:
    """The recipe's status crash can hand back control while its last task is still writing: wait until every
    file exists and its size held still for one poll."""
    last, end = None, time.time() + timeout_s
    while time.time() < end:
        now = [p.stat().st_size if p.is_file() else -1 for p in paths]
        if min(now) > 0 and now == last:
            return True
        last = now
        time.sleep(poll_s)
    return False


def run(job_path: Path) -> int:
    from ladybug.wea import Wea
    from lbt_recipes.recipe import Recipe, RecipeSettings
    import numpy as np

    job = json.loads(job_path.read_text(encoding="utf-8"))
    out = Path(job["out"])
    sim = out / "sim"
    if sim.exists():
        shutil.rmtree(sim)
    sim.mkdir(parents=True)
    wea = Wea.from_epw_file(job["epw"])
    wea_path = wea.write(str(sim / "site.wea"))
    r = Recipe("annual-irradiance")
    # our own file in our own folder: given a Model object, the recipe writes it to a shared temp file, and two
    # runs at once then read each other's half-written HBJSON ("Model translation failed", JSONDecodeError)
    hbjson = build_model(job).to_hbjson("model", folder=str(sim))
    r.input_value_by_name("model", hbjson)
    r.input_value_by_name("wea", wea_path)
    r.input_value_by_name("north", float(job.get("north", 0.0)))
    r.input_value_by_name("radiance-parameters", job["radiance_parameters"])
    t = time.time()
    qb = str(Path(sys.executable).parent / ("queenbee.exe" if sys.platform == "win32" else "queenbee"))
    try:
        folder = Path(r.run(RecipeSettings(str(sim), workers=int(job.get("workers", 8))), radiance_check=True,
                            silent=True, queenbee_path=qb))
    except Exception as e:                       # the status-writing crash; the files decide below
        print(f"recipe raised {type(e).__name__}: {e}", file=sys.stderr)
        folder = sim
    res = folder / "annual_irradiance" / "results" / "total"
    ill, hrs = res / f"{GRID}.ill", res / "sun-up-hours.txt"
    if not wait_for([ill, hrs]):
        print(f"WORKER: no results in {res}: see the logs under {folder / 'annual_irradiance' / '__logs__'}",
              file=sys.stderr)
        return 2
    irr = np.loadtxt(ill, dtype=np.float32, ndmin=2)
    hours = np.loadtxt(hrs, dtype=np.float64, ndmin=1)
    if irr.shape != (len(job["sensors"]), len(hours)):
        print(f"WORKER: result shape {irr.shape} does not match {len(job['sensors'])} sensors x "
              f"{len(hours)} hours", file=sys.stderr)
        return 3
    np.save(out / "irradiance.npy", irr)
    np.save(out / "hours.npy", hours)
    (out / "done.json").write_text(json.dumps({"seconds": round(time.time() - t, 1), "sensors": irr.shape[0],
                                               "hours": irr.shape[1],
                                               "parameters": job["radiance_parameters"]}), encoding="utf-8")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(check() if sys.argv[1] == "--check" else run(Path(sys.argv[1])))
