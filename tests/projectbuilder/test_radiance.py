"""projectbuilder.radiance and the shaded path of step 4: sensors, shade mesh, EPW cache, the worker call (fake
runner), irradiance -> kWh, per-surface rows, and compute_yields/gate with a fake simulation."""

import json
import subprocess
import sys

import httpx
import numpy as np
import pandas as pd
import pytest

from projectbuilder import radiance
from projectbuilder.steps import sun as ss
from test_sun import FakeGet, _ctx, _tools, panel
from test_surfaces import house


def flat(pid, y0, y1, z=3000.0, x0=0.0, x1=4000.0, watt=600, surface="roof:R1"):
    """A horizontal panel (sun side up) from x0..x1, y0..y1 mm at height z."""
    return {"id": pid, "kind": "roof_tiles", "surface": surface, "watt": watt, "tilt_deg": 0.0,
            "azimuth_deg": 180.0, "area_m2": (x1 - x0) * (y1 - y0) / 1e6, "thickness": 30.0,
            "corners": [[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]]}


def weather(temp=25.0, wind=1.0, tz=0.0):
    idx = pd.date_range("2026-01-01", periods=8760, freq="1h")
    w = pd.DataFrame({"ghi": 0.0, "dni": 0.0, "dhi": 0.0, "temp_air": temp, "wind_speed": wind,
                      "month": idx.month.to_numpy()})
    w.attrs["tz"] = tz
    return w


def epw_text(n=8760):
    head = ["LOCATION,x,-,x,x,x,23.0,72.6,5,50"] + ["H"] * 7
    return "\n".join(head + ["2005,1,1,1,0,x"] * n) + "\n"


# ---------- sensors ----------

def test_sensor_grid_spacing_lift_and_normal():
    s, owner = radiance.panel_sensors([flat("a", 0, 1000)], spacing_m=0.5)
    assert len(s) == 8 * 2 and owner == [0] * 16
    pts = np.asarray(s)
    assert np.allclose(pts[:, 2], 3.05)                          # 3000 mm + 30 thick + 20 lift
    assert np.allclose(pts[:, 3:], [0, 0, 1])
    assert pts[:, 0].min() == pytest.approx(0.25) and pts[:, 0].max() == pytest.approx(3.75)
    assert sorted(set(np.round(pts[:, 1], 3))) == [0.25, 0.75]


def test_small_panel_gets_its_centre_and_owner_follows_panel_order():
    s, owner = radiance.panel_sensors([flat("a", 0, 200, x1=200), flat("b", 0, 1000, x1=1000)], spacing_m=0.5)
    assert owner[0] == 0 and owner.count(0) == 1 and owner.count(1) == 4
    assert s[0][:2] == pytest.approx([0.1, 0.1])


def test_facade_sensors_lift_outwards():
    south = {"id": "f", "kind": "facade", "surface": "wall:0", "watt": 100, "tilt_deg": 90, "azimuth_deg": 180,
             "thickness": 10.0, "corners": [[0, 0, 0], [1000, 0, 0], [1000, 0, 1000], [0, 0, 1000]]}
    s, _ = radiance.panel_sensors([south], spacing_m=1.0)
    assert len(s) == 1 and s[0][1] == pytest.approx(-0.03) and s[0][3:] == pytest.approx([0, -1, 0])


# ---------- shade mesh ----------

def test_shade_mesh_is_the_model_in_metres_z_up():
    v, f = radiance.shade_mesh(house(), [flat("a", 0, 1000, z=5000)])
    v = np.asarray(v)
    assert len(f) > 20 and np.asarray(f).max() < len(v)
    assert v[:, 0].min() == pytest.approx(0.0, abs=0.11) and v[:, 0].max() == pytest.approx(6.0, abs=0.11)
    assert v[:, 1].min() == pytest.approx(-0.1, abs=0.06) and v[:, 1].max() < 4.2
    assert v[:, 2].min() == pytest.approx(0.0, abs=0.2) and v[:, 2].max() == pytest.approx(5.03, abs=0.01)


def test_empty_model_has_no_mesh():
    assert radiance.shade_mesh({}, []) == ([], [])


# ---------- weather ----------

def test_fetch_epw_caches_and_asks_pvgis_tmy(tmp_path):
    calls = []

    def get(url, params=None, timeout=None):
        calls.append((url, params))
        return httpx.Response(200, text=epw_text(), request=httpx.Request("GET", url))
    p = radiance.fetch_epw(23.0, 72.6, tmp_path, get=get)
    assert p.is_file() and p.read_text().startswith("LOCATION")
    assert calls == [(radiance.TMY_URL, {"lat": 23.0, "lon": 72.6, "outputformat": "epw"})]
    assert radiance.fetch_epw(23.0, 72.6, tmp_path, get=get) == p and len(calls) == 1
    radiance.fetch_epw(23.1, 72.6, tmp_path, get=get)
    assert len(calls) == 2


def test_fetch_epw_keeps_crlf_bytes_as_sent(tmp_path):
    """PVGIS sends CRLF; saved in text mode on Windows it became CR CR LF and broke Ladybug's header parser."""
    body = epw_text().replace("\n", "\r\n").encode()

    def get(url, params=None, timeout=None):
        return httpx.Response(200, content=body, request=httpx.Request("GET", url))
    p = radiance.fetch_epw(23.0, 72.6, tmp_path, get=get)
    assert p.read_bytes() == body and b"\r\r\n" not in p.read_bytes()


@pytest.mark.parametrize("text", ["<html>busy</html>", epw_text(100), "x\n" * 9000])
def test_fetch_epw_rejects_non_epw(tmp_path, text):
    def get(url, params=None, timeout=None):
        return httpx.Response(200, text=text, request=httpx.Request("GET", url))
    with pytest.raises(ValueError, match="EPW"):
        radiance.fetch_epw(23.0, 72.6, tmp_path, get=get)
    assert not list(tmp_path.glob("*.epw"))


def test_fetch_epw_http_error(tmp_path):
    def get(url, params=None, timeout=None):
        return httpx.Response(503, text="x", request=httpx.Request("GET", url))
    with pytest.raises(httpx.HTTPError):
        radiance.fetch_epw(23.0, 72.6, tmp_path, get=get)


# ---------- the worker call ----------

class FakeRunner:
    def __init__(self, code=0, shape=None, write=True):
        self.code, self.shape, self.write, self.calls = code, shape, write, []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        job = json.loads(open(cmd[2], encoding="utf-8").read())
        out = job["out"]
        if self.write:
            n = len(job["sensors"])
            shape = self.shape or (n, 5)
            np.save(f"{out}/irradiance.npy", np.full(shape, 500, dtype=np.float32))
            np.save(f"{out}/hours.npy", np.arange(shape[1]) + 10.5)
            open(f"{out}/done.json", "w").write("{}")
        return subprocess.CompletedProcess(cmd, self.code, "out", "boom\nlast line")


def test_simulate_writes_job_and_reads_results(tmp_path):
    run = FakeRunner()
    ps = [flat("a", 0, 1000), flat("b", 3000, 4000)]
    irr, hours, owner = radiance.simulate(tmp_path / "rad", house(), ps, tmp_path / "w.epw", north_deg=12.5,
                                          quality="draft", workers=3, runner=run)
    cmd, kw = run.calls[0]
    assert cmd[0] == str(radiance.LBT_PYTHON) and cmd[1] == str(radiance.WORKER)
    assert kw["env"]["RAYPATH"] == str(radiance.RADIANCE / "lib") and kw["timeout"] == radiance.TIMEOUT_S
    job = json.loads((tmp_path / "rad" / "job.json").read_text())
    assert job["north"] == 12.5 and job["radiance_parameters"] == radiance.QUALITY["draft"] and job["workers"] == 3
    assert len(job["sensors"]) == 32 and job["mesh"]["faces"] and job["epw"].endswith("w.epw")
    assert irr.shape == (32, 5) and hours[0] == 10.5 and owner == [0] * 16 + [1] * 16
    assert json.loads((tmp_path / "rad" / "owner.json").read_text()) == owner
    assert "exit 0" in (tmp_path / "rad" / "worker.log").read_text()


def test_simulate_default_quality_is_final(tmp_path):
    radiance.simulate(tmp_path, house(), [flat("a", 0, 1000)], tmp_path / "w.epw", runner=FakeRunner())
    assert json.loads((tmp_path / "job.json").read_text())["radiance_parameters"] == radiance.QUALITY["final"]


def test_simulate_failure_names_the_log(tmp_path):
    with pytest.raises(RuntimeError, match="worker.log") as e:
        radiance.simulate(tmp_path, house(), [flat("a", 0, 1000)], tmp_path / "w.epw",
                          runner=FakeRunner(code=2, write=False))
    assert "last line" in str(e.value) and "exit 2" in str(e.value)


def test_simulate_failure_prefers_the_workers_own_message(tmp_path):
    class Loud(FakeRunner):
        def __call__(self, cmd, **kw):
            r = super().__call__(cmd, **kw)
            r.stderr = "WORKER: no results in x\nTraceback\nTypeError: offset-naive"
            return r
    with pytest.raises(RuntimeError) as e:
        radiance.simulate(tmp_path, house(), [flat("a", 0, 1000)], tmp_path / "w.epw", runner=Loud(code=2, write=False))
    assert "WORKER: no results" in str(e.value) and "offset-naive" not in str(e.value)


def _worker():
    import importlib.util
    spec = importlib.util.spec_from_file_location("lbt_worker", radiance.WORKER)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_worker_waits_for_files_to_stop_growing(tmp_path, monkeypatch):
    w = _worker()
    a, b = tmp_path / "a.ill", tmp_path / "b.txt"
    clock = {"t": 0.0}
    monkeypatch.setattr(w.time, "time", lambda: clock["t"])

    def sleep(s):
        clock["t"] += s
        if clock["t"] == 1:
            a.write_text("1")
        if clock["t"] == 2:
            a.write_text("12"), b.write_text("x")
    monkeypatch.setattr(w.time, "sleep", sleep)
    assert w.wait_for([a, b], timeout_s=10, poll_s=1)
    assert clock["t"] == 3                                     # sizes first seen at t=2, unchanged at t=3


def test_worker_wait_gives_up(tmp_path, monkeypatch):
    w = _worker()
    clock = {"t": 0.0}
    monkeypatch.setattr(w.time, "time", lambda: clock["t"])
    monkeypatch.setattr(w.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    assert not w.wait_for([tmp_path / "never.ill"], timeout_s=5, poll_s=1)


def test_simulate_nonzero_exit_fails_even_with_files(tmp_path):
    with pytest.raises(RuntimeError, match="exit 3"):
        radiance.simulate(tmp_path, house(), [flat("a", 0, 1000)], tmp_path / "w.epw", runner=FakeRunner(code=3))


def test_simulate_stale_results_are_not_reused(tmp_path):
    radiance.simulate(tmp_path, house(), [flat("a", 0, 1000)], tmp_path / "w.epw", runner=FakeRunner())
    with pytest.raises(RuntimeError):
        radiance.simulate(tmp_path, house(), [flat("a", 0, 1000)], tmp_path / "w.epw",
                          runner=FakeRunner(code=0, write=False))


def test_simulate_shape_mismatch(tmp_path):
    with pytest.raises(RuntimeError, match="shape"):
        radiance.simulate(tmp_path, house(), [flat("a", 0, 1000)], tmp_path / "w.epw",
                          runner=FakeRunner(shape=(3, 5)))


def test_simulate_checks_quality_and_panels(tmp_path):
    with pytest.raises(ValueError, match="quality"):
        radiance.simulate(tmp_path, house(), [flat("a", 0, 1000)], tmp_path / "w.epw", quality="best",
                          runner=FakeRunner())
    with pytest.raises(ValueError, match="no panels"):
        radiance.simulate(tmp_path, house(), [], tmp_path / "w.epw", runner=FakeRunner())


# ---------- kWh ----------

def test_panel_yields_temperature_loss_and_monthly():
    ps = [flat("a", 0, 1000, watt=600), flat("b", 0, 1000, watt=300)]
    hours = np.arange(10) + 4000.5                                  # mid June
    irr = np.full((3, 10), 1000.0)
    rows = radiance.panel_yields(ps, [0, 0, 1], irr, hours, weather(temp=25.0, wind=1.0))
    a, b = rows
    ideal = 0.6 * 10 * (1 - radiance.LOSS)                         # 600 W at STC for 10 h, less system loss
    assert 0.7 * ideal < a["kwh_year"] < 0.85 * ideal              # insulated back: ~82 C cell, ~23 % less
    assert b["kwh_year"] == pytest.approx(a["kwh_year"] / 2, rel=1e-3)
    assert a["kwh_per_kwp"] == pytest.approx(a["kwh_year"] / 0.6, abs=0.1)
    assert a["irradiation_kwh_m2"] == pytest.approx(10.0) and a["shading_loss"] is None
    assert sum(a["monthly"]) == pytest.approx(a["kwh_year"], abs=0.01) and a["monthly"][5] > 0
    assert a["monthly"][0] == 0


def test_hotter_air_means_less_energy():
    ps, hours, irr = [flat("a", 0, 1000)], np.arange(10) + 4000.5, np.full((1, 10), 900.0)
    cool = radiance.panel_yields(ps, [0], irr, hours, weather(temp=10.0))[0]["kwh_year"]
    hot = radiance.panel_yields(ps, [0], irr, hours, weather(temp=40.0))[0]["kwh_year"]
    assert hot < cool


def test_panel_without_sensors_makes_nothing():
    rows = radiance.panel_yields([flat("a", 0, 1000), flat("b", 0, 1000)], [0], np.full((1, 4), 800.0),
                                 np.arange(4) + 12.5, weather())
    assert rows[1]["kwh_year"] == 0 and rows[0]["kwh_year"] > 0


@pytest.mark.parametrize("ref,want", [(2.0, 0.5), (0.5, 0.0), (0.0, None)])
def test_shading_loss_against_open_sky(ref, want):
    hours, irr = np.arange(4) + 12.5, np.full((1, 4), 800.0)
    rows = radiance.panel_yields([flat("a", 0, 1000)], [0], irr, hours, weather(),
                                 open_sky=lambda p, r, h: np.full(len(h), 800.0 * ref))
    assert rows[0]["shading_loss"] == (pytest.approx(want) if want is not None else None)


def test_open_sky_reference_is_on_the_panels_plane():
    """Real pvlib reference: a south-facing 90 deg panel sees less open sky than a flat one at noon in June."""
    w = weather(tz=5.5)
    w.loc[:, ["ghi", "dni", "dhi"]] = [900.0, 800.0, 100.0]
    hours = np.array([4000.0 + 12.5 - 4000 % 24])                  # a mid-June 12:30 local
    flat_ref = radiance._open_sky_poa(0, 180, np.floor(hours).astype(int), hours, w, 23.0, 72.6)
    wall_ref = radiance._open_sky_poa(90, 180, np.floor(hours).astype(int), hours, w, 23.0, 72.6)
    assert flat_ref[0] > 850 and wall_ref[0] < 0.4 * flat_ref[0]


def test_surface_rows_group_and_sum():
    ps = [flat("a", 0, 1000), flat("b", 1000, 2000), flat("c", 0, 1000, surface="roof:R2")]
    per = [{"id": i, "kwp": 0.6, "kwh_year": k, "monthly": [k / 12] * 12, "shading_loss": s}
           for i, k, s in (("a", 600.0, 0.1), ("b", 900.0, 0.3), ("c", 1000.0, None))]
    rows = {r["surface"]: r for r in radiance.surface_rows(ps, per)}
    r1 = rows["roof:R1"]
    assert r1["panels"] == 2 and r1["kwp"] == pytest.approx(1.2) and r1["kwh_year"] == pytest.approx(1500)
    assert r1["kwh_per_kwp"] == pytest.approx(1250) and r1["shading_loss"] == pytest.approx(0.2)
    assert r1["monthly"][0] == pytest.approx(125) and r1["source"] == "Radiance"
    assert rows["roof:R2"]["shading_loss"] is None


# ---------- step 4, shaded ----------

SITE = {"site": {"lat": 23.0, "lon": 72.6, "tz": "Asia/Kolkata"}}


def _fake_sim(irr_value=800.0):
    def sim(job_dir, model, panels, epw, north_deg=0.0, quality="final"):
        sim.args = {"north": north_deg, "quality": quality, "epw": epw, "walls": len(model["walls"])}
        sensors, owner = radiance.panel_sensors(panels)
        return np.full((len(sensors), 6), irr_value), np.arange(6) + 4000.5, owner
    return sim


@pytest.fixture
def shaded(monkeypatch, tmp_path):
    monkeypatch.setattr(ss, "RADIANCE_OK", lambda: True)
    monkeypatch.setattr(ss, "GET", FakeGet())
    monkeypatch.setattr(radiance, "fetch_epw", lambda lat, lon, d, get=None: tmp_path / "w.epw")
    monkeypatch.setattr(radiance, "read_weather", lambda epw: weather())
    monkeypatch.setattr(radiance, "_open_sky_poa", lambda *a: np.full(len(a[3]), 1000.0))


def test_compute_yields_shaded_writes_per_panel_and_surface_rows(tmp_path, monkeypatch, shaded):
    sim = _fake_sim()
    monkeypatch.setattr(ss, "SIMULATE", sim)
    ctx = _ctx(tmp_path / "p", panels=[panel("a", "roof:R1"), panel("b", "wall:0", "facade", 120, 90, 180)],
               params={**SITE, "north_deg": 15.0})
    ps = json.loads((ctx.project.step_dir("bipv") / "panels.json").read_text())
    for p in ps:
        p["corners"], p["thickness"] = [[0, 0, 3000], [1000, 0, 3000], [1000, 500, 3000], [0, 500, 3000]], 20
    (ctx.project.step_dir("bipv") / "panels.json").write_text(json.dumps(ps))
    out = _tools(ctx)["compute_yields"].fn({"quality": "draft"})
    assert sim.args["north"] == 15.0 and sim.args["quality"] == "draft" and sim.args["walls"] == 4
    assert out["sources"] == ["Radiance"] and "note" not in out
    assert out["most_shaded"][0]["shading_loss"] == pytest.approx(0.2)
    d = ctx.project.step_dir("sun")
    per = json.loads((d / "panel_yields.json").read_text())
    assert [r["id"] for r in per] == ["a", "b"] and per[0]["kwh_year"] > 0
    rows = json.loads((d / "yields.json").read_text())
    assert {r["source"] for r in rows} == {"Radiance"} and len(rows) == 2
    g = ss.gate(ctx)
    assert ss.SHADED in g["notes"] and ss.UNSHADED not in g["notes"]
    assert g["panel_yields"] == "sun/panel_yields.json"
    surf = next(x for x in g["tables"] if x["title"].startswith("Per surface"))
    assert "Shading loss" in surf["columns"] and surf["rows"][0][8] == "20.0%"


def test_most_shaded_lists_the_worst_first(tmp_path, monkeypatch, shaded):
    def sim(job_dir, model, panels, epw, north_deg=0.0, quality="final"):
        sensors, owner = radiance.panel_sensors(panels)
        irr = np.array([[300.0 if o == 1 else 900.0] * 6 for o in owner])      # panel b sits in shade
        return irr, np.arange(6) + 4000.5, owner
    monkeypatch.setattr(ss, "SIMULATE", sim)
    ctx = _ctx(tmp_path / "p", panels=[flat("a", 0, 500), flat("b", 1000, 1500), flat("c", 2000, 2500)],
               params=SITE)
    out = _tools(ctx)["compute_yields"].fn({})
    assert [r["id"] for r in out["most_shaded"]][0] == "b"
    assert out["most_shaded"][0]["shading_loss"] == pytest.approx(0.7)


def test_compute_yields_defaults_to_final(tmp_path, monkeypatch, shaded):
    sim = _fake_sim()
    monkeypatch.setattr(ss, "SIMULATE", sim)
    ctx = _ctx(tmp_path / "p", panels=[dict(flat("a", 0, 500), surface="roof:R1")], params=SITE)
    _tools(ctx)["compute_yields"].fn({})
    assert sim.args["quality"] == "final"


def test_radiance_failure_falls_back_to_unshaded_pvgis(tmp_path, monkeypatch, shaded):
    def boom(*a, **k):
        raise RuntimeError("Radiance run failed (exit 2)")
    monkeypatch.setattr(ss, "SIMULATE", boom)
    ctx = _ctx(tmp_path / "p", panels=[flat("a", 0, 500)], params=SITE)
    d = ctx.project.step_dir("sun")
    (d / "panel_yields.json").write_text("[]")                   # a stale shaded result must not survive
    out = _tools(ctx)["compute_yields"].fn({})
    assert out["sources"] == ["PVGIS"] and "Radiance failed" in out["note"] and "exit 2" in out["note"]
    assert not (d / "panel_yields.json").exists()
    g = ss.gate(ctx)
    assert ss.UNSHADED in g["notes"] and g["panel_yields"] is None


def test_no_radiance_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "RADIANCE_OK", lambda: False)
    monkeypatch.setattr(ss, "GET", FakeGet())
    ctx = _ctx(tmp_path / "p", panels=[flat("a", 0, 500)], params=SITE)
    out = _tools(ctx)["compute_yields"].fn({})
    assert "not installed" in out["note"] and out["sources"] == ["PVGIS"]


def test_shaded_needs_the_drawing_model(tmp_path, monkeypatch, shaded):
    monkeypatch.setattr(ss, "SIMULATE", _fake_sim())
    ctx = _ctx(tmp_path / "p", panels=[flat("a", 0, 500)], params=SITE)
    (ctx.project.step_dir("drawing") / "model.json").unlink()
    out = _tools(ctx)["compute_yields"].fn({})
    assert "Radiance failed" in out["note"] and "model.json" in out["note"]


def test_available_needs_python_radiance_and_worker(tmp_path, monkeypatch):
    py, rad = tmp_path / "python.exe", tmp_path / "rad"
    monkeypatch.setattr(radiance, "LBT_PYTHON", py)
    monkeypatch.setattr(radiance, "RADIANCE", rad)
    assert not radiance.available()
    py.write_text("")
    assert not radiance.available()
    (rad / "bin").mkdir(parents=True)
    (rad / "bin" / "rtrace.exe").write_text("")
    assert radiance.available()


def test_brief_mentions_radiance():
    from projectbuilder.steps import SPECS
    b = SPECS["sun"].brief()
    assert "Radiance" in b and "draft" in b and "—" not in b


# ---------- smoke: the Ladybug side starts ----------

@pytest.fixture
def radiance_available():
    if not radiance.available():
        pytest.skip("Ladybug venv or Radiance not installed")


def test_smoke_worker_check(radiance_available):
    p = subprocess.run([str(radiance.LBT_PYTHON), str(radiance.WORKER), "--check"], capture_output=True, text=True,
                       env=radiance._env(), timeout=120)
    assert p.returncode == 0, p.stderr
    info = json.loads(p.stdout.strip().splitlines()[-1])
    assert info["radiance_bin"].lower().startswith(str(radiance.RADIANCE).lower())


def test_smoke_module_check(radiance_available):
    p = subprocess.run([sys.executable, "-m", "projectbuilder.radiance"], capture_output=True, text=True,
                       timeout=120, cwd=str(radiance.ROOT))
    assert p.returncode == 0 and "radiance_bin" in p.stdout, p.stdout + p.stderr


def test_smoke_worker_usage_without_args(radiance_available):
    p = subprocess.run([str(radiance.LBT_PYTHON), str(radiance.WORKER)], capture_output=True, text=True,
                       timeout=120)
    assert p.returncode != 0 and "job.json" in p.stderr
