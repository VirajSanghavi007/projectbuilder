"""Usability: the activity feed (what a step did, what it waits on, what it cost), API keys taken from the saved
Windows user settings, and a clear message when the port is taken."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from fakes import local_client
from projectbuilder import activity as act
from projectbuilder import llm
from projectbuilder import __main__ as main

REPO = Path(__file__).resolve().parents[2]


def ev(t, kind, **data):
    return {"t": f"2026-12-09T11:{t}", "step": "drawing", "kind": kind, "data": data}


def write_log(root: Path, step: str, events: list[dict], usage: list[dict] = ()) -> None:
    (root / "log").mkdir(parents=True, exist_ok=True)
    (root / "log" / f"{step}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    (root / "log" / "usage.jsonl").write_text("".join(json.dumps(u) + "\n" for u in usage), encoding="utf-8")


# ---------- unit: activity ----------
def test_label_uses_plain_words_and_falls_back_to_the_tool_name():
    assert act.label("list_layers") == "listing the drawing's layers"
    assert act.label("some_new_tool") == "some new tool"


def test_every_step_tool_has_a_plain_label():
    import re
    names = set()
    for f in (REPO / "projectbuilder").rglob("*.py"):
        names |= set(re.findall(r'^\s+t\("([a-z_]+)"', f.read_text(encoding="utf-8"), re.M))
        names |= set(re.findall(r'Tool\(\s*"([a-z_]+)"', f.read_text(encoding="utf-8")))
    names.discard("echo")
    assert names and names <= set(act.TOOL_LABELS), sorted(names - set(act.TOOL_LABELS))


def test_describe_times_a_finished_tool_and_reports_the_open_one():
    lines, open_tool = act.describe([
        ev("33:35", "status", status="running", mode="run"),
        ev("33:35", "tool", name="dwg_to_dxf", input={}),
        ev("33:41", "tool_result", name="dwg_to_dxf", result="{}"),
        ev("33:42", "usage", cost_usd=0.01),
        ev("33:42", "tool", name="list_layers", input={}),
    ])
    assert [l["text"] for l in lines] == ["Started", "Converting the DWG to DXF", "Done: converting the DWG to DXF (6 s)",
                                         "Listing the drawing's layers"]
    assert open_tool == {"t": "2026-12-09T11:33:42", "name": "list_layers", "label": "listing the drawing's layers"}


def test_describe_minutes_errors_text_and_status_lines():
    lines, open_tool = act.describe([
        ev("34:28", "tool", name="read_labels", input={}),
        ev("36:29", "tool_result", name="read_labels", result="{}"),
        ev("36:30", "tool", name="clean_roofs", input={}),
        ev("36:31", "tool_error", name="clean_roofs", error="ValueError: no roofs"),
        ev("36:32", "text", text="  I will   try\nagain "),
        ev("36:33", "status", status="waiting_human"),
        ev("36:40", "status", status="running", mode="answer"),
        ev("36:50", "status", status="at_gate"),
    ])
    assert [l["text"] for l in lines] == [
        "Reading the levels and labels", "Done: reading the levels and labels (2 min 1 s)",
        "Cleaning the roof outlines", "Problem while cleaning the roof outlines: ValueError: no roofs",
        "I will try again", "Stopped: it has a question for you", "Carrying on with your answer",
        "Finished: ready for your review"]
    assert [l["kind"] for l in lines][3] == "tool_error"
    assert open_tool is None


def test_a_stopped_step_has_no_open_tool_and_a_mismatched_result_has_no_time():
    lines, open_tool = act.describe([ev("1:00", "tool", name="a"), ev("1:05", "status", status="failed")])
    assert open_tool is None and lines[-1]["text"] == "Failed"
    lines, _ = act.describe([ev("1:00", "tool", name="a"), ev("1:05", "tool_result", name="b")])
    assert lines[-1]["text"] == "Done: b"


def test_duration_switches_to_minutes_at_60_s():
    assert act._duration(59.4) == "59 s" and act._duration(60) == "1 min 0 s" and act._duration(None) == ""


def test_a_result_for_another_tool_is_not_timed_and_a_result_closes_the_tool():
    lines, open_tool = act.describe([ev("01:00", "tool", name="a"), ev("01:05", "tool_result", name="b")])
    assert lines[-1]["text"] == "Done: b" and open_tool is None
    lines, open_tool = act.describe([ev("01:00", "tool", name="a"), ev("01:05", "tool_error", name="a", error="x")])
    assert open_tool is None


def test_a_bad_line_in_the_middle_of_a_log_is_skipped(tmp_path):
    (tmp_path / "log").mkdir()
    lines = [json.dumps(ev("01:00", "tool", name="a")), "not json", json.dumps(ev("01:01", "tool", name="b"))]
    (tmp_path / "log" / "sun.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert act.activity(tmp_path, "sun")["waiting_on"]["name"] == "b"


def test_long_model_text_is_cut():
    lines, _ = act.describe([ev("1:00", "text", text="x" * 1000)])
    assert len(lines[0]["text"]) == act.TEXT_MAX and lines[0]["text"].endswith("...")
    assert act.describe([ev("1:00", "text", text="   ")])[0] == []


def test_fix_status_line():
    assert act.describe([ev("1:00", "status", status="running", mode="fix")])[0][0]["text"] == "Fixing the step"


def test_latest_run_starts_at_the_last_run_or_fix_but_not_at_an_answer():
    events = [ev("1:00", "tool", name="old"),
              ev("2:00", "status", status="running", mode="run"), ev("2:01", "tool", name="a"),
              ev("3:00", "status", status="running", mode="fix"), ev("3:01", "tool", name="b"),
              ev("4:00", "status", status="running", mode="answer"), ev("4:01", "tool", name="c")]
    assert [e["data"].get("name") for e in act.latest_run(events)] == [None, "b", None, "c"]
    assert act.latest_run(events[:1]) == events[:1]          # an old log without status lines is one run


def test_activity_reads_the_logs_and_skips_a_half_written_line(tmp_path):
    write_log(tmp_path, "drawing", [ev("1:00", "status", status="running", mode="run"),
                                    ev("1:01", "usage", cost_usd=0.02), ev("1:02", "tool", name="list_layers")],
              usage=[{"cost_usd": 0.5}, {"cost_usd": None}, {"cost_usd": 0.02}])
    with open(tmp_path / "log" / "drawing.jsonl", "a", encoding="utf-8") as f:
        f.write('{"t": "2026-12-09T11:1:03", "kind": "tool_res')
    a = act.activity(tmp_path, "drawing")
    assert a["step"] == "drawing" and len(a["lines"]) == 2
    assert a["waiting_on"]["name"] == "list_layers" and a["last_t"] == "2026-12-09T11:1:02"
    assert a["run_cost_usd"] == pytest.approx(0.02) and a["project_cost_usd"] == pytest.approx(0.52)


def test_activity_of_a_step_with_no_log(tmp_path):
    assert act.activity(tmp_path, "model") == {"step": "model", "lines": [], "waiting_on": None, "last_t": None,
                                               "run_cost_usd": 0, "project_cost_usd": 0}


# ---------- unit: route ----------
def test_activity_route(tmp_path, monkeypatch):
    import io
    from projectbuilder import server
    from test_server import FakePipeline
    monkeypatch.setattr(server, "notify", lambda *a: None)
    c = local_client(server.create_app(tmp_path, client_factory=lambda: None, revit_factory=lambda: None,
                                       pipeline_factory=FakePipeline))
    assert c.post("/api/projects", data={"name": "p1", "prompt": "x"},
                  files={"dwg": ("a.dxf", io.BytesIO(b"0\nEOF\n"), "application/octet-stream")}).status_code == 200
    write_log(tmp_path / "projects" / "p1", "drawing", [ev("1:02", "tool", name="list_layers")], [{"cost_usd": 0.3}])
    r = c.get("/api/projects/p1/activity", params={"step": "drawing"})
    assert r.status_code == 200 and r.json()["waiting_on"]["name"] == "list_layers"
    assert r.json()["project_cost_usd"] == pytest.approx(0.3)
    assert c.get("/api/projects/p1/activity", params={"step": "nope"}).status_code == 404
    assert c.get("/api/projects/zz/activity", params={"step": "drawing"}).status_code == 404


# ---------- unit: runner writes the status lines the feed needs ----------
def test_runner_logs_status_lines_with_the_run_mode(tmp_path):
    from test_runner import FakeSteps, finish
    from fakes import FakeClient, msg, tool
    from projectbuilder.lessons import LessonStore
    from projectbuilder.project import Project
    from projectbuilder.runner import Pipeline
    dwg = tmp_path / "plan.dxf"
    dwg.write_text("0\nEOF\n")
    project = Project.create(tmp_path / "projects", "p1", dwg, "house")
    pipe = Pipeline(project, FakeClient([msg(tool("echo", {"x": "a"})), finish()]),
                    LessonStore(tmp_path / "l.json", corrections_path=None), None, lambda k, d: None,
                    specs=FakeSteps().specs())
    pipe.run_step("drawing").result()
    log = [json.loads(l) for l in (project.root / "log" / "drawing.jsonl").read_text().splitlines()]
    statuses = [e["data"] for e in log if e["kind"] == "status"]
    assert statuses[0] == {"status": "running", "mode": "run"} and statuses[-1] == {"status": "at_gate"}
    lines = act.activity(project.root, "drawing")["lines"]
    assert lines[0]["text"] == "Started" and lines[-1]["text"] == "Finished: ready for your review"


# ---------- unit: saved keys ----------
def test_load_saved_keys_fills_only_what_is_missing_and_returns_names():
    env = {"OPENAI_API_KEY": "already", "ANTHROPIC_API_KEY": ""}
    saved = {"ANTHROPIC_API_KEY": " sk-ant-x \n", "OPENAI_API_KEY": "other", "PB_PROVIDER": None}
    assert llm.load_saved_keys(env, read=saved.get) == ["ANTHROPIC_API_KEY"]
    assert env == {"OPENAI_API_KEY": "already", "ANTHROPIC_API_KEY": "sk-ant-x"}


def test_load_saved_keys_with_nothing_saved_or_only_spaces():
    env = {}
    assert llm.load_saved_keys(env, read=lambda n: None) == [] and env == {}
    assert llm.load_saved_keys(env, read=lambda n: "  \n") == [] and env == {}


def test_main_reports_filled_key_names_but_never_values(monkeypatch, capsys):
    monkeypatch.setattr(main, "port_in_use", lambda port, host=main.HOST: False)
    monkeypatch.setattr(llm, "load_saved_keys", lambda: ["ANTHROPIC_API_KEY"])
    monkeypatch.setattr(main, "build_app", lambda: "app")
    monkeypatch.setattr(main.uvicorn, "run", lambda *a, **k: None)
    main.main(["--no-browser", "--port", "9912"])
    out = capsys.readouterr().out
    assert "ANTHROPIC_API_KEY: not set in this window" in out and "http://127.0.0.1:9912/" in out


# ---------- unit: port ----------
def test_port_taken_message_names_the_port_and_a_free_one():
    m = main.port_taken_message(8765, 8766)
    assert "Port 8765 is already in use" in m and "http://127.0.0.1:8765/" in m and "--port 8766" in m
    assert "--port" not in main.port_taken_message(8765, None)


def test_main_exits_with_the_message_when_the_port_is_taken(monkeypatch, capsys):
    monkeypatch.setattr(main, "port_in_use", lambda port, host=main.HOST: port == 8765)
    monkeypatch.setattr(main, "build_app", lambda: pytest.fail("must not build the app"))
    with pytest.raises(SystemExit) as e:
        main.main(["--no-browser"])
    assert e.value.code == 1
    err = capsys.readouterr().err
    assert "Port 8765 is already in use" in err and "--port 8766" in err


def test_free_port_skips_taken_ports(monkeypatch):
    monkeypatch.setattr(main, "port_in_use", lambda port, host=main.HOST: port < 9003)
    assert main.free_port(9000) == 9003
    assert main.free_port(9000, tries=2) is None


# ---------- integration: real sockets, real registry ----------
def test_port_in_use_with_a_real_listener():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert main.port_in_use(port)
    assert not main.port_in_use(port)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
def test_saved_user_variable_reads_the_real_registry():
    assert llm.saved_user_variable("PB_TEST_SURELY_NOT_SET_1f3a") is None
    # TEMP is saved as a user variable on every Windows account; read it only to prove the lookup works.
    assert llm.saved_user_variable("TEMP")


# ---------- smoke: a real server refuses a taken port, and serves the feed ----------
def _start(port, root):
    env = {**os.environ, "PB_ROOT": str(root)}
    return subprocess.Popen([sys.executable, "-m", "projectbuilder", "--port", str(port), "--no-browser"], cwd=REPO,
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_real_server_serves_activity_and_a_second_one_says_the_port_is_taken(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    root = tmp_path
    proj = root / "projects" / "p1"
    proj.mkdir(parents=True)
    (proj / "state.json").write_text(json.dumps({"name": "p1", "steps": {}}), encoding="utf-8")
    write_log(proj, "drawing", [ev("1:02", "tool", name="list_layers")], [{"cost_usd": 0.25}])
    first = _start(port, root)
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/projects/p1/activity?step=drawing",
                                            timeout=1) as r:
                    body = json.loads(r.read())
                break
            except OSError:
                time.sleep(0.2)
        else:
            pytest.fail("server did not start")
        assert body["waiting_on"]["label"] == "listing the drawing's layers"
        assert body["project_cost_usd"] == pytest.approx(0.25)
        second = _start(port, root)
        _, err = second.communicate(timeout=60)
        assert second.returncode == 1 and f"Port {port} is already in use" in err
    finally:
        first.terminate()
        first.wait(10)
