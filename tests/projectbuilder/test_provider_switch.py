"""The header's model picker: llm.choices/has_key, POST /api/provider (switch, refuse, roll back), health lists the
choices, and the page wires the picker."""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import local_client
from test_server import FakeModels, FakePipeline, make_project

from projectbuilder import llm, server

STATIC = Path(server.__file__).resolve().parent / "static"


class ClientPipeline(FakePipeline):
    def __init__(self, project, client, lessons, revit, on_event):
        super().__init__(project, client, lessons, revit, on_event)
        self.client = client


@pytest.fixture
def env(tmp_path, monkeypatch):
    ClientPipeline.made.clear()
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PB_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-claude")
    made = []

    def factory():
        c = SimpleNamespace(models=FakeModels(), provider=llm.provider())
        made.append(c)
        return c
    monkeypatch.setattr(server, "notify", lambda *a: None)
    app = server.create_app(tmp_path, client_factory=factory, revit_factory=lambda: None, pipeline_factory=ClientPipeline)
    return local_client(app), tmp_path, made


# ---------- unit ----------
def test_has_key_reads_presence_only():
    assert llm.has_key("openai", {"OPENAI_API_KEY": "x"}) and not llm.has_key("claude", {"OPENAI_API_KEY": "x"})
    assert not llm.has_key("openai", {"OPENAI_API_KEY": "  "})


def test_choices_list_three_providers_with_models_and_availability():
    got = llm.choices({"ANTHROPIC_API_KEY": "x", "GEMINI_API_KEY": "g"})
    assert [c["provider"] for c in got] == ["openai", "claude", "gemini"]
    assert got[0] == {"provider": "openai", "label": "OpenAI", "model": llm.OPENAI_STEP_MODEL,
                      "defaults": {"step": llm.OPENAI_STEP_MODEL, "fix": llm.OPENAI_FIX_MODEL},
                      "models": llm.MODELS["openai"], "available": False}
    assert got[1]["label"] == "Anthropic" and got[1]["model"] == llm.CLAUDE_MODEL and got[1]["available"] is True
    assert got[2]["label"] == "Gemini" and got[2]["available"] is True
    assert got[2]["defaults"] == {"step": "gemini-4-neon", "fix": "gemini-4-carbon"}
    for c in got:     # the defaults are offered first, so the picker shows them
        assert c["models"][:2] == list(dict.fromkeys(c["defaults"].values()))[:2] or             c["models"][0] == c["defaults"]["step"]


# ---------- the route ----------
def test_health_lists_the_choices(env):
    c, _, _ = env
    h = c.get("/api/health").json()
    assert [x["provider"] for x in h["choices"]] == ["openai", "claude", "gemini"]
    assert all(x["available"] for x in h["choices"][:2])
    assert "sk-test" not in json.dumps(h)


def test_switch_to_claude_changes_provider_client_and_open_pipelines(env):
    c, _, made = env
    make_project(c)
    assert c.post("/api/projects/p1/start").status_code == 200
    assert c.get("/api/health").json()["provider"] == "openai"
    r = c.post("/api/provider", json={"provider": "claude"})
    assert r.status_code == 200 and r.json()["provider"] == "claude"
    assert r.json()["models"]["step"] == llm.CLAUDE_MODEL
    assert made[-1].provider == "claude" and ClientPipeline.made[0].client is made[-1]
    assert c.get("/api/health").json()["provider"] == "claude"


def test_switch_back_to_openai(env):
    c, _, _ = env
    c.post("/api/provider", json={"provider": "claude"})
    r = c.post("/api/provider", json={"provider": "openai"})
    assert r.status_code == 200 and r.json()["models"]["step"] == llm.OPENAI_STEP_MODEL


def test_unknown_provider_is_refused(env):
    c, _, _ = env
    r = c.post("/api/provider", json={"provider": "mistral"})
    assert r.status_code == 400 and "openai" in r.json()["detail"] and "gemini" in r.json()["detail"]


def test_provider_without_a_key_is_refused_and_nothing_changes(env, monkeypatch):
    c, _, made = env
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    n = len(made)
    r = c.post("/api/provider", json={"provider": "claude"})
    assert r.status_code == 400 and "ANTHROPIC_API_KEY" in r.json()["detail"] and len(made) == n
    assert c.get("/api/health").json()["provider"] == "openai"


@pytest.mark.parametrize("status", ["running", "waiting_human"])
def test_switch_is_refused_while_a_step_is_in_progress(env, status):
    c, root, _ = env
    make_project(c)
    f = root / "projects" / "p1" / "state.json"
    s = json.loads(f.read_text(encoding="utf-8"))
    s["steps"]["drawing"]["status"] = status
    f.write_text(json.dumps(s), encoding="utf-8")
    r = c.post("/api/provider", json={"provider": "claude"})
    assert r.status_code == 409 and "p1" in r.json()["detail"]
    assert c.get("/api/health").json()["provider"] == "openai"


def test_failed_client_build_rolls_the_choice_back(tmp_path, monkeypatch):
    for k in ("PB_PROVIDER",):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    calls = []

    def factory():
        calls.append(llm.provider())
        if llm.provider() == "claude":
            raise RuntimeError("sdk missing")
        return SimpleNamespace(models=FakeModels())
    app = server.create_app(tmp_path, client_factory=factory, revit_factory=lambda: None, pipeline_factory=ClientPipeline)
    c = local_client(app)
    r = c.post("/api/provider", json={"provider": "claude"})
    assert r.status_code == 503 and "sdk missing" in r.json()["detail"]
    assert llm.provider() == "openai"


# ---------- the page ----------
def test_page_has_the_provider_picker_wired_to_the_route():
    html, js = (STATIC / "index.html").read_text(encoding="utf-8"), (STATIC / "app.js").read_text(encoding="utf-8")
    pop = re.search(r'id="llm-pop".*?</div>', html, re.S).group(0)
    assert 'id="provider"' in pop and 'id="step-model"' in pop and 'id="fix-model"' in pop
    assert 'id="llm-project"' in pop and 'id="llm-default"' in pop
    assert 'post("/api/provider", picked())' in js and "/llm`" in js and 'method: "PUT"' in js
    assert "health_.choices" in js and "(no key)" in js and "modelOptions(" in js


def test_a_project_opened_after_the_switch_gets_the_new_client(env):
    c, _, made = env
    c.post("/api/provider", json={"provider": "claude"})
    make_project(c)
    assert c.post("/api/projects/p1/start").status_code == 200
    assert ClientPipeline.made[-1].client is made[-1] and made[-1].provider == "claude"


def test_the_switch_checks_the_new_provider_not_a_cached_answer(env):
    c, _, made = env
    c.get("/api/health")
    assert made[0].models.n == 1
    c.post("/api/provider", json={"provider": "claude"})
    assert made[-1].models.n == 1          # the new client was asked, the old "ok" was not reused


def test_a_failed_switch_restores_the_choice_made_before(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("PB_PROVIDER", "claude")

    def factory():
        if llm.provider() == "openai":
            raise RuntimeError("sdk missing")
        return SimpleNamespace(models=FakeModels())
    c = local_client(server.create_app(tmp_path, client_factory=factory, revit_factory=lambda: None,
                                       pipeline_factory=ClientPipeline))
    assert c.post("/api/provider", json={"provider": "openai"}).status_code == 503
    import os
    assert os.environ["PB_PROVIDER"] == "claude"
