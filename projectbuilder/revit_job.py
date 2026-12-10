"""Run one pyRevit script headless and prove it did something.

    runner = RevitRunner(ROOT)
    result = runner.run(ROOT / "dynamo" / "maitri_revit.py", {"MODEL": ..., "RVT": ...}, step_dir / "build.json")

`pyrevit run` needs a model argument to start Revit; it gets a temp copy of `revit/BIPV sample.rvt` (never the
project's own .rvt). The Revit version is env `PB_REVIT` (default 2027); Revit never saves down, so files for an older
Revit (an employer on 2025) are built in that version. Other versions start from their own DefaultMetric.rte, since
the sample seed is in 2027 format. The entry script sets the globals and execs the absolute script path (a relative one makes
pyRevit do nothing for 70 s). A run counts only when the script wrote result_json after the start with
"done": true; otherwise RevitRunError names the newest PyRevitRunner log. One Revit job at a time.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

PYREVIT = Path(r"C:\Program Files\pyRevit-Master\bin\pyrevit.exe")
SEED_REL = Path("revit") / "BIPV sample.rvt"
DEFAULT_REVIT = "2027"           # the version SEED_REL is saved in
TEMPLATE = r"C:\ProgramData\Autodesk\RVT {v}\Templates\English\DefaultMetric.rte"
_LOCK = threading.Lock()          # one Revit at a time, across every project


class RevitRunError(Exception):
    def __init__(self, message: str, log: Path | None = None):
        super().__init__(message + (f" (pyRevit log: {log})" if log else " (no pyRevit log found)"))
        self.log = log


ERROR_FILE = "revit_error.json"     # in the step folder: the last Revit run that failed, with its log


def run_fresh(rv, tool: str, script: Path, globals_: dict, result_json: Path, step_dir: Path, outputs) -> dict:
    """rv.run, after removing the step's old Revit outputs, so a run that fails or silently does nothing can never
    leave an earlier run's files to pass the step's check. A RevitRunError is written to ERROR_FILE (message and
    pyRevit log path) for the check and the gate, then raised for the agent."""
    d = Path(step_dir)
    for n in (*outputs, ERROR_FILE):
        (d / n).unlink(missing_ok=True)
    try:
        return rv.run(script, globals_, result_json)
    except RevitRunError as e:
        (d / ERROR_FILE).write_text(json.dumps({"tool": tool, "error": str(e), "log": str(e.log) if e.log else None},
                                               indent=1), encoding="utf-8")
        raise


def error_report(step_dir: Path) -> tuple[list[str], list[str]]:
    """(problems, notes) from ERROR_FILE, empty when the last Revit run of the step did not fail."""
    p = Path(step_dir) / ERROR_FILE
    if not p.is_file():
        return [], []
    e = json.loads(p.read_text(encoding="utf-8"))
    return ([f"Revit run failed in {e['tool']}: {e['error']}"],
            [f"pyRevit log: {e['log']}" if e.get("log") else "pyRevit log: none found"])


def entry_text(script: Path, globals_: dict) -> str:
    lines = ["#! python3", "# written by ProjectBuilder: set the globals, then run the script"]
    lines += [f"{k} = {v!r}" for k, v in globals_.items()]
    s = repr(str(Path(script).resolve()))
    lines.append(f"exec(compile(open({s}, encoding='utf-8').read(), {s}, 'exec'))")
    return "\n".join(lines) + "\n"


def template_path(version: str) -> Path:
    """The metric project template Revit <version> installs."""
    return Path(TEMPLATE.format(v=version))


class RevitRunner:
    def __init__(self, root: Path, pyrevit: Path = PYREVIT, revit: str | None = None, runner=subprocess.run,
                 seed: Path | None = None, log_root: Path | None = None):
        self.root = Path(root)
        self.pyrevit = Path(pyrevit)
        self.revit = str(revit or os.environ.get("PB_REVIT") or DEFAULT_REVIT)
        self.runner = runner
        if seed:
            self.seed = Path(seed)
        else:
            self.seed = self.root / SEED_REL if self.revit == DEFAULT_REVIT else template_path(self.revit)
        self.log_root = Path(log_root) if log_root else Path(tempfile.gettempdir())

    def newest_log(self) -> Path | None:
        logs = list(self.log_root.glob("*/PyRevitRunner_*.log")) if self.log_root.is_dir() else []
        return max(logs, key=lambda p: p.stat().st_mtime, default=None)

    def run(self, script: Path, globals_: dict, result_json: Path, timeout: int = 1200) -> dict:
        result_json = Path(result_json).resolve()
        work = result_json.parent
        seed_src = self.seed.resolve()
        project_files = {Path(str(v)).resolve() for v in globals_.values()
                         if isinstance(v, (str, Path)) and str(v).lower().endswith(".rvt")}
        if seed_src in project_files or work in seed_src.parents:
            raise RevitRunError(f"refusing to use {seed_src} as the seed: it is one of the project's own files")
        tag = uuid.uuid4().hex[:12]
        entry = work / f"entry_{tag}.py"
        entry.write_text(entry_text(script, globals_), encoding="utf-8")
        seed = Path(tempfile.gettempdir()) / f"pb_seed_{tag}{seed_src.suffix or '.rvt'}"
        with _LOCK:
            shutil.copyfile(seed_src, seed)
            start = time.time()
            try:
                self.runner([str(self.pyrevit), "run", str(entry), str(seed), f"--revit={self.revit}"],
                            cwd=str(work), capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                raise RevitRunError(f"Revit timed out after {timeout} s", self.newest_log()) from None
            finally:
                seed.unlink(missing_ok=True)
        if not result_json.is_file() or result_json.stat().st_mtime < start - 1:
            raise RevitRunError(f"the Revit script did not write {result_json.name}", self.newest_log())
        try:
            data = json.loads(result_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise RevitRunError(f"{result_json.name} is not valid JSON ({e})", self.newest_log()) from None
        if not isinstance(data, dict) or data.get("done") is not True:
            raise RevitRunError(f'{result_json.name} has no "done": true: the script stopped early',
                                self.newest_log())
        return data
