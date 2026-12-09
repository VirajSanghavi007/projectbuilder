"""clean_roof.save_dxf: the cleaned DXF is written even when a dimension style points at an arrowhead block the
drawing never defined (the Yugee sheet: Block "_OBLIQUE" does not exist)."""

import ezdxf
import pytest

import clean_roof


def _doc_with_missing_arrow(name="_OBLIQUE", attr="dimblk"):
    doc = ezdxf.new("R2018")
    doc.dimstyles.get("Standard").dxf.set(attr, name)
    assert name not in doc.blocks
    return doc


def test_saveas_alone_fails_on_the_missing_arrow_block(tmp_path):
    """The bug itself: this is what clean_roofs hit on the Yugee drawing."""
    with pytest.raises(ezdxf.DXFValueError, match="_OBLIQUE"):
        _doc_with_missing_arrow().saveas(tmp_path / "x.dxf")


def test_save_dxf_writes_the_file_and_keeps_the_dimstyle(tmp_path):
    doc = _doc_with_missing_arrow()
    out = clean_roof.save_dxf(doc, tmp_path / "x.dxf")
    assert out == tmp_path / "x.dxf" and out.stat().st_size > 0
    back = ezdxf.readfile(str(out))
    assert back.dimstyles.get("Standard").dxf.dimblk == "_OBLIQUE"
    assert "_OBLIQUE" in back.blocks


@pytest.mark.parametrize("attr", ["dimblk", "dimblk1", "dimblk2", "dimldrblk"])
def test_every_arrow_slot_is_repaired(tmp_path, attr):
    doc = _doc_with_missing_arrow("_DOT", attr)
    clean_roof.save_dxf(doc, tmp_path / "x.dxf")
    assert "_DOT" in ezdxf.readfile(str(tmp_path / "x.dxf")).blocks


def test_unknown_arrow_name_still_saves(tmp_path):
    doc = _doc_with_missing_arrow("MY_OWN_ARROW")
    assert clean_roof.save_dxf(doc, tmp_path / "x.dxf").is_file()


def test_nothing_to_repair_changes_nothing(tmp_path):
    doc = ezdxf.new("R2018")
    before = sorted(b.name for b in doc.blocks)
    assert clean_roof.repair_arrow_blocks(doc) == []
    assert sorted(b.name for b in doc.blocks) == before
    clean_roof.save_dxf(doc, tmp_path / "x.dxf")


def test_repair_reports_what_it_added():
    assert clean_roof.repair_arrow_blocks(_doc_with_missing_arrow()) == ["_OBLIQUE"]


def test_clean_roofs_tool_writes_roofs_clean_dxf_when_a_dimstyle_lacks_its_arrow(tmp_path, monkeypatch):
    """The walls_roofs tool: no 'roofs_clean.dxf not written' warning any more. The file the tool reads is
    swapped for an in-memory drawing whose dimstyle has the missing arrow (a DXF cannot hold one)."""
    from projectbuilder.project import Project
    from projectbuilder.steps import SPECS, StepContext
    src = tmp_path / "plan.dxf"
    doc = ezdxf.new("R2018")
    doc.layers.add("A Roof")
    doc.modelspace().add_lwpolyline([(0, 0), (8000, 0), (8000, 6000), (0, 6000)], close=True,
                                    dxfattribs={"layer": "A Roof"})
    doc.saveas(src)
    p = Project.create(tmp_path / "projects", "r1", src, "test")
    d = p.step_dir("drawing")
    (d / "drawing.dxf").write_bytes(src.read_bytes())
    broken = _doc_with_missing_arrow()
    broken.layers.add("A Roof")
    broken.modelspace().add_lwpolyline([(0, 0), (8000, 0), (8000, 6000), (0, 6000)], close=True,
                                       dxfattribs={"layer": "A Roof"})
    monkeypatch.setattr(ezdxf, "readfile", lambda *a, **k: broken)
    tool = {t.name: t for t in SPECS["drawing"].tools(StepContext(project=p))}["clean_roofs"]
    out = tool.fn({})
    assert "warning" not in out and (d / "roofs_clean.dxf").stat().st_size > 0


def test_standard_arrow_gets_its_drawn_shape():
    doc = _doc_with_missing_arrow("_OBLIQUE")
    clean_roof.repair_arrow_blocks(doc)
    assert len(doc.blocks.get("_OBLIQUE")) > 0                           # ezdxf drew the tick, not an empty block


def test_arrow_block_the_drawing_defines_is_left_alone():
    doc = ezdxf.new("R2018")
    blk = doc.blocks.new("MY_ARROW")
    blk.add_line((0, 0), (1, 1))
    doc.dimstyles.get("Standard").dxf.dimblk = "MY_ARROW"
    assert clean_roof.repair_arrow_blocks(doc) == []
    assert len(doc.blocks.get("MY_ARROW")) == 1
