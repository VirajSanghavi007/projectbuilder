"""The local web app: FastAPI on 127.0.0.1 serving the UI, the project API and a server-sent event stream.

    app = create_app(ROOT, client_factory=..., revit_factory=...)

One Pipeline (one worker thread) per project. Project state is read from state.json on disk (saved atomically
by the worker), never from the live dict, so a request never races the worker. Events from the pipeline go to
an EventHub: every open event stream of that project gets them; events sent while no stream is open wait for
the next one. A step that stops for the reviewer (a question or the gate) also raises a Windows toast.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import tempfile
import threading
from collections import defaultdict, deque
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

from projectbuilder import llm
from projectbuilder.activity import activity
from projectbuilder.code_edit import CodeEdit
from projectbuilder.lessons import LessonStore
from projectbuilder.project import STEPS, TITLES, Project, busy_reason, check_name, rename_project, trash_project
from projectbuilder.project import read_state as read_project_state
from projectbuilder.revit_job import PYREVIT
from projectbuilder.runner import ROOT as CODE_ROOT
from projectbuilder.runner import Pipeline

ROOT = Path(__file__).resolve().parents[1]
STATIC = Path(__file__).resolve().parent / "static"
ACCORECONSOLE = Path(os.environ.get("ACCORECONSOLE", r"C:\Program Files\Autodesk\AutoCAD 2027\accoreconsole.exe"))
DRAWING_SUFFIXES = (".dwg", ".dxf")
INPUT_SUFFIXES = (".json",)          # the partner's BIPV components file (docs/formats/bipv-components.md)
LESSON_FIELDS = {"rule", "step", "scope", "project", "surface", "setting", "retired"}
STOP_TEXT = {"waiting_human": "a question is waiting for you", "at_gate": "ready for your review"}
KEEPALIVE_S = 15


VERSIONED = ("app.js", "style.css")       # named in index.html
IMPORTED = ("viewer.js", "sunmath.js")    # imported by app.js; versioned through the import map


def static_version(name: str) -> str:
    """12 hex digits of the file's sha256: the URL changes whenever the file does."""
    return hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:12]


def versioned_page(html: str) -> str:
    """index.html with every local file named by a content-versioned URL, so a browser that cached an older
    script (before no-cache was sent) can never run it next to newer ones. Missing files are left as named."""
    for name in [n for n in VERSIONED if (STATIC / n).is_file()]:
        html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={static_version(name)}"')
    marker = '"imports": {'
    extra = "".join(f'\n      "/static/{n}": "/static/{n}?v={static_version(n)}",' for n in IMPORTED
                    if (STATIC / n).is_file())
    return html.replace(marker, marker + extra, 1)


def notify(title: str, text: str) -> None:
    """Windows toast; does nothing if win11toast is missing or fails. Runs on its own thread (it can block)."""
    try:
        from win11toast import notify as toast
    except Exception:
        return

    def show():
        try:
            toast(title, text)
        except Exception:
            pass
    threading.Thread(target=show, daemon=True).start()


class EventHub:
    def __init__(self, backlog: int = 500):
        self._subs: dict[str, list[queue.Queue]] = defaultdict(list)
        self._waiting: dict[str, deque] = defaultdict(lambda: deque(maxlen=backlog))
        self._lock = threading.Lock()

    def subscribe(self, name: str) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self._lock:
            while self._waiting[name]:
                q.put(self._waiting[name].popleft())
            self._subs[name].append(q)
        return q

    def unsubscribe(self, name: str, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs[name]:
                self._subs[name].remove(q)

    def publish(self, name: str, kind: str, data: dict) -> None:
        with self._lock:
            subs = list(self._subs[name])
            if not subs:
                self._waiting[name].append((kind, data))
        for q in subs:
            q.put((kind, data))

    def stream(self, name: str, once: bool = False):
        q = self.subscribe(name)
        try:
            while True:
                try:
                    kind, data = q.get(timeout=KEEPALIVE_S)
                except queue.Empty:
                    yield ": keepalive\n\n"
                    continue
                yield f"event: {kind}\ndata: {json.dumps(data, default=str)}\n\n"
                if once:
                    return
        finally:
            self.unsubscribe(name, q)


class TextIn(BaseModel):
    text: str

    @field_validator("text")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("text is empty")
        return v


class RenameIn(BaseModel):
    name: str


class LessonIn(BaseModel):
    rule: str
    scope: str
    surface: str | None = None
    setting: dict | None = None


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
FIX_UNDONE = ("the fix was interrupted: its unverified script edits were undone "
              "(tools/, dynamo/, projectbuilder/, tests/)")
NO_LLM = ("The language model cannot be reached: set OPENAI_API_KEY (or ANTHROPIC_API_KEY with PB_PROVIDER=claude) "
          "as a Windows user environment variable, then restart ProjectBuilder")


def _recover_fix(projects_dir: Path, code_root: Path) -> None:
    """A fix edits the live scripts; if the app closed during one (not one waiting for the reviewer's answer),
    its unverified edits are undone and the step says so."""
    def keep(owner: str) -> bool:      # another app's project (a test run's temp app included), or waiting
        name, _, step = owner.rpartition("/")
        try:
            return read_project_state(projects_dir / name)["steps"][step]["status"] == "waiting_human"
        except (OSError, ValueError, KeyError):
            return True
    try:
        owner = CodeEdit.recover(code_root, keep=keep)
    except (OSError, RuntimeError):
        return
    if owner is None:
        return
    name, _, step = owner.rpartition("/")
    try:
        p = Project.open(projects_dir / name)
    except (OSError, ValueError, KeyError):
        return
    st = p.step(step)
    st["problems"] = list(st.get("problems") or []) + [FIX_UNDONE]
    p.save()


def create_app(root: Path, client_factory, revit_factory, pipeline_factory=Pipeline,
               code_root: Path = CODE_ROOT) -> FastAPI:
    root = Path(root)
    projects_dir = root / "projects"
    app = FastAPI(title="ProjectBuilder")
    lessons = LessonStore(root / "lessons" / "lessons.json", corrections_path=root / "corrections" / "corrections.xlsx")
    lessons.ensure_seeded()
    hub = EventHub()
    app.state.lessons, app.state.hub = lessons, hub
    # A step left "running" by a crash or a closed app becomes "failed" (interrupted, press Re-run) now, before
    # any project has a worker; the read routes read state.json from disk and would show it running forever.
    if projects_dir.is_dir():
        for d in sorted(projects_dir.iterdir()):
            if (d / "state.json").is_file():
                try:
                    Project.open(d)
                except (OSError, ValueError, KeyError):
                    pass                          # a broken project folder must not stop the app from starting
    _recover_fix(projects_dir, Path(code_root))
    lock = threading.Lock()
    pipelines: dict[str, object] = {}
    shared: dict[str, object] = {}
    health_llm: dict[str, object] = {}

    # ---------- helpers ----------
    def client():
        with lock:
            if "client" not in shared:
                shared["client"] = client_factory()
            return shared["client"]

    def project_root(name: str) -> Path:
        try:
            check_name(name)
        except ValueError:
            raise HTTPException(404, f"no project {name!r}") from None
        r = projects_dir / name
        if not (r / "state.json").is_file():
            raise HTTPException(404, f"no project {name!r}")
        return r

    def on_event_for(name: str):
        def on_event(kind: str, data: dict) -> None:
            hub.publish(name, kind, data)
            if kind == "status" and data.get("status") in STOP_TEXT:
                step = data.get("step", "")
                notify(f"ProjectBuilder: {name}", f"{TITLES.get(step, step)}: {STOP_TEXT[data['status']]}")
        return on_event

    def pipeline(name: str):
        r = project_root(name)
        with lock:   # held while the pipeline is made, so a project never gets two workers
            if name not in pipelines:
                # Project.open turns a step left "running" by a crash into "failed"; that is only safe here,
                # before this project has a worker.
                if "client" not in shared:
                    try:
                        shared["client"] = client_factory()
                    except Exception as e:     # no API key: say what to set instead of a bare 500
                        raise HTTPException(503, f"{NO_LLM} ({type(e).__name__}: {e})") from None
                c = shared["client"]
                rv = shared["revit"] = shared["revit"] if "revit" in shared else revit_factory()
                pipelines[name] = pipeline_factory(Project.open(r), c, lessons, rv, on_event_for(name))
            return pipelines[name]

    def act(name: str, step: str, method: str, *args):
        if step not in STEPS:
            raise HTTPException(404, f"no step {step!r}")
        p = pipeline(name)
        try:
            getattr(p, method)(step, *args)
        except ValueError as e:
            raise HTTPException(409, str(e)) from None
        return {"ok": True}

    def read_state(r: Path) -> dict:
        return read_project_state(r)

    # ---------- UI ----------
    @app.get("/", response_class=HTMLResponse)
    def index():
        page = STATIC / "index.html"
        if page.is_file():
            return HTMLResponse(versioned_page(page.read_text(encoding="utf-8")))
        return HTMLResponse("<!doctype html><title>ProjectBuilder</title><p>The UI is not built yet.</p>")

    if STATIC.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def local_only(request, call_next):
        # Only this machine's own page may drive the server. Another host name means DNS rebinding (a web page
        # whose name points at 127.0.0.1); a cross-site POST could re-run steps or start a fix that commits code.
        if request.url.hostname not in LOCAL_HOSTS:
            return JSONResponse({"detail": "refused: this server answers only to the host names 127.0.0.1 and "
                                           "localhost"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            cross = request.headers.get("sec-fetch-site") == "cross-site"
            if cross or (origin is not None and urlsplit(origin).netloc != request.headers.get("host")):
                return JSONResponse({"detail": "refused: a request from another site"}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def revalidate_ui(request, call_next):
        # The page and its scripts are revalidated on every load (ETag makes that cheap), so after an update the
        # browser never runs an old viewer.js next to a new sunmath.js.
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # ---------- health ----------
    @app.get("/api/health")
    def health():
        try:
            prov = llm.provider()
        except ValueError:
            prov = "unknown"
        if "ok" not in health_llm:
            try:
                client().models.retrieve(llm.model_for("step", prov if prov != "unknown" else "openai"))
                health_llm["ok"] = prov != "unknown"
            except Exception:
                health_llm["ok"] = False
        models = ({r: llm.model_for(r, prov) for r in llm.ROLES} if prov != "unknown" else {})
        return {"llm": health_llm["ok"], "provider": prov, "models": models, "accoreconsole": Path(ACCORECONSOLE).is_file(),
                "pyrevit": Path(PYREVIT).is_file()}

    # ---------- projects ----------
    @app.get("/api/projects")
    def list_projects():
        if not projects_dir.is_dir():
            return []
        out = []
        for d in sorted(projects_dir.iterdir()):
            if (d / "state.json").is_file():
                s = read_state(d)
                out.append({"name": s["name"], "created": s.get("created"),
                            "steps": {k: v["status"] for k, v in s["steps"].items()}})
        return out

    @app.post("/api/projects")
    def create_project(name: str = Form(...), prompt: str = Form(...), dwg: UploadFile = File(...)):
        filename = Path(dwg.filename or "").name
        if Path(filename).suffix.lower() not in DRAWING_SUFFIXES:
            raise HTTPException(400, "the drawing must be a .dwg or .dxf file")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / filename
            with open(src, "wb") as f:
                shutil.copyfileobj(dwg.file, f)
            try:
                p = Project.create(projects_dir, name, src, prompt)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
        return p.state

    @app.get("/api/projects/{name}")
    def get_project(name: str):
        return read_state(project_root(name))

    def release(name: str, r: Path) -> None:
        """Before a project's folder moves: refuse while it is busy, then drop its worker (waits for a job that
        slipped in after the check, then checks again)."""
        why = busy_reason(read_state(r))
        held = CodeEdit.claim_owner(Path(code_root))
        if why is None and held and held.rpartition("/")[0] == name:
            why = "a fix of this project holds the scripts; wait for it to finish"
        if why:
            raise HTTPException(409, f"cannot change project {name!r} now: {why}")
        with lock:
            p = pipelines.pop(name, None)
        pool = getattr(p, "_pool", None)
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)
        why = busy_reason(read_state(r))
        if why:
            raise HTTPException(409, f"cannot change project {name!r} now: {why}")

    @app.patch("/api/projects/{name}")
    def rename(name: str, body: RenameIn):
        r = project_root(name)
        new = body.name.strip()
        if new == name:
            return read_state(r)
        try:
            check_name(new)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        if (projects_dir / new).exists() and new.lower() != name.lower():
            raise HTTPException(409, f"project {new!r} already exists")
        release(name, r)
        try:
            dst = rename_project(projects_dir, name, new)
        except FileExistsError as e:
            raise HTTPException(409, str(e)) from None
        except OSError as e:
            raise HTTPException(409, f"could not rename: a file in the project is open ({e.strerror}); close it "
                                     "and try again") from None
        lessons.rename_project(name, new)
        return read_state(dst)

    @app.delete("/api/projects/{name}")
    def delete(name: str):
        r = project_root(name)
        release(name, r)
        try:
            dst = trash_project(projects_dir, name, root / "trash")
        except OSError as e:
            raise HTTPException(409, f"could not delete: a file in the project is open ({e.strerror}); close it "
                                     "and try again") from None
        return {"trash": str(dst)}

    @app.post("/api/projects/{name}/start")
    def start(name: str):
        return act(name, STEPS[0], "run_step")

    @app.post("/api/projects/{name}/inputs")
    def upload_input(name: str, file: UploadFile = File(...)):
        r = project_root(name)
        filename = Path((file.filename or "").replace("\\", "/")).name
        if not filename or Path(filename).suffix.lower() not in INPUT_SUFFIXES:
            raise HTTPException(400, f"inputs must be {', '.join(INPUT_SUFFIXES)} files (the BIPV components file)")
        dest = r / "input" / filename
        with open(dest, "wb") as f:
            shutil.copyfileobj(file.file, f)
        return {"path": f"input/{filename}"}

    @app.get("/api/projects/{name}/files/{path:path}")
    def project_file(name: str, path: str):
        r = project_root(name).resolve()
        try:
            target = (r / path).resolve()
            target.relative_to(r)
        except (ValueError, OSError):
            raise HTTPException(404, "not found") from None
        if not target.is_file():
            raise HTTPException(404, "not found")
        return FileResponse(target)

    @app.get("/api/projects/{name}/activity")
    def step_activity(name: str, step: str):
        if step not in STEPS:
            raise HTTPException(404, f"no step {step!r}")
        return activity(project_root(name), step)

    @app.get("/api/projects/{name}/events")
    def events(name: str, once: int = 0):
        project_root(name)
        return StreamingResponse(hub.stream(name, once=bool(once)), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    # ---------- steps ----------
    @app.post("/api/projects/{name}/steps/{step}/approve")
    def approve(name: str, step: str):
        return act(name, step, "approve")

    @app.post("/api/projects/{name}/steps/{step}/rerun")
    def rerun(name: str, step: str):
        return act(name, step, "rerun")

    @app.post("/api/projects/{name}/steps/{step}/fix")
    def fix(name: str, step: str, body: TextIn):
        return act(name, step, "fix", body.text)

    @app.post("/api/projects/{name}/steps/{step}/answer")
    def answer(name: str, step: str, body: TextIn):
        return act(name, step, "answer", body.text)

    @app.post("/api/projects/{name}/steps/{step}/lesson")
    def lesson(name: str, step: str, body: LessonIn):
        if step not in STEPS:
            raise HTTPException(404, f"no step {step!r}")
        try:
            x = pipeline(name).save_lesson(step, body.rule, body.scope, body.surface, body.setting)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return {"id": x.id, "rule": x.rule}

    # ---------- lessons ----------
    @app.get("/api/lessons")
    def list_lessons():
        return [asdict(x) for x in lessons.all()]

    @app.patch("/api/lessons/{id_}")
    def patch_lesson(id_: str, body: dict):
        bad = set(body) - LESSON_FIELDS
        if bad:
            raise HTTPException(400, f"cannot change {', '.join(sorted(bad))}")
        try:
            return asdict(lessons.update(id_, **body))
        except KeyError:
            raise HTTPException(404, f"no lesson {id_!r}") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @app.delete("/api/lessons/{id_}")
    def retire_lesson(id_: str):
        try:
            lessons.retire(id_)
        except KeyError:
            raise HTTPException(404, f"no lesson {id_!r}") from None
        return {"ok": True}

    return app
