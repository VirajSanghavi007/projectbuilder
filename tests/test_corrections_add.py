import pytest

import corrections as corr


def test_add_correction_writes_reviewer_row_that_resolve_uses(tmp_path):
    sheet = tmp_path / "c.xlsx"
    corr.add_correction(sheet, "P", "R1", "margin_mm", 15, "this project", "from a fix", when="2026-12-08")
    rows = corr.read_rows(sheet)
    assert len(rows) == 1
    r = rows[0]
    assert (r.project, r.roof, r.setting, r.correct, r.scope) == ("P", "R1", "margin_mm", 15, "this project")
    values, sources, _ = corr.resolve(rows, "P", "R2")
    assert values["margin_mm"] == 15.0 and sources["margin_mm"] == "this project"


def test_add_correction_rejects_unknown_setting_and_scope(tmp_path):
    with pytest.raises(ValueError):
        corr.add_correction(tmp_path / "c.xlsx", "P", "R1", "nope", 1, "this roof", "")
    with pytest.raises(ValueError):
        corr.add_correction(tmp_path / "c.xlsx", "P", "R1", "margin_mm", 1, "everywhere", "")
    with pytest.raises(ValueError):
        corr.add_correction(tmp_path / "c.xlsx", "P", "R1", "margin_mm", "abc", "this roof", "")
