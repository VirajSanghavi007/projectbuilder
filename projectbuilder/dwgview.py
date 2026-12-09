"""The source drawing as an SVG for the page, so a reviewer can check the agent's words against the real DWG.

The DWG is converted to DXF once (AutoCAD's accoreconsole; a .dxf upload is used as it is, and the drawing step's
own drawing/drawing.dxf is reused when it exists), then drawn with ezdxf in black on white. The SVG is cached in
projects/<name>/view/ and redrawn only when the DXF is newer.
"""

from __future__ import annotations

import json
from pathlib import Path

from projectbuilder import steps as _steps  # noqa: F401  (puts tools/ on sys.path for clean_roof)


def render_svg(dxf: Path, svg: Path) -> Path:
    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext, layout, svg as svg_mod
    from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration

    doc = ezdxf.readfile(str(dxf))
    config = Configuration(background_policy=BackgroundPolicy.WHITE, color_policy=ColorPolicy.BLACK,
                           min_lineweight=0.35, lineweight_scaling=2.0)
    backend = svg_mod.SVGBackend()
    Frontend(RenderContext(doc), backend, config=config).draw_layout(doc.modelspace())
    page = layout.Page(0, 0, layout.Units.mm, margins=layout.Margins.all(5))
    svg.parent.mkdir(parents=True, exist_ok=True)
    svg.write_text(backend.get_string(page), encoding="utf-8")
    return svg


def source_svg(project_root: Path) -> Path:
    """projects/<name>/view/source.svg, made (or refreshed) from the project's input drawing."""
    root = Path(project_root)
    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    src = root / state["dwg"]
    view = root / "view"
    if src.suffix.lower() == ".dxf":
        dxf = src
    elif (root / "drawing" / "drawing.dxf").is_file():
        dxf = root / "drawing" / "drawing.dxf"
    else:
        dxf = view / "source.dxf"
        if not dxf.is_file():
            view.mkdir(exist_ok=True)
            import clean_roof
            clean_roof.dwg_to_dxf(src, dxf)
    svg = view / "source.svg"
    if not svg.is_file() or svg.stat().st_mtime < dxf.stat().st_mtime:
        render_svg(dxf, svg)
    return svg
