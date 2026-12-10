"""Step 2 (3D model): Revit build, readback, verify and exports, with a fake RevitRunner."""

import json
from pathlib import Path

import pytest

from projectbuilder.project import Project
from projectbuilder.revit_job import RevitRunError
from projectbuilder.steps import SPECS, StepContext
from projectbuilder.steps import model as mo

ROOT = Path(__file__).resolve().parents[2]
MAITRI_MODEL = ROOT / "data" / "clean" / "maitri_model.json"


class FakeRevit:
    """Plays maitri_revit.py / maitri_readback.py: writes what the script would write."""

    def __init__(self, readback=None, build=None, fail=None):
        self.calls = []
        self.readback = readback
        self.build = build
        self.fail = fail

    def run(self, script, globals_, result_json, timeout=1200):
        self.calls.append((Path(script).name, dict(globals_), Path(result_json)))
        if self.fail:
            raise RevitRunError(self.fail)
        if Path(script).name == "maitri_revit.py":
            Path(globals_["RVT"]).write_bytes(b"rvt")
            data = self.build or {"setup": {}, "walls": {"n": 2}, "counts": {"walls": 2, "roofs": 1, "floors": 1},
                                  "done": True}
        else:
            data = {**(self.readback or {}), "done": True}
        Path(result_json).write_text(json.dumps(data))
        return data


def small_model():
    return {
        "units": "mm", "origin_in_drawing": [0, 0],
        "levels": {"EGL": 0.0, "Slab top": 275.0, "Lintel": 2825.0, "Roof eave": 3900.0},
        "walls": [{"kind": "wall", "thickness": 200, "start": [0, 0], "end": [5000, 0], "base": 0.0, "top": 3000.0,
                   "attach_roof": None, "outside": "right"}],
        "roofs": [{"id": "R1", "outline": [[0, 0], [6000, 0], [6000, 4000], [0, 4000]], "pitch_deg": 8.0,
                   "eave_edge": 0, "eave_mm": 3900.0, "thickness": 150.0}],
        "floors": [{"id": "F-R1", "top": 275.0, "outline": [[0, 0], [5000, 0], [5000, 3000], [0, 3000]]}],
    }


def good_readback(model):
    w = model["walls"][0]
    return {"walls": [{"start": w["start"], "end": w["end"], "width": w["thickness"], "type": "Wall 200",
                       "base": 0.0, "height": 3000.0, "attached": 0, "bb_top": 3000.0}],
            "floors": [{"pts": model["floors"][0]["outline"], "top": 275.0, "thick": 150.0}],
            "roofs": [{"pts": model["roofs"][0]["outline"], "slopes_deg": [8.0], "offset": 3900.0, "thick": 150.0,
                       "zmin": 3900, "zmax": 4600}],
            "link": [{"linked": True, "origin": [0, 0]}]}


def _ctx(tmp_path, revit, model=None, params=None):
    dwg = tmp_path / "plan.dxf"
    dwg.write_text("0\nEOF\n")
    p = Project.create(tmp_path / "projects", "m1", dwg, "test house")
    (p.step_dir("drawing") / "model.json").write_text(json.dumps(model or small_model()))
    p.params.update(params or {})
    return StepContext(project=p, revit=revit)


def _tools(ctx):
    return {t.name: t for t in SPECS["model"].tools(ctx)}


def test_spec_registered_with_tools(tmp_path):
    assert set(_tools(_ctx(tmp_path, FakeRevit()))) == {"build_revit", "readback_revit", "verify_revit",
                                                         "export_3d"}


def test_build_revit_passes_absolute_paths_and_clad(tmp_path):
    rv = FakeRevit()
    ctx = _ctx(tmp_path, rv, params={"clad": {"name": "stone", "thickness": 25}})
    out = _tools(ctx)["build_revit"].fn({})
    name, g, res = rv.calls[0]
    d = ctx.project.step_dir("model")
    assert name == "maitri_revit.py"
    assert g["MODEL"] == str(ctx.project.step_dir("drawing") / "model.json")
    assert g["RVT"] == str(d / "model.rvt") and g["RESULT"] == str(d / "build.json") and res == d / "build.json"
    assert g["CHECKS"] == str(d) and g["DWG"] == str(ctx.project.input_dwg())
    assert g["CLAD"] == {"name": "stone", "thickness": 25}
    assert all(Path(g[k]).is_absolute() for k in ("MODEL", "RVT", "RESULT", "CHECKS", "DWG"))
    assert out["failed_steps"] == [] and out["counts"]["walls"] == 2


def test_build_revit_without_clad_param_sends_none(tmp_path):
    rv = FakeRevit()
    ctx = _ctx(tmp_path, rv)
    _tools(ctx)["build_revit"].fn({})
    assert rv.calls[0][1]["CLAD"] is None


def test_build_revit_reports_failed_steps(tmp_path):
    rv = FakeRevit(build={"setup": {}, "roofs": "ERROR Traceback ... boom", "done": True})
    ctx = _ctx(tmp_path, rv)
    out = _tools(ctx)["build_revit"].fn({})
    assert out["failed_steps"] == [{"step": "roofs", "error": "ERROR Traceback ... boom"}]


def test_build_revit_without_revit_raises_readable(tmp_path):
    ctx = _ctx(tmp_path, None)
    with pytest.raises(RuntimeError, match="Revit is not available"):
        _tools(ctx)["build_revit"].fn({})


def test_readback_reads_the_step_rvt(tmp_path):
    rv = FakeRevit(readback=good_readback(small_model()))
    ctx = _ctx(tmp_path, rv)
    t = _tools(ctx)
    t["build_revit"].fn({})
    out = t["readback_revit"].fn({})
    name, g, res = rv.calls[1]
    d = ctx.project.step_dir("model")
    assert name == "maitri_readback.py" and g == {"RVT": str(d / "model.rvt"), "OUT": str(d / "readback.json")}
    assert out == {"walls": 1, "floors": 1, "roofs": 1, "shapes": 0, "linked": True}


def test_readback_before_build_raises(tmp_path):
    ctx = _ctx(tmp_path, FakeRevit())
    with pytest.raises(FileNotFoundError, match="build_revit"):
        _tools(ctx)["readback_revit"].fn({})


def test_verify_revit_writes_report(tmp_path):
    rv = FakeRevit(readback=good_readback(small_model()))
    ctx = _ctx(tmp_path, rv)
    t = _tools(ctx)
    t["build_revit"].fn({})
    t["readback_revit"].fn({})
    out = t["verify_revit"].fn({})
    assert out["problems"] == []
    assert json.loads((ctx.project.step_dir("model") / "revit_check.json").read_text())["problems"] == []


def test_verify_uses_clad_thickness(tmp_path):
    rb = good_readback(small_model())
    rb["walls"][0].update(type="Wall 200 + cladding", width=230.0)
    rv = FakeRevit(readback=rb)
    ctx = _ctx(tmp_path, rv, params={"clad": {"name": "stone", "thickness": 30}})
    t = _tools(ctx)
    t["build_revit"].fn({})
    t["readback_revit"].fn({})
    assert t["verify_revit"].fn({})["problems"] == []


def test_export_3d_writes_glb_obj_dae(tmp_path):
    ctx = _ctx(tmp_path, None)
    out = _tools(ctx)["export_3d"].fn({})
    d = ctx.project.step_dir("model")
    assert {Path(v).name for v in out["files"].values()} == {"model.glb", "model.obj", "model.dae"}
    assert (d / "model.glb").is_file()


def _full_run(ctx):
    t = _tools(ctx)
    for name in ("build_revit", "readback_revit", "verify_revit", "export_3d"):
        t[name].fn({})


def test_model_check_passes_on_clean_run(tmp_path):
    ctx = _ctx(tmp_path, FakeRevit(readback=good_readback(small_model())))
    _full_run(ctx)
    assert mo.check(ctx) == []


def test_model_check_fails_on_readback_problems(tmp_path):
    rb = good_readback(small_model())
    rb["walls"] = []
    ctx = _ctx(tmp_path, FakeRevit(readback=rb))
    _full_run(ctx)
    probs = mo.check(ctx)
    assert any("walls: model 1, Revit 0" in p for p in probs)


def test_model_check_fails_on_failed_build_step(tmp_path):
    rv = FakeRevit(readback=good_readback(small_model()),
                   build={"roofs": "ERROR boom", "done": True})
    ctx = _ctx(tmp_path, rv)
    _full_run(ctx)
    assert any("roofs" in p and "failed" in p for p in mo.check(ctx))


def test_model_check_needs_rvt_and_glb(tmp_path):
    ctx = _ctx(tmp_path, FakeRevit())
    probs = mo.check(ctx)
    assert any("model.rvt" in p for p in probs) and any("model.glb" in p for p in probs)


def test_model_check_without_revit_needs_only_exports(tmp_path):
    ctx = _ctx(tmp_path, None)
    _tools(ctx)["export_3d"].fn({})
    assert mo.check(ctx) == []


def test_model_check_stale_readback_is_a_problem(tmp_path):
    import os
    import time
    ctx = _ctx(tmp_path, FakeRevit(readback=good_readback(small_model())))
    _full_run(ctx)
    d = ctx.project.step_dir("model")
    old = time.time() - 600
    os.utime(d / "revit_check.json", (old, old))
    assert any("verify_revit" in p for p in mo.check(ctx))


def test_gate_shows_counts_pngs_and_glb(tmp_path):
    ctx = _ctx(tmp_path, FakeRevit(readback=good_readback(small_model())))
    _full_run(ctx)
    d = ctx.project.step_dir("model")
    (d / "Maitri 3D SE.png").write_bytes(b"png")
    g = mo.gate(ctx)
    assert g["glb"] == "model/model.glb"
    assert g["images"] == ["model/Maitri 3D SE.png"]
    assert g["metrics"]["revit"] == {"walls": 2, "roofs": 1, "floors": 1}
    assert g["metrics"]["readback_problems"] == 0
    assert any("model.dae" in n for n in g["notes"])


def test_gate_without_revit_says_so(tmp_path):
    ctx = _ctx(tmp_path, None)
    _tools(ctx)["export_3d"].fn({})
    g = mo.gate(ctx)
    assert any("Revit is not available" in n for n in g["notes"])


def test_brief_order_and_limits():
    b = SPECS["model"].brief()
    for w in ("build_revit", "readback_revit", "verify_revit", "export_3d", "twice", "fix agent"):
        assert w in b
    assert "—" not in b


def test_maitri_readback_reads_globals_first():
    src = (ROOT / "dynamo" / "maitri_readback.py").read_text(encoding="utf-8")
    assert 'g.get("RVT"' in src and 'g.get("OUT"' in src and 'res["done"] = True' in src


def test_maitri_revit_png_folder_is_a_global():
    src = (ROOT / "dynamo" / "maitri_revit.py").read_text(encoding="utf-8")
    assert 'CHECKS = g.get("CHECKS"' in src


@pytest.fixture
def revit_run_allowed(revit_available):
    """A real Revit build takes about 5 minutes and Revit runs one job at a time, so it runs only on request."""
    import os
    if os.environ.get("PB_REVIT") != "1":
        pytest.skip("real Revit runs need PB_REVIT=1 (about 5 minutes)")
    return revit_available


def test_build_and_readback_maitri_in_revit(tmp_path, revit_run_allowed):
    from projectbuilder.revit_job import RevitRunner
    dwg = ROOT / "data" / "261017_Maitri_Architectural Drawings.dwg"
    if not dwg.exists() or not (ROOT / "revit" / "BIPV sample.rvt").exists():
        pytest.skip("Maitri DWG or revit/BIPV sample.rvt missing")
    p = Project.create(tmp_path / "projects", "maitri-it", dwg, "Maitri house")
    model = json.loads(MAITRI_MODEL.read_text())
    (p.step_dir("drawing") / "model.json").write_text(json.dumps(model))
    p.params["clad"] = {"name": "stone cladding", "thickness": 20.0}
    ctx = StepContext(project=p, revit=RevitRunner(ROOT))
    t = _tools(ctx)
    built = t["build_revit"].fn({})
    assert built["failed_steps"] == []
    rb = t["readback_revit"].fn({})
    assert rb["walls"] == len(model["walls"]) == 137 and rb["roofs"] == 4 and rb["linked"]
    assert t["verify_revit"].fn({})["problems"] == []
    t["export_3d"].fn({})
    assert mo.check(ctx) == []


def test_readback_error_in_revit_raises_readable(tmp_path):
    rv = FakeRevit(readback={"error": "Traceback: cannot open file"})
    ctx = _ctx(tmp_path, rv)
    t = _tools(ctx)
    t["build_revit"].fn({})
    with pytest.raises(RuntimeError, match="(?s)readback failed in Revit.*cannot open"):
        t["readback_revit"].fn({})


def test_revit_script_makes_shapes_from_meshes_json():
    src = (ROOT / "dynamo" / "maitri_revit.py").read_text(encoding="utf-8")
    assert 'MESHES = g.get("MESHES")' in src and 'step("shapes"' in src and "DirectShape.CreateElement" in src
    rb = (ROOT / "dynamo" / "maitri_readback.py").read_text(encoding="utf-8")
    assert 'res["shapes"].append' in rb


def test_revit_scripts_never_build_a_net_list_from_a_python_list():
    # Revit's CPython 3 engine has no List[T](python_list) overload: every Yugee pane failed with
    # "No method matches given arguments for List`1..ctor". Make the list empty and Add each item.
    import re
    for name in ("maitri_revit.py", "maitri_readback.py"):
        src = (ROOT / "dynamo" / name).read_text(encoding="utf-8")
        assert not re.search(r"List\[[^\]]+\]\(\s*[^)\s]", src), name


def test_revit_script_names_shapes_with_set_name():
    src = (ROOT / "dynamo" / "maitri_revit.py").read_text(encoding="utf-8")
    assert "ds.SetName(" in src
