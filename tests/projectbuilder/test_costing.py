"""projectbuilder.costing and step 5: quantities, the costing workbook, rates file."""

import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from projectbuilder import costing
from projectbuilder.project import Project
from projectbuilder.steps import SPECS, StepContext
from projectbuilder.steps import costing as cs

ROOT = Path(__file__).resolve().parents[2]


def panel(pid, kind="roof_tiles", surface="roof:R1", watt=100, area=0.5, name="Tile", placeholder=False,
          price_key=None):
    return {"id": pid, "kind": kind, "surface": surface, "watt": watt, "area_m2": area, "name": name,
            "price_key": price_key or f"{kind}:{name}", "placeholder": placeholder}


PANELS = [panel("a"), panel("b"), panel("c", surface="roof:R2"),
          panel("d", "spandrel", "wall:0", 120, 0.72, "Span", True)]
YIELDS = [{"surface": "roof:R1", "kind": "roof_tiles", "kwh_year": 320.0, "kwp": 0.2},
          {"surface": "roof:R2", "kind": "roof_tiles", "kwh_year": 150.0, "kwp": 0.1},
          {"surface": "wall:0", "kind": "spandrel", "kwh_year": 80.0, "kwp": 0.12}]


def test_quantities_group_by_kind_and_surface():
    rows = costing.quantities(PANELS, YIELDS)
    by = {(r["kind"], r["surface"]): r for r in rows}
    r1 = by[("roof_tiles", "roof:R1")]
    assert r1["count"] == 2 and r1["area_m2"] == pytest.approx(1.0) and r1["kwp"] == pytest.approx(0.2)
    assert r1["kwh_year"] == pytest.approx(320.0) and r1["price_key"] == "roof_tiles:Tile"
    assert r1["placeholder"] is False and r1["name"] == "Tile"
    assert by[("spandrel", "wall:0")]["placeholder"] is True
    assert len(rows) == 3


def test_quantities_split_kwh_between_price_keys_by_kwp():
    ps = [panel("a"), panel("b", watt=300, name="Big")]
    rows = costing.quantities(ps, [{"surface": "roof:R1", "kind": "roof_tiles", "kwh_year": 400.0, "kwp": 0.4}])
    by = {r["name"]: r for r in rows}
    assert by["Tile"]["kwh_year"] == pytest.approx(100.0) and by["Big"]["kwh_year"] == pytest.approx(300.0)


def test_quantities_without_yields_gives_zero_kwh():
    rows = costing.quantities([panel("a")], [])
    assert rows[0]["kwh_year"] == 0.0


def _sheet(path):
    wb = load_workbook(path)
    ws = wb["Quantities"]
    head = [c.value for c in ws[1]]
    return wb, ws, head


def test_amount_is_formula_and_rate_blank_without_rates(tmp_path):
    out = costing.write_costing(costing.quantities(PANELS, YIELDS), tmp_path / "costing.xlsx")
    wb, ws, head = _sheet(out)
    assert set(wb.sheetnames) == {"Quantities", "Summary", "Notes"}
    rate_col, amt_col, cnt_col = head.index("Rate") + 1, head.index("Amount") + 1, head.index("Count") + 1
    for r in range(2, ws.max_row + 1):
        assert ws.cell(r, rate_col).value is None
        f = ws.cell(r, amt_col).value
        assert isinstance(f, str) and f.startswith("=")
        assert f"{ws.cell(r, cnt_col).column_letter}{r}" in f and f"{ws.cell(r, rate_col).column_letter}{r}" in f


def rates_file(tmp_path, rates, placeholder=False, currency="INR"):
    p = tmp_path / "rates.json"
    p.write_text(json.dumps({"placeholder": placeholder, "currency": currency, "note": "from sheet 3",
                             "rates": rates}))
    return p


def test_rates_file_fills_rate(tmp_path):
    rp = rates_file(tmp_path, {"roof_tiles:Tile": {"rate": 5000, "unit": "each"}})
    out = costing.write_costing(costing.quantities(PANELS, YIELDS), tmp_path / "c.xlsx", rates=rp)
    wb, ws, head = _sheet(out)
    rows = {(ws.cell(r, 1).value, ws.cell(r, 2).value): r for r in range(2, ws.max_row + 1)}
    r = rows[("roof_tiles", "roof:R1")]
    assert ws.cell(r, head.index("Rate") + 1).value == 5000
    assert ws.cell(r, head.index("Unit") + 1).value == "each"
    assert ws.cell(rows[("spandrel", "wall:0")], head.index("Rate") + 1).value is None
    assert ws.cell(r, head.index("Currency") + 1).value == "INR"


def test_type_fallback_rate_and_unit_m2_multiplies_area(tmp_path):
    rp = rates_file(tmp_path, {"spandrel:*": {"rate": 4500, "unit": "m2"}})
    out = costing.write_costing(costing.quantities(PANELS, YIELDS), tmp_path / "c.xlsx", rates=rp)
    wb, ws, head = _sheet(out)
    r = next(r for r in range(2, ws.max_row + 1) if ws.cell(r, 1).value == "spandrel")
    f = ws.cell(r, head.index("Amount") + 1).value
    area = ws.cell(r, head.index("Area (m2)") + 1).coordinate
    assert area in f and ws.cell(r, head.index("Rate") + 1).value == 4500


def test_rate_unit_kwp_multiplies_kwp(tmp_path):
    rp = rates_file(tmp_path, {"roof_tiles:*": {"rate": 50000, "unit": "kWp"}})
    out = costing.write_costing(costing.quantities(PANELS, YIELDS), tmp_path / "c.xlsx", rates=rp)
    wb, ws, head = _sheet(out)
    f = ws.cell(2, head.index("Amount") + 1).value
    assert ws.cell(2, head.index("kWp") + 1).coordinate in f


def test_load_rates_rejects_bad_unit(tmp_path):
    with pytest.raises(ValueError, match="unit"):
        costing.load_rates(rates_file(tmp_path, {"x:*": {"rate": 1, "unit": "box"}}))
    with pytest.raises(ValueError, match="rate"):
        costing.load_rates(rates_file(tmp_path, {"x:*": {"rate": "cheap", "unit": "each"}}))
    with pytest.raises(ValueError, match="rate"):
        costing.load_rates(rates_file(tmp_path, {"x:*": {"rate": -5, "unit": "each"}}))
    p = tmp_path / "r.json"
    p.write_text("[1, 2]")
    with pytest.raises(ValueError, match="rates"):
        costing.load_rates(p)


def _notes(path):
    return [c.value for c in load_workbook(path)["Notes"]["A"] if c.value]


def test_placeholders_listed_in_notes(tmp_path):
    out = costing.write_costing(costing.quantities(PANELS, YIELDS), tmp_path / "c.xlsx")
    notes = _notes(out)
    assert any("spandrel" in n and "Span" in n and "placeholder" in n.lower() for n in notes)
    assert any("Prices: to come from the costing sheets" in n for n in notes)


def test_placeholder_rates_file_said_in_notes(tmp_path):
    rp = rates_file(tmp_path, {"roof_tiles:*": {"rate": None, "unit": "each"}}, placeholder=True)
    notes = _notes(costing.write_costing(costing.quantities(PANELS, YIELDS), tmp_path / "c.xlsx", rates=rp))
    assert any("placeholder, not real prices" in n for n in notes)
    real = rates_file(tmp_path, {"roof_tiles:*": {"rate": 10, "unit": "each"}})
    notes = _notes(costing.write_costing(costing.quantities(PANELS, YIELDS), tmp_path / "d.xlsx", rates=real))
    assert not any("placeholder, not real prices" in n for n in notes) and any("from sheet 3" in n for n in notes)


def test_summary_totals_per_kind(tmp_path):
    out = costing.write_costing(costing.quantities(PANELS, YIELDS), tmp_path / "c.xlsx")
    ws = load_workbook(out)["Summary"]
    vals = {ws.cell(r, 1).value: [ws.cell(r, c).value for c in range(2, 6)] for r in range(2, ws.max_row + 1)}
    assert vals["roof_tiles"][:4] == [3, pytest.approx(1.5), pytest.approx(0.3), pytest.approx(470.0)]
    assert vals["Total"][:4] == [4, pytest.approx(2.22), pytest.approx(0.42), pytest.approx(550.0)]


def test_shipped_rates_file_is_placeholder_without_prices():
    r = costing.load_rates(costing.DEFAULT_RATES)
    assert costing.DEFAULT_RATES == ROOT / "rates" / "rates.json"
    assert r["placeholder"] is True and r["rates"]
    assert all(v["rate"] is None for v in r["rates"].values())
    from projectbuilder.bipv import KINDS
    assert {f"{k}:*" for k in KINDS} <= set(r["rates"])


def test_rates_doc_matches_units():
    doc = (ROOT / "docs" / "formats" / "rates.md").read_text(encoding="utf-8")
    for u in costing.UNITS:
        assert f"`{u}`" in doc


# ---------- step 5 ----------

def _ctx(tmp_path, panels=PANELS, yields=YIELDS):
    tmp_path.mkdir(parents=True, exist_ok=True)
    dwg = tmp_path / "plan.dxf"
    dwg.write_text("0\nEOF\n")
    p = Project.create(tmp_path / "projects", "c1", dwg, "test house")
    if panels is not None:
        (p.step_dir("bipv") / "panels.json").write_text(json.dumps(panels))
    if yields is not None:
        (p.step_dir("sun") / "yields.json").write_text(json.dumps(yields))
    return StepContext(project=p)


def _tools(ctx):
    return {t.name: t for t in SPECS["costing"].tools(ctx)}


def test_spec_registered_with_tools(tmp_path):
    assert set(_tools(_ctx(tmp_path))) == {"build_costing", "set_rates_file"}


def test_build_costing_writes_workbook_with_default_rates(tmp_path):
    ctx = _ctx(tmp_path)
    out = _tools(ctx)["build_costing"].fn({})
    d = ctx.project.step_dir("costing")
    assert (d / "costing.xlsx").is_file() and out["rows"] == 3
    assert out["rates_file"] == str(costing.DEFAULT_RATES) and out["rates_placeholder"] is True
    assert cs.check(ctx) == []


def test_set_rates_file_only_inside_project(tmp_path):
    ctx = _ctx(tmp_path)
    t = _tools(ctx)["set_rates_file"]
    with pytest.raises(ValueError, match="project folder"):
        t.fn({"path": "../../rates.json"})
    with pytest.raises(FileNotFoundError):
        t.fn({"path": "input/rates.json"})
    rp = ctx.project.root / "input" / "rates.json"
    rp.write_text(json.dumps({"placeholder": False, "currency": "INR", "rates": {"roof_tiles:*": {"rate": 7,
                                                                                                "unit": "each"}}}))
    assert t.fn({"path": "input/rates.json"})["rates"] == 1
    assert ctx.project.params["rates_file"] == "input/rates.json"
    _tools(ctx)["build_costing"].fn({})
    wb, ws, head = _sheet(ctx.project.step_dir("costing") / "costing.xlsx")
    assert ws.cell(2, head.index("Rate") + 1).value == 7


def test_set_rates_file_rejects_bad_file(tmp_path):
    ctx = _ctx(tmp_path)
    (ctx.project.root / "input" / "r.json").write_text(json.dumps({"rates": {"a": {"rate": 1, "unit": "kg"}}}))
    with pytest.raises(ValueError, match="unit"):
        _tools(ctx)["set_rates_file"].fn({"path": "input/r.json"})
    assert "rates_file" not in ctx.project.params


def test_build_costing_needs_panels(tmp_path):
    ctx = _ctx(tmp_path, panels=None)
    with pytest.raises(FileNotFoundError, match="step 3"):
        _tools(ctx)["build_costing"].fn({})


def test_check_flags_missing_and_empty(tmp_path):
    ctx = _ctx(tmp_path)
    assert any("build_costing" in p for p in cs.check(ctx))
    ctx2 = _ctx(tmp_path / "b", panels=[])
    _tools(ctx2)["build_costing"].fn({})
    assert any("no rows" in p for p in cs.check(ctx2))


def test_gate_shows_rows_totals_and_placeholder_notes(tmp_path):
    ctx = _ctx(tmp_path)
    _tools(ctx)["build_costing"].fn({})
    g = cs.gate(ctx)
    assert g["tables"][0]["columns"][:3] == ["Kind", "Surface", "Name"] and len(g["tables"][0]["rows"]) == 3
    assert g["metrics"]["panels"] == 4 and g["metrics"]["kwp"] == pytest.approx(0.42)
    assert g["files"] == ["costing/costing.xlsx"]
    assert any("placeholder" in n for n in g["notes"])


def test_brief():
    b = SPECS["costing"].brief()
    for w in ("build_costing", "set_rates_file", "placeholder", "Never invent"):
        assert w in b
    assert "—" not in b


def test_quantities_add_yield_rows_of_one_surface_and_kind():
    ys = [{"surface": "roof:R1", "kind": "roof_tiles", "kwh_year": 100.0},
          {"surface": "roof:R1", "kind": "roof_tiles", "kwh_year": 50.0}]
    assert costing.quantities([panel("a")], ys)[0]["kwh_year"] == pytest.approx(150.0)


def test_step_uses_yields_and_says_rates_are_placeholder(tmp_path):
    ctx = _ctx(tmp_path, panels=[panel("a"), panel("b")])
    _tools(ctx)["build_costing"].fn({})
    rows = json.loads((ctx.project.step_dir("costing") / "costing.json").read_text())
    assert rows[0]["kwh_year"] == pytest.approx(320.0)
    assert any("rates are a placeholder" in n for n in cs.gate(ctx)["notes"])
