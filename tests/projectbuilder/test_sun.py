"""projectbuilder.sun and step 4: sun path, PVGIS yield (fake get), clear-sky fallback, per-surface rows."""

import json
import os
from pathlib import Path

import httpx
import pytest

from projectbuilder import sun
from projectbuilder.project import Project
from projectbuilder.steps import SPECS, StepContext
from projectbuilder.steps import sun as ss
from test_surfaces import house

AMD = (23.0, 72.6, "Asia/Kolkata")


@pytest.fixture(autouse=True)
def no_radiance(monkeypatch):
    """These tests cover the PVGIS path; test_radiance.py covers the shaded one."""
    monkeypatch.setattr(ss, "RADIANCE_OK", lambda: False)


@pytest.fixture(scope="module")
def path():
    return sun.sun_path(*AMD)


def test_june_noon_elevation_near_90_minus_lat_plus_23_4(path):
    top = max(p["el"] for p in path["days"]["Jun 21"])
    assert top == pytest.approx(90 - abs(23.0 - 23.44), abs=1.0)
    dec = max(p["el"] for p in path["days"]["Dec 21"])
    assert dec == pytest.approx(90 - 23.0 - 23.44, abs=1.0)


def test_only_positive_elevations(path):
    for curves in (path["days"], path["hours"]):
        for pts in curves.values():
            assert pts and all(p["el"] > 0 for p in pts)
    assert set(path["days"]) == {"Mar 21", "Jun 21", "Sep 21", "Dec 21"}


def test_points_have_iso_time_and_azimuth_from_north(path):
    p = max(path["days"]["Mar 21"], key=lambda q: q["el"])
    assert p["t"].startswith("2026-03-21T12") or p["t"].startswith("2026-03-21T13")
    assert 150 < p["az"] < 210                               # noon sun due south-ish
    morning = path["days"]["Mar 21"][0]
    assert 60 < morning["az"] < 120                           # rises in the east
    assert set(path["hours"]) >= {"09", "12", "15"} and "00" not in path["hours"]
    assert len(path["hours"]["12"]) == 12                     # 21st of each month


def pvgis_json(e_y=1600.0):
    return {"outputs": {"totals": {"fixed": {"E_y": e_y}},
                        "monthly": {"fixed": [{"month": m, "E_m": e_y / 12} for m in range(1, 13)]}}}


class FakeGet:
    def __init__(self, payload=None, exc=None):
        self.calls = []
        self.payload = payload or pvgis_json()
        self.exc = exc

    def __call__(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        if self.exc:
            raise self.exc
        return httpx.Response(200, json=self.payload, request=httpx.Request("GET", url))


def test_pvgis_aspect_conversion_and_parsing():
    get = FakeGet()
    out = sun.pvgis_yield(23.0, 72.6, 8.0, 90.0, 2.5, get=get)
    url, q = get.calls[0]
    assert url == sun.PVGIS_URL
    assert q["aspect"] == -90 and q["angle"] == 8.0 and q["peakpower"] == 2.5 and q["loss"] == 14.0
    assert q["outputformat"] == "json" and q["lat"] == 23.0 and q["lon"] == 72.6
    assert out == {"kwh_year": 1600.0, "monthly": [pytest.approx(1600 / 12)] * 12, "source": "PVGIS"}
    assert sun.pvgis_yield(23, 72.6, 8, 270, 1, get=get) and get.calls[-1][1]["aspect"] == 90
    sun.pvgis_yield(23, 72.6, 8, 10, 1, get=get)
    assert get.calls[-1][1]["aspect"] == -170


def test_pvgis_http_error_status_raises():
    def get(url, params=None, timeout=None):
        return httpx.Response(500, json={"message": "x"}, request=httpx.Request("GET", url))
    with pytest.raises(httpx.HTTPError):
        sun.pvgis_yield(23, 72.6, 8, 180, 1, get=get)


def test_clearsky_south_tilted_beats_north_facade():
    south = sun.clearsky_yield(23.0, 72.6, 8, 180, 1.0)
    north = sun.clearsky_yield(23.0, 72.6, 90, 0, 1.0)
    assert south["source"] == "clear-sky estimate" and len(south["monthly"]) == 12
    assert 1400 < south["kwh_year"] < 2600
    assert north["kwh_year"] < 0.5 * south["kwh_year"]
    assert sum(south["monthly"]) == pytest.approx(south["kwh_year"], rel=1e-6)
    assert sun.clearsky_yield(23.0, 72.6, 8, 180, 2.0)["kwh_year"] == pytest.approx(2 * south["kwh_year"])


def panel(pid, surface, kind="roof_tiles", watt=100, tilt=8.0, az=180.0):
    return {"id": pid, "kind": kind, "surface": surface, "watt": watt, "tilt_deg": tilt, "azimuth_deg": az,
            "area_m2": 0.5}


def test_yields_group_by_surface_kind_and_orientation(tmp_path):
    get = FakeGet()
    ps = [panel("a", "roof:R1"), panel("b", "roof:R1"), panel("c", "wall:0", "fins", 60, 90, 180),
          panel("d", "wall:0", "spandrel", 120, 90, 180)]
    rows = sun.yields_per_surface(ps, [], 23.0, 72.6, tmp_path / "cache.json", get=get)
    by = {(r["surface"], r["kind"]): r for r in rows}
    r1 = by[("roof:R1", "roof_tiles")]
    assert r1["kwp"] == pytest.approx(0.2) and r1["kwh_year"] == pytest.approx(0.2 * 1600)
    assert r1["kwh_per_kwp"] == pytest.approx(1600) and r1["source"] == "PVGIS" and r1["panels"] == 2
    assert r1["monthly"][0] == pytest.approx(0.2 * 1600 / 12, abs=0.01)
    assert ("wall:0", "fins") in by and ("wall:0", "spandrel") in by
    assert all(c[1]["peakpower"] == 1.0 for c in get.calls)     # asked per 1 kWp, scaled locally


def test_pvgis_error_falls_back_to_clearsky_with_source_label(tmp_path):
    get = FakeGet(exc=httpx.ConnectError("offline"))
    rows = sun.yields_per_surface([panel("a", "roof:R1")], [], 23.0, 72.6, tmp_path / "c.json", get=get)
    assert rows[0]["source"] == "clear-sky estimate" and rows[0]["kwh_year"] > 0
    assert json.loads((tmp_path / "c.json").read_text()) == {}            # estimates are not cached


def test_bad_pvgis_payload_falls_back(tmp_path):
    get = FakeGet(payload={"outputs": {}})
    rows = sun.yields_per_surface([panel("a", "roof:R1")], [], 23.0, 72.6, tmp_path / "c.json", get=get)
    assert rows[0]["source"] == "clear-sky estimate"


def test_yields_cache_avoids_second_call(tmp_path):
    get = FakeGet()
    cache = tmp_path / "c.json"
    sun.yields_per_surface([panel("a", "roof:R1")], [], 23.0, 72.6, cache, get=get)
    sun.yields_per_surface([panel("a", "roof:R2")], [], 23.001, 72.6, cache, get=get)
    assert len(get.calls) == 1
    sun.yields_per_surface([panel("a", "roof:R2", tilt=20)], [], 23.0, 72.6, cache, get=get)
    assert len(get.calls) == 2


# ---------- step 4 ----------

def _ctx(tmp_path, panels=None, params=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    dwg = tmp_path / "plan.dxf"
    dwg.write_text("0\nEOF\n")
    p = Project.create(tmp_path / "projects", "s1", dwg, "test house")
    (p.step_dir("drawing") / "model.json").write_text(json.dumps(house()))
    if panels is not None:
        (p.step_dir("bipv") / "panels.json").write_text(json.dumps(panels))
        (p.step_dir("bipv") / "model.glb").write_bytes(b"glb")
    p.params.update(params or {})
    return StepContext(project=p)


def _tools(ctx):
    return {t.name: t for t in SPECS["sun"].tools(ctx)}


def test_spec_registered_with_tools(tmp_path):
    assert set(_tools(_ctx(tmp_path))) == {"set_site", "compute_sun_path", "compute_yields"}


@pytest.mark.parametrize("bad", [{"lat": 95, "lon": 72.6, "tz": "Asia/Kolkata"},
                                 {"lat": 23, "lon": 181, "tz": "Asia/Kolkata"},
                                 {"lat": 23, "lon": 72.6, "tz": "Mars/Base"}])
def test_set_site_range_checked(tmp_path, bad):
    ctx = _ctx(tmp_path)
    with pytest.raises(ValueError):
        _tools(ctx)["set_site"].fn(bad)
    assert "site" not in ctx.project.params


def test_set_site_saves_param(tmp_path):
    ctx = _ctx(tmp_path)
    _tools(ctx)["set_site"].fn({"lat": 23.0, "lon": 72.6, "tz": "Asia/Kolkata"})
    assert ctx.project.params["site"] == {"lat": 23.0, "lon": 72.6, "tz": "Asia/Kolkata"}


def test_tools_need_site(tmp_path):
    ctx = _ctx(tmp_path, panels=[panel("a", "roof:R1")])
    with pytest.raises(ValueError, match="set_site"):
        _tools(ctx)["compute_sun_path"].fn({})


def test_compute_sun_path_writes_json(tmp_path):
    ctx = _ctx(tmp_path, params={"site": {"lat": 23.0, "lon": 72.6, "tz": "Asia/Kolkata"}})
    out = _tools(ctx)["compute_sun_path"].fn({})
    assert out["days"] == 4 and (ctx.project.step_dir("sun") / "sunpath.json").is_file()


def test_compute_yields_writes_rows(tmp_path, monkeypatch):
    get = FakeGet()
    monkeypatch.setattr(ss, "GET", get)
    ctx = _ctx(tmp_path, panels=[panel("a", "roof:R1"), panel("b", "wall:0", "facade", 120, 90, 180)],
               params={"site": {"lat": 23.0, "lon": 72.6, "tz": "Asia/Kolkata"}})
    out = _tools(ctx)["compute_yields"].fn({})
    assert out["kwh_year"] == pytest.approx(0.22 * 1600) and out["rows"] == 2
    rows = json.loads((ctx.project.step_dir("sun") / "yields.json").read_text())
    assert {r["surface"] for r in rows} == {"roof:R1", "wall:0"}


def _full(tmp_path, monkeypatch, panels):
    monkeypatch.setattr(ss, "GET", FakeGet())
    ctx = _ctx(tmp_path, panels=panels, params={"site": {"lat": 23.0, "lon": 72.6, "tz": "Asia/Kolkata"}})
    t = _tools(ctx)
    t["compute_sun_path"].fn({})
    t["compute_yields"].fn({})
    return ctx


def test_check_clean_and_missing(tmp_path, monkeypatch):
    ctx = _full(tmp_path, monkeypatch, [panel("a", "roof:R1")])
    assert ss.check(ctx) == []
    ctx2 = _ctx(tmp_path / "b", panels=[panel("a", "roof:R1")])
    probs = ss.check(ctx2)
    assert any("site" in p for p in probs) and any("compute_yields" in p for p in probs)
    assert any("compute_sun_path" in p for p in probs)


def test_check_flags_surface_without_row(tmp_path, monkeypatch):
    ctx = _full(tmp_path, monkeypatch, [panel("a", "roof:R1")])
    (ctx.project.step_dir("bipv") / "panels.json").write_text(json.dumps([panel("a", "roof:R1"),
                                                                           panel("b", "wall:0")]))
    assert any("wall:0" in p for p in ss.check(ctx))


def test_gate_lists_weakest_first_and_says_unshaded(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "GET", lambda url, params=None, timeout=None: httpx.Response(
        200, json=pvgis_json(1600 if params["angle"] < 45 else 700), request=httpx.Request("GET", url)))
    ctx = _ctx(tmp_path, panels=[panel("a", "roof:R1"), panel("b", "wall:0", "facade", 120, 90, 180)],
               params={"site": {"lat": 23.0, "lon": 72.6, "tz": "Asia/Kolkata"}})
    t = _tools(ctx)
    t["compute_sun_path"].fn({})
    t["compute_yields"].fn({})
    g = ss.gate(ctx)
    surf = next(x for x in g["tables"] if x["title"].startswith("Per surface"))
    assert [r[0] for r in surf["rows"]] == ["wall:0", "roof:R1"]
    month = next(x for x in g["tables"] if x["title"].startswith("Monthly"))
    assert len(month["rows"]) == 12
    assert any("unshaded" in n for n in g["notes"])
    assert g["glb"] == "bipv/model.glb" and g["sunpath"] == "sun/sunpath.json" and g["yields"] == "sun/yields.json"
    assert g["metrics"]["kwh_year"] == pytest.approx(0.1 * 1600 + 0.12 * 700)


def test_gate_notes_clear_sky_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "GET", FakeGet(exc=httpx.ConnectError("offline")))
    ctx = _ctx(tmp_path, panels=[panel("a", "roof:R1")],
               params={"site": {"lat": 23.0, "lon": 72.6, "tz": "Asia/Kolkata"}})
    _tools(ctx)["compute_yields"].fn({})
    assert any("clear-sky" in n for n in ss.gate(ctx)["notes"])


def test_brief():
    b = SPECS["sun"].brief()
    for w in ("set_site", "ask_human", "unshaded", "clear-sky"):
        assert w in b
    assert "—" not in b


@pytest.fixture
def pvgis_online():
    if os.environ.get("PB_LIVE") != "1":
        pytest.skip("live PVGIS test needs PB_LIVE=1")
    try:
        httpx.get(sun.PVGIS_URL, timeout=10)
    except httpx.HTTPError:
        pytest.skip("PVGIS not reachable")


def test_live_pvgis_one_surface(pvgis_online):
    out = sun.pvgis_yield(23.0, 72.6, 8.0, 180.0, 1.0)
    assert out["source"] == "PVGIS" and 1200 <= out["kwh_year"] <= 2000


def test_pvgis_months_in_calendar_order():
    payload = {"outputs": {"totals": {"fixed": {"E_y": 780.0}},
                           "monthly": {"fixed": [{"month": m, "E_m": m * 10.0} for m in (12, 3, 1, 2, 4, 5, 6, 7,
                                                                                         8, 9, 10, 11)]}}}
    out = sun.pvgis_yield(23, 72.6, 8, 180, 1, get=FakeGet(payload))
    assert out["monthly"] == [m * 10.0 for m in range(1, 13)]


def test_gate_monthly_table_sums_rows(tmp_path, monkeypatch):
    ctx = _full(tmp_path, monkeypatch, [panel("a", "roof:R1"), panel("b", "roof:R1")])
    month = next(x for x in ss.gate(ctx)["tables"] if x["title"].startswith("Monthly"))
    assert month["rows"][0] == ["Jan", pytest.approx(0.2 * 1600 / 12, abs=0.1)]


def test_gate_has_a_monthly_bar_chart_matching_the_table(tmp_path, monkeypatch):
    ctx = _full(tmp_path, monkeypatch, [panel("a", "roof:R1"), panel("b", "roof:R1")])
    g = ss.gate(ctx)
    month = next(x for x in g["tables"] if x["title"].startswith("Monthly"))
    (chart,) = g["charts"]
    assert chart["type"] == "bar" and chart["unit"] == "kWh" and chart["title"] == "Monthly kWh (all surfaces)"
    assert chart["labels"] == [r[0] for r in month["rows"]] and chart["values"] == [r[1] for r in month["rows"]]


def test_gate_without_yields_has_no_chart(tmp_path):
    ctx = _ctx(tmp_path, panels=[panel("a", "roof:R1")], params={})
    assert ss.gate(ctx)["charts"] == []


# ---------- building-integrated mounting ----------

def test_pvgis_asks_for_building_mounting_and_horizon():
    get = FakeGet()
    sun.pvgis_yield(23.0, 72.6, 90.0, 180.0, 1.0, get=get)
    q = get.calls[0][1]
    assert q["mountingplace"] == "building" and q["usehorizon"] == 1


def test_cache_entries_from_another_mounting_are_not_reused(tmp_path):
    cache = tmp_path / "c.json"
    old_key = "23.0,72.6,8.0,180.0"                                  # pre-mounting key, free-standing yield
    cache.write_text(json.dumps({old_key: {"kwh_year": 9999.0, "monthly": [1.0] * 12, "source": "PVGIS"},
                                 old_key + ",free": {"kwh_year": 9999.0, "monthly": [1.0] * 12,
                                                     "source": "PVGIS"}}))
    get = FakeGet()
    rows = sun.yields_per_surface([panel("a", "roof:R1")], [], 23.0, 72.6, cache, get=get)
    assert len(get.calls) == 1 and rows[0]["kwh_per_kwp"] == pytest.approx(1600)
    assert old_key + ",building" in json.loads(cache.read_text())


def test_live_building_mounting_yields_less_than_free(pvgis_online, monkeypatch):
    building = sun.pvgis_yield(23.0, 72.6, 8.0, 180.0, 1.0)
    monkeypatch.setattr(sun, "MOUNTING", "free")
    free = sun.pvgis_yield(23.0, 72.6, 8.0, 180.0, 1.0)
    assert building["kwh_year"] < free["kwh_year"]
