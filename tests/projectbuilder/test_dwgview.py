"""The Drawing view: the input drawing drawn as an SVG for the page (unit, smoke, integration) and its route."""

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import ezdxf
import pytest
from fakes import local_client
from test_server import FakeModels, FakePipeline

from projectbuilder import dwgview, server


def make_dxf(path: Path, text="HELLO"):
    doc = ezdxf.new()
    m = doc.modelspace()
    m.add_lwpolyline([(0, 0), (10, 0), (10, 5), (0, 5)], close=True)
    m.add_text(text, dxfattribs={"height": 1})
    doc.saveas(path)
    return path


def make_project_dir(root: Path, dwg_name="in.dxf", name="p1") -> Path:
    p = root / "projects" / name
    (p / "input").mkdir(parents=True)
    make_dxf(p / "input" / dwg_name)
    (p / "state.json").write_text(json.dumps({"name": name, "dwg": f"input/{dwg_name}", "steps": {}, "params": {}}),
                                  encoding="utf-8")
    return p


def test_render_svg_draws_the_geometry(tmp_path):
    svg = dwgview.render_svg(make_dxf(tmp_path / "a.dxf"), tmp_path / "v" / "a.svg")
    text = svg.read_text(encoding="utf-8")
    assert text.startswith("<?xml") and "<svg" in text and "<path" in text


def test_source_svg_from_a_dxf_input_is_cached_and_refreshed(tmp_path):
    p = make_project_dir(tmp_path)
    svg = dwgview.source_svg(p)
    assert svg == p / "view" / "source.svg" and svg.is_file()
    t0 = svg.stat().st_mtime_ns
    assert dwgview.source_svg(p) == svg and svg.stat().st_mtime_ns == t0           # cached, not redrawn
    dxf = p / "input" / "in.dxf"
    os.utime(dxf, (time.time() + 5, time.time() + 5))                              # the drawing changed
    dwgview.source_svg(p)
    assert svg.stat().st_mtime_ns > t0


def test_source_svg_reuses_the_drawing_steps_dxf_for_a_dwg(tmp_path):
    p = make_project_dir(tmp_path, dwg_name="in.dwg")                              # a .dwg (here: dxf bytes)
    (p / "drawing").mkdir()
    make_dxf(p / "drawing" / "drawing.dxf")
    assert dwgview.source_svg(p).is_file() and not (p / "view" / "source.dxf").exists()


def test_source_svg_converts_a_dwg_once_when_there_is_no_dxf_yet(tmp_path, monkeypatch):
    import clean_roof
    p = make_project_dir(tmp_path, dwg_name="in.dwg")
    calls = []

    def fake(dwg, dxf):
        calls.append(dwg)
        make_dxf(Path(dxf))
        return Path(dxf)
    monkeypatch.setattr(clean_roof, "dwg_to_dxf", fake)
    dwgview.source_svg(p)
    dwgview.source_svg(p)
    assert len(calls) == 1 and (p / "view" / "source.svg").is_file()


@pytest.fixture
def client(tmp_path):
    app = server.create_app(tmp_path, client_factory=lambda: SimpleNamespace(models=FakeModels()),
                            revit_factory=lambda: None, pipeline_factory=FakePipeline)
    return local_client(app), tmp_path


def test_route_serves_the_svg(client):
    c, root = client
    make_project_dir(root)
    r = c.get("/api/projects/p1/source-drawing")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml") and b"<svg" in r.content


def test_route_explains_a_drawing_that_cannot_be_drawn(client):
    c, root = client
    p = make_project_dir(root)
    (p / "input" / "in.dxf").write_text("not a dxf", encoding="utf-8")
    r = c.get("/api/projects/p1/source-drawing")
    assert r.status_code == 503 and "Could not draw" in r.json()["detail"]


def test_route_unknown_project_is_404(client):
    c, _ = client
    assert c.get("/api/projects/nope/source-drawing").status_code == 404
