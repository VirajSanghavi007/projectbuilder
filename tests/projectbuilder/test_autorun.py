"""autorun: start a project hands-free and open the browser on it."""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from projectbuilder import autorun

REPO = Path(__file__).resolve().parents[2]


# ---------- unit ----------
def test_unique_name():
    assert autorun.unique_name("yugee-run", set()) == "yugee-run"
    assert autorun.unique_name("yugee-run", {"yugee-run"}) == "yugee-run-2"
    assert autorun.unique_name("yugee-run", {"yugee-run", "yugee-run-2", "yugee-run-3"}) == "yugee-run-4"


def test_project_url_quotes_the_name():
    assert autorun.project_url(8765, "Yugee Run2") == "http://127.0.0.1:8765/#project=Yugee%20Run2"


def test_defaults_point_at_the_yugee_drawing_and_prompt():
    assert autorun.YUGEE_DWG.name == "Yugee_Yugeen_RECTANGULAR_Dome_skylight_R01.dwg"
    assert "Mumbai" in autorun.YUGEE_PROMPT and "—" not in autorun.YUGEE_PROMPT


def test_wait_ready_gives_up(monkeypatch):
    monkeypatch.setattr(autorun.httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("no")))
    with pytest.raises(RuntimeError, match="did not answer"):
        autorun.wait_ready("http://127.0.0.1:1", timeout=0, sleep=lambda s: None)


def test_wait_ready_retries_until_up(monkeypatch):
    answers = [httpx.ConnectError("no"), httpx.Response(503), httpx.Response(200)]

    def get(*a, **k):
        x = answers.pop(0)
        if isinstance(x, Exception):
            raise x
        return x
    monkeypatch.setattr(autorun.httpx, "get", get)
    autorun.wait_ready("http://x", timeout=60, sleep=lambda s: None)
    assert answers == []


def _main_env(monkeypatch, in_use=False):
    seen = {}
    monkeypatch.setattr(autorun, "port_in_use", lambda p, host=None: in_use and p == 8765)
    monkeypatch.setattr(autorun, "free_port", lambda p, host=None: p)
    monkeypatch.setattr(autorun.llm, "load_saved_keys", lambda: seen.setdefault("keys", True))
    monkeypatch.setattr(autorun, "start_server", lambda port, prov: seen.update(server=(port, prov)))
    monkeypatch.setattr(autorun, "wait_ready", lambda base: seen.update(base=base))
    monkeypatch.setattr(autorun, "create_and_start",
                        lambda base, name, prompt, dwg, start=True: seen.update(made=(name, prompt, start)) or name)
    monkeypatch.setattr(autorun.webbrowser, "open", lambda url: seen.update(url=url))
    return seen


def test_main_starts_a_server_creates_the_project_and_opens_it(monkeypatch, tmp_path):
    dwg = tmp_path / "a.dwg"
    dwg.write_bytes(b"x")
    seen = _main_env(monkeypatch)
    assert autorun.main(["--dwg", str(dwg), "--prompt", "hi", "--name", "r"]) == 0
    assert seen["server"] == (8765, "claude") and seen["keys"] is True
    assert seen["made"] == ("r", "hi", True) and seen["url"] == "http://127.0.0.1:8765/#project=r"


def test_main_moves_to_the_next_port_when_taken(monkeypatch, tmp_path):
    dwg = tmp_path / "a.dwg"
    dwg.write_bytes(b"x")
    seen = _main_env(monkeypatch, in_use=True)
    assert autorun.main(["--dwg", str(dwg), "--no-browser", "--no-start"]) == 0
    assert seen["server"][0] == 8766 and seen["base"] == "http://127.0.0.1:8766" and "url" not in seen
    assert seen["made"][2] is False


def test_main_with_a_running_server_starts_nothing(monkeypatch, tmp_path):
    dwg = tmp_path / "a.dwg"
    dwg.write_bytes(b"x")
    seen = _main_env(monkeypatch, in_use=True)
    assert autorun.main(["--dwg", str(dwg), "--use-running", "--no-browser"]) == 0
    assert "server" not in seen and "keys" not in seen and seen["base"] == "http://127.0.0.1:8765"


def test_main_without_the_drawing(monkeypatch, tmp_path, capsys):
    seen = _main_env(monkeypatch)
    assert autorun.main(["--dwg", str(tmp_path / "missing.dwg")]) == 2
    assert "No drawing" in capsys.readouterr().err and seen == {}


def test_main_reports_a_failure(monkeypatch, tmp_path, capsys):
    dwg = tmp_path / "a.dwg"
    dwg.write_bytes(b"x")
    _main_env(monkeypatch)
    monkeypatch.setattr(autorun, "wait_ready", lambda base: (_ for _ in ()).throw(RuntimeError("down")))
    assert autorun.main(["--dwg", str(dwg), "--no-browser"]) == 1
    assert "down" in capsys.readouterr().err


# ---------- smoke + integration: a real server, a real upload, no model call ----------
def test_create_on_a_real_server(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "PB_ROOT": str(tmp_path)}
    proc = subprocess.Popen([sys.executable, "-m", "projectbuilder", "--port", str(port), "--no-browser"], cwd=REPO,
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = f"http://127.0.0.1:{port}"
        autorun.wait_ready(base)
        dxf = tmp_path / "plan.dxf"
        dxf.write_text("0\nEOF\n")
        assert autorun.create_and_start(base, "run", "a house", dxf, start=False) == "run"
        assert autorun.create_and_start(base, "run", "a house", dxf, start=False) == "run-2"
        state = json.loads((tmp_path / "projects" / "run-2" / "state.json").read_text(encoding="utf-8"))
        assert state["steps"]["drawing"]["status"] == "pending"
        assert (tmp_path / "projects" / "run-2" / "input" / "plan.dxf").is_file()
        with pytest.raises(RuntimeError, match="could not create"):
            autorun.create_and_start(base, "bad/name", "x", dxf, start=False)
    finally:
        proc.terminate()
        proc.wait(10)


def _fake_server(monkeypatch, start_status=200):
    calls = []

    def handler(req):
        calls.append((req.method, req.url.path))
        if req.method == "GET":
            return httpx.Response(200, json=[{"name": "r"}])
        if req.url.path.endswith("/start"):
            return httpx.Response(start_status, json={"detail": "no key"})
        return httpx.Response(200, json={"name": "r-2"})
    real = httpx.Client
    monkeypatch.setattr(autorun.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return calls


def test_create_and_start_starts_step_1(monkeypatch, tmp_path):
    dwg = tmp_path / "a.dwg"
    dwg.write_bytes(b"x")
    calls = _fake_server(monkeypatch)
    assert autorun.create_and_start("http://127.0.0.1:1", "r", "p", dwg) == "r-2"
    assert calls == [("GET", "/api/projects"), ("POST", "/api/projects"), ("POST", "/api/projects/r-2/start")]


def test_create_and_start_reports_a_refused_start(monkeypatch, tmp_path):
    dwg = tmp_path / "a.dwg"
    dwg.write_bytes(b"x")
    _fake_server(monkeypatch, start_status=503)
    with pytest.raises(RuntimeError, match="could not start step 1: .*no key"):
        autorun.create_and_start("http://127.0.0.1:1", "r", "p", dwg)


def test_unique_name_counts_one_at_a_time():
    assert autorun.unique_name("r", {"r", "r-2"}) == "r-3"


def test_create_without_start_does_not_start(monkeypatch, tmp_path):
    dwg = tmp_path / "a.dwg"
    dwg.write_bytes(b"x")
    calls = _fake_server(monkeypatch)
    autorun.create_and_start("http://127.0.0.1:1", "r", "p", dwg, start=False)
    assert ("POST", "/api/projects/r-2/start") not in calls


def test_start_server_runs_the_app_with_the_chosen_provider(monkeypatch):
    seen = {}
    monkeypatch.delenv("PB_PROVIDER", raising=False)
    monkeypatch.setattr(autorun.subprocess, "Popen", lambda args, **kw: seen.update(args=args, **kw) or "proc")
    assert autorun.start_server(8799, "claude") == "proc"
    assert seen["args"][1:] == ["-m", "projectbuilder", "--port", "8799", "--no-browser"]
    assert seen["env"]["PB_PROVIDER"] == "claude" and seen["cwd"] == autorun.REPO
    autorun.start_server(8799, None)
    assert "PB_PROVIDER" not in seen["env"]
