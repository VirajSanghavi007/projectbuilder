# Internship workflow: project instructions

## Shaded sun analysis: Ladybug Tools + Radiance (built 2026-12-09)

Step 4 (sun) computes shaded yield with the official Honeybee `annual-irradiance` recipe (`lbt-recipes`) on the
whole model, then pvlib. Viraj chose the official recipe over direct `gendaymtx`/`rcontrib` calls and over our own
ray casting: it is the industry standard, results can be checked against Grasshopper/Rhino runs, and the report
can say "Honeybee-Radiance annual irradiance". Keep it that way. Roadmap item 16 is done.

- **Shading geometry is everything in `drawing/model.json`** plus the panels: neighbouring buildings are drawn as
  blocks on the plan and built by the 2D to 3D engine, so there is no separate context input. The mesh is
  `export3d.model_scene()`, the same geometry as `model.glb`.
- **Pipeline:** `projectbuilder/radiance.py` (shared venv) writes `sun/radiance/job.json` (shade mesh in m, Z-up;
  sensors on a 0.5 m grid over each panel's sun face, lifted thickness + 20 mm) -> starts
  `projectbuilder/lbt_worker.py` in `.venv-lbt` -> the recipe -> `irradiance.npy` [sensors x sun-up hours, W/m2]
  -> per panel: mean over its sensors, pvlib SAPM insulated-back cell temperature + PVWatts DC (-0.4 %/K), less
  14 % loss -> `sun/panel_yields.json` (per panel, shading loss vs open sky) and `sun/yields.json` (per surface,
  same shape as before, so costing is unchanged). The viewer colours each panel by its own kWh/kWp.
- **Weather:** PVGIS typical-year EPW for the site (`/api/v5_3/tmy?outputformat=epw`), cached in `sun/weather/`.
- **north_deg** goes straight to the recipe's `north` (counterclockwise from +Y); the integration test proves it
  matches `bipv/surfaces.tilt_azimuth`.
- **Quality:** `compute_yields {"quality": "draft"}` (`-ab 1 -ad 1000`) while trying layouts; default `final` is
  the recipe's own `-ab 2 -ad 5000 -lw 2e-05` for client numbers.
- **Fallback:** Radiance missing or the run fails -> unshaded PVGIS (with `mountingplace=building`,
  `usehorizon=1`), `note` in the tool result, "unshaded" in the gate.
- **Check the install:** `python -m projectbuilder.radiance` (prints the Radiance path, exit 0).
- **Tests:** `tests/projectbuilder/test_radiance.py` (unit + smoke), `test_radiance_integration.py` (real
  Radiance, Denver EPW from the OpenStudio install, about a minute per run, skips when missing).

### Ladybug/Radiance setup on this laptop (installed 2026-12-09)

- **Own venv `workflow\.venv-lbt`** (Python 3.11, gitignored), pinned in `projectbuilder/requirements-lbt.txt`.
  It cannot live in the shared `C:\Users\Viraj\venv`: `honeybee-radiance-postprocess` pins `numpy==2.1.0` and the
  shared venv's pandas 3 needs numpy >= 2.3.5. Never install `lbt-*` or `honeybee-*` into the shared venv (a
  failed attempt removed click, tenacity, loguru, python-dateutil and numpy's metadata, since repaired).
  ProjectBuilder only starts it as a subprocess; never import Ladybug from ProjectBuilder code.
  Recreate: `uv venv --python 3.11 .venv-lbt` then
  `uv pip install --python .venv-lbt\Scripts\python.exe -r projectbuilder\requirements-lbt.txt`.
- **Radiance 6.1** (LBNL release `rad6R0P3`, Windows zip) in `C:\Users\Viraj\ladybug_tools\radiance` (`bin`,
  `lib`), the folder Honeybee looks in by default. User env var `RAYPATH` = that `lib` folder (radiance.py also
  sets it for the worker). Zip kept in `C:\Users\Viraj\Downloads\radiance-6.0.3\`. Override paths with
  `PB_LBT_PYTHON` and `PB_RADIANCE`.
- **Recipe gotchas, already handled in lbt_worker.py (keep them):**
  - pass `queenbee_path=<.venv-lbt>\Scripts\queenbee.exe`, or lbt-recipes looks for `ladybug_tools\python` (only
    the Rhino installer makes it) and fails at once with "The system cannot find the path specified";
  - write the model to our own HBJSON in the job folder and pass the path: given a Model object the recipe writes
    a shared temp file, and two runs at once read each other's half-written JSON ("Model translation failed");
  - after all tasks finish, `annual_irradiance/run.py` raises "can't subtract offset-naive and offset-aware
    datetimes" while writing its status: judge success by the result files (the worker waits until they stop
    growing), never by the exit code. "Failed to find ~/.queenbee/config.yml" is harmless too.
