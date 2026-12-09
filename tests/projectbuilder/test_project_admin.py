"""Renaming and deleting projects: the folder, state.json, lessons, the worker, and when it must be refused."""

import io
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from fakes import local_client
from projectbuilder import server
from projectbuilder.code_edit import CodeEdit
from projectbuilder.lessons import LessonStore
from projectbuilder.project import Project, busy_reason, rename_project, trash_project

REPO = Path(__file__).resolve().parents[2]


def make(projects: Path, name="p1") -> Project:
    dwg = projects.parent / "plan.dxf"
    dwg.write_text("0\nEOF\n")
    return Project.create(projects, name, dwg, "a house")


# ---------- unit: project ----------
def test_busy_reason():
    steps = {s: {"status": "approved"} for s in ("drawing", "model")}
    assert busy_reason({"steps": steps}) is None
    assert busy_reason({"steps": {**steps, "model": {"status": "running"}}}) == \
        "step '3D model' is running; wait for it to stop"
    assert "waiting for your answer" in busy_reason({"steps": {"drawing": {"status": "waiting_human", "mode": "fix"}}})
    assert busy_reason({"steps": {"drawing": {"status": "waiting_human", "mode": "run"}}}) is None
    assert busy_reason({}) is None


def test_rename_project_moves_the_folder_and_sets_the_name(tmp_path):
    projects = tmp_path / "projects"
    make(projects)
    dst = rename_project(projects, "p1", "Yugee Final")
    assert dst == projects / "Yugee Final" and not (projects / "p1").exists()
    assert json.loads((dst / "state.json").read_text(encoding="utf-8"))["name"] == "Yugee Final"
    assert (dst / "input" / "plan.dxf").is_file()


def test_rename_project_refuses_a_bad_or_taken_name(tmp_path):
    projects = tmp_path / "projects"
    make(projects, "p1")
    make(projects, "p2")
    with pytest.raises(ValueError, match="bad project name"):
        rename_project(projects, "p1", "../x")
    with pytest.raises(FileExistsError):
        rename_project(projects, "p1", "p2")
    assert (projects / "p1" / "state.json").is_file()


def test_rename_project_can_change_only_the_case(tmp_path):
    projects = tmp_path / "projects"
    make(projects, "yugee")
    rename_project(projects, "yugee", "Yugee")
    assert [p.name for p in projects.iterdir()] == ["Yugee"]
    assert json.loads((projects / "Yugee" / "state.json").read_text(encoding="utf-8"))["name"] == "Yugee"


def test_trash_project_keeps_the_files(tmp_path):
    projects = tmp_path / "projects"
    make(projects)
    a = trash_project(projects, "p1", tmp_path / "trash")
    assert not (projects / "p1").exists() and (a / "state.json").is_file() and a.name.startswith("p1 ")
    make(projects)
    b = trash_project(projects, "p1", tmp_path / "trash")       # same second: still a new folder
    assert b != a and (b / "state.json").is_file() and (a / "state.json").is_file()


def test_lessons_follow_a_renamed_project(tmp_path):
    store = LessonStore(tmp_path / "l.json", corrections_path=None)
    mine = store.add("R1 drains south", "drawing", "project", project="old")
    other = store.add("x", "drawing", "project", project="other")
    shared = store.add("y", "drawing", "all")
    assert store.rename_project("old", "new") == 1
    again = LessonStore(tmp_path / "l.json", corrections_path=None)
    assert again.get(mine.id).project == "new" and again.get(other.id).project == "other"
    assert again.get(shared.id).project is None
    assert store.rename_project("nobody", "x") == 0


# ---------- unit: routes ----------
class Worker:
    """Stands in for the runner's Pipeline: only what the routes touch."""
    made = []

    def __init__(self, project, client, lessons, revit, on_event):
        self.project = project
        self._pool = ThreadPoolExecutor(max_workers=1)
        Worker.made.append(self)

    def rerun(self, step):
        return self._pool.submit(lambda: None)


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "notify", lambda *a: None)
    code = tmp_path / "code"
    code.mkdir()
    app = server.create_app(tmp_path, client_factory=lambda: object(), revit_factory=lambda: None,
                            pipeline_factory=Worker, code_root=code)
    c = local_client(app)
    r = c.post("/api/projects", data={"name": "p1", "prompt": "x"},
               files={"dwg": ("a.dxf", io.BytesIO(b"0\nEOF\n"), "application/octet-stream")})
    assert r.status_code == 200
    return c, tmp_path, app, code


def set_status(root: Path, name: str, step: str, **fields):
    p = Project.open(root / "projects" / name)
    p.step(step).update(fields)
    p.save()


def test_rename_route(app_env):
    c, root, app, _ = app_env
    app.state.lessons.add("keep me", "drawing", "project", project="p1")
    r = c.patch("/api/projects/p1", json={"name": "  Yugee Final "})
    assert r.status_code == 200 and r.json()["name"] == "Yugee Final"
    assert [p["name"] for p in c.get("/api/projects").json()] == ["Yugee Final"]
    assert c.get("/api/projects/p1").status_code == 404
    assert [x.project for x in app.state.lessons.all() if x.rule == "keep me"] == ["Yugee Final"]


def test_rename_to_the_same_name_changes_nothing(app_env):
    c, root, _, _ = app_env
    r = c.patch("/api/projects/p1", json={"name": "p1"})
    assert r.status_code == 200 and (root / "projects" / "p1").is_dir()


def test_rename_route_refusals(app_env):
    c, root, _, _ = app_env
    c.post("/api/projects", data={"name": "p2", "prompt": "x"},
           files={"dwg": ("a.dxf", io.BytesIO(b"0\nEOF\n"), "application/octet-stream")})
    assert c.patch("/api/projects/p1", json={"name": "a/b"}).status_code == 400
    assert c.patch("/api/projects/p1", json={"name": "p2"}).status_code == 409
    assert c.patch("/api/projects/nope", json={"name": "x"}).status_code == 404
    assert c.patch("/api/projects/p1", json={}).status_code == 422


def test_rename_drops_the_old_worker(app_env):
    c, root, _, _ = app_env
    Worker.made.clear()
    c.post("/api/projects/p1/steps/drawing/rerun")          # makes the worker for p1
    w = Worker.made[-1]
    assert c.patch("/api/projects/p1", json={"name": "p9"}).status_code == 200
    assert w._pool._shutdown
    c.post("/api/projects/p9/steps/drawing/rerun")
    assert Worker.made[-1] is not w and Worker.made[-1].project.root == root / "projects" / "p9"


@pytest.mark.parametrize("fields,word", [({"status": "running"}, "is running"),
                                         ({"status": "waiting_human", "mode": "fix"}, "answer it first")])
def test_busy_projects_cannot_be_renamed_or_deleted(app_env, fields, word):
    c, root, _, _ = app_env
    set_status(root, "p1", "model", **fields)
    for r in (c.patch("/api/projects/p1", json={"name": "p2"}), c.delete("/api/projects/p1")):
        assert r.status_code == 409 and word in r.json()["detail"]
    assert (root / "projects" / "p1").is_dir()


def test_a_fix_holding_the_scripts_blocks_only_its_project(app_env):
    c, root, _, code = app_env
    (code / CodeEdit._claim_path(code).name).write_text("p1/drawing", encoding="utf-8")
    r = c.delete("/api/projects/p1")
    assert r.status_code == 409 and "holds the scripts" in r.json()["detail"]
    (code / CodeEdit._claim_path(code).name).write_text("p10/drawing", encoding="utf-8")
    assert c.delete("/api/projects/p1").status_code == 200


def test_delete_route_moves_the_project_to_trash(app_env):
    c, root, _, _ = app_env
    r = c.delete("/api/projects/p1")
    assert r.status_code == 200
    trash = Path(r.json()["trash"])
    assert trash.parent == root / "trash" and (trash / "state.json").is_file()
    assert c.get("/api/projects").json() == [] and c.delete("/api/projects/p1").status_code == 404


def test_an_open_file_is_reported_not_crashed(app_env, monkeypatch):
    c, root, _, _ = app_env

    def locked(*a):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(server, "rename_project", locked)
    monkeypatch.setattr(server, "trash_project", locked)
    for r in (c.patch("/api/projects/p1", json={"name": "p2"}), c.delete("/api/projects/p1")):
        assert r.status_code == 409 and "a file in the project is open" in r.json()["detail"]


def test_a_job_that_slips_in_is_seen_after_the_worker_stops(app_env, monkeypatch):
    c, root, _, _ = app_env
    calls = []
    real = server.busy_reason

    def flips(state):
        calls.append(1)
        return None if len(calls) == 1 else "step 'x' is running; wait for it to stop"
    monkeypatch.setattr(server, "busy_reason", flips)
    r = c.delete("/api/projects/p1")
    assert r.status_code == 409 and len(calls) == 2 and real is not flips


# ---------- static ----------
def test_page_has_rename_and_delete():
    static = REPO / "projectbuilder" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    js = (static / "app.js").read_text(encoding="utf-8")
    assert 'id="rename-project"' in html and 'id="delete-project"' in html
    assert 'method: "PATCH"' in js and 'method: "DELETE" });\n    closeProject();' in js
    assert "confirm(`Delete project" in js


# ---------- smoke + integration: a real server, real folders ----------
def test_rename_and_delete_on_a_real_server(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    make(tmp_path / "projects", "p1")
    proc = subprocess.Popen([sys.executable, "-m", "projectbuilder", "--port", str(port), "--no-browser"], cwd=REPO,
                            env={**os.environ, "PB_ROOT": str(tmp_path)}, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"

    def call(method, path, body=None):
        req = urllib.request.Request(base + path, method=method, data=None if body is None else
                                     json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    try:
        for _ in range(100):
            try:
                call("GET", "/api/projects")
                break
            except OSError:
                time.sleep(0.2)
        else:
            pytest.fail("server did not start")
        assert call("PATCH", "/api/projects/p1", {"name": "renamed"})["name"] == "renamed"
        trash = Path(call("DELETE", "/api/projects/renamed")["trash"])
        assert (trash / "input" / "plan.dxf").is_file() and call("GET", "/api/projects") == []
    finally:
        proc.terminate()
        proc.wait(10)


def test_a_new_project_with_the_old_name_gets_its_own_worker(app_env):
    c, root, _, _ = app_env
    Worker.made.clear()
    c.post("/api/projects/p1/steps/drawing/rerun")
    old = Worker.made[-1]
    assert c.patch("/api/projects/p1", json={"name": "p9"}).status_code == 200
    c.post("/api/projects", data={"name": "p1", "prompt": "x"},
           files={"dwg": ("a.dxf", io.BytesIO(b"0\nEOF\n"), "application/octet-stream")})
    c.post("/api/projects/p1/steps/drawing/rerun")
    assert Worker.made[-1] is not old and not Worker.made[-1]._pool._shutdown


def test_keeping_the_name_is_fine_even_while_running(app_env):
    c, root, _, _ = app_env
    set_status(root, "p1", "drawing", status="running")
    assert c.patch("/api/projects/p1", json={"name": "p1 "}).status_code == 200


def test_a_taken_name_is_refused_before_the_worker_is_stopped(app_env):
    c, root, _, _ = app_env
    c.post("/api/projects", data={"name": "p2", "prompt": "x"},
           files={"dwg": ("a.dxf", io.BytesIO(b"0\nEOF\n"), "application/octet-stream")})
    Worker.made.clear()
    c.post("/api/projects/p1/steps/drawing/rerun")
    r = c.patch("/api/projects/p1", json={"name": "p2"})
    assert r.status_code == 409 and r.json()["detail"] == "project 'p2' already exists"
    assert not Worker.made[-1]._pool._shutdown
