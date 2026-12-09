"""Steps 1 and 2 and export3d go through the model-type registry: a second (fake) type gets every call that
belongs to it, and walls_roofs keeps the rest."""

import json
from pathlib import Path

import ezdxf
import pytest

from projectbuilder import export3d
from projectbuilder import modeltypes as mt
from projectbuilder.agent import Tool, obj_schema
from projectbuilder.modeltypes import walls_roofs
from projectbuilder.project import Project
from projectbuilder.steps import SPECS, StepContext
from projectbuilder.steps import drawing as dr
from projectbuilder.steps import model as mo

from test_modeltypes import fake_type, fake_types  # noqa: F401  (fixture)

LAYERS = [{"layer": "0_STEEL", "entities": 30, "closed_polylines": 2, "hatches": 0, "sample_texts": []}]


def _ctx(tmp_path, revit=None, layers=None, model=None, params=None) -> StepContext:
    tmp_path.mkdir(parents=True, exist_ok=True)
    src = tmp_path / "plan.dxf"
    doc = ezdxf.new()
    doc.modelspace().add_line((0, 0), (1000, 0), dxfattribs={"layer": "0_STEEL"})
    doc.saveas(src)
    p = Project.create(tmp_path / "projects", "d1", src, "test")
    d = p.step_dir("drawing")
    if layers is not None:
        (d / "layers.json").write_text(json.dumps(layers))
    if model is not None:
        (d / "model.json").write_text(json.dumps(model))
    p.params.update(params or {})
    return StepContext(project=p, revit=revit)


def _tools(ctx, step="drawing"):
    return {t.name: t for t in SPECS[step].tools(ctx)}


# ---------- step 1 ----------

def test_model_type_takes_param_else_saved_layers_else_default(tmp_path, fake_types):
    dome, _ = fake_type("dome", score=0.9)
    fake_types(dome)
    assert dr.model_type(_ctx(tmp_path / "a")).name == "walls_roofs"                       # no layers.json yet
    assert dr.model_type(_ctx(tmp_path / "b", layers=LAYERS)).name == "dome"
    assert dr.model_type(_ctx(tmp_path / "c", layers=LAYERS, params={"model_type": "walls_roofs"})).name \
        == "walls_roofs"


def test_build_model_runs_the_chosen_types_builder(tmp_path, fake_types):
    dome, calls = fake_type("dome", score=0.9)
    fake_types(dome)
    ctx = _ctx(tmp_path, layers=LAYERS)
    out = _tools(ctx)["build_model"].fn({})
    assert out == {"by": "dome", "part": "build"}
    assert [c for c in calls if c[0] != "extra_tools"] == [("build", (ctx,))]


def test_verify_check_and_gate_use_the_type_in_model_json(tmp_path, fake_types):
    dome, calls = fake_type("dome", score=0.0)
    fake_types(dome)
    ctx = _ctx(tmp_path, layers=[], model={"type": "dome"})        # detect would say walls_roofs
    d = ctx.project.step_dir("drawing")
    (d / "contents.json").write_text(json.dumps({"c": 1}))
    assert _tools(ctx)["verify_drawing"].fn({}) == {"by": "dome", "part": "verify"}
    (d / "verify.json").write_text(json.dumps({"problems": ["v problem"], "notes": ["v note"]}))
    assert dr.check(ctx) == ["fake problem", "v problem"]
    g = dr.gate(ctx)
    assert g["metrics"] == {"model_type": "dome", "fake_metric": 1}
    assert g["notes"] == ["problem: v problem", "v note", "fake note"]
    calls = [c for c in calls if c[0] != "extra_tools"]
    assert [c[0] for c in calls] == ["verify", "contents_problems", "gate_view"]
    assert calls[1][1] == ({"c": 1},) and calls[2][1][1:] == ({"type": "dome"}, {"c": 1})


def test_verify_drawing_needs_a_model_first(tmp_path):
    with pytest.raises(FileNotFoundError, match="build_model"):
        dr.verify_drawing(_ctx(tmp_path))


def test_set_params_validates_and_merges_by_the_owning_type(tmp_path, fake_types):
    dome, _ = fake_type("dome", params={"dome_rings": "dict"})
    fake_types(dome)
    ctx = _ctx(tmp_path)
    t = _tools(ctx)["set_params"]
    assert "dome_rings" in t.description and "(dome only)" in t.description
    out = t.fn({"params_json": json.dumps({"dome_rings": "ok", "model_type": "dome"})})
    assert out["accepted"] == ["dome_rings", "model_type"] and out["rejected"] == {}
    out = t.fn({"params_json": json.dumps({"dome_rings": "nope"})})
    assert out["rejected"] == {"dome_rings": "bad"}


def test_set_params_merges_dict_keys_of_merged_params_only(tmp_path, fake_types):
    dome, _ = fake_type("dome", params={"rings": "dict", "box": "dict"}, merged=("rings",),
                        check_param=lambda k, v: None)
    fake_types(dome)
    ctx = _ctx(tmp_path)
    t = _tools(ctx)["set_params"]
    t.fn({"params_json": json.dumps({"rings": {"a": 1}, "box": {"a": 1}})})
    t.fn({"params_json": json.dumps({"rings": {"b": 2}, "box": {"b": 2}})})
    assert ctx.project.params["rings"] == {"a": 1, "b": 2} and ctx.project.params["box"] == {"b": 2}


def test_every_types_extra_tools_are_offered(tmp_path, fake_types):
    extra = Tool("dome_fit", "dome only", obj_schema(), lambda inp: 1)
    dome, calls = fake_type("dome", extra_tools=lambda ctx: [extra])
    fake_types(dome)
    names = list(_tools(_ctx(tmp_path)))
    assert names[-3:] == ["clean_roofs", "roof_offset_fit", "dome_fit"]


def test_detect_model_type_reads_saved_layers(tmp_path, fake_types):
    dome, _ = fake_type("dome", params={"dome_rings": "d", "dome_box": "b"}, score=0.9)
    fake_types(dome)
    roof = {"layer": "A Roof", "entities": 9, "closed_polylines": 3, "hatches": 0, "sample_texts": []}
    ctx = _ctx(tmp_path, layers=LAYERS + [roof], params={"model_type": "walls_roofs"})
    out = _tools(ctx)["detect_model_type"].fn({})
    assert [(r["type"], r["score"]) for r in out["ranked"]] == [("dome", 0.9), ("walls_roofs", 0.6)]
    assert out["chosen"] == "walls_roofs" and out["set"] == "walls_roofs"
    ctx.project.params.pop("model_type")
    out = dr.detect_model_type(ctx)
    assert out["chosen"] == "dome" and out["set"] is None
    assert out["params"]["dome"] == ["dome_box", "dome_rings"]
    assert out["params"]["walls_roofs"] == sorted(walls_roofs.PARAMS)


def test_detect_model_type_lists_layers_first_when_none_saved(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.project.step_dir("drawing").joinpath("drawing.dxf").write_bytes(ctx.project.input_dwg().read_bytes())
    out = dr.detect_model_type(ctx)
    assert out["ranked"][0]["type"] == "walls_roofs" and out["chosen"] == "walls_roofs" and out["set"] is None
    saved = json.loads((ctx.project.step_dir("drawing") / "layers.json").read_text())
    assert saved[0]["layer"] == "0_STEEL"


# ---------- step 2 and export3d ----------

def test_revit_tools_dispatch_on_the_models_type(tmp_path, fake_types):
    dome, calls = fake_type("dome")
    fake_types(dome)
    ctx = _ctx(tmp_path, model={"type": "dome"})
    t = _tools(ctx, "model")
    d = ctx.project.step_dir("model")
    for name in ("build_revit", "readback_revit", "verify_revit"):
        assert t[name].fn({}) == {"by": "dome", "part": name}
    assert calls == [(n, (ctx, d)) for n in ("build_revit", "readback_revit", "verify_revit")]


def test_revit_tools_need_step_1s_model(tmp_path):
    ctx = _ctx(tmp_path)
    for fn in (mo.build_revit, mo.readback_revit, mo.verify_revit, mo.export_3d):
        with pytest.raises(FileNotFoundError, match="step 1"):
            fn(ctx)


def test_export_all_draws_the_types_scene(tmp_path, fake_types):
    import trimesh
    box = trimesh.Scene([trimesh.creation.box((1, 1, 1))])
    dome, calls = fake_type("dome", scene=lambda model, panels: calls.append((model, panels)) or box)
    fake_types(dome)
    files = export3d.export_all({"type": "dome"}, ["p"], tmp_path / "out")
    assert calls == [({"type": "dome"}, ["p"])]
    assert {k: v.name for k, v in files.items()} == {"glb": "model.glb", "obj": "model.obj", "dae": "model.dae"}
    assert all(v.stat().st_size > 0 for v in files.values())


def test_export_3d_tool_goes_through_the_registry(tmp_path, fake_types, monkeypatch):
    seen = []
    monkeypatch.setattr(export3d, "export_all", lambda model, panels, out: seen.append((model, panels, out)) or
                        {"glb": Path(out) / "model.glb"})
    ctx = _ctx(tmp_path, model={"type": "dome"})
    out = _tools(ctx, "model")["export_3d"].fn({})
    assert seen == [({"type": "dome"}, [], ctx.project.step_dir("model"))]
    assert out == {"files": {"glb": str(ctx.project.step_dir("model") / "model.glb")}}


def test_walls_roofs_scene_is_export3ds_model_scene(monkeypatch):
    monkeypatch.setattr(export3d, "model_scene", lambda m, p: ("scene", m, p))
    assert walls_roofs.scene({"walls": []}, ["x"]) == ("scene", {"walls": []}, ["x"])


# ---------- integration: the real walls_roofs type through step 1 ----------

def test_list_detect_build_gate_on_a_real_dxf_names_walls_roofs(tmp_path):
    from test_step_drawing import LM, _ctx as house_ctx
    ctx = house_ctx(tmp_path)
    t = {x.name: x for x in SPECS["drawing"].tools(ctx)}
    t["dwg_to_dxf"].fn({})
    t["list_layers"].fn({})
    det = t["detect_model_type"].fn({})
    assert det["chosen"] == "walls_roofs" and det["ranked"][0]["type"] == "walls_roofs"
    t["set_params"].fn({"params_json": json.dumps(LM)})
    t["build_model"].fn({})
    t["verify_drawing"].fn({})
    d = ctx.project.step_dir("drawing")
    assert json.loads((d / "model.json").read_text())["type"] == "walls_roofs"
    assert json.loads((d / "contents.json").read_text())["type"] == "walls_roofs"
    assert dr.gate(ctx)["metrics"]["model_type"] == "walls_roofs"
