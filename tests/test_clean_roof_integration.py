"""Integration: the real sample DWG through real AutoCAD (skips without accoreconsole)."""

import ezdxf
import pytest

import clean_roof as cr


def test_sample_roof_end_to_end(accoreconsole_available, tmp_path):
    out, js, dwg = tmp_path / "clean.dxf", tmp_path / "roofs.json", tmp_path / "clean.dwg"
    s = cr.run(accoreconsole_available, out, js, dwg)
    roofs = {r["id"]: r for r in s["roofs"]}
    assert len(roofs) == 5
    assert roofs["R1"]["preference"] == "MOST PREFERRED"
    assert roofs["R1"]["plan_area_m2"] == pytest.approx(140.04, abs=0.1)
    assert roofs["R5"]["preference"] == "LEAST PREFERRED"
    assert roofs["R5"]["plan_area_m2"] == pytest.approx(60.8, abs=0.1)
    assert all(r["pitch_deg"] == 8.0 for r in s["roofs"] if r["id"] != "R4")
    assert any("BIPV ROOFTILE" in n for n in roofs["R1"]["notes"])

    back = cr.dwg_to_dxf(dwg, tmp_path / "back.dxf")
    doc = ezdxf.readfile(back)
    assert doc.header["$INSUNITS"] == 4
    layers = {e.dxf.layer for e in doc.modelspace()}
    assert {cr.OUT_ROOF, cr.OUT_LABEL, cr.OUT_NOTES, "Site Boundary", "A-Stone"} <= layers
    assert not {"Plumbing", "Vehicles", "A Furniture Movable"} & layers
