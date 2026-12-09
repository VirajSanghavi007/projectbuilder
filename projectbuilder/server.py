"""The local web app: FastAPI on 127.0.0.1 serving the UI, the project API and a server-sent event stream.

    app = create_app(ROOT, client_factory=..., revit_factory=...)

One Pipeline (one worker thread) per project, so projects run side by side: a batch (POST /api/batch) creates
several projects from several drawings and prompts at once and starts them all; each keeps its own folder, worker
and model settings, and the page switches between them. A project's "llm" ({provider, step, fix}) picks its models;
a project without one follows the app's default (the header picker). Project state is read from state.json on disk (saved atomically
by the worker), never from the live dict, so a request never races the worker. Events from the pipeline go to
an EventHub: every open event stream of that project gets them; events sent while no stream is open wait for
the next one. A step that stops for the reviewer (a question or the gate) also raises a Windows toast.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import queue
import re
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

from projectbuilder import dwgview, llm
from projectbuilder.activity import activity
from projectbuilder.code_edit import CodeEdit
from projectbuilder.lessons import LessonStore
from projectbuilder.project import STEPS, TITLES, Project, _now, busy_reason, check_name, rename_project, trash_project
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


def _now_stamp() -> str:
    return _now()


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


class ProviderIn(BaseModel):
    provider: str
    step: str | None = None
    fix: str | None = None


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
NO_LLM = ("The language model cannot be reached: set OPENAI_API_KEY, ANTHROPIC_API_KEY or GEMINI_API_KEY "
          "as a Windows user environment variable, then restart ProjectBuilder")
MAX_BATCH = 50


def name_from_file(filename: str) -> str:
    """A project name from a drawing's file name: characters a name cannot have become '-'."""
    stem = re.sub(r"[^A-Za-z0-9 _.()-]", "-", Path(filename).stem)
    stem = re.sub(r"^[^A-Za-z0-9]+", "", stem)[:72].rstrip()
    return stem or "project"


def unique_name(base: str, taken: set[str]) -> str:
    """base, or base (2), base (3)... whichever is not in taken (compared ignoring case, as Windows does)."""
    low = {t.lower() for t in taken}
    if base.lower() not in low:
        return base
    i = 2
    while f"{base} ({i})".lower() in low:
        i += 1
    return f"{base} ({i})"


def _takes_provider(factory) -> bool:
    try:
        return bool(inspect.signature(factory).parameters)
    except (TypeError, ValueError):
        return False


def busy_for_llm(state: dict) -> str | None:
    """Why this project's model cannot change now (a transcript is in one provider's format), or None."""
    for step in STEPS:
        if (state["steps"].get(step) or {}).get("status") in ("running", "waiting_human"):
            return (f"step {TITLES[step]!r} of {state['name']!r} is running or waiting for an answer; change the "
                    "model when no step is in progress (or cancel it)")
    return None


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
    lock = threading.RLock()
    create_lock = threading.Lock()
    pipelines: dict[str, object] = {}
    shared: dict[str, object] = {}
    clients: dict[str, object] = {}       # one client per provider
    default_models: dict[str, dict] = {}  # provider -> {step, fix} picked in the header (else llm.DEFAULTS)
    health_llm: dict[str, object] = {}
    by_provider = _takes_provider(client_factory)

    # ---------- helpers ----------
    def default_provider() -> str:
        try:
            return llm.provider()
        except ValueError:
            return "unknown"

    def default_settings() -> dict:
        prov = default_provider()
        prov = prov if prov in llm.PROVIDERS else "openai"
        return {"provider": prov, **(default_models.get(prov) or llm.DEFAULTS[prov])}

    def settings_of(state: dict) -> dict:
        return state.get("llm") or default_settings()

    def client_of(prov: str):
        with lock:
            if prov not in clients:
                clients[prov] = client_factory(prov) if by_provider else client_factory()
            return clients[prov]

    def client():
        return client_of(default_settings()["provider"])

    def wire(p, state: dict) -> None:
        """Point a project's pipeline at its provider's client and its models."""
        st = settings_of(state)
        p.client = client_of(st["provider"])
        p.models = {"step": st["step"], "fix": st["fix"]}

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
                proj = Project.open(r)
                try:
                    c = client_of(settings_of(proj.state)["provider"])
                except Exception as e:     # no API key: say what to set instead of a bare 500
                    raise HTTPException(503, f"{NO_LLM} ({type(e).__name__}: {e})") from None
                rv = shared["revit"] = shared["revit"] if "revit" in shared else revit_factory()
                pipelines[name] = pipeline_factory(proj, c, lessons, rv, on_event_for(name))
                wire(pipelines[name], proj.state)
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
        prov = default_provider()
        st = default_settings()
        if "ok" not in health_llm:
            try:
                m = client().models
                if hasattr(m, "retrieve"):
                    m.retrieve(st["step"])
                else:                       # Gemini
                    m.get(model=st["step"])
                health_llm["ok"] = prov != "unknown"
            except Exception:
                health_llm["ok"] = False
        models = {r: st[r] for r in llm.ROLES} if prov != "unknown" else {}
        return {"llm": health_llm["ok"], "provider": prov, "models": models, "choices": llm.choices(),
                "accoreconsole": Path(ACCORECONSOLE).is_file(), "pyrevit": Path(PYREVIT).is_file()}

    @app.post("/api/provider")
    def set_provider(body: ProviderIn):
        """The app's default model (provider, step and fix model), from the page's header. New projects take it,
        and so do projects that never picked their own."""
        st = checked_settings(body.provider, body.step, body.fix)
        # A step in the middle of a run, or waiting for an answer, keeps its transcript in one provider's format.
        for d in (sorted(projects_dir.iterdir()) if projects_dir.is_dir() else []):
            if (d / "state.json").is_file():
                s = read_state(d)
                why = None if s.get("llm") else busy_for_llm(s)
                if why:
                    raise HTTPException(409, why)
        with lock:
            previous = os.environ.get("PB_PROVIDER")
            os.environ["PB_PROVIDER"] = st["provider"]
            old = clients.pop(st["provider"], None)
            try:
                client_of(st["provider"])
            except Exception as e:
                if previous is None:
                    os.environ.pop("PB_PROVIDER", None)
                else:
                    os.environ["PB_PROVIDER"] = previous
                if old is not None:
                    clients[st["provider"]] = old
                raise HTTPException(503, f"{NO_LLM} ({type(e).__name__}: {e})") from None
            if not by_provider:          # one factory for every provider: its client follows PB_PROVIDER
                clients.clear()
                client_of(st["provider"])
            default_models[st["provider"]] = {"step": st["step"], "fix": st["fix"]}
            health_llm.clear()
            for p in pipelines.values():      # a project with its own models keeps them (wire reads them)
                wire(p, p.project.state)
        return health()

    def checked_settings(provider: str, step: str | None, fix: str | None) -> dict:
        try:
            st = llm.settings(provider, step, fix)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        if not llm.has_key(provider):
            raise HTTPException(400, f"{llm.LABELS[provider]} is not set up: save {llm.KEY_FOR[provider]} "
                                     "in your Windows user variables and restart ProjectBuilder")
        return st

    # ---------- projects ----------
    @app.get("/api/projects")
    def list_projects():
        if not projects_dir.is_dir():
            return []
        out = []
        for d in sorted(projects_dir.iterdir()):
            if (d / "state.json").is_file():
                s = read_state(d)
                out.append({"name": s["name"], "created": s.get("created"), "batch": s.get("batch"),
                            "llm": settings_of(s), "own_llm": bool(s.get("llm")),
                            "steps": {k: v["status"] for k, v in s["steps"].items()}})
        return out

    def form_settings(provider: str, step_model: str, fix_model: str) -> dict | None:
        """A project's own model settings from a form, or None (follow the app default) when no provider."""
        return checked_settings(provider, step_model, fix_model) if provider.strip() else None

    def save_upload(up: UploadFile, folder: Path) -> Path:
        src = folder / Path((up.filename or "").replace("\\", "/")).name
        with open(src, "wb") as f:
            shutil.copyfileobj(up.file, f)
        return src

    @app.post("/api/projects")
    def create_project(name: str = Form(...), prompt: str = Form(...), dwg: UploadFile = File(...),
                       provider: str = Form(""), step_model: str = Form(""), fix_model: str = Form("")):
        filename = Path(dwg.filename or "").name
        if Path(filename).suffix.lower() not in DRAWING_SUFFIXES:
            raise HTTPException(400, "the drawing must be a .dwg or .dxf file")
        own = form_settings(provider, step_model, fix_model)
        with tempfile.TemporaryDirectory() as tmp:
            src = save_upload(dwg, Path(tmp))
            try:
                with create_lock:
                    p = Project.create(projects_dir, name, src, prompt, llm=own)
            except (ValueError, FileExistsError) as e:
                raise HTTPException(400, str(e)) from None
        return p.state

    @app.post("/api/batch")
    def create_batch(dwgs: list[UploadFile] = File(...), prompts: list[str] = Form(...),
                     names: list[str] | None = Form(None), provider: str = Form(""), step_model: str = Form(""),
                     fix_model: str = Form(""), start: bool = Form(True)):
        """Several drawings, each with its own prompt (or one prompt for all), become one project each and all
        start at once. Names come from the form or the file names; a taken name gets " (2)" and so on, so no
        project of the batch can overwrite another or an existing one. Everything is checked before any project
        is made."""
        n = len(dwgs)
        if not 1 <= n <= MAX_BATCH:
            raise HTTPException(400, f"a batch takes 1 to {MAX_BATCH} drawings")
        if len(prompts) not in (1, n):
            raise HTTPException(400, f"give one prompt per drawing ({n}) or one prompt for all")
        prompts = prompts * n if len(prompts) == 1 else prompts
        names = names or []
        if names and len(names) != n:
            raise HTTPException(400, f"give one name per drawing ({n}) or none")
        wanted = []
        for i, up in enumerate(dwgs):
            fn = Path((up.filename or "").replace("\\", "/")).name
            if Path(fn).suffix.lower() not in DRAWING_SUFFIXES:
                raise HTTPException(400, f"{fn or 'file ' + str(i + 1)}: the drawing must be a .dwg or .dxf file")
            if not prompts[i].strip():
                raise HTTPException(400, f"{fn}: the prompt is empty")
            name = (names[i].strip() if names else "") or name_from_file(fn)
            try:
                check_name(name)
            except ValueError as e:
                raise HTTPException(400, f"{fn}: {e}") from None
            wanted.append(name)
        own = form_settings(provider, step_model, fix_model)
        batch_id = _now_stamp()
        made = []
        with tempfile.TemporaryDirectory() as tmp, create_lock:
            taken = {d.name for d in projects_dir.iterdir()} if projects_dir.is_dir() else set()
            for i, up in enumerate(dwgs):
                folder = Path(tmp) / str(i)
                folder.mkdir()
                src = save_upload(up, folder)
                name = unique_name(wanted[i], taken)
                taken.add(name)
                p = Project.create(projects_dir, name, src, prompts[i], llm=own,
                                   batch={"id": batch_id, "index": i + 1, "of": n})
                made.append(p.state["name"])
        out = []
        for name in made:
            item = {"name": name, "started": False}
            if start:
                try:
                    pipeline(name).run_step(STEPS[0])
                    item["started"] = True
                except HTTPException as e:
                    item["error"] = e.detail
            out.append(item)
        return {"batch": batch_id, "projects": out}

    @app.put("/api/projects/{name}/llm")
    def set_project_llm(name: str, body: ProviderIn):
        """This project's own models (provider, step, fix). Refused while one of its steps runs or waits."""
        r = project_root(name)
        st = checked_settings(body.provider, body.step, body.fix)
        why = busy_for_llm(read_state(r))
        if why:
            raise HTTPException(409, why)
        with lock:
            p = pipelines.get(name)
            proj = p.project if p is not None else Project.open(r)
            proj.state["llm"] = st
            proj.save()
            if p is not None:
                try:
                    wire(p, proj.state)
                except Exception as e:
                    raise HTTPException(503, f"{NO_LLM} ({type(e).__name__}: {e})") from None
        return read_state(r)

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

    @app.get("/api/projects/{name}/source-drawing")
    def source_drawing(name: str):
        """The project's input drawing as an SVG (cached), for the page's Drawing view."""
        r = project_root(name)
        try:
            svg = dwgview.source_svg(r)
        except Exception as e:      # no AutoCAD, a drawing ezdxf cannot read, ...
            raise HTTPException(503, f"Could not draw the source drawing ({type(e).__name__}: {e})") from None
        return FileResponse(svg, media_type="image/svg+xml")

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

    @app.post("/api/projects/{name}/steps/{step}/cancel")
    def cancel(name: str, step: str):
        return act(name, step, "cancel")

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
