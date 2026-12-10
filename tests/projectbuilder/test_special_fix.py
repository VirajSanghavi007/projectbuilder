"""Leftovers route to a new Specialised module: the gate's fix text, live pickup of a new module, and revert."""

import json
import uuid
from pathlib import Path

import pytest

import general_helpers as gh
from projectbuilder import runner, special
from projectbuilder.general import engine
from projectbuilder.project import Project
from projectbuilder.steps import SPECS, StepContext

ROOT = Path(__file__).resolve().parents[2]
ROLES = {"layer_roles": {"WALLS": "wall", "SLAB": "solid", "ROOF": "roof"}}      # PLANTER left over

PLANTER = '''from projectbuilder.special import Special


def claims(raw, model, params):
    ids = [o["id"] for o in raw["outlines"] if o["layer"] == "PLANTER"]
    return {"ids": ids, "why": "planter boxes"} if ids else None


def build(raw, model, claim, params):
    return {"boxes": sorted(claim["ids"])}


SPECIAL = Special(name="planter", title="Planter boxes", claims=claims, build=build)
'''


@pytest.fixture
def tmp_specials(tmp_path, monkeypatch):
    """special.FOLDER / PACKAGE point at an empty package of their own (xdist workers never share it)."""
    name = f"pbspecials_{uuid.uuid4().hex[:8]}"
    pkg = tmp_path / "pkgs" / name
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    monkeypatch.syspath_prepend(str(pkg.parent))
    monkeypatch.setattr(special, "FOLDER", pkg)
    monkeypatch.setattr(special, "PACKAGE", name)
    special._SPECIALS.clear()
    special._STAMP.clear()
    yield pkg
    special._SPECIALS.clear()
    special._STAMP.clear()


def _ctx(tmp_path):
    project = Project.create(tmp_path / "projects", "p", gh.make_dxf(tmp_path / "g.dxf"), "test")
    ctx = StepContext(project=project, revit=None)
    t = {x.name: x for x in SPECS["drawing"].tools(ctx)}
    t["dwg_to_dxf"].fn({})
    t["list_layers"].fn({})
    assert t["set_params"].fn({"params_json": json.dumps(ROLES)})["rejected"] == {}
    return ctx, t


def _model(ctx):
    return json.loads((ctx.project.step_dir("drawing") / "model.json").read_text())


def test_leftovers_open_a_fix_with_ids(tmp_path):
    ctx, t = _ctx(tmp_path)
    t["build_model"].fn({})
    left = _model(ctx)["leftovers"]
    assert [r["layer"] for r in left] == ["PLANTER"] and len(left[0]["ids"]) == 1
    table = next(tb for tb in SPECS["drawing"].gate(ctx)["tables"] if tb["title"].startswith("Leftovers"))
    fix = table["fix"]
    assert fix["label"] == "Write a special module"
    assert "PLANTER" in fix["text"] and left[0]["ids"][0] in fix["text"] and "special module" in fix["text"]
    assert "t.fix" in (ROOT / "projectbuilder" / "static" / "app.js").read_text(encoding="utf-8")
    assert "New special module" in (ROOT / "projectbuilder" / "prompts" / "fix.md").read_text(encoding="utf-8")


def test_no_leftovers_no_fix_button():
    assert engine.special_fix([]) is None


def test_fix_text_lists_at_most_max_list_ids():
    rows = [{"layer": "X", "outlines": 500, "area_m2": 1.0, "ids": [f"O{i}" for i in range(500)]}]
    text = engine.special_fix(rows)["text"]
    assert "O0" in text and "O499" not in text and "500 outlines" in text
    assert f"and {500 - engine.MAX_LIST} more" in text


def test_new_special_is_picked_up_without_registration(tmp_path, tmp_specials):
    ctx, t = _ctx(tmp_path)
    t["build_model"].fn({})
    assert [r["layer"] for r in _model(ctx)["leftovers"]] == ["PLANTER"]
    (tmp_specials / "planter.py").write_text(PLANTER)               # what the fix agent writes
    t["build_model"].fn({})
    model = _model(ctx)
    assert model["leftovers"] == [] and model["special"]["planter"]["boxes"]
    assert json.loads((ctx.project.step_dir("drawing") / "specials.json").read_text()) == ["planter"]


def test_failed_special_fix_reverts(tmp_path, tmp_specials):
    mod = tmp_specials / "planter.py"
    mod.write_text(PLANTER)
    assert "planter" in special.specials()
    mod.unlink()                                                   # code_edit reverted the failed fix
    assert "planter" not in special.specials()
    ctx, t = _ctx(tmp_path)
    t["build_model"].fn({})
    assert [r["layer"] for r in _model(ctx)["leftovers"]] == ["PLANTER"] and _model(ctx)["special"] == {}


def test_kept_special_module_reloads_without_restart(monkeypatch):
    calls = []
    monkeypatch.setattr(special, "reload", lambda: calls.append(1) or {})
    out = runner.reload_changed(["projectbuilder/special/planter.py", "tests/projectbuilder/test_special_planter.py"],
                                ROOT)
    assert out == {"reloaded": ["special.planter"], "restart": []} and calls == [1]
    out = runner.reload_changed(["projectbuilder/special/__init__.py"], ROOT)
    assert out == {"reloaded": [], "restart": ["projectbuilder/special/__init__.py"]}


def test_an_edited_special_module_is_loaded_again(tmp_specials):
    mod = tmp_specials / "planter.py"
    mod.write_text(PLANTER)
    assert special.specials()["planter"].title == "Planter boxes"
    mod.write_text(PLANTER.replace("Planter boxes", "Raised planter beds"))
    assert special.specials()["planter"].title == "Raised planter beds"
