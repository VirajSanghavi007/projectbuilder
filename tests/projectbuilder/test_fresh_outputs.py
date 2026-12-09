"""Final review #4 and #5: a re-run must never pass its check on an earlier run's files.

#4: a Revit run that fails (or silently does nothing) removes the step's old Revit outputs first and leaves
revit_error.json with the message and the pyRevit log path; check lists it, so the gate shows it.
#5: every step's output must be newer than the step before it wrote (model.json -> model.glb/.rvt,
panels.json -> yields.json -> costing.xlsx)."""

import json
import os
from pathlib import Path

import pytest

import test_step_bipv as tb
import test_step_model as tm
from projectbuilder.project import Project
from projectbuilder.revit_job import RevitRunError
from projectbuilder.steps import StepContext
from projectbuilder.steps import bipv as bs
from projectbuilder.steps import costing as cs
from projectbuilder.steps import model as mo
from projectbuilder.steps import sun as su

LOG = Path("C:/pyrevit/logs/run-17.log")


class NoOpRevit:
    """pyRevit that writes nothing: RevitRunner raises like this when the result JSON is missing."""
    def __init__(self):
        self.calls = 0

    def run(self, script, g, result_json, timeout=1200):
        self.calls += 1
        raise RevitRunError(f"the Revit script did not write {Path(result_json).name}", LOG)


def age(p: Path, seconds: float) -> None:
    """Make p look older than now by seconds."""
    t = p.stat().st_mtime - seconds
    os.utime(p, (t, t))


# ---------- #4 step 2 ----------

def _good_model_run(tmp_path):
    model = tm.small_model()
    ctx = tm._ctx(tmp_path, tm.FakeRevit(readback=tm.good_readback(model)), model=model)
    t = tm._tools(ctx)
    for n in ("build_revit", "readback_revit", "verify_revit", "export_3d"):
        t[n].fn({})
    assert mo.check(ctx) == []
    return ctx


def test_a_failed_rebuild_removes_the_old_revit_outputs_and_check_shows_the_log(tmp_path):
    ctx = _good_model_run(tmp_path)
    d = ctx.project.step_dir("model")
    ctx.revit = NoOpRevit()
    with pytest.raises(RevitRunError):
        mo.build_revit(ctx)
    for n in ("model.rvt", "build.json", "readback.json", "revit_check.json"):
        assert not (d / n).exists(), n
    err = json.loads((d / "revit_error.json").read_text())
    assert err["tool"] == "build_revit" and "did not write build.json" in err["error"] and err["log"] == str(LOG)
    problems = mo.check(ctx)
    assert any("Revit run failed" in p and str(LOG) in p for p in problems), problems
    assert any("pyRevit log" in n and str(LOG) in n for n in mo.gate(ctx)["notes"])


def test_a_failed_readback_is_recorded_and_a_good_run_clears_it(tmp_path):
    ctx = _good_model_run(tmp_path)
    d = ctx.project.step_dir("model")
    good = ctx.revit
    ctx.revit = NoOpRevit()
    with pytest.raises(RevitRunError):
        mo.readback_revit(ctx)
    assert not (d / "readback.json").exists() and not (d / "revit_check.json").exists()
    assert (d / "model.rvt").exists()                                 # the build itself still stands
    assert json.loads((d / "revit_error.json").read_text())["tool"] == "readback_revit"
    ctx.revit = good
    t = tm._tools(ctx)
    for n in ("build_revit", "readback_revit", "verify_revit"):
        t[n].fn({})
    assert not (d / "revit_error.json").exists() and mo.check(ctx) == []


# ---------- #4 step 3 ----------

def test_a_failed_bipv_revit_run_removes_bipv_rvt_and_check_shows_it(tmp_path):
    ctx = tb._ctx(tmp_path, revit=tb.FakeRevit(), comps=tb.tiles())
    tb._run(ctx)
    assert bs.check(ctx) == []
    d = ctx.project.step_dir("bipv")
    ctx.revit = NoOpRevit()
    with pytest.raises(RevitRunError):
        bs.apply_revit(ctx)
    assert not (d / "bipv.rvt").exists() and not (d / "revit.json").exists()
    problems = bs.check(ctx)
    assert any("Revit run failed" in p and str(LOG) in p for p in problems), problems
    assert f"pyRevit log: {LOG}" in bs.gate(ctx)["notes"]
    ctx.revit = tb.FakeRevit()
    bs.apply_revit(ctx)
    assert not (d / "revit_error.json").exists() and bs.check(ctx) == []


# ---------- #5 freshness ----------

def test_model_outputs_older_than_step_1s_model_are_stale(tmp_path):
    ctx = _good_model_run(tmp_path)
    d = ctx.project.step_dir("model")
    for n in ("model.glb", "model.rvt", "build.json", "readback.json", "revit_check.json"):
        age(d / n, 60)
    problems = mo.check(ctx)
    assert any("model.glb is older than drawing/model.json" in p for p in problems), problems
    assert any("model.rvt is older than drawing/model.json" in p for p in problems), problems


def test_model_without_revit_stale_glb(tmp_path):
    ctx = tm._ctx(tmp_path, None)
    tm._tools(ctx)["export_3d"].fn({})
    assert mo.check(ctx) == []
    age(ctx.project.step_dir("model") / "model.glb", 60)
    assert mo.check(ctx) == ["model.glb is older than drawing/model.json: run export_3d again"]


def test_bipv_outputs_older_than_their_inputs_are_stale(tmp_path):
    ctx = tb._ctx(tmp_path, revit=None, comps=tb.tiles())
    tb._run(ctx)
    assert bs.check(ctx) == []
    d = ctx.project.step_dir("bipv")
    age(d / "model.glb", 60)
    assert bs.check(ctx) == ["model.glb is older than panels.json: run export_3d again"]
    tb._run(ctx)
    for n in ("panels.json", "import.json", "model.glb"):
        age(d / n, 60)
    assert "panels.json is older than drawing/model.json: run import_components again" in bs.check(ctx)


def _sun_costing_ctx(tmp_path):
    dwg = tmp_path / "plan.dxf"
    dwg.write_text("0\nEOF\n")
    p = Project.create(tmp_path / "projects", "s1", dwg, "x")
    p.params["site"] = {"lat": 23.0, "lon": 72.6, "tz": "Asia/Kolkata"}
    panels = [{"id": "T1", "kind": "roof_tiles", "surface": "R1", "watt": 100, "area_m2": 0.5, "tilt_deg": 8.0,
               "azimuth_deg": 180.0, "placeholder": False, "spec": {"name": "Tile", "price_key": "tile"}}]
    (p.step_dir("bipv") / "panels.json").write_text(json.dumps(panels))
    (p.step_dir("sun") / "sunpath.json").write_text("{}")
    (p.step_dir("sun") / "yields.json").write_text(json.dumps([{"surface": "R1", "kwh_year": 1.0,
                                                                "monthly": [0.1] * 12}]))
    return StepContext(project=p)


def test_yields_older_than_panels_are_stale(tmp_path):
    ctx = _sun_costing_ctx(tmp_path)
    assert su.check(ctx) == []
    age(ctx.project.step_dir("sun") / "yields.json", 60)
    assert su.check(ctx) == ["yields.json is older than bipv/panels.json: run compute_yields again"]


def test_costing_older_than_panels_or_yields_is_stale(tmp_path):
    ctx = _sun_costing_ctx(tmp_path)
    d = ctx.project.step_dir("costing")
    (d / "costing.xlsx").write_bytes(b"x")
    (d / "costing.json").write_text(json.dumps([{"count": 1}]))
    assert cs.check(ctx) == []
    for n in ("costing.xlsx", "costing.json"):
        age(d / n, 60)
    age(ctx.project.step_dir("bipv") / "panels.json", 120)
    assert cs.check(ctx) == ["costing.xlsx is older than sun/yields.json: run build_costing again"]
    age(ctx.project.step_dir("sun") / "yields.json", 120)
    os.utime(ctx.project.step_dir("bipv") / "panels.json")              # panels re-imported now
    assert cs.check(ctx) == ["costing.xlsx is older than bipv/panels.json: run build_costing again"]
