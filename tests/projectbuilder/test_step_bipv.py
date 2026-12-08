"""Step 3 (BIPV import): tools, check and gate, with a fake RevitRunner."""

import json
import os
import time
from pathlib import Path

import pytest

from projectbuilder.bipv import importer
from projectbuilder.project import Project
from projectbuilder.steps import SPECS, StepContext
from projectbuilder.steps import bipv as bs
from test_surfaces import house

ROOT = Path(__file__).resolve().parents[2]
SPEC = {"name": "Tile", "watt": 100, "thickness_mm": 9}


def tiles(n=3):
    return [{"id": f"T{i}", "type": "roof_tiles", "host": "R1",
             "outline": [[500 + i * 1300, 500], [1700 + i * 1300, 500], [1700 + i * 1300, 920], [500 + i * 1300, 920]],
             "spec": dict(SPEC)} for i in range(n)]


class FakeRevit:
    def __init__(self, in_model=None):
        self.calls = []
        self.in_model = in_model

    def run(self, script, g, result_json, timeout=1200):
        self.calls.append((Path(script).name, dict(g)))
        n = len(json.loads(Path(g["PANELS"]).read_text()))
        Path(g["RVT_OUT"]).write_bytes(b"rvt")
        data = {"placed": n, "removed": 0, "in_model": n if self.in_model is None else self.in_model,
                "errors": [], "done": True}
        Path(result_json).write_text(json.dumps(data))
        return data


def _ctx(tmp_path, revit=None, model=None, comps=None, params=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    dwg = tmp_path / "plan.dxf"
    dwg.write_text("0\nEOF\n")
    p = Project.create(tmp_path / "projects", "b1", dwg, "test house")
    (p.step_dir("drawing") / "model.json").write_text(json.dumps(model or house()))
    (p.step_dir("model") / "model.rvt").write_bytes(b"rvt")
    if comps is not None:
        (p.root / "input" / "components.json").write_text(json.dumps(
            {"format": importer.FORMAT, "frame": "model", "components": comps}))
    p.params.update(params or {})
    return StepContext(project=p, revit=revit)


def _tools(ctx):
    return {t.name: t for t in SPECS["bipv"].tools(ctx)}


def test_spec_registered_with_tools(tmp_path):
    assert set(_tools(_ctx(tmp_path))) == {"list_surfaces", "list_inputs", "import_components", "set_components",
                                           "apply_revit", "export_3d"}


def test_list_surfaces_counts_per_kind(tmp_path):
    out = _tools(_ctx(tmp_path))["list_surfaces"].fn({})
    kinds = {r["kind"]: r for r in out}
    assert kinds["roof"]["count"] == 1 and kinds["wall"]["count"] == 2 and kinds["slab"]["count"] == 1
    assert kinds["roof"]["surfaces"][0]["tilt"] == pytest.approx(8.0)


def test_list_inputs_shows_json_files(tmp_path):
    ctx = _ctx(tmp_path, comps=tiles())
    assert _tools(ctx)["list_inputs"].fn({}) == {"json_files": ["components.json"]}


def test_import_writes_panels_and_report(tmp_path):
    comps = tiles() + [{"id": "X", "type": "roof_tiles", "host": "R7", "outline": tiles(1)[0]["outline"],
                        "spec": dict(SPEC)}]
    ctx = _ctx(tmp_path, comps=comps)
    out = _tools(ctx)["import_components"].fn({"file": "components.json"})
    d = ctx.project.step_dir("bipv")
    assert out["counts"] == {"roof_tiles": 3} and out["rejected"][0]["id"] == "X"
    assert len(json.loads((d / "panels.json").read_text())) == 3
    rep = json.loads((d / "import.json").read_text())
    assert rep["file"] == "components.json" and len(rep["rejected"]) == 1


def test_import_uses_project_components_and_north(tmp_path):
    comps = tiles(1) + [{"id": "FL", "type": "floor", "outline": [[100, 100], [700, 100], [700, 700], [100, 700]],
                         "spec": dict(SPEC)}]
    ctx = _ctx(tmp_path, comps=comps, params={"components": ["floor"], "north_deg": 90.0})
    out = _tools(ctx)["import_components"].fn({"file": "components.json"})
    assert out["counts"] == {"floor": 1} and any("roof_tiles" in n for n in out["notes"])
    ctx2 = _ctx(tmp_path / "b", comps=tiles(1), params={"north_deg": 90.0})
    _tools(ctx2)["import_components"].fn({"file": "components.json"})
    p = json.loads((ctx2.project.step_dir("bipv") / "panels.json").read_text())[0]
    assert p["azimuth_deg"] == pytest.approx(270.0)


@pytest.mark.parametrize("name", ["../state.json", "sub/x.json", "missing.json", "prompt.md"])
def test_import_file_must_be_a_json_in_input(tmp_path, name):
    ctx = _ctx(tmp_path, comps=tiles())
    with pytest.raises((ValueError, FileNotFoundError), match=r"\.json file|input folder|not found"):
        _tools(ctx)["import_components"].fn({"file": name})


def test_set_components_rejects_kind_without_host(tmp_path):
    m = house()
    m["roofs"] = []
    ctx = _ctx(tmp_path, model=m)
    out = _tools(ctx)["set_components"].fn({"kinds": ["roof_tiles", "facade", "solar_paint"]})
    assert out["accepted"] == ["facade"]
    assert "no roof" in out["rejected"]["roof_tiles"] and "unknown" in out["rejected"]["solar_paint"]
    assert ctx.project.params["components"] == ["facade"]


def test_apply_revit_passes_paths(tmp_path):
    rv = FakeRevit()
    ctx = _ctx(tmp_path, revit=rv, comps=tiles())
    t = _tools(ctx)
    t["import_components"].fn({"file": "components.json"})
    out = t["apply_revit"].fn({})
    name, g = rv.calls[0]
    d = ctx.project.step_dir("bipv")
    assert name == "components_revit.py"
    assert g == {"RVT_IN": str(ctx.project.step_dir("model") / "model.rvt"), "RVT_OUT": str(d / "bipv.rvt"),
                 "PANELS": str(d / "panels.json"), "RESULT": str(d / "revit.json")}
    assert out == {"placed": 3, "in_model": 3, "removed": 0, "errors": []}


def test_apply_revit_needs_import_and_step2_rvt(tmp_path):
    ctx = _ctx(tmp_path, revit=FakeRevit(), comps=tiles())
    with pytest.raises(FileNotFoundError, match="import_components"):
        _tools(ctx)["apply_revit"].fn({})
    (ctx.project.step_dir("model") / "model.rvt").unlink()
    _tools(ctx)["import_components"].fn({"file": "components.json"})
    with pytest.raises(FileNotFoundError, match="model.rvt"):
        _tools(ctx)["apply_revit"].fn({})


def test_apply_revit_without_revit_raises(tmp_path):
    ctx = _ctx(tmp_path, comps=tiles())
    _tools(ctx)["import_components"].fn({"file": "components.json"})
    with pytest.raises(RuntimeError, match="Revit is not available"):
        _tools(ctx)["apply_revit"].fn({})


def _run(ctx):
    t = _tools(ctx)
    t["import_components"].fn({"file": "components.json"})
    if ctx.revit is not None:
        t["apply_revit"].fn({})
    t["export_3d"].fn({})


def test_check_clean_run(tmp_path):
    ctx = _ctx(tmp_path, revit=FakeRevit(), comps=tiles())
    _run(ctx)
    assert bs.check(ctx) == []


def test_check_fails_when_revit_count_differs(tmp_path):
    ctx = _ctx(tmp_path, revit=FakeRevit(in_model=2), comps=tiles())
    _run(ctx)
    assert any("Revit has 2" in p and "3 panels" in p for p in bs.check(ctx))


def test_check_needs_panels_rvt_and_lists_rejected(tmp_path):
    ctx = _ctx(tmp_path, revit=FakeRevit(), comps=tiles())
    assert any("import_components" in p for p in bs.check(ctx))
    comps = [{"id": "X", "type": "roof_tiles", "host": "R7", "outline": tiles(1)[0]["outline"], "spec": dict(SPEC)}]
    ctx = _ctx(tmp_path / "b", revit=FakeRevit(), comps=comps)
    _tools(ctx)["import_components"].fn({"file": "components.json"})
    probs = bs.check(ctx)
    assert any("no panels" in p for p in probs) and any("X rejected" in p for p in probs)
    assert any("bipv.rvt" in p for p in probs)


def test_check_stale_revit_after_reimport(tmp_path):
    ctx = _ctx(tmp_path, revit=FakeRevit(), comps=tiles())
    _run(ctx)
    d = ctx.project.step_dir("bipv")
    old = time.time() - 600
    os.utime(d / "revit.json", (old, old))
    assert any("apply_revit" in p for p in bs.check(ctx))


def test_check_without_revit_needs_only_panels_and_glb(tmp_path):
    ctx = _ctx(tmp_path, comps=tiles())
    _run(ctx)
    assert bs.check(ctx) == []


def test_gate_table_sums_kwp(tmp_path):
    comps = tiles(3) + [dict(tiles(1)[0], id="P", spec={**SPEC, "watt": 250, "placeholder": True},
                             outline=[[500, 2000], [1700, 2000], [1700, 2420], [500, 2420]])]
    ctx = _ctx(tmp_path, revit=FakeRevit(), comps=comps)
    _run(ctx)
    g = bs.gate(ctx)
    t = g["tables"][0]
    assert t["columns"][:4] == ["Kind", "Surface", "Panels", "Area (m2)"]
    rows = {(r[0], r[5]): r for r in t["rows"]}
    assert rows[("roof_tiles", False)][2] == 3 and rows[("roof_tiles", False)][4] == pytest.approx(0.3)
    assert rows[("roof_tiles", True)][4] == pytest.approx(0.25)
    assert g["metrics"]["kwp"] == pytest.approx(0.55) and g["metrics"]["panels"] == 4
    assert g["glb"] == "bipv/model.glb"
    assert any("placeholder" in n for n in g["notes"])


def test_gate_lists_rejected(tmp_path):
    comps = tiles(1) + [{"id": "X", "type": "roof_tiles", "host": "R7", "outline": tiles(1)[0]["outline"],
                         "spec": dict(SPEC)}]
    ctx = _ctx(tmp_path, comps=comps)
    _run(ctx)
    g = bs.gate(ctx)
    rej = next(t for t in g["tables"] if t["title"] == "Rejected components")
    assert rej["rows"][0][0] == "X" and "R7" in rej["rows"][0][2]


def test_export_includes_panels(tmp_path):
    ctx = _ctx(tmp_path, comps=tiles())
    _run(ctx)
    import trimesh
    sc = trimesh.load(ctx.project.step_dir("bipv") / "model.glb")
    assert sum(n.startswith("panel_") for n in sc.graph.nodes_geometry) == 3


def test_brief_says_import_only_and_never_invent():
    b = SPECS["bipv"].brief()
    for w in ("partner", "import_components", "never", "ask_human", "rejected"):
        assert w in b
    assert "—" not in b


@pytest.fixture
def revit_run_allowed(revit_available):
    if os.environ.get("PB_REVIT") != "1":
        pytest.skip("real Revit runs need PB_REVIT=1")
    return revit_available


def test_roof_tiles_into_maitri_rvt(tmp_path, revit_run_allowed):
    """R1 tiles laid by fit_tiles (standing in for the partner) into a Maitri .rvt from step 2."""
    from bipv_helpers import fitted_tiles
    from projectbuilder.revit_job import RevitRunner
    rvt = Path(os.environ.get("PB_MAITRI_RVT", ROOT / "revit" / "Maitri.rvt"))
    if not rvt.is_file():
        pytest.skip("no Maitri .rvt to add panels to (set PB_MAITRI_RVT)")
    model = json.loads((ROOT / "data" / "clean" / "maitri_model.json").read_text())
    comps = fitted_tiles(model, "R1")
    ctx = _ctx(tmp_path, revit=RevitRunner(ROOT), model=model, comps=comps)
    (ctx.project.step_dir("model") / "model.rvt").write_bytes(rvt.read_bytes())
    t = _tools(ctx)
    out = t["import_components"].fn({"file": "components.json"})
    assert out["counts"] == {"roof_tiles": len(comps)} == {"roof_tiles": 250} and out["rejected"] == []
    rv = t["apply_revit"].fn({})
    assert rv["in_model"] == rv["placed"] == 250 and rv["errors"] == []
    t["export_3d"].fn({})
    assert bs.check(ctx) == []


def test_check_without_export_asks_for_it(tmp_path):
    ctx = _ctx(tmp_path, comps=tiles())
    _tools(ctx)["import_components"].fn({"file": "components.json"})
    assert any("model.glb" in p for p in bs.check(ctx))


def test_apply_revit_script_error_raises_readable(tmp_path):
    class Broken(FakeRevit):
        def run(self, script, g, result_json, timeout=1200):
            return {"error": "Traceback: OpenDocumentFile failed", "done": True}
    ctx = _ctx(tmp_path, revit=Broken(), comps=tiles())
    _tools(ctx)["import_components"].fn({"file": "components.json"})
    with pytest.raises(RuntimeError, match="(?s)components_revit.py failed.*OpenDocumentFile"):
        _tools(ctx)["apply_revit"].fn({})
