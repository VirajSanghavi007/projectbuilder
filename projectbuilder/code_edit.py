"""Script edits by the fix agent, kept only if the whole test suite passes.

start() needs a clean tree in the editable folders. The agent reads and writes through tools() (paths are
checked: only tools/, dynamo/, projectbuilder/ and new files under tests/). finish() runs the full suite:
pass -> commit, fail -> every editable folder goes back to the last commit and new files are removed.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable

from .agent import Tool, obj_schema

EDITABLE = ("tools", "dynamo", "projectbuilder", "tests")
MAX_READ = 60_000


@dataclass
class TestRun:
    __test__ = False
    passed: bool
    output: str


@dataclass
class EditOutcome:
    kept: bool
    diff: str
    test_output: str
    commit: str | None


def _pytest(root: Path, args: list[str], timeout: int) -> TestRun:
    try:
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args], cwd=root,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return TestRun(False, f"tests timed out after {timeout} s")
    return TestRun(p.returncode == 0, (p.stdout + p.stderr)[-4000:])


def run_full_suite(root: Path, timeout: int = 1200) -> TestRun:
    return _pytest(root, ["-n", "20"], timeout)


def run_selected(root: Path, selector: str, timeout: int = 600) -> TestRun:
    return _pytest(root, [selector], timeout)


class CodeEdit:
    def __init__(self, root: Path, run_tests: Callable[[Path], TestRun] = run_full_suite,
                 run_selected: Callable[[Path, str], TestRun] = run_selected,
                 git_identity: tuple[str, str] | None = ("ProjectBuilder", "projectbuilder@localhost")):
        self.root = Path(root).resolve()
        self.run_tests = run_tests
        self.run_selected = run_selected
        self.identity = git_identity

    # ---------- git ----------
    def _git(self, *args, check=True) -> str:
        pre = []
        if self.identity:
            pre = ["-c", f"user.name={self.identity[0]}", "-c", f"user.email={self.identity[1]}"]
        p = subprocess.run(["git", *pre, *args], cwd=self.root, capture_output=True, text=True)
        if check and p.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {p.stderr.strip()}")
        return p.stdout

    def _folders(self) -> list[str]:
        return [d for d in EDITABLE if (self.root / d).exists()]

    def start(self) -> None:
        if self._git("status", "--porcelain", "--", *self._folders()).strip():
            raise RuntimeError("uncommitted changes in editable folders; commit or discard them first")

    def changed(self) -> bool:
        return bool(self._git("status", "--porcelain", "--", *self._folders()).strip())

    def _diff(self) -> str:
        self._git("add", "-N", "--", *self._folders())   # show new files in the diff
        return self._git("diff", "--", *self._folders())

    def finish(self, message: str) -> EditOutcome:
        if not self.changed():
            return EditOutcome(True, "", "", None)
        diff = self._diff()
        run = self.run_tests(self.root)
        if run.passed:
            self._git("add", "-A", "--", *self._folders())
            self._git("commit", "-q", "-m", message + "\n\nMade by the ProjectBuilder fix agent; full suite passed.")
            return EditOutcome(True, diff, run.output, self._git("rev-parse", "--short", "HEAD").strip())
        self.revert()
        return EditOutcome(False, diff, run.output, None)

    def revert(self) -> None:
        folders = self._folders()
        self._git("reset", "-q", "--", *folders, check=False)
        self._git("checkout", "--", *folders, check=False)
        self._git("clean", "-fdq", "--", *folders)

    # ---------- paths ----------
    def _path(self, rel: str, write: bool) -> Path:
        pp = PurePosixPath(str(rel).replace("\\", "/"))
        if pp.is_absolute() or ":" in str(rel) or ".." in pp.parts or not pp.parts:
            raise PermissionError(f"{rel}: give a path relative to the project, without '..'")
        if pp.parts[0] not in EDITABLE or len(pp.parts) < 2:
            raise PermissionError(f"{rel}: only files under {', '.join(EDITABLE)} can be used")
        full = (self.root / Path(*pp.parts)).resolve()
        if self.root not in full.parents:
            raise PermissionError(f"{rel}: outside the project")
        if write and pp.parts[0] == "tests" and self._in_head(pp.as_posix()):
            raise PermissionError(f"{rel}: existing tests are read-only; add a new test file instead")
        return full

    def _in_head(self, rel: str) -> bool:
        return bool(self._git("ls-tree", "--name-only", "HEAD", "--", rel, check=False).strip())

    # ---------- agent tools ----------
    def _read(self, i):
        p = self._path(i["path"], write=False)
        text = p.read_text(encoding="utf-8")
        return text if len(text) <= MAX_READ else text[:MAX_READ] + "\n... (truncated)"

    def _list(self, i):
        folder = i["folder"].strip("/\\")
        base = self._path(folder + "/x", write=False).parent
        if not base.is_dir():
            raise FileNotFoundError(folder)
        return "\n".join(sorted(p.relative_to(self.root).as_posix() for p in base.rglob("*")
                                if p.is_file() and "__pycache__" not in p.parts))

    def _write(self, i):
        p = self._path(i["path"], write=True)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(i["content"], encoding="utf-8")
        return f"wrote {i['path']} ({len(i['content'])} chars)"

    def _replace(self, i):
        p = self._path(i["path"], write=True)
        text = p.read_text(encoding="utf-8")
        n = text.count(i["old"])
        if n != 1:
            raise ValueError(f"old text found {n} times in {i['path']}; it must occur exactly once")
        p.write_text(text.replace(i["old"], i["new"]), encoding="utf-8")
        return f"replaced in {i['path']}"

    def _tests(self, i):
        r = self.run_selected(self.root, i["selector"])
        return f"passed: {r.passed}\n{r.output}"

    def tools(self) -> list[Tool]:
        s = {"type": "string"}
        return [
            Tool("read_file", "Read a source file (tools/, dynamo/, projectbuilder/, tests/).",
                 obj_schema(path=s), self._read),
            Tool("list_files", "List files under one of tools, dynamo, projectbuilder, tests.",
                 obj_schema(folder=s), self._list),
            Tool("write_file", "Create or overwrite a file under tools/, dynamo/ or projectbuilder/, or create a "
                 "NEW test file under tests/. Existing tests cannot be changed.",
                 obj_schema(path=s, content=s), self._write),
            Tool("replace_in_file", "Replace text that occurs exactly once in an editable file.",
                 obj_schema(path=s, old=s, new=s), self._replace),
            Tool("run_tests", "Run a pytest selector (for example tests/test_fit_tiles.py) for quick feedback. "
                 "The full suite runs automatically when you finish.", obj_schema(selector=s), self._tests),
        ]
