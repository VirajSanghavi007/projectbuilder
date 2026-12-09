"""Script edits by the fix agent, kept only if the whole test suite passes.

start() needs a clean tree in the editable folders. The agent reads and writes through tools() (paths are
checked: only tools/, dynamo/, projectbuilder/ and new files under tests/). finish() runs the full suite:
pass -> commit, fail -> every editable folder goes back to the last commit and new files are removed.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable

from .agent import Tool, obj_schema

EDITABLE = ("tools", "dynamo", "projectbuilder", "tests")
CLAIM_FILE = "projectbuilder-fix"
_CLAIM_LOCK = threading.Lock()
MAX_READ = 60_000


class ClaimHeld(RuntimeError):
    """Another fix holds the scripts; owner is who ("project/step")."""

    def __init__(self, owner: str):
        super().__init__(f"another fix ({owner}) is editing the scripts; finish it at its gate first")
        self.owner = owner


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
        self._created: set[str] = set()      # tests/ files this session made (lower case), still writable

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

    # ---------- the claim: one fix edits the scripts at a time, across projects ----------
    @staticmethod
    def _claim_path(root: Path) -> Path:
        git_dir = Path(root) / ".git"            # inside .git: never part of the tree, never committed
        return (git_dir if git_dir.is_dir() else Path(root)) / CLAIM_FILE

    @classmethod
    def claim_owner(cls, root: Path) -> str | None:
        p = cls._claim_path(Path(root).resolve())
        try:
            return p.read_text(encoding="utf-8").strip() or None
        except FileNotFoundError:
            return None

    def start(self, owner: str | None = None) -> None:
        """owner ("project/step") claims the scripts until release(); another owner's fix is refused meanwhile
        (fixes edit the live tree, so two at once would commit or revert each other's edits)."""
        with _CLAIM_LOCK:
            held = self.claim_owner(self.root)
            if owner and held and held != owner:
                raise ClaimHeld(held)
            dirty = self._git("status", "--porcelain", "--", *self._folders()).strip()
            if dirty and not (owner and held == owner):
                raise RuntimeError("uncommitted changes in editable folders; commit or discard them first")
            if owner and held is None:
                self._claim_path(self.root).write_text(owner, encoding="utf-8")

    def release(self) -> None:
        self._claim_path(self.root).unlink(missing_ok=True)

    def abort(self, owner: str) -> None:
        """A fix that crashed: undo its unverified edits and free the scripts, if it owns them."""
        with _CLAIM_LOCK:
            if self.claim_owner(self.root) == owner:
                self.revert()
                self.release()

    @classmethod
    def recover(cls, root: Path, keep: Callable[[str], bool]) -> str | None:
        """At startup: a fix still holding the claim was interrupted (closed app, crash). Undo its edits and
        return its owner, unless keep(owner) (it waits for the reviewer's answer and goes on with them)."""
        owner = cls.claim_owner(root)
        if owner is None or keep(owner):
            return None
        cls(root).abort(owner)
        return owner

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
            self._created.clear()             # committed now: existing tests from here on
            return EditOutcome(True, diff, run.output, self._git("rev-parse", "--short", "HEAD").strip())
        self.revert()
        return EditOutcome(False, diff, run.output, None)

    def revert(self) -> None:
        self._created.clear()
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
        if any(part != part.rstrip(". ") for part in pp.parts):     # NTFS drops them: "a.py." is "a.py"
            raise PermissionError(f"{rel}: a name may not end in a dot or a space")
        if write and pp.parts[0] == "tests":
            self._check_new_test(rel, pp, full)
        return full

    def _check_new_test(self, rel, pp: PurePosixPath, full: Path) -> None:
        """Under tests/ only new test_*.py files: no conftest.py or helper module (they could switch tests off),
        nothing in HEAD or already on disk, compared without case as Windows does. The agent's own new files
        stay writable."""
        if not (pp.name.lower().startswith("test_") and pp.name.lower().endswith(".py")):
            raise PermissionError(f"{rel}: under tests/ only new test_*.py files can be written")
        key = pp.as_posix().lower()
        if key in self._created:
            return
        if key in self._head_tests() or full.exists():
            raise PermissionError(f"{rel}: existing tests are read-only; add a new test file instead")
        self._created.add(key)

    def _head_tests(self) -> set[str]:
        out = self._git("ls-tree", "-r", "--name-only", "HEAD", "--", "tests", check=False)
        return {line.strip().lower() for line in out.splitlines() if line.strip()}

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
                 "NEW test_*.py file under tests/. Existing tests, conftest.py and helpers cannot be changed.",
                 obj_schema(path=s, content=s), self._write),
            Tool("replace_in_file", "Replace text that occurs exactly once in an editable file.",
                 obj_schema(path=s, old=s, new=s), self._replace),
            Tool("run_tests", "Run a pytest selector (for example tests/test_fit_tiles.py) for quick feedback. "
                 "The full suite runs automatically when you finish.", obj_schema(selector=s), self._tests),
        ]
