"""render_preview.py: DXF -> PNG (unit, smoke, CLI and an integration run on the real drawing)."""

import subprocess
import sys
from pathlib import Path

import ezdxf
import numpy as np
import pytest
from matplotlib.image import imread

import render_preview as rp

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "render_preview.py"
REAL = ROOT / "data" / "clean" / "All roofs tiles.dxf"


def square_dxf(tmp_path):
    """A filled-in red square at (1000..2000, 1000..2000) and a blue frame round 0..10000."""
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (10000, 0), (10000, 10000), (0, 10000)], close=True,
                       dxfattribs={"color": 5})
    hatch = msp.add_hatch(color=1)
    hatch.paths.add_polyline_path([(1000, 1000), (2000, 1000), (2000, 2000), (1000, 2000)])
    p = tmp_path / "sq.dxf"
    doc.saveas(p)
    return p


def pixels(png):
    img = imread(png)
    return img[..., :3]


def redness(img):
    return ((img[..., 0] > 0.8) & (img[..., 1] < 0.3) & (img[..., 2] < 0.3)).mean()


def test_render_whole_drawing_white_background(tmp_path):
    out = rp.render(square_dxf(tmp_path), tmp_path / "sub" / "a.png", dpi=50, size=(4, 4))
    assert out == tmp_path / "sub" / "a.png"
    img = pixels(out)
    assert img.shape[:2] == (200, 200)
    assert np.allclose(img[0, 0], 1.0)                 # white corner
    assert 0 < redness(img) < 0.05                    # the small square is there, small


def test_render_view_zooms_in(tmp_path):
    dxf = square_dxf(tmp_path)
    near = pixels(rp.render(dxf, tmp_path / "near.png", view=(900, 2100, 900, 2100), dpi=50,
                            size=(4, 4)))
    away = pixels(rp.render(dxf, tmp_path / "away.png", view=(5000, 6000, 5000, 6000), dpi=50,
                            size=(4, 4)))
    assert redness(near) > 0.5 and redness(away) == 0.0


@pytest.mark.parametrize("view", [(10, 10, 0, 5), (0, 5, 9, 1), (5, 0, 0, 5)])
def test_render_bad_view(tmp_path, view):
    with pytest.raises(ValueError, match="XMIN < XMAX"):
        rp.render(square_dxf(tmp_path), tmp_path / "x.png", view=view)
    assert not (tmp_path / "x.png").exists()


def test_main_and_cli_smoke(tmp_path, capsys):
    dxf = square_dxf(tmp_path)
    assert rp.main([str(dxf), str(tmp_path / "m.png"), "--view", "900", "2100", "900", "2100",
                    "--dpi", "40", "--size", "3", "2"]) == 0
    assert capsys.readouterr().out.strip().endswith("m.png")
    img = pixels(tmp_path / "m.png")
    assert img.shape[:2] == (80, 120) and redness(img) > 0.3
    p = subprocess.run([sys.executable, str(TOOL), str(dxf), str(tmp_path / "c.png"),
                        "--dpi", "30"], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    assert pixels(tmp_path / "c.png").shape[:2] == (300, 480)        # default 16 x 10 in


@pytest.fixture
def real_drawing_available():
    if not REAL.exists():
        pytest.skip("data/clean/All roofs tiles.dxf missing (run fit_all.py first)")
    return REAL


def test_render_real_drawing(real_drawing_available, tmp_path):
    img = pixels(rp.render(real_drawing_available, tmp_path / "real.png",
                           view=(58000, 104000, 40000, 68000), dpi=40, size=(8, 5)))
    drawn = (img.sum(axis=2) < 2.7).mean()               # anything not near-white
    assert 0.01 < drawn < 0.9


def test_render_closes_its_figure(tmp_path):
    import matplotlib.pyplot as plt
    before = set(plt.get_fignums())
    rp.render(square_dxf(tmp_path), tmp_path / "f.png", dpi=20, size=(2, 2))
    assert set(plt.get_fignums()) == before
