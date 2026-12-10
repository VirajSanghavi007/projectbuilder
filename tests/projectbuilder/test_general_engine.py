"""The General engine through the steps: params (old ones translated), build, verify, gate, export, Revit dispatch."""

import json
from pathlib import Path

import pytest

import general_helpers as gh
import skylight_helpers as sh
from projectbuilder.general import engine
from projectbuilder.project import Project
from projectbuilder.steps import SPECS, StepContext
from projectbuilder.steps import drawing as dr
from projectbuilder.steps import model as mo

ROOT = Path(__file__).resolve().parents[2]


def _project(tmp_path, dxf, name="p"):
    return Project.create(tmp_path / "projects", name, dxf, "test")


def _tools(ctx, step="drawing"):
    return {t.name: t for t in SPECS[step].tools(ctx)}


def _step1(ctx, params=None):
    t = _tools(ctx)
    t["dwg_to_dxf"].fn({})
    t["list_layers"].fn({})
    if params:
        out = t["set_params"].fn({"params_json": json.dumps(params)})
        assert out["rejected"] == {}, out
    built = t["build_model"].fn({})
    t["verify_drawing"].fn({})
    return t, built


# ---------- params ----------

@pytest.mark.parametrize("old,new", [
    ({"model_type": "walls_roofs", "north_deg": 5}, {"north_deg": 5}),
    ({"model_type": "skylight", "sky_levels": {"base": 1}}, {"specials": ["dome_glazing"], "sky_levels": {"base": 1}}),
    ({"model_type": "skylight", "specials": []}, {"specials": []}),
    ({"layer_map": {"wall": ["W"], "glass": ["G"], "wall_from": "both"}, "roof_layers": ["R"]},
     {"layer_roles": {"W": "wall", "G": "glass", "R": "roof"}, "wall_from": "both"}),
    ({"layer_roles": {"X": "roof", "Y": "solid"}, "roof_layers": ["R"]},
     {"layer_roles": {"Y": "solid", "R": "roof"}}),
    ({"north_deg": 1}, {"north_deg": 1}),
    ({"roof_layers": [], "layer_roles": {"X": "roof", "Y": "solid"}}, {"layer_roles": {"Y": "solid"}}),
])
def test_translate_params(old, new):
    assert engine.translate_params(old) == new


def test_old_params_translate_when_a_project_opens(tmp_path):
    p = _project(tmp_path, gh.make_dxf(tmp_path / "g.dxf"))
    p.state["params"] = {"model_type": "skylight", "layer_map": {"wall": ["WALLS"]}}
    p.save()
    q = Project.open(p.root)
    assert q.params == {"specials": ["dome_glazing"], "layer_roles": {"WALLS": "wall"}}
    assert json.loads((p.root / "state.json").read_text())["params"] == q.params


def test_check_param_routes_general_legacy_and_special_keys():
    assert engine.check_param("layer_roles", {"A": "solid"}) is None
    assert engine.check_param("layer_roles", {"A": "door"})
    assert engine.check_param("specials", ["dome_glazing"]) is None and engine.check_param("specials", None) is None
    assert engine.check_param("specials", ["nope"])
    assert engine.check_param("model_type", "skylight") is None and engine.check_param("model_type", "dome")
    assert engine.check_param("glass_thickness", 30) is None and engine.check_param("glass_thickness", 0)
    assert engine.check_param("plan_box", [0, 0, 1, 1]) is None and engine.check_param("plan_box", [1, 0, 0, 1])
    assert engine.check_param("wall_from", "both") is None and engine.check_param("wall_from", "lines")
    assert engine.check_param("colour", "red") == "unknown key"
    schema = engine.param_schema()
    assert "layer_roles" in schema and schema["sky_levels"].endswith("(special dome_glazing)")
    assert {"layer_roles", "layer_heights", "sky_levels"} <= engine.merged_keys()


def test_layer_roles_add_up_across_calls(tmp_path):
    ctx = StepContext(project=_project(tmp_path, gh.make_dxf(tmp_path / "g.dxf")), revit=None)
    t = _tools(ctx)["set_params"]
    t.fn({"params_json": json.dumps({"layer_roles": {"WALLS": "wall"}})})
    t.fn({"params_json": json.dumps({"layer_roles": {"PLANTER": "solid"}})})
    assert ctx.project.params["layer_roles"] == {"WALLS": "wall", "PLANTER": "solid"}


def test_bad_dimensions_skip_diameter_and_radius_labels():
    got = engine.bad_dimensions([(45.0, "D90"), (45.0, "%%c90"), (45.0, "R45"), (450.0, "500"), (450.0, "")])
    assert [d["text"] for d in got] == ["500"]


# ---------- a house of solids through steps 1 and 2 ----------

HOUSE = {"layer_roles": {"WALLS": "wall", "PLANTER": "solid", "SLAB": "solid"}}


def test_house_through_steps_1_and_2(tmp_path):
    ctx = StepContext(project=_project(tmp_path, gh.make_dxf(tmp_path / "g.dxf")), revit=None)
    t, built = _step1(ctx, HOUSE)
    assert built["walls_modelled"] == 4 and built["solids"] == 2 and built["read_plans"] == ["drawing/read.png"]
    assert [r["layer"] for r in built["unassigned"]] == ["ROOF"]
    t["list_layers"].fn({})                                             # roles as set now
    rows = {r["layer"]: r for r in json.loads((ctx.project.step_dir("drawing") / "layers.json").read_text())}
    assert rows["WALLS"]["role"] == "wall" and rows["ROOF"]["role"] == "unassigned" and rows["ROOF"]["suggest"] == "roof"
    assert dr.check(ctx) == []
    g = SPECS["drawing"].gate(ctx)
    titles = [tb["title"] for tb in g["tables"]]
    assert "Solid layers (mm)" in titles and "Leftovers: layers no role names (not modelled)" in titles
    left = next(tb for tb in g["tables"] if tb["title"].startswith("Leftovers"))
    assert left["rows"] == [["ROOF", 1, pytest.approx(91.16), "roof"]]
    assert g["metrics"]["leftover_layers"] == 1 and g["metrics"]["specials"] == []
    files = _tools(ctx, "model")["export_3d"].fn({})["files"]
    assert Path(files["glb"]).stat().st_size > 2000 and mo.check(ctx) == []


def test_nothing_with_a_role_is_a_problem(tmp_path):
    ctx = StepContext(project=_project(tmp_path, gh.make_dxf(tmp_path / "g.dxf")), revit=None)
    _step1(ctx)
    assert any("the drawing gave nothing to model" in p for p in dr.check(ctx))


def test_a_solid_with_its_top_below_its_base_fails_verify(tmp_path):
    ctx = StepContext(project=_project(tmp_path, gh.make_dxf(tmp_path / "g.dxf")), revit=None)
    _step1(ctx, {**HOUSE, "layer_heights": {"PLANTER": {"base": 900, "top": 100}}})
    assert any("solid S1 on PLANTER: top 100.0 is not above base 900.0" in p for p in dr.check(ctx))


def test_raw_drawing_is_cached_until_the_dxf_changes(tmp_path, monkeypatch):
    ctx = StepContext(project=_project(tmp_path, gh.make_dxf(tmp_path / "g.dxf")), revit=None)
    _tools(ctx)["dwg_to_dxf"].fn({})
    first = engine.raw_drawing(ctx)
    from projectbuilder.general import read
    monkeypatch.setattr(read, "read_drawing", lambda *_: pytest.fail("read again"))
    assert engine.raw_drawing(ctx) == first
    dxf = ctx.project.step_dir("drawing") / "drawing.dxf"
    gh.make_dxf(dxf, labels=False)
    monkeypatch.setattr(read, "read_drawing", lambda *_: {"outlines": [], "levels": []})
    assert engine.raw_drawing(ctx) == {"outlines": [], "levels": []}


def test_promote_candidate_note(tmp_path):
    ctx = StepContext(project=_project(tmp_path, gh.make_dxf(tmp_path / "g.dxf")), revit=None)
    _step1(ctx, HOUSE)
    for name in ("a", "b"):
        d = tmp_path / "projects" / name / "drawing"
        d.mkdir(parents=True)
        (d / "specials.json").write_text('["dome_glazing"]')
    notes = SPECS["drawing"].gate(ctx)["notes"]
    assert any("special dome_glazing is used by 2 projects (a, b)" in n for n in notes)


# ---------- the made-up dome through steps 1 and 2 ----------

def test_dome_through_steps_1_and_2(tmp_path):
    ctx = StepContext(project=_project(tmp_path, sh.make_dxf(tmp_path / "dome.dxf")), revit=None)
    t, built = _step1(ctx)
    assert built["specials"]["dome_glazing"]["claimed"] > 20 and built["read_plans"] == ["drawing/read_dome_glazing.png"]
    d = ctx.project.step_dir("drawing")
    assert not (d / "read.png").exists() and json.loads((d / "specials.json").read_text()) == ["dome_glazing"]
    assert dr.check(ctx) == []
    g = SPECS["drawing"].gate(ctx)
    assert g["metrics"]["dome_glazing.panes"] == 20 and g["metrics"]["specials"] == ["dome_glazing"]
    assert g["images"][0] == "drawing/read_dome_glazing.png"
    model = json.loads((d / "model.json").read_text())
    assert all(w["special"] == "dome_glazing" for w in model["walls"]) and len(model["walls"]) == 8
    lst = t["list_specials"].fn({})
    assert lst["would_claim"]["dome_glazing"]["outlines"] > 20
    files = _tools(ctx, "model")["export_3d"].fn({})["files"]
    import trimesh
    sc = trimesh.load(files["glb"])
    assert sum(n.startswith("glass_G") for n in sc.geometry) == 20 and mo.check(ctx) == []


def test_specials_empty_list_turns_the_dome_off(tmp_path):
    ctx = StepContext(project=_project(tmp_path, sh.make_dxf(tmp_path / "dome.dxf")), revit=None)
    _, built = _step1(ctx, {"specials": []})
    assert built["specials"] == {} and any("nothing to model" in p for p in dr.check(ctx))


# ---------- Revit dispatch (fake Revit) ----------

class FakeRevit:
    def __init__(self):
        self.calls = []

    def run(self, script, globals_, timeout_s=None, **_):
        self.calls.append((Path(script).name, dict(globals_)))
        if Path(script).name == "maitri_revit.py":
            Path(globals_["RVT"]).write_text("rvt")
            out = {"counts": {"walls": 8, "shapes": 20}, "done": True}
            Path(globals_["RESULT"]).write_text(json.dumps(out))
        else:
            meshes = json.loads(Path(globals_["RVT"]).with_name("meshes.json").read_text())["meshes"]
            out = {"walls": [], "floors": [], "roofs": [], "link": [], "done": True,
                   "shapes": [{"name": m["name"]} for m in meshes[:-1]]}
            Path(globals_["OUT"]).write_text(json.dumps(out))
        return out


def test_revit_gets_the_meshes_and_verify_counts_the_shapes(tmp_path, monkeypatch):
    import projectbuilder.general.engine as eng
    seen = {}

    def fake_run_fresh(rv, name, script, g, result, d, files):
        seen[name] = g
        return rv.run(script, g)
    monkeypatch.setattr(eng, "run_fresh", fake_run_fresh)
    import verify_maitri as vm
    monkeypatch.setattr(vm, "check_revit", lambda model, rb, clad_mm=0: {
        "problems": [], "notes": [], "walls": {"model": len(model["walls"]), "revit": 0}})
    ctx = StepContext(project=_project(tmp_path, sh.make_dxf(tmp_path / "dome.dxf")), revit=FakeRevit())
    _step1(ctx)
    t = _tools(ctx, "model")
    t["build_revit"].fn({})
    meshes = json.loads(Path(seen["build_revit"]["MESHES"]).read_text())["meshes"]
    assert len(meshes) == 20 and {m["category"] for m in meshes} == {"dome_glazing"}
    assert t["readback_revit"].fn({})["shapes"] == 19
    rep = t["verify_revit"].fn({})
    assert rep["shapes"] == {"model": 20, "revit": 19}
    assert any("1 of 20 shapes" in p for p in rep["problems"])


# ---------- the real Yugee sheet through the steps ----------

YUGEE_DWG = ROOT / "data" / "Yugee_Yugeen_RECTANGULAR_Dome_skylight_R01.dwg"


@pytest.mark.timeout(900)
def test_yugee_through_steps_1_and_2(tmp_path, accoreconsole_available):
    if not YUGEE_DWG.exists():
        pytest.skip(f"{YUGEE_DWG.name} missing")
    ctx = StepContext(project=_project(tmp_path, YUGEE_DWG, "yugee"), revit=None)
    t, built = _step1(ctx)
    part = built["specials"]["dome_glazing"]
    assert part["problems"] == [] and part["walls"] == 8
    rep = json.loads((ctx.project.step_dir("drawing") / "verify.json").read_text())
    assert rep["problems"] == [], rep["problems"]
    assert dr.check(ctx) == []
    g = SPECS["drawing"].gate(ctx)
    assert g["metrics"]["dome_glazing.panes"] == 162 and 650 < g["metrics"]["dome_glazing.glass_m2"] < 780
    files = _tools(ctx, "model")["export_3d"].fn({})["files"]
    assert Path(files["glb"]).stat().st_size > 20000 and mo.check(ctx) == []


def test_check_levels_without_a_slab_level():
    import verify_maitri as vm
    labels = {"toc": {150: 3}, "bottom_of_slab": [], "roof_angle": []}
    assert vm.check_levels(labels, {"levels": {"EGL": 0.0, "Base": 17120.0}, "roofs": []}) == ([], [])
