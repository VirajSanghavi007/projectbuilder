"""The model-type registry: one module per kind of drawing, found without being listed anywhere.

Today the folder holds two types, walls_roofs and skylight. Tests that need a second type install a fake one into the
registry (fake_types) or build a throwaway package in tmp_path."""

import dataclasses
import textwrap

import pytest

from projectbuilder import modeltypes as mt
from projectbuilder.modeltypes import _common, skylight, walls_roofs

FIELDS = ("name", "title", "params", "merged", "check_param", "detect", "extra_tools", "build", "verify",
          "contents_problems", "gate_view", "scene", "build_revit", "readback_revit", "verify_revit")

# list_layers rows (layer, entities, closed_polylines, hatches, sample_texts) as Sample roof.dwg gives them
SAMPLE_ROOF_LAYERS = [
    {"layer": "A Roof", "entities": 120, "closed_polylines": 6, "hatches": 0, "sample_texts": []},
    {"layer": "A Elevation 03", "entities": 80, "closed_polylines": 2, "hatches": 0, "sample_texts": []},
    {"layer": "A Wall", "entities": 400, "closed_polylines": 10, "hatches": 96, "sample_texts": []},
    {"layer": "A Text", "entities": 40, "closed_polylines": 0, "hatches": 0, "sample_texts": ["Roof angle 8"]},
]
OTHER_LAYERS = [{"layer": "0_STEEL", "entities": 3000, "closed_polylines": 20, "hatches": 0, "sample_texts": []}]


def _noop(*a, **k):
    return None


def fake_type(name, score=0.5, params=None, merged=(), **kw):
    """A ModelType whose every part records its call in .calls and returns a marker."""
    calls = []

    def rec(part, ret=None):
        def f(*a):
            calls.append((part, a))
            return ret if ret is not None else {"by": name, "part": part}
        return f

    parts = dict(check_param=lambda k, v: None if v == "ok" else "bad", detect=lambda rows: {"score": score,
                 "why": [f"{name} says {score}"]}, extra_tools=rec("extra_tools", []), build=rec("build"),
                 verify=rec("verify"), contents_problems=rec("contents_problems", ["fake problem"]),
                 gate_view=rec("gate_view", {"metrics": {"fake_metric": 1}, "tables": [], "notes": ["fake note"]}),
                 scene=rec("scene"), build_revit=rec("build_revit"), readback_revit=rec("readback_revit"),
                 verify_revit=rec("verify_revit"))
    parts.update(kw)
    t = mt.ModelType(name=name, title=name.title(), params=params or {}, merged=merged, **parts)
    return t, calls


@pytest.fixture
def fake_types(monkeypatch):
    """Replace the registry with the given types (the real walls_roofs stays unless replaced)."""
    def install(*ts):
        reg = {"walls_roofs": walls_roofs.TYPE}
        reg.update({t.name: t for t in ts})
        monkeypatch.setattr(mt, "_TYPES", reg)
        return reg
    return install


# ---------- the real folder ----------

def test_registry_holds_both_types_with_every_part():
    types = mt.types()
    assert set(types) == {"walls_roofs", "skylight"}
    for name, t in types.items():
        assert t is mt.get(name) and t.name == name and t.title
        for f in FIELDS:
            assert getattr(t, f) is not None, (name, f)
        for f in FIELDS[4:]:
            assert callable(getattr(t, f)), (name, f)


def test_types_loads_once_and_caches(monkeypatch):
    monkeypatch.setattr(mt, "_TYPES", {})
    calls = []
    real = mt.load_types
    monkeypatch.setattr(mt, "load_types", lambda *a: calls.append(1) or real(*a))
    assert set(mt.types()) == {"walls_roofs", "skylight"}
    assert set(mt.types()) == {"walls_roofs", "skylight"}
    assert calls == [1]


def test_param_keys_are_not_common_keys_and_merged_keys_are_params():
    t = mt.get("walls_roofs")
    assert not set(t.params) & set(mt.COMMON_PARAMS)
    assert set(t.merged) <= set(t.params)
    assert mt.merged_keys() == {"levels", "slope_down", "sky_levels"}


def test_check_param_routes_common_and_type_keys():
    assert mt.check_param("slope_down", {"R1": "S"}) is None
    assert "N" in mt.check_param("slope_down", {"R1": "up"})
    assert mt.check_param("ground_box", [0, 0, 10, 10]) is None
    assert mt.check_param("ground_box", [10, 0, 0, 10])
    assert mt.check_param("model_type", "walls_roofs") is None
    assert "walls_roofs" in mt.check_param("model_type", "curved_skylight")     # dropped type is refused
    assert mt.check_param("north_deg", 12.5) is None
    assert mt.check_param("no_such_key", 1) == "unknown key"
    assert mt.check_param("plan_box", [0, 0, 1, 1]) is None                       # a skylight key
    assert mt.check_param("glass_layers", "GLASS") == "must be a non-empty list of layer names"


@pytest.mark.parametrize("key,good,bad", [
    ("north_deg", [0, -360, 360, 12.5], [361, -361, True, "12", None]),
    ("site", [{"lat": 18.5, "lon": 73.9, "tz": "Asia/Kolkata"}, {"lat": -90, "lon": 180, "tz": "UTC"}],
     [{"lat": 91, "lon": 0, "tz": "UTC"}, {"lat": 0, "lon": -181, "tz": "UTC"}, {"lat": 0, "lon": 0, "tz": ""},
      {"lat": 0, "lon": 0}, {"lat": True, "lon": 0, "tz": "UTC"}, {"lat": 0, "lon": 0, "tz": 5},
      {"lat": 0, "lon": 0, "tz": "UTC", "x": 1}, [0, 0, "UTC"]]),
    ("components", [[], ["roof_tiles", "louvers"]], [["skylight"], "roof_tiles", None]),
])
def test_common_param_checks(key, good, bad):
    for v in good:
        assert mt.check_param(key, v) is None, (key, v)
    for v in bad:
        assert mt.check_param(key, v), (key, v)


def test_param_schema_lists_common_and_type_keys_with_owner():
    schema = mt.param_schema()
    assert set(schema) == set(mt.COMMON_PARAMS) | set(walls_roofs.PARAMS) | set(skylight.PARAMS)
    assert schema["glass_layers"].endswith("(skylight only)")
    assert schema["layer_map"].endswith("(walls_roofs only)") and "walls_roofs" not in schema["north_deg"]


def test_for_model_defaults_to_walls_roofs_and_refuses_unknown():
    assert mt.for_model({"walls": []}).name == "walls_roofs"
    assert mt.for_model({"type": None}).name == "walls_roofs"
    assert mt.for_model({"type": "walls_roofs"}).name == "walls_roofs"
    with pytest.raises(ValueError, match="igloo"):
        mt.for_model({"type": "igloo"})
    with pytest.raises(ValueError, match="known: \\['skylight', 'walls_roofs'\\]"):
        mt.get("igloo")


def test_detect_ranks_the_sample_roof_as_walls_roofs():
    r, other = mt.detect_all(SAMPLE_ROOF_LAYERS)
    assert r == {"type": "walls_roofs", "title": walls_roofs.TYPE.title, "score": 1.0,
                 "why": r["why"]} and len(r["why"]) == 4
    assert other["type"] == "skylight" and other["score"] == 0.0


def test_choose_takes_the_param_else_detect_else_walls_roofs():
    assert mt.choose({"model_type": "walls_roofs"}, OTHER_LAYERS).name == "walls_roofs"
    assert mt.choose({}, SAMPLE_ROOF_LAYERS).name == "walls_roofs"
    assert mt.choose({}, None).name == "walls_roofs"
    with pytest.raises(ValueError):
        mt.choose({"model_type": "igloo"}, SAMPLE_ROOF_LAYERS)


# ---------- walls_roofs.detect ----------

def test_walls_roofs_detect_adds_each_signal():
    base = walls_roofs.detect([])
    assert base["score"] == pytest.approx(0.15) and len(base["why"]) == 1
    roof = walls_roofs.detect([SAMPLE_ROOF_LAYERS[0]])
    assert roof["score"] == pytest.approx(0.60) and "A Roof" in roof["why"][1]
    wall = walls_roofs.detect([SAMPLE_ROOF_LAYERS[2]])
    assert wall["score"] == pytest.approx(0.45) and "A Wall" in wall["why"][1]
    label = walls_roofs.detect([SAMPLE_ROOF_LAYERS[3]])
    assert label["score"] == pytest.approx(0.25) and "Roof angle 8" in label["why"][1]
    assert walls_roofs.detect(SAMPLE_ROOF_LAYERS)["score"] == pytest.approx(1.0)


@pytest.mark.parametrize("text,counts", [("TOC +275", True), ("B.O. SLAB +3900", True), ("SLAB LVL 300", True),
                                         ("Roof angle 8", True), ("ROOF PLAN", False), ("KITCHEN", False)])
def test_walls_roofs_detect_counts_house_level_labels_only(text, counts):
    row = {"layer": "TXT", "entities": 1, "closed_polylines": 0, "hatches": 0, "sample_texts": [text]}
    assert walls_roofs.detect([row])["score"] == pytest.approx(0.25 if counts else 0.15)


def test_walls_roofs_detect_needs_outlines_or_hatches():
    open_roof = {"layer": "Roof", "entities": 5, "closed_polylines": 0, "hatches": 0, "sample_texts": []}
    bare_wall = {"layer": "WALLS", "entities": 5, "closed_polylines": 0, "hatches": 0, "sample_texts": []}
    poly_wall = {**bare_wall, "closed_polylines": 3}
    assert walls_roofs.detect([open_roof, bare_wall])["score"] == pytest.approx(0.15)
    assert walls_roofs.detect([poly_wall])["score"] == pytest.approx(0.45)
    assert walls_roofs.detect(OTHER_LAYERS)["score"] == pytest.approx(0.15)


# ---------- the registry rules, with fake types ----------

def test_detect_all_ranks_best_first_and_clamps(fake_types):
    hi, _ = fake_type("dome", score=1.7)
    lo, _ = fake_type("vault", score=-0.4)
    fake_types(hi, lo)
    ranked = mt.detect_all(OTHER_LAYERS)
    assert [r["type"] for r in ranked] == ["dome", "walls_roofs", "vault"]
    assert [r["score"] for r in ranked] == [1.0, 0.15, 0.0]
    assert ranked[0]["title"] == "Dome" and ranked[0]["why"] == ["dome says 1.7"]


def test_detect_all_rounds_and_breaks_ties_default_first_then_by_name(fake_types):
    a, _ = fake_type("b_type", score=0.15)
    b, _ = fake_type("a_type", score=0.15)
    c, _ = fake_type("c_type", score=0.123456)
    fake_types(a, b, c)
    ranked = mt.detect_all([])
    assert [r["type"] for r in ranked] == ["walls_roofs", "a_type", "b_type", "c_type"]
    assert ranked[-1]["score"] == 0.123


def test_detect_all_passes_an_empty_list_for_none(fake_types):
    seen = []
    t, _ = fake_type("dome", detect=lambda rows: seen.append(rows) or {"score": 0, "why": ["x"]})
    fake_types(t)
    mt.detect_all(None)
    assert seen == [[]]


def test_choose_uses_detect_only_when_the_best_scores_above_zero(fake_types, monkeypatch):
    dome, _ = fake_type("dome", score=0.9)
    fake_types(dome)
    assert mt.choose({}, OTHER_LAYERS).name == "dome"
    assert mt.choose({"model_type": "walls_roofs"}, OTHER_LAYERS).name == "walls_roofs"
    assert mt.choose({}, []).name == "walls_roofs"                 # no rows: no detect
    # every score 0: the default (a_zero would sort first by name)
    zero, _ = fake_type("a_zero", score=0.0)
    flat = dataclasses.replace(walls_roofs.TYPE, detect=lambda rows: {"score": 0, "why": ["none"]})
    monkeypatch.setattr(mt, "_TYPES", {"a_zero": zero, "walls_roofs": flat})
    assert mt.choose({}, OTHER_LAYERS) is flat


def test_check_param_routes_to_the_type_that_owns_the_key(fake_types):
    dome, _ = fake_type("dome", params={"dome_box": "box"}, merged=("dome_box",))
    fake_types(dome)
    assert mt.check_param("dome_box", "ok") is None
    assert mt.check_param("dome_box", "nope") == "bad"
    assert mt.check_param("model_type", "dome") is None
    assert mt.param_schema()["dome_box"] == "box (dome only)"
    assert mt.merged_keys() == {"levels", "slope_down", "dome_box"}


# ---------- loading a folder ----------

def test_a_new_type_is_one_module_in_the_folder(tmp_path, monkeypatch):
    """Adding a type means adding one file: nothing else lists it."""
    pkg = tmp_path / "pbtypes_extra"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "_helper.py").write_text("X = 1\n")      # a private module is not a type
    (pkg / "barrel_vault.py").write_text(textwrap.dedent('''
        from projectbuilder.modeltypes import ModelType
        f = lambda *a, **k: None
        TYPE = ModelType(name="barrel_vault", title="Barrel vault", params={"vault_box": "box"}, merged=(),
                         check_param=f, detect=lambda rows: {"score": 0.1, "why": ["test"]}, extra_tools=lambda c: [],
                         build=f, verify=f, contents_problems=lambda c: [], gate_view=f, scene=f, build_revit=f,
                         readback_revit=f, verify_revit=f)
    '''))
    monkeypatch.syspath_prepend(str(tmp_path))
    found = mt.load_types(pkg, "pbtypes_extra")
    assert set(found) == {"barrel_vault"} and found["barrel_vault"].title == "Barrel vault"


def test_a_module_without_a_type_is_refused(tmp_path, monkeypatch):
    pkg = tmp_path / "pbtypes_bad"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "dome.py").write_text("TYPE = None\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(TypeError, match="dome"):
        mt.load_types(pkg, "pbtypes_bad")


def test_a_type_named_unlike_its_module_is_refused(tmp_path, monkeypatch):
    pkg = tmp_path / "pbtypes_misnamed"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "dome.py").write_text(textwrap.dedent('''
        from projectbuilder.modeltypes import ModelType
        f = lambda *a, **k: None
        TYPE = ModelType(name="vault", title="V", params={}, merged=(), check_param=f, detect=f, extra_tools=f,
                         build=f, verify=f, contents_problems=f, gate_view=f, scene=f, build_revit=f,
                         readback_revit=f, verify_revit=f)
    '''))
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(TypeError, match="dome"):
        mt.load_types(pkg, "pbtypes_misnamed")


# ---------- _common ----------

def test_common_helpers(tmp_path):
    assert _common.num(1) and _common.num(2.5) and not _common.num(True) and not _common.num("1")
    assert _common.read_json(tmp_path / "none.json", {"d": 1}) == {"d": 1}
    _common.write_json(tmp_path / "a.json", {"x": [1]})
    assert _common.read_json(tmp_path / "a.json") == {"x": [1]}
    build = {"setup": {}, "walls": "ERROR: boom", "roofs": "ok", "floors": "ERROR " + "x" * 2000}
    fs = _common.failed_steps(build)
    assert [f["step"] for f in fs] == ["walls", "floors"] and len(fs[1]["error"]) == 1500


def test_common_paths_and_revit_say_what_to_run_first(tmp_path):
    from projectbuilder.project import Project
    from projectbuilder.steps import StepContext
    from projectbuilder.steps.model import NO_REVIT
    dwg = tmp_path / "p.dxf"
    dwg.write_text("0\nEOF\n")
    ctx = StepContext(project=Project.create(tmp_path / "projects", "c1", dwg, "x"))
    with pytest.raises(FileNotFoundError, match="dwg_to_dxf"):
        _common.dxf_path(ctx)
    with pytest.raises(FileNotFoundError, match="step 1"):
        _common.model_json(ctx)
    with pytest.raises(RuntimeError, match="pyRevit"):
        _common.revit(ctx)
    assert NO_REVIT
    (_common.drawing_dir(ctx) / "drawing.dxf").write_text("x")
    (_common.drawing_dir(ctx) / "model.json").write_text("{}")
    assert _common.dxf_path(ctx).name == "drawing.dxf" and _common.model_json(ctx).name == "model.json"
    ctx.revit = object()
    assert _common.revit(ctx) is ctx.revit
