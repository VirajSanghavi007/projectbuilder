"""Batching: several drawings and prompts become separate projects that start at once and never collide; each
project keeps its own model settings (PUT /llm); the cancel route; and an integration run of two real pipelines
side by side."""

import io
import json
import threading
from types import SimpleNamespace

import pytest
from fakes import FakeClient, local_client, msg, tool
from test_runner import FakeSteps
from test_server import FakeModels, FakePipeline, make_project

from projectbuilder import llm, server
from projectbuilder.runner import Pipeline


def dwg(name, body=b"0\nEOF\n"):
    return ("dwgs", (name, io.BytesIO(body), "application/octet-stream"))


@pytest.fixture
def benv(tmp_path, monkeypatch):
    FakePipeline.made.clear()
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PB_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(k, "test")
    made = []

    def factory(provider):
        c = SimpleNamespace(models=FakeModels(), provider=provider)
        made.append(c)
        return c
    monkeypatch.setattr(server, "notify", lambda *a: None)
    app = server.create_app(tmp_path, client_factory=factory, revit_factory=lambda: None,
                            pipeline_factory=FakePipeline)
    return local_client(app), tmp_path, made


def state(root, name):
    return json.loads((root / "projects" / name / "state.json").read_text(encoding="utf-8"))


# ---------- unit ----------
@pytest.mark.parametrize("fn,want", [("Maitri House.dwg", "Maitri House"), ("a/b\\c#1.dxf", "c-1"),
                                     ("__x.dwg", "x"), ("%%%.dwg", "project"), ("x" * 100 + ".dwg", "x" * 72)])
def test_name_from_file(fn, want):
    got = server.name_from_file(fn.replace("\\", "/").split("/")[-1])
    assert got == want


def test_unique_name_ignores_case_and_counts_up():
    assert server.unique_name("a", set()) == "a"
    assert server.unique_name("a", {"A"}) == "a (2)"
    assert server.unique_name("a", {"a", "a (2)", "A (3)"}) == "a (4)"


# ---------- the batch route ----------
def test_batch_makes_one_project_per_drawing_with_its_own_prompt_and_starts_all(benv):
    c, root, _ = benv
    r = c.post("/api/batch", data={"prompts": ["house A", "house B", "house C"]},
               files=[dwg("plan.dwg"), dwg("plan.dwg", b"other"), dwg("Site 2.dxf")])
    assert r.status_code == 200, r.text
    names = [p["name"] for p in r.json()["projects"]]
    assert names == ["plan", "plan (2)", "Site 2"] and all(p["started"] for p in r.json()["projects"])
    assert [state(root, n)["prompt"] for n in names] == ["house A", "house B", "house C"]
    assert (root / "projects" / "plan (2)" / "input" / "plan.dwg").read_bytes() == b"other"
    assert (root / "projects" / "plan" / "input" / "plan.dwg").read_bytes() == b"0\nEOF\n"
    b = [state(root, n)["batch"] for n in names]
    assert [x["index"] for x in b] == [1, 2, 3] and {x["of"] for x in b} == {3} and len({x["id"] for x in b}) == 1
    started = {p.project.name: p.calls for p in FakePipeline.made}
    assert all(started[n] == [("run_step", "drawing")] for n in names)


def test_one_prompt_for_all_and_given_names_and_no_start(benv):
    c, root, _ = benv
    make_project(c, "Tower")
    r = c.post("/api/batch", data={"prompts": ["same"], "names": ["Tower", ""], "start": "false"},
               files=[dwg("a.dwg"), dwg("b.dwg")])
    assert r.status_code == 200
    assert [p["name"] for p in r.json()["projects"]] == ["Tower (2)", "b"]
    assert not any(p["started"] for p in r.json()["projects"]) and FakePipeline.made == []
    assert state(root, "b")["prompt"] == "same"


@pytest.mark.parametrize("data,files,word", [
    ({"prompts": ["a", "b"]}, [dwg("a.dwg"), dwg("b.pdf")], ".dwg or .dxf"),
    ({"prompts": ["a", "b"]}, [dwg("a.dwg"), dwg("b.dwg"), dwg("c.dwg")], "one prompt per drawing"),
    ({"prompts": ["a", "  "]}, [dwg("a.dwg"), dwg("b.dwg")], "prompt is empty"),
    ({"prompts": ["a"], "names": ["x"]}, [dwg("a.dwg"), dwg("b.dwg")], "one name per drawing"),
    ({"prompts": ["a"], "names": ["ok", "bad/name"]}, [dwg("a.dwg"), dwg("b.dwg")], "b.dwg"),
    ({"prompts": ["a"], "provider": "mistral"}, [dwg("a.dwg")], "provider"),
])
def test_a_bad_item_refuses_the_whole_batch_before_anything_is_made(benv, data, files, word):
    c, root, _ = benv
    r = c.post("/api/batch", data=data, files=files)
    assert r.status_code == 400 and word in r.json()["detail"]
    assert not (root / "projects").exists() or not any((root / "projects").iterdir())


def test_batch_with_models_stores_them_on_every_project(benv):
    c, root, made = benv
    r = c.post("/api/batch", data={"prompts": ["p"], "provider": "gemini", "step_model": "gemini-3.8-flash"},
               files=[dwg("a.dwg"), dwg("b.dwg")])
    assert r.status_code == 200
    for n in ("a", "b"):
        assert state(root, n)["llm"] == {"provider": "gemini", "step": "gemini-3.8-flash", "fix": "gemini-4-carbon"}
    for p in FakePipeline.made:
        assert p.client.provider == "gemini" and p.models["step"] == "gemini-3.8-flash"


def test_project_list_shows_models_and_batch(benv):
    c, _, _ = benv
    make_project(c, "solo")
    c.post("/api/batch", data={"prompts": ["p"], "provider": "claude"}, files=[dwg("a.dwg")])
    rows = {p["name"]: p for p in c.get("/api/projects").json()}
    assert rows["solo"]["own_llm"] is False and rows["solo"]["llm"]["provider"] == "openai"
    assert rows["a"]["own_llm"] is True and rows["a"]["llm"]["provider"] == "claude" and rows["a"]["batch"]["of"] == 1


def test_new_project_form_takes_models(benv):
    c, root, _ = benv
    r = c.post("/api/projects", data={"name": "g", "prompt": "x", "provider": "gemini"},
               files={"dwg": ("p.dxf", io.BytesIO(b"0\nEOF\n"), "application/octet-stream")})
    assert r.status_code == 200 and state(root, "g")["llm"]["step"] == llm.GEMINI_STEP_MODEL


# ---------- per-project models ----------
def test_put_llm_switches_one_project_only(benv):
    c, root, made = benv
    make_project(c, "a")
    make_project(c, "b")
    c.post("/api/projects/a/start")
    c.post("/api/projects/b/start")
    r = c.put("/api/projects/a/llm", json={"provider": "gemini", "fix": "gemini-4-argon"})
    assert r.status_code == 200 and r.json()["llm"] == {"provider": "gemini", "step": "gemini-4-neon",
                                                         "fix": "gemini-4-argon"}
    pa, pb = FakePipeline.made
    assert pa.client.provider == "gemini" and pa.models["fix"] == "gemini-4-argon"
    assert pb.client.provider == "openai"
    # the app default changes b (it follows it) but never a
    assert c.post("/api/provider", json={"provider": "claude"}).status_code == 200
    assert pa.client.provider == "gemini" and pb.client.provider == "claude"


def test_put_llm_refused_while_the_project_is_busy_or_bad(benv):
    c, root, _ = benv
    make_project(c, "a")
    f = root / "projects" / "a" / "state.json"
    s = json.loads(f.read_text(encoding="utf-8"))
    s["steps"]["model"]["status"] = "running"
    f.write_text(json.dumps(s), encoding="utf-8")
    assert c.put("/api/projects/a/llm", json={"provider": "claude"}).status_code == 409
    s["steps"]["model"]["status"] = "approved"
    f.write_text(json.dumps(s), encoding="utf-8")
    assert c.put("/api/projects/a/llm", json={"provider": "claude", "step": "bad id"}).status_code == 400
    assert c.put("/api/projects/nope/llm", json={"provider": "claude"}).status_code == 404


def test_default_switch_is_not_blocked_by_a_busy_project_with_its_own_models(benv):
    c, root, _ = benv
    c.post("/api/batch", data={"prompts": ["p"], "provider": "gemini"}, files=[dwg("a.dwg")])
    f = root / "projects" / "a" / "state.json"
    s = json.loads(f.read_text(encoding="utf-8"))
    s["steps"]["drawing"]["status"] = "running"
    f.write_text(json.dumps(s), encoding="utf-8")
    r = c.post("/api/provider", json={"provider": "claude", "step": "claude-sonnet-5-5"})
    assert r.status_code == 200 and r.json()["models"]["step"] == "claude-sonnet-5-5"


def test_health_reports_the_picked_default_models(benv):
    c, _, _ = benv
    c.post("/api/provider", json={"provider": "gemini", "step": "gemini-3.8-flash"})
    h = c.get("/api/health").json()
    assert h["provider"] == "gemini" and h["models"] == {"step": "gemini-3.8-flash", "fix": "gemini-4-carbon"}


# ---------- cancel route ----------
def test_cancel_route_calls_the_pipeline(benv):
    c, _, _ = benv
    make_project(c, "a")
    assert c.post("/api/projects/a/steps/drawing/cancel").status_code == 200
    assert FakePipeline.made[0].calls == [("cancel", "drawing")]
    assert c.post("/api/projects/a/steps/nope/cancel").status_code == 404


# ---------- integration: real pipelines side by side ----------
def test_batch_runs_real_pipelines_in_parallel_without_collisions(tmp_path, monkeypatch):
    """Two projects of one batch run at the same time on their own workers: both are inside a model call at
    once; then one is cancelled and the other reaches its gate, each with its own files."""
    monkeypatch.setattr(server, "notify", lambda *a: None)
    inside, release, passed = threading.Barrier(2, timeout=10), threading.Event(), []
    steps = FakeSteps()

    def slow_finish(summary):
        def item(kwargs):
            inside.wait()               # both projects' model calls are in flight together
            passed.append(summary)
            release.wait(10)
            return msg(tool("finish_step", {"summary": summary}))
        return item
    scripts = {"a": [slow_finish("A done")], "b": [slow_finish("B done")]}

    class Pinned(Pipeline):
        """Keeps its own scripted client (the server points pipelines at one shared client per provider)."""
        client = property(lambda self: self._fake, lambda self, v: None)

    def pf(project, client, lessons, revit, on_event):
        p = Pinned.__new__(Pinned)
        p._fake = FakeClient(scripts[project.name])
        Pipeline.__init__(p, project, None, lessons, revit, on_event, specs=steps.specs())
        return p
    for k in ("PB_PROVIDER",):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    app = server.create_app(tmp_path, client_factory=lambda: SimpleNamespace(models=FakeModels()),
                            revit_factory=lambda: None, pipeline_factory=pf)
    c = local_client(app)
    r = c.post("/api/batch", data={"prompts": ["pa", "pb"], "names": ["a", "b"]},
               files=[dwg("x.dwg"), dwg("x.dwg")])
    assert r.status_code == 200
    import time
    deadline = time.monotonic() + 10
    while len(passed) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert c.post("/api/projects/a/steps/drawing/cancel").status_code == 200
    release.set()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        sa, sb = (c.get(f"/api/projects/{n}").json()["steps"]["drawing"] for n in "ab")
        if sa["status"] == "cancelled" and sb["status"] == "at_gate":
            break
        time.sleep(0.02)
    assert sa["status"] == "cancelled" and sb["status"] == "at_gate" and sb["summary"] == "B done"
    assert c.get("/api/projects/a").json()["prompt"] == "pa" and c.get("/api/projects/b").json()["prompt"] == "pb"
