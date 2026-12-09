"""Server: routes, file guard, uploads, lessons, SSE, notifications, health, __main__ binding, real uvicorn smoke."""

import io
import json
import socket
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import local_client
from fastapi.testclient import TestClient  # noqa: F401

from projectbuilder import server
from projectbuilder.project import Project

REPO = Path(__file__).resolve().parents[2]


def done(value=None) -> Future:
    f = Future()
    f.set_result(value)
    return f


class FakePipeline:
    """Records calls; on_event is kept so tests can push events like the real runner does."""
    made = []

    def __init__(self, project, client, lessons, revit, on_event):
        self.project, self.on_event, self.calls = project, on_event, []
        FakePipeline.made.append(self)

    def __getattr__(self, name):
        if name in ("run_step", "approve", "rerun", "fix", "answer"):
            return lambda *a: (self.calls.append((name, *a)), done())[1]
        raise AttributeError(name)

    def save_lesson(self, step, rule, scope, surface=None, setting=None):
        self.calls.append(("save_lesson", step, rule, scope, surface))
        return SimpleNamespace(id="L1", rule=rule)


class FakeModels:
    def __init__(self, ok=True):
        self.ok, self.n = ok, 0

    def retrieve(self, model):
        self.n += 1
        if not self.ok:
            raise RuntimeError("no credentials")
        return SimpleNamespace(id=model)


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    FakePipeline.made.clear()
    notes = []
    models = FakeModels()
    monkeypatch.setattr(server, "notify", lambda title, text: notes.append((title, text)))
    app = server.create_app(tmp_path, client_factory=lambda: SimpleNamespace(models=models),
                            revit_factory=lambda: None, pipeline_factory=FakePipeline)
    return local_client(app), tmp_path, notes, models


def make_project(c, name="p1", suffix=".dxf", prompt="Maitri house"):
    return c.post("/api/projects", data={"name": name, "prompt": prompt},
                  files={"dwg": (f"plan{suffix}", io.BytesIO(b"0\nEOF\n"), "application/octet-stream")})


# ---------- unit ----------
def test_health_reports_three_flags(app_env, monkeypatch):
    c, root, _, models = app_env
    monkeypatch.setattr(server, "ACCORECONSOLE", root / "nope.exe")
    monkeypatch.setattr(server, "PYREVIT", root / "pyrevit.exe")
    (root / "pyrevit.exe").write_text("x")
    h = c.get("/api/health").json()
    assert h["llm"] is True and h["accoreconsole"] is False and h["pyrevit"] is True
    assert h["provider"] in ("openai", "claude")
    from projectbuilder import llm
    assert h["models"] == {"step": llm.model_for("step", h["provider"]), "fix": llm.model_for("fix", h["provider"])}
    c.get("/api/health")
    assert models.n == 1   # checked once, then cached


def test_health_llm_false_when_credentials_fail(tmp_path, monkeypatch):
    app = server.create_app(tmp_path, client_factory=lambda: SimpleNamespace(models=FakeModels(ok=False)),
                            revit_factory=lambda: None, pipeline_factory=FakePipeline)
    assert local_client(app).get("/api/health").json()["llm"] is False


def test_health_llm_false_when_client_cannot_be_made(tmp_path):
    def boom():
        raise RuntimeError("no sdk")
    app = server.create_app(tmp_path, client_factory=boom, revit_factory=lambda: None,
                            pipeline_factory=FakePipeline)
    assert local_client(app).get("/api/health").json()["llm"] is False


def test_create_project_rejects_non_drawing_upload(app_env):
    c, root, _, _ = app_env
    r = make_project(c, suffix=".pdf")
    assert r.status_code == 400 and "dwg" in r.json()["detail"].lower()
    assert not (root / "projects" / "p1").exists()


def test_create_and_list_and_get_project(app_env):
    c, root, _, _ = app_env
    r = make_project(c)
    assert r.status_code == 200 and r.json()["name"] == "p1"
    assert (root / "projects" / "p1" / "input" / "plan.dxf").is_file()
    assert [p["name"] for p in c.get("/api/projects").json()] == ["p1"]
    st = c.get("/api/projects/p1").json()
    assert st["prompt"] == "Maitri house" and st["steps"]["drawing"]["status"] == "pending"


def test_create_project_bad_name_or_duplicate_is_400(app_env):
    c, _, _, _ = app_env
    assert make_project(c, name="../x").status_code == 400
    assert make_project(c).status_code == 200
    assert make_project(c).status_code == 400


def test_unknown_project_is_404(app_env):
    c, _, _, _ = app_env
    assert c.get("/api/projects/nope").status_code == 404
    assert c.post("/api/projects/nope/start").status_code == 404


def test_start_runs_the_first_step(app_env):
    c, _, _, _ = app_env
    make_project(c)
    assert c.post("/api/projects/p1/start").status_code == 200
    assert FakePipeline.made[0].calls == [("run_step", "drawing")]


def test_fix_route_calls_pipeline_fix(app_env):
    c, _, _, _ = app_env
    make_project(c)
    r = c.post("/api/projects/p1/steps/model/fix", json={"text": "make the roof 8 degrees"})
    assert r.status_code == 200
    assert FakePipeline.made[0].calls == [("fix", "model", "make the roof 8 degrees")]


def test_step_routes_call_the_pipeline(app_env):
    c, _, _, _ = app_env
    make_project(c)
    c.post("/api/projects/p1/steps/drawing/approve")
    c.post("/api/projects/p1/steps/drawing/answer", json={"text": "north is up"})
    c.post("/api/projects/p1/steps/drawing/rerun")
    c.post("/api/projects/p1/steps/drawing/lesson", json={"rule": "r", "scope": "project"})
    assert FakePipeline.made[0].calls == [("approve", "drawing"), ("answer", "drawing", "north is up"),
                                          ("rerun", "drawing"), ("save_lesson", "drawing", "r", "project", None)]
    assert len(FakePipeline.made) == 1   # one pipeline per project


def test_pipeline_refusal_is_409_and_unknown_step_404(app_env):
    c, _, _, _ = app_env
    make_project(c)
    pipe = c.get("/api/projects/p1") and None
    c.post("/api/projects/p1/start")
    p = FakePipeline.made[0]

    def refuse(*a):
        raise ValueError("step drawing can be approved only at_gate")
    p.approve = refuse
    r = c.post("/api/projects/p1/steps/drawing/approve")
    assert r.status_code == 409 and "at_gate" in r.json()["detail"]
    assert c.post("/api/projects/p1/steps/nope/approve").status_code == 404


def test_empty_fix_text_is_422(app_env):
    c, _, _, _ = app_env
    make_project(c)
    assert c.post("/api/projects/p1/steps/model/fix", json={"text": "  "}).status_code == 422


def test_file_route_blocks_path_escape(app_env):
    c, root, _, _ = app_env
    make_project(c)
    (root / "secret.txt").write_text("no")
    (root / "projects" / "p1" / "steps").mkdir(exist_ok=True)
    (root / "projects" / "p1" / "steps" / "a.txt").write_text("yes")
    assert c.get("/api/projects/p1/files/steps/a.txt").text == "yes"
    for bad in ("../../secret.txt", "..%2F..%2Fsecret.txt", "%2E%2E/%2E%2E/secret.txt"):
        assert c.get(f"/api/projects/p1/files/{bad}").status_code == 404, bad
    assert c.get("/api/projects/p1/files/steps/missing.txt").status_code == 404


def test_project_name_cannot_leave_the_projects_folder(app_env):
    c, root, _, _ = app_env
    (root / "other").mkdir()
    (root / "other" / "state.json").write_text('{"name": "other", "steps": {}}')
    assert c.get("/api/projects/..%5Cother").status_code == 404


def test_file_route_blocks_absolute_path(app_env):
    c, root, _, _ = app_env
    make_project(c)
    (root / "secret.txt").write_text("no")
    target = str(root / "secret.txt").replace("\\", "/")
    assert c.get(f"/api/projects/p1/files/{target}").status_code == 404


def test_upload_components_file_goes_into_input(app_env):
    c, root, _, _ = app_env
    make_project(c)
    r = c.post("/api/projects/p1/inputs", files={"file": ("../../evil components.json", io.BytesIO(b"{}"),
                                                          "application/json")})
    assert r.status_code == 200 and r.json()["path"] == "input/evil components.json"
    assert (root / "projects" / "p1" / "input" / "evil components.json").read_bytes() == b"{}"
    bad = c.post("/api/projects/p1/inputs", files={"file": ("x.exe", io.BytesIO(b"MZ"), "application/x")})
    assert bad.status_code == 400


def test_lessons_routes(app_env):
    c, root, _, _ = app_env
    lessons = c.app.state.lessons
    x = lessons.add("never invent geometry", "*", "all")
    got = c.get("/api/lessons").json()
    assert any(l["id"] == x.id and l["rule"] == "never invent geometry" for l in got)
    r = c.patch(f"/api/lessons/{x.id}", json={"rule": "never invent roofs"})
    assert r.status_code == 200 and lessons.get(x.id).rule == "never invent roofs"
    assert c.patch(f"/api/lessons/{x.id}", json={"id": "other"}).status_code == 400
    assert c.delete(f"/api/lessons/{x.id}").status_code == 200 and lessons.get(x.id).retired
    assert c.patch("/api/lessons/nope", json={"rule": "x"}).status_code == 404


def test_events_stream_yields_queued_event(app_env):
    c, _, _, _ = app_env
    make_project(c)
    hub = c.app.state.hub
    hub.publish("p1", "status", {"step": "drawing", "status": "running"})
    got = list(hub.stream("p1", once=True))
    assert got and got[0].startswith("event: status\ndata: ")
    assert json.loads(got[0].split("data: ", 1)[1]) == {"step": "drawing", "status": "running"}


def test_events_route_is_an_event_stream(app_env):
    c, _, _, _ = app_env
    make_project(c)
    c.app.state.hub.publish("p1", "status", {"step": "drawing", "status": "at_gate"})
    with c.stream("GET", "/api/projects/p1/events?once=1") as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        body = "".join(r.iter_text())
    assert "event: status" in body and "at_gate" in body


def test_events_reach_every_listener(app_env):
    c, _, _, _ = app_env
    hub = c.app.state.hub
    a, b = hub.subscribe("p1"), hub.subscribe("p1")
    hub.publish("p1", "x", {"n": 1})
    assert a.get_nowait() == ("x", {"n": 1}) and b.get_nowait() == ("x", {"n": 1})
    hub.unsubscribe("p1", a)
    hub.publish("p1", "x", {"n": 2})
    assert a.empty() and b.get_nowait() == ("x", {"n": 2})


def test_notify_called_on_waiting_human(app_env):
    c, _, notes, _ = app_env
    make_project(c)
    c.post("/api/projects/p1/start")
    on_event = FakePipeline.made[0].on_event
    q = c.app.state.hub.subscribe("p1")
    on_event("status", {"step": "drawing", "status": "running"})
    assert notes == [] and q.get_nowait() == ("status", {"step": "drawing", "status": "running"})
    on_event("status", {"step": "drawing", "status": "waiting_human"})
    on_event("status", {"step": "drawing", "status": "at_gate"})
    assert len(notes) == 2 and "p1" in notes[0][0] and "question" in notes[0][1].lower()
    assert "review" in notes[1][1].lower()


def test_notify_is_a_noop_without_win11toast(monkeypatch):
    import builtins
    real = builtins.__import__

    def no_toast(name, *a, **k):
        if name == "win11toast":
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_toast)
    server.notify("t", "x")   # must not raise


def test_index_and_static(app_env, monkeypatch, tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html>pb</html>")
    (static / "app.js").write_text("// app")
    monkeypatch.setattr(server, "STATIC", static)
    app = server.create_app(tmp_path, client_factory=lambda: None, revit_factory=lambda: None,
                            pipeline_factory=FakePipeline)
    c = local_client(app)
    assert c.get("/").text == "<html>pb</html>" and c.get("/static/app.js").text == "// app"


def test_binds_localhost_only(monkeypatch):
    from projectbuilder import __main__ as main
    seen = {}
    monkeypatch.setattr(main.uvicorn, "run", lambda app, host, port, **k: seen.update(host=host, port=port))
    monkeypatch.setattr(main.webbrowser, "open", lambda url: seen.update(url=url))
    monkeypatch.setattr(main, "build_app", lambda: "app")
    monkeypatch.setattr(main, "port_in_use", lambda port, host=main.HOST: False)
    from projectbuilder import llm
    monkeypatch.setattr(llm, "load_saved_keys", lambda: [])
    main.main(["--port", "9911"])
    assert seen == {"host": "127.0.0.1", "port": 9911, "url": "http://127.0.0.1:9911/"}
    seen.clear()
    main.main(["--no-browser"])
    assert seen == {"host": "127.0.0.1", "port": 8765}


def test_pb_root_sets_where_projects_live(tmp_path, monkeypatch):
    from projectbuilder import __main__ as main
    monkeypatch.setenv("PB_ROOT", str(tmp_path))
    c = local_client(main.build_app())
    assert make_project(c).status_code == 200
    assert (tmp_path / "projects" / "p1" / "state.json").is_file()


# ---------- smoke: a real uvicorn process ----------
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_server_starts_and_serves_index(tmp_path):
    port = _free_port()
    env = {**__import__("os").environ, "PB_ROOT": str(tmp_path)}
    proc = subprocess.Popen([sys.executable, "-m", "projectbuilder", "--port", str(port), "--no-browser"],
                            cwd=REPO, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/projects", timeout=1) as r:
                    assert r.status == 200 and json.loads(r.read()) == []
                break
            except OSError:
                time.sleep(0.2)
        else:
            pytest.fail("server did not start")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
            assert r.status == 200
    finally:
        proc.terminate()
        proc.wait(10)


# ---------- integration: real Pipeline, fake LLM, real project on disk ----------
def test_real_pipeline_runs_a_step_through_the_routes(tmp_path, monkeypatch):
    from fakes import FakeClient, msg, tool
    from projectbuilder import steps as steps_mod
    from projectbuilder.agent import Tool, obj_schema
    from projectbuilder.runner import Pipeline
    from projectbuilder.steps import StepSpec

    def tools(ctx):
        return [Tool("echo", "echo", obj_schema(x={"type": "string"}), lambda x: x)]
    specs = {name: StepSpec(name, name, tools, lambda ctx: [], lambda ctx: {"metrics": {}})
             for name in steps_mod.SPECS}
    client = FakeClient([msg(tool("finish_step", {"summary": "read 4 roofs"}))])
    monkeypatch.setattr(server, "notify", lambda *a: None)
    app = server.create_app(tmp_path, client_factory=lambda: client, revit_factory=lambda: None,
                            pipeline_factory=lambda *a: Pipeline(*a, specs=specs))
    c = local_client(app)
    make_project(c)
    c.post("/api/projects/p1/start")
    for _ in range(100):
        if c.get("/api/projects/p1").json()["steps"]["drawing"]["status"] == "at_gate":
            break
        time.sleep(0.05)
    st = c.get("/api/projects/p1").json()["steps"]["drawing"]
    assert st["status"] == "at_gate", st.get("problems")
    assert st["summary"] == "read 4 roofs"
    assert Project.open(tmp_path / "projects" / "p1").step("drawing")["status"] == "at_gate"


# ---------- audit fix A6: reading state.json while the worker replaces it ----------
def test_state_read_retries_while_the_file_is_being_replaced(app_env, monkeypatch):
    c, root, _, _ = app_env
    make_project(c)
    real = Path.read_text
    fails = {"n": 2}

    def flaky(self, *a, **k):
        if self.name == "state.json" and fails["n"] > 0:
            fails["n"] -= 1
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", flaky)
    r = c.get("/api/projects/p1")
    assert r.status_code == 200 and r.json()["name"] == "p1" and fails["n"] == 0
    fails["n"] = 2
    assert c.get("/api/projects").json()[0]["name"] == "p1"


def test_state_read_gives_up_after_the_retry_time(tmp_path, monkeypatch):
    from projectbuilder import project as project_mod
    (tmp_path / "state.json").write_text("{}")
    monkeypatch.setattr(project_mod, "SAVE_RETRY_S", 0.05)
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError(13, "x")))
    with pytest.raises(PermissionError):
        project_mod.read_state(tmp_path)


# ---------- final review #2: a step left running by a crash ----------
def test_a_step_left_running_shows_failed_after_a_restart(tmp_path):
    src = tmp_path / "plan.dxf"
    src.write_text("0\nEOF\n")
    p = Project.create(tmp_path / "projects", "P1", src, "x")
    p.set_status("model", "running")                       # the app was closed while step 2 ran
    p.save()
    app = server.create_app(tmp_path, client_factory=lambda: SimpleNamespace(models=FakeModels()),
                            revit_factory=lambda: None, pipeline_factory=FakePipeline)
    c = local_client(app)
    st = c.get("/api/projects/P1").json()["steps"]["model"]
    assert st["status"] == "failed" and st["problems"] == ["interrupted, press Re-run"]
    assert c.get("/api/projects").json()[0]["steps"]["model"] == "failed"
    assert FakePipeline.made == []                          # no worker was made just to read it


# ---------- final review #3: no API key ----------
def test_start_without_an_api_key_says_how_to_fix_it_and_starts_nothing(tmp_path):
    def no_key():
        raise RuntimeError("The api_key client option must be set")
    app = server.create_app(tmp_path, client_factory=no_key, revit_factory=lambda: None,
                            pipeline_factory=FakePipeline)
    FakePipeline.made.clear()
    c = local_client(app, raise_server_exceptions=False)
    assert make_project(c).status_code == 200
    r = c.post("/api/projects/p1/start")
    assert r.status_code == 503
    assert "OPENAI_API_KEY" in r.json()["detail"] and "ANTHROPIC_API_KEY" in r.json()["detail"]
    assert "api_key client option" in r.json()["detail"]
    assert FakePipeline.made == [] and c.get("/api/projects/p1").json()["steps"]["drawing"]["status"] == "pending"
    assert c.get("/api/health").json()["llm"] is False


# ---------- final review #6: a fix interrupted by a closed app ----------
def _code_repo(tmp_path):
    from projectbuilder.code_edit import CodeEdit
    code = tmp_path / "code"
    (code / "tools").mkdir(parents=True)
    (code / "tools" / "a.py").write_text("X = 1\n")
    g = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=code, check=True,
                                  capture_output=True)
    g("init", "-q")
    g("add", "-A")
    g("commit", "-qm", "base")
    ce = CodeEdit(code)
    return code, ce


@pytest.mark.parametrize("status,undone", [("running", True), ("waiting_human", False)])
def test_startup_undoes_the_edits_of_an_interrupted_fix_but_not_of_one_waiting(tmp_path, status, undone):
    from projectbuilder.code_edit import CodeEdit
    code, ce = _code_repo(tmp_path)
    src = tmp_path / "plan.dxf"
    src.write_text("0\nEOF\n")
    p = Project.create(tmp_path / "projects", "P1", src, "x")
    p.set_status("model", status, mode="fix")
    p.save()
    ce.start("P1/model")
    (code / "tools" / "a.py").write_text("X = 2\n")                  # the fix's unverified edit
    app = server.create_app(tmp_path, client_factory=lambda: SimpleNamespace(models=FakeModels()),
                            revit_factory=lambda: None, pipeline_factory=FakePipeline, code_root=code)
    st = local_client(app).get("/api/projects/P1").json()["steps"]["model"]
    assert ((code / "tools" / "a.py").read_text() == "X = 1\n") is undone
    assert (CodeEdit.claim_owner(code) is None) is undone
    if undone:
        assert st["status"] == "failed"
        assert any("script edits were undone" in x for x in st["problems"]), st["problems"]
    else:
        assert st["status"] == "waiting_human"


def test_startup_leaves_a_fix_of_a_project_it_does_not_have_alone(tmp_path):
    """The fix's own full-suite run starts apps on temp folders: they must never undo the running fix's edits."""
    from projectbuilder.code_edit import CodeEdit
    code, ce = _code_repo(tmp_path)
    ce.start("elsewhere/model")
    (code / "tools" / "a.py").write_text("X = 2\n")
    server.create_app(tmp_path, client_factory=lambda: SimpleNamespace(models=FakeModels()),
                      revit_factory=lambda: None, pipeline_factory=FakePipeline, code_root=code)
    assert (code / "tools" / "a.py").read_text() == "X = 2\n" and CodeEdit.claim_owner(code) == "elsewhere/model"


# ---------- final review #7: only this machine's own page may drive the server ----------
@pytest.mark.parametrize("host", ["evil.example", "evil.example:8765", "192.168.1.20:8765"])
def test_a_request_under_another_host_name_is_refused(app_env, host):
    c = app_env[0]
    make_project(c)
    r = c.get("/api/projects/p1", headers={"host": host})          # DNS rebinding: the page's name, our address
    assert r.status_code == 403 and "host" in r.json()["detail"].lower()
    assert c.post("/api/projects/p1/steps/drawing/rerun", headers={"host": host}).status_code == 403
    assert FakePipeline.made == []


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "[::1]:8765", "127.0.0.1"])
def test_local_host_names_are_served(app_env, host):
    assert app_env[0].get("/api/health", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("headers", [{"origin": "http://evil.example"}, {"origin": "null"},
                                     {"origin": "http://127.0.0.1:9999"},
                                     {"sec-fetch-site": "cross-site"}])
def test_a_cross_site_post_is_refused(app_env, headers):
    c = app_env[0]
    make_project(c)
    r = c.post("/api/projects/p1/steps/drawing/rerun", headers=headers)
    assert r.status_code == 403 and "another site" in r.json()["detail"]
    r = c.post("/api/projects", data={"name": "p2", "prompt": "x"}, headers=headers,
               files={"dwg": ("plan.dxf", io.BytesIO(b"0\nEOF\n"), "application/octet-stream")})
    assert r.status_code == 403 and not (app_env[1] / "projects" / "p2").exists()
    assert FakePipeline.made == []


@pytest.mark.parametrize("headers", [{}, {"origin": "http://127.0.0.1:8765"}, {"sec-fetch-site": "same-origin"}])
def test_the_apps_own_page_and_plain_clients_may_post(app_env, headers):
    c = app_env[0]
    make_project(c)
    assert c.post("/api/projects/p1/steps/drawing/rerun", headers=headers).status_code == 200
