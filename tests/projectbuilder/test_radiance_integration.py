"""Real Ladybug Tools + Radiance runs (draft quality): a tall wall shades the panel strip next to it, and the
project's north_deg turns the sky the way bipv/surfaces.tilt_azimuth reads azimuths. Skips when Radiance, the
Ladybug venv or the weather file is missing. About a minute per run."""

from pathlib import Path

import numpy as np
import pytest

from projectbuilder import radiance
from projectbuilder.bipv.surfaces import tilt_azimuth
from test_radiance import flat

DENVER = Path(r"C:\Program Files\NREL\OpenStudio CLI For Revit 2027\weather\USA_CO_Denver.Intl.AP.725650_TMY3.epw")


@pytest.fixture
def radiance_available():
    if not radiance.available():
        pytest.skip("Ladybug venv or Radiance not installed")
    if not DENVER.is_file():
        pytest.skip(f"weather file missing: {DENVER}")


def wall(start, end, top=7000.0):
    return {"kind": "wall", "thickness": 200, "start": start, "end": end, "base": 0.0, "top": top,
            "attach_roof": None, "outside": None}


def strip_irradiation(tmp_path, model, panels, north):
    irr, hours, owner = radiance.simulate(tmp_path, model, panels, DENVER, north_deg=north, quality="draft",
                                          workers=16)
    owner = np.asarray(owner)
    return [float(irr[owner == i].mean(axis=0).sum()) / 1000.0 for i in range(len(panels))]


def test_wall_south_of_panels_shades_the_near_strip(tmp_path, radiance_available):
    """North up (north_deg 0): a 7 m wall just south (y = -500) of two 4 m x 1 m strips at 3 m height."""
    model = {"walls": [wall([0, -500], [4000, -500])]}
    near, far = flat("near", 0, 1000), flat("far", 3000, 4000)
    k_near, k_far = strip_irradiation(tmp_path, model, [near, far], 0.0)
    assert 1200 < k_far < 2400                            # Denver horizontal is about 1,700 kWh/m2 a year
    assert k_near < 0.75 * k_far


def test_north_deg_turns_the_sky(tmp_path, radiance_available):
    """north_deg 90: drawing +x faces azimuth 180 (south), so a wall on the +x side shades the strip next to
    it; drawing -x faces north, so the same wall there hardly matters."""
    assert tilt_azimuth([1, 0, 0], 90.0)[1] == pytest.approx(180.0)
    near, far = flat("near", 0, 4000, x0=3000, x1=4000), flat("far", 0, 4000, x0=0, x1=1000)
    south_wall = {"walls": [wall([4500, 0], [4500, 4000])]}
    k_near, k_far = strip_irradiation(tmp_path / "a", south_wall, [near, far], 90.0)
    assert k_near < 0.75 * k_far
    north_wall = {"walls": [wall([-500, 0], [-500, 4000])]}
    n_far, n_near = strip_irradiation(tmp_path / "b", north_wall, [near, far], 90.0)
    assert n_near > 0.85 * n_far                          # the strip beside a north wall keeps most of its sun
