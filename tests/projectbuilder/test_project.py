import json

import pytest

from projectbuilder.project import STEPS, Project


@pytest.fixture
def dwg(tmp_path):
    p = tmp_path / "plan.dwg"
    p.write_bytes(b"AC1032 fake")
    return p


def test_create_copies_input_and_writes_pending_steps(tmp_path, dwg):
    p = Project.create(tmp_path / "projects", "Maitri", dwg, "Maitri house, roof tiles")
    assert (p.root / "input" / "plan.dwg").read_bytes() == b"AC1032 fake"
    assert (p.root / "input" / "prompt.md").read_text(encoding="utf-8") == "Maitri house, roof tiles"
    assert [p.state["steps"][s]["status"] for s in STEPS] == ["pending"] * 5
    assert p.state["dwg"] == "input/plan.dwg"


def test_state_round_trips_after_open(tmp_path, dwg):
    p = Project.create(tmp_path, "A", dwg, "x")
    p.params["north_deg"] = 12.5
    p.set_status("drawing", "at_gate", summary="ok")
    q = Project.open(p.root)
    assert q.params["north_deg"] == 12.5
    assert q.state["steps"]["drawing"]["status"] == "at_gate"
    assert q.state["steps"]["drawing"]["summary"] == "ok"
    assert json.loads((p.root / "state.json").read_text(encoding="utf-8"))["name"] == "A"


def test_current_step_is_first_not_approved(tmp_path, dwg):
    p = Project.create(tmp_path, "A", dwg, "x")
    assert p.current_step() == "drawing"
    p.set_status("drawing", "approved")
    assert p.current_step() == "model"
    for s in STEPS:
        p.set_status(s, "approved")
    assert p.current_step() is None


def test_mark_stale_after_model_marks_bipv_sun_costing_only(tmp_path, dwg):
    p = Project.create(tmp_path, "A", dwg, "x")
    for s in STEPS:
        p.set_status(s, "approved")
    p.mark_stale_after("model")
    st = {s: p.state["steps"][s]["status"] for s in STEPS}
    assert st == {"drawing": "approved", "model": "approved", "bipv": "stale", "sun": "stale",
                  "costing": "stale"}


def test_mark_stale_leaves_pending_steps_pending(tmp_path, dwg):
    p = Project.create(tmp_path, "A", dwg, "x")
    p.mark_stale_after("drawing")
    assert p.state["steps"]["model"]["status"] == "pending"


def test_open_turns_running_into_failed_interrupted(tmp_path, dwg):
    p = Project.create(tmp_path, "A", dwg, "x")
    p.set_status("model", "running")
    q = Project.open(p.root)
    assert q.state["steps"]["model"]["status"] == "failed"
    assert "interrupted, press Re-run" in q.state["steps"]["model"]["problems"]


@pytest.mark.parametrize("bad", ["../x", "a/b", "a\\b", "", "  ", "con:"])
def test_name_with_path_chars_rejected(tmp_path, dwg, bad):
    with pytest.raises(ValueError):
        Project.create(tmp_path, bad, dwg, "x")


def test_existing_project_name_rejected(tmp_path, dwg):
    Project.create(tmp_path, "A", dwg, "x")
    with pytest.raises(ValueError):
        Project.create(tmp_path, "A", dwg, "x")


def test_step_dir_created_and_unknown_step_rejected(tmp_path, dwg):
    p = Project.create(tmp_path, "A", dwg, "x")
    assert p.step_dir("bipv").is_dir()
    with pytest.raises(KeyError):
        p.step_dir("nope")
    with pytest.raises(KeyError):
        p.set_status("nope", "running")
    with pytest.raises(ValueError):
        p.set_status("drawing", "weird")


def test_log_event_appends_jsonl(tmp_path, dwg):
    p = Project.create(tmp_path, "A", dwg, "x")
    p.log_event("drawing", "tool", {"name": "list_layers"})
    p.log_event("drawing", "text", {"text": "hi"})
    lines = (p.root / "log" / "drawing.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["kind"] for x in lines] == ["tool", "text"]
    assert json.loads(lines[0])["data"] == {"name": "list_layers"}


def test_list_projects(tmp_path, dwg):
    Project.create(tmp_path, "B", dwg, "x")
    Project.create(tmp_path, "A", dwg, "x")
    assert [p.name for p in Project.list(tmp_path)] == ["A", "B"]


def test_save_waits_for_a_reader_holding_state_json(tmp_path):
    """On Windows a reader with state.json open makes os.replace fail with Access denied; save must retry."""
    import threading
    import time
    dwg = tmp_path / "plan.dxf"
    dwg.write_text("0\nEOF\n")
    p = Project.create(tmp_path, "A", dwg, "x")
    f = open(p.root / "state.json", encoding="utf-8")
    threading.Timer(0.3, f.close).start()
    t0 = time.time()
    p.set_status("drawing", "at_gate")
    assert json.loads((p.root / "state.json").read_text())["steps"]["drawing"]["status"] == "at_gate"
    assert not list(p.root.glob("*.tmp"))
    assert time.time() - t0 < 3


def test_save_gives_up_after_its_retries(tmp_path, monkeypatch):
    import os
    from projectbuilder import project as project_mod
    dwg = tmp_path / "plan.dxf"
    dwg.write_text("0\nEOF\n")
    p = Project.create(tmp_path, "A", dwg, "x")

    def denied(a, b):
        raise PermissionError(5, "Access is denied")
    monkeypatch.setattr(project_mod.os, "replace", denied)
    monkeypatch.setattr(project_mod, "SAVE_RETRY_S", 0.05)
    with pytest.raises(PermissionError):
        p.save()
    assert not list(p.root.glob("*.tmp"))
