"""Model type skylight on the real Yugee dome skylight DWG, through AutoCAD (accoreconsole) and steps 1 and 2."""

import json
from pathlib import Path

import pytest

from projectbuilder.project import Project
from projectbuilder.steps import SPECS, StepContext
from projectbuilder.steps import drawing as dr
from projectbuilder.steps import model as mo

ROOT = Path(__file__).resolve().parents[2]
YUGEE_DWG = ROOT / "data" / "Yugee_Yugeen_RECTANGULAR_Dome_skylight_R01.dwg"


def _tools(ctx, step="drawing"):
    return {t.name: t for t in SPECS[step].tools(ctx)}


@pytest.mark.timeout(900)
def test_yugee_drawing_builds_a_skylight(tmp_path, accoreconsole_available):
    if not YUGEE_DWG.exists():
        pytest.skip(f"{YUGEE_DWG.name} missing")
    p = Project.create(tmp_path / "projects", "yugee", YUGEE_DWG, "test")
    ctx = StepContext(project=p, revit=None)
    t = _tools(ctx)
    t["dwg_to_dxf"].fn({})
    t["list_layers"].fn({})
    t["set_params"].fn({"params_json": json.dumps({"model_type": "skylight"})})
    built = t["build_model"].fn({})
    assert built["panes"] >= 150 and 650 < built["glass_m2"] < 780
    assert built["levels"]["base"] == 17120 and built["rise_mm"] > 5000 and built["oculus_radius"] > 2000
    assert t["verify_drawing"].fn({})["problems"] == []
    assert dr.check(ctx) == []
    files = _tools(ctx, "model")["export_3d"].fn({})["files"]
    assert Path(files["glb"]).stat().st_size > 20000
    assert mo.check(ctx) == []
