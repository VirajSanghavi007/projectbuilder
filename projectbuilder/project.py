"""A ProjectBuilder project: one folder under projects/ with the input, each step's outputs and state.json.

    projects/<name>/
        input/        the DWG and prompt.md
        <step>/       each step's outputs
        state.json    status per step, params, gate data
        log/          <step>.jsonl events, usage.jsonl
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

STEPS = ("drawing", "model", "bipv", "sun", "costing")
TITLES = {"drawing": "Read + clean drawing", "model": "3D model", "bipv": "BIPV application",
          "sun": "Sun path + generation", "costing": "Costing sheet"}
STATUSES = ("pending", "running", "waiting_human", "at_gate", "approved", "stale", "failed")
INTERRUPTED = "interrupted, press Re-run"
SAVE_RETRY_S = 5.0
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.()-]{0,79}$")


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _empty_step() -> dict:
    return {"status": "pending", "summary": "", "problems": [], "gate": None, "question": None,
            "lessons_used": [], "proposed_lesson": None, "fix_result": None, "runs": []}


def check_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name) or name.strip() != name or ".." in name:
        raise ValueError(f"bad project name {name!r}: use letters, digits, space, _ . ( ) -")
    return name


def read_state(root: Path) -> dict:
    """state.json of a project folder. On Windows a read fails while the worker's save replaces the file, so it
    retries for up to SAVE_RETRY_S, like the save."""
    deadline = time.monotonic() + SAVE_RETRY_S
    while True:
        try:
            return json.loads((Path(root) / "state.json").read_text(encoding="utf-8"))
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


class Project:
    def __init__(self, root: Path, state: dict):
        self.root = Path(root)
        self.state = state

    @property
    def name(self) -> str:
        return self.state["name"]

    @property
    def params(self) -> dict:
        return self.state["params"]

    # ---------- create / open ----------
    @classmethod
    def create(cls, projects_dir: Path, name: str, dwg: Path, prompt: str) -> "Project":
        check_name(name)
        root = Path(projects_dir) / name
        if root.exists():
            raise ValueError(f"project {name!r} already exists")
        (root / "input").mkdir(parents=True)
        (root / "log").mkdir()
        dwg = Path(dwg)
        shutil.copy2(dwg, root / "input" / dwg.name)
        (root / "input" / "prompt.md").write_text(prompt, encoding="utf-8")
        state = {"name": name, "created": _now(), "dwg": f"input/{dwg.name}", "prompt": prompt,
                 "params": {}, "steps": {s: _empty_step() for s in STEPS}}
        p = cls(root, state)
        p.save()
        return p

    @classmethod
    def open(cls, root: Path) -> "Project":
        root = Path(root)
        state = json.loads((root / "state.json").read_text(encoding="utf-8"))
        p = cls(root, state)
        changed = False
        for s in STEPS:
            st = state["steps"].setdefault(s, _empty_step())
            if st["status"] == "running":
                st["status"] = "failed"
                st["problems"] = [INTERRUPTED]
                changed = True
        if changed:
            p.save()
        return p

    @classmethod
    def list(cls, projects_dir: Path) -> list["Project"]:
        d = Path(projects_dir)
        if not d.is_dir():
            return []
        return [cls.open(x) for x in sorted(d.iterdir()) if (x / "state.json").is_file()]

    # ---------- state ----------
    def save(self) -> None:
        """Atomic: write a temp file, then replace. On Windows the replace fails while a reader (the server) has
        state.json open, so it retries for up to SAVE_RETRY_S."""
        fd, tmp = tempfile.mkstemp(dir=self.root, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.state, f, indent=1, default=str)
            deadline = time.monotonic() + SAVE_RETRY_S
            while True:
                try:
                    os.replace(tmp, self.root / "state.json")
                    return
                except PermissionError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def step(self, step: str) -> dict:
        if step not in STEPS:
            raise KeyError(step)
        return self.state["steps"][step]

    def step_dir(self, step: str) -> Path:
        if step not in STEPS:
            raise KeyError(step)
        d = self.root / step
        d.mkdir(exist_ok=True)
        return d

    def set_status(self, step: str, status: str, **info) -> None:
        if status not in STATUSES:
            raise ValueError(status)
        st = self.step(step)
        st["status"] = status
        st.update(info)
        st["changed"] = _now()
        self.save()

    def mark_stale_after(self, step: str) -> None:
        for s in STEPS[STEPS.index(step) + 1:]:
            if self.state["steps"][s]["status"] != "pending":
                self.state["steps"][s]["status"] = "stale"
        self.save()

    def current_step(self) -> str | None:
        return next((s for s in STEPS if self.state["steps"][s]["status"] != "approved"), None)

    def input_dwg(self) -> Path:
        return self.root / self.state["dwg"]

    def log_event(self, step: str, kind: str, data: dict) -> None:
        (self.root / "log").mkdir(exist_ok=True)
        line = json.dumps({"t": _now(), "step": step, "kind": kind, "data": data}, default=str)
        with open(self.root / "log" / f"{step}.jsonl", "a", encoding="utf-8") as f:
            f.write(line + "\n")
