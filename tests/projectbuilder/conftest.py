import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


import pytest  # noqa: E402

DATA = Path(__file__).resolve().parents[2] / "data"


def _converted(tmp_path_factory, dwg_name, dxf_name):
    import clean_roof
    dwg = DATA / dwg_name
    if not Path(clean_roof.ACCORECONSOLE).exists():
        pytest.skip("AutoCAD accoreconsole.exe not installed")
    if not dwg.exists():
        pytest.skip(f"data/{dwg_name} missing")
    out = tmp_path_factory.mktemp("real") / dxf_name
    clean_roof.dwg_to_dxf(dwg, out)
    return out


@pytest.fixture(scope="session")
def maitri_dxf_available(tmp_path_factory):
    """The Maitri architectural DWG as DXF (AutoCAD), converted once per worker; skips without AutoCAD."""
    return _converted(tmp_path_factory, "261017_Maitri_Architectural Drawings.dwg", "maitri.dxf")


@pytest.fixture(scope="session")
def yugee_dxf_available(tmp_path_factory):
    """The Yugee dome skylight DWG as DXF (AutoCAD); skips without AutoCAD."""
    return _converted(tmp_path_factory, "Yugee_Yugeen_RECTANGULAR_Dome_skylight_R01.dwg", "yugee.dxf")
