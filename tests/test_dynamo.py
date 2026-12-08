"""Tests for the Dynamo side: bipv_core (pure), bipv_revit.run with a fake Revit api, and the
generated .dyn graph. The real RevitApi adapter needs Revit: see test_revit_adapter_live."""

import json
import math
import shutil
from contextlib import contextmanager
from pathlib import Path

import pytest

import bipv_core as core
import bipv_revit as br
import make_dyn

FT = 304.8


def tile_json(tmp_path, name="R1", pitch=8.0, tiles=2, eave=None, layout=True, count=None):
    outline = [[0, 0], [12000, 0], [12000, 9000], [0, 9000]]
    lay_tiles = [{"centre_mm": [600 + 1200 * i, 510], "corners_mm":
                  [[1200 * i, 300], [1200 * (i + 1), 300], [1200 * (i + 1), 720],
                   [1200 * i, 720]], "upslope_mm": 510} for i in range(tiles)]
    data = {"roof": name, "pitch_deg": pitch, "tiles": tiles if count is None else count,
            "tile_watt": 100.0, "kwp": tiles / 10,
            "eave_mm": eave or [[0, 0], [12000, 0]]}
    if layout:
        data["layout"] = {"outline_mm": outline, "along_eave": [1.0, 0.0], "tiles": lay_tiles}
    p = tmp_path / f"{name} tiles.json"
    p.write_text(json.dumps(data))
    return p


# ------------------------------------------------------------------ core

def test_ft():
    assert core.ft(304.8) == 1.0


@pytest.mark.parametrize("value,want", [
    (None, []), ("", []), ("a.json", ["a.json"]), ('"a b.json"; c.json', ["a b.json", "c.json"]),
    ("a\nb", ["a", "b"]), (["x", " ", "y"], ["x", "y"]), (("p",), ["p"])])
def test_parse_paths(value, want):
    assert core.parse_paths(value) == want


def test_footprint_ft_closes_and_drops_repeats():
    segs = core.footprint_ft([[0, 0], [0, 0], [304.8, 0], [304.8, 304.8], [0, 0]])
    assert segs == [((0, 0), (1, 0)), ((1, 0), (1, 1)), ((1, 1), (0, 0))]
    with pytest.raises(ValueError):
        core.footprint_ft([[0, 0], [1, 1], [0, 0]])


def test_same_segment_and_eave_index():
    a = ((0, 0), (10, 0))
    assert core.same_segment(a, ((0.01, 0), (10, 0.01)))
    assert core.same_segment(a, ((10, 0), (0, 0)))
    assert not core.same_segment(a, ((0, 0), (10, 1)))
    assert not core.same_segment(a, ((0, 1), (10, 0)))
    segs = [((0, 0), (10, 0)), ((10, 0), (10, 5)), ((10, 5), (0, 5))]
    assert core.eave_index(segs, ((10, 5), (10, 0))) == 1
    with pytest.raises(ValueError):
        core.eave_index(segs, ((3, 3), (4, 4)))


def test_slope_ratio():
    assert core.slope_ratio(45) == pytest.approx(1)
    assert core.slope_ratio(8) == pytest.approx(0.14054, abs=1e-5)


def test_plane_z():
    assert core.plane_z(5, 7, (0, 0, 3), (0, 0, 1)) == 3
    n = (0, -math.sin(math.radians(45)), math.cos(math.radians(45)))   # rises towards +y
    assert core.plane_z(2, 4, (0, 0, 1), n) == pytest.approx(5)
    assert core.plane_z(2, 4, (1, 2, 1), (1, 0, 1)) == pytest.approx(0)
    with pytest.raises(ValueError):
        core.plane_z(0, 0, (0, 0, 0), (1, 0, 0))


def test_roof_plan_from_json(tmp_path):
    p = core.load_roof(str(tile_json(tmp_path)))
    assert p["roof"] == "R1" and p["tag"] == "BIPV-AUTO R1"
    assert p["eave_index"] == 0 and p["slope"] == pytest.approx(math.tan(math.radians(8)))
    assert len(p["segments"]) == 4 and len(p["tiles"]) == 2 and p["warnings"] == []
    assert p["tiles"][0]["centre"] == pytest.approx((600 / FT, 510 / FT))
    assert p["tiles"][1]["corners"][1] == pytest.approx((2400 / FT, 300 / FT))
    assert p["along_eave"] == (1.0, 0.0) and p["kwp"] == 0.2 and p["tile_watt"] == 100.0


@pytest.mark.parametrize("kw,warn", [
    ({"pitch": None}, "pitch missing"), ({"pitch": 0}, "pitch missing"),
    ({"eave": [[5, 5], [6, 6]]}, "eave edge not found"), ({"tiles": 0}, "no tiles"),
    ({"count": 9}, "summary says 9 tiles but layout has 2")])
def test_roof_plan_warnings(tmp_path, kw, warn):
    p = core.load_roof(str(tile_json(tmp_path, **kw)))
    assert any(warn in w for w in p["warnings"])
    if "pitch" in kw or "eave" in kw:
        assert p["slope"] == 0.0


def test_roof_plan_eave_missing_index_none(tmp_path):
    p = core.load_roof(str(tile_json(tmp_path, eave=[[5, 5], [6, 6]])))
    assert p["eave_index"] is None


def test_roof_plan_needs_layout(tmp_path):
    with pytest.raises(ValueError, match="no 'layout'"):
        core.load_roof(str(tile_json(tmp_path, layout=False)))


def test_tile_points_on_plane():
    t = {"centre": (1, 2), "corners": [(0, 0), (2, 0), (2, 4), (0, 4)]}
    n = (0, -0.6, 0.8)
    out = core.tile_points_on_plane(t, (0, 0, 10), n)
    assert out["centre"] == pytest.approx((1, 2, 11.5))
    assert out["corners"][2] == pytest.approx((2, 4, 13))


# ------------------------------------------------------------------ run() with a fake api

class FakeApi:
    def __init__(self, fail=None, link_ok=True, symbol="SYM", removed=3):
        self.calls, self.fail, self.link_ok, self.symbol, self.removed = [], fail or set(), \
            link_ok, symbol, removed
        self.in_tx = False

    def _hit(self, name, *a):
        self.calls.append((name, a))
        if name in self.fail:
            raise RuntimeError(f"{name} broke")

    def level(self, name):
        self._hit("level", name)
        return "L"

    @contextmanager
    def transaction(self, name):
        self.in_tx = True
        self.calls.append(("tx", (name,)))
        yield
        self.in_tx = False

    def delete_tagged(self, prefix):
        assert self.in_tx
        self._hit("delete", prefix)
        return self.removed

    def link_dwg(self, path, level):
        assert self.in_tx
        self._hit("link", path, level)
        return "linked"

    def tile_symbol(self, name):
        self._hit("symbol", name)
        return self.symbol

    def create_roof(self, plan, level, off, rtype):
        assert self.in_tx
        self._hit("roof", plan["roof"], level, off, rtype)
        return {"roof": plan["roof"]}

    def element_id(self, roof):
        return 42

    def top_face(self, roof):
        self._hit("top", roof["roof"])
        return {"origin": (0, 0, 10), "normal": (0, -0.6, 0.8), "face": "F"}

    def place_family(self, sym, top, centre, along, tag, watt):
        self._hit("family", sym, centre, along, tag, watt)
        if "family_once" in self.fail and sum(c[0] == "family" for c in self.calls) == 1:
            raise RuntimeError("first tile broke")

    def place_directshape(self, corners, normal, thick, tag):
        self._hit("ds", corners, normal, thick, tag)


def names(api):
    return [c[0] for c in api.calls]


def test_run_full_directshape(tmp_path):
    j1, j2 = tile_json(tmp_path, "R1"), tile_json(tmp_path, "R2", tiles=3)
    api = FakeApi()
    rep = br.run({"tile_jsons": f"{j1};{j2}", "dwg_path": "C:/x.dwg", "roof_offset_mm": "250",
                  "roof_type_name": "Generic 300", "link_dwg": "true"}, api)
    assert rep["ok"] and rep["removed_previous"] == 3 and rep["linked_dwg"] == "linked"
    assert [r["tiles_placed"] for r in rep["roofs"]] == [2, 3]
    assert {r["tile_mode"] for r in rep["roofs"]} == {"directshape"}
    assert rep["roofs"][0]["roof_id"] == 42 and rep["roofs"][1]["kwp_expected"] == 0.3
    assert names(api)[:4] == ["level", "tx", "delete", "link"]
    roof_call = next(c for c in api.calls if c[0] == "roof")
    assert roof_call[1][1:] == ("L", 250.0, "Generic 300")
    ds = next(c for c in api.calls if c[0] == "ds")
    corners, normal, thick, tag = ds[1]
    assert tag == "BIPV-AUTO R1 T001" and thick == pytest.approx(9 / FT)
    lift = 11.6 / FT                                      # lower edge raised on its clip
    assert corners[0][2] == pytest.approx(10 + 0.6 * (300 / FT) / 0.8 + 0.8 * lift)
    assert corners[0][1] == pytest.approx(300 / FT - 0.6 * lift)
    assert corners[2][2] == pytest.approx(10 + 0.6 * (720 / FT) / 0.8)   # upper edge on roof
    log = json.loads((tmp_path / "revit_build_log.json").read_text())
    assert log["roofs"][1]["tiles_placed"] == 3 and rep["log"].endswith("revit_build_log.json")


def test_run_family_mode_and_tags(tmp_path):
    api = FakeApi()
    rep = br.run({"tile_jsons": [str(tile_json(tmp_path))], "tile_family_type": "BIPV : A",
                  "link_dwg": False, "dwg_path": "d.dwg", "log_path": str(tmp_path / "l.json")}, api)
    assert rep["roofs"][0]["tile_mode"] == "family"
    fam = [c[1] for c in api.calls if c[0] == "family"]
    assert [f[3] for f in fam] == ["BIPV-AUTO R1 T001", "BIPV-AUTO R1 T002"]
    assert fam[0][0] == "SYM" and fam[0][2] == (1.0, 0.0) and fam[0][4] == 100.0
    assert fam[0][1][2] == pytest.approx(10 + 0.6 * (510 / FT) / 0.8)
    assert "link" not in names(api) and (tmp_path / "l.json").exists()


def test_run_missing_family_falls_back(tmp_path):
    api = FakeApi(symbol=None)
    rep = br.run({"tile_jsons": str(tile_json(tmp_path)), "tile_family_type": "Nope"}, api)
    assert rep["roofs"][0]["tile_mode"] == "directshape" and not rep["ok"]
    assert any("not loaded" in e for e in rep["errors"])


def test_run_switches_off(tmp_path):
    api = FakeApi()
    rep = br.run({"tile_jsons": str(tile_json(tmp_path)), "make_roofs": False,
                  "replace_previous": "no", "dwg_path": "d.dwg"}, api)
    assert "roof" not in names(api) and "delete" not in names(api)
    assert rep["roofs"][0]["tiles_placed"] == 0 and rep["removed_previous"] == 0
    api2 = FakeApi()
    rep2 = br.run({"tile_jsons": str(tile_json(tmp_path)), "place_tiles": 0,
                   "tile_family_type": "BIPV : A"}, api2)
    assert "symbol" not in names(api2)
    assert "roof" in names(api2) and "top" not in names(api2)
    assert rep2["roofs"][0]["tiles_placed"] == 0 and rep2["ok"]


def test_run_errors_are_reported_not_raised(tmp_path):
    good = tile_json(tmp_path)
    rep = br.run({"tile_jsons": f"{tmp_path / 'missing.json'};{good}", "dwg_path": "d.dwg"},
                 FakeApi(fail={"link"}))
    assert not rep["ok"] and rep["roofs"][0]["tiles_placed"] == 2
    assert any("missing.json" in e for e in rep["errors"])
    assert any(e.startswith("link d.dwg") for e in rep["errors"])
    rep2 = br.run({"tile_jsons": str(good)}, FakeApi(fail={"roof"}))
    assert rep2["roofs"][0]["errors"] == ["roof: roof broke"]
    assert rep2["errors"] == [] and rep2["ok"] is False
    rep3 = br.run({"tile_jsons": str(good)}, FakeApi(fail={"top"}))
    assert rep3["roofs"][0]["errors"] == ["top face: top broke"] and rep3["roofs"][0]["roof_id"]
    rep4 = br.run({"tile_jsons": str(good), "tile_family_type": "X"},
                  FakeApi(fail={"family_once"}))
    assert rep4["roofs"][0]["tiles_placed"] == 1 and rep4["roofs"][0]["errors"] == [
        "tile 1: first tile broke"]


def test_run_stops_after_five_tile_errors(tmp_path):
    rep = br.run({"tile_jsons": str(tile_json(tmp_path, tiles=9))}, FakeApi(fail={"ds"}))
    errs = rep["roofs"][0]["errors"]
    assert len(errs) == 6 and errs[-1] == "stopped after 5 tile errors"


def test_run_no_inputs():
    api = FakeApi()
    rep = br.run({}, api)
    assert not rep["ok"] and "no usable roof JSON" in rep["errors"][0]
    assert "level" in names(api) and "log" not in rep


def test_run_no_plans_no_link_skips_level():
    api = FakeApi()
    br.run({"link_dwg": False}, api)
    assert "level" not in names(api)


@pytest.mark.parametrize("v,want", [(True, True), ("YES", True), ("1", True), (" y ", True),
                                    ("false", False), ("0", False), (0, False), (None, False)])
def test_as_bool(v, want):
    assert br.as_bool(v) is want


def test_normalise_defaults_and_none():
    cfg = br.normalise({"roof_offset_mm": None, "dwg_path": '"a.dwg"; b.dwg', "link_dwg": None})
    assert cfg["roof_offset_mm"] == 0.0 and cfg["dwg_path"] == "a.dwg" and cfg["link_dwg"]
    assert br.normalise(None)["tile_jsons"] == [] and br.normalise({"roof_offset_mm": ""})[
        "roof_offset_mm"] == 0.0


def test_default_log_path(tmp_path):
    assert br.default_log_path({"log_path": "x.json", "tile_jsons": []}) == "x.json"
    assert br.default_log_path({"log_path": "", "tile_jsons": []}) == ""
    p = br.default_log_path({"log_path": "", "tile_jsons": [str(tmp_path / "a.json")]})
    assert Path(p) == tmp_path / "revit_build_log.json"


def test_real_r1_json_builds_with_fake_api(tmp_path):
    real = Path(__file__).resolve().parents[1] / "data" / "clean" / "R1 tiles.json"
    if not real.exists():
        pytest.skip("run fit_tiles.py for R1 first")
    want = json.loads(real.read_text())
    api = FakeApi()
    rep = br.run({"tile_jsons": str(real), "log_path": str(tmp_path / "log.json")}, api)
    r = rep["roofs"][0]
    assert r["tiles_placed"] == want["tiles"] > 0 and r["warnings"] == []
    assert r["kwp_expected"] == want["kwp"]
    assert r["tile_thickness_mm"] == want.get("tile_thickness_mm", 9.0)
    thick = [c[1][2] for c in api.calls if c[0] == "ds"]
    assert thick == [pytest.approx(r["tile_thickness_mm"] / FT)] * want["tiles"]


# ------------------------------------------------------------------ the .dyn graph

def test_dyn_graph_wiring(tmp_path):
    g = make_dyn.build("CPython3")
    ids = {n["Id"]: n for n in g["Nodes"]}
    py = next(n for n in g["Nodes"] if n["NodeType"] == "PythonScriptNode")
    assert py["Engine"] == "CPython3" and len(py["Inputs"]) == len(make_dyn.INPUTS)
    out_ports = {p["Id"]: nid for nid, n in ids.items() for p in n["Outputs"]}
    in_ports = {p["Id"]: nid for nid, n in ids.items() for p in n["Inputs"]}
    for c in g["Connectors"]:
        assert c["Start"] in out_ports and c["End"] in in_ports
    targets = sorted(int(p["Name"][3:-1]) for p in py["Inputs"]
                     if any(c["End"] == p["Id"] for c in g["Connectors"]))
    assert targets == list(range(len(make_dyn.INPUTS)))
    assert len({n["Id"] for n in g["Nodes"]}) == len(g["Nodes"])
    assert sum(v["IsSetAsInput"] for v in g["View"]["NodeViews"]) == len(make_dyn.INPUTS)
    assert [i["Name"] for i in g["Inputs"]] == [i[0] for i in make_dyn.INPUTS]
    bools = [n for n in g["Nodes"] if n["NodeType"] == "BooleanInputNode"]
    assert len(bools) == 4 and all(n["InputValue"] is True for n in bools)
    assert next(n for n in g["Nodes"] if n["NodeType"] == "NumberInputNode")["NumberType"] \
        == "Double"


def test_dyn_inputs_match_dynamo_main_order():
    names_in = [i[0] for i in make_dyn.INPUTS][1:]
    assert len(names_in) == 10   # dynamo_main maps IN[1:] onto its 10 keys in this order
    assert names_in[0] == "Tile JSON files" and names_in[-1] == "Replace previous run"


def test_dyn_python_code_runs_against_fake_module(tmp_path, monkeypatch):
    mod = tmp_path / "scripts"
    mod.mkdir()
    (mod / "bipv_core.py").write_text("")
    (mod / "bipv_revit.py").write_text("def dynamo_main(rest):\n    return ['got', list(rest)]\n")
    for m in ("bipv_core", "bipv_revit"):
        monkeypatch.delitem(__import__("sys").modules, m, raising=False)
    monkeypatch.setattr(__import__("sys"), "path", list(__import__("sys").path))
    ns = {"IN": [str(mod), "a", "b"]}
    exec(make_dyn.PY_CODE, ns)
    assert ns["OUT"] == ["got", ["a", "b"]]


def test_make_dyn_cli_writes_json(tmp_path):
    out = tmp_path / "g.dyn"
    assert make_dyn.main(["--out", str(out), "--engine", "PythonNet3"]) == 0
    g = json.loads(out.read_text())
    assert g["Name"] == "BIPV_Build" and any(n.get("Engine") == "PythonNet3" for n in g["Nodes"])
    assert make_dyn.build() == make_dyn.build()          # stable ids, clean diffs


def _without_paths(g):
    """The graph minus the default path values (absolute, so they differ per checkout)."""
    g = json.loads(json.dumps(g))
    for i in g["Inputs"]:
        if i["Type"] == "string":
            i["Value"] = ""
    for n in g["Nodes"]:
        if n["NodeType"] == "StringInputNode":
            n["InputValue"] = ""
    return g


def test_checked_in_dyn_is_current():
    path = Path(__file__).resolve().parents[1] / "dynamo" / "BIPV_Build.dyn"
    assert _without_paths(json.loads(path.read_text())) == _without_paths(make_dyn.build())


# ------------------------------------------------------------------ live Revit (manual)

def test_revit_adapter_live():
    if shutil.which("Revit.exe") is None and not Path(
            r"C:\Program Files\Autodesk\Revit 2027\Revit.exe").exists():
        pytest.skip("Revit not installed: run BIPV_Build.dyn by hand (see dynamo/README.md)")
    pytest.skip("Revit is installed but the adapter can only be exercised from inside Dynamo")
