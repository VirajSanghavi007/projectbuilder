"""Render a DXF to a PNG (white background) for a quick look, optionally zoomed to a box.

    python tools/render_preview.py "data/clean/All roofs tiles.dxf" "data/clean/All roofs tiles preview.png"
        [--view XMIN XMAX YMIN YMAX] [--dpi 200] [--size 16 10]

--view is in drawing units (mm here); without it the whole drawing is shown.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import ezdxf


def render(dxf: Path, png: Path, view=None, dpi: int = 200, size=(16.0, 10.0)) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.config import BackgroundPolicy, Configuration
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend

    if view is not None:
        xmin, xmax, ymin, ymax = view
        if xmin >= xmax or ymin >= ymax:
            raise ValueError("view needs XMIN < XMAX and YMIN < YMAX")
    doc = ezdxf.readfile(dxf)
    fig = plt.figure(figsize=size)
    ax = fig.add_axes([0, 0, 1, 1])
    cfg = Configuration(background_policy=BackgroundPolicy.WHITE)
    backend = MatplotlibBackend(ax, adjust_figure=False)   # keep the asked-for figure size
    Frontend(RenderContext(doc), backend, config=cfg).draw_layout(doc.modelspace(), finalize=True)
    if view is not None:
        ax.set_xlim(xmin, xmax)
        ax.set_ylim(ymin, ymax)
    ax.set_aspect("equal", adjustable="datalim")
    png = Path(png)
    png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png, dpi=dpi, facecolor="white")
    plt.close(fig)
    return png


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("dxf", type=Path)
    ap.add_argument("png", type=Path)
    ap.add_argument("--view", type=float, nargs=4, metavar=("XMIN", "XMAX", "YMIN", "YMAX"))
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--size", type=float, nargs=2, default=(16.0, 10.0),
                    metavar=("W_IN", "H_IN"), help="figure size, inches")
    a = ap.parse_args(argv)
    print(render(a.dxf, a.png, a.view, a.dpi, tuple(a.size)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
