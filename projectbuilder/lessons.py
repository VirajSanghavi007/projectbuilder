"""Lessons: rules learned from reviewers' fixes (and failed fix attempts), fed into later prompts.

Scope: "surface" (one roof / wall of one project) > "project" > "all" projects. Newer wins at the same
scope. A lesson whose setting key is a corrections.py setting also writes a reviewer row to
corrections.xlsx, so the tile fitting picks it up the existing way.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .project import STEPS

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

SEED_PATH = Path(__file__).resolve().parent / "prompts" / "seed_lessons.json"
DEFAULT_PATH = ROOT / "lessons" / "lessons.json"
DEFAULT_CORRECTIONS = ROOT / "corrections" / "corrections.xlsx"
SCOPES = ("surface", "project", "all")
RANK = {"surface": 3, "project": 2, "all": 1}
TO_SHEET_SCOPE = {"surface": "this roof", "project": "this project", "all": "all projects"}


@dataclass
class Lesson:
    id: str
    rule: str
    step: str
    scope: str
    project: str | None = None
    surface: str | None = None
    created: str = ""
    source: str = ""
    kind: str = "lesson"          # "lesson" | "failed_attempt"
    setting: dict | None = None   # {"key", "value", "roof"}
    used: int = 0
    retired: bool = False
    seed_id: str | None = None
    detail: dict = field(default_factory=dict)


class LessonStore:
    def __init__(self, path: Path = DEFAULT_PATH, corrections_path: Path | None = DEFAULT_CORRECTIONS):
        self.path = Path(path)
        self.corrections_path = corrections_path
        self._lock = threading.RLock()
        self._items: list[Lesson] = []
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._items = [Lesson(**x) for x in raw]

    # ---------- storage ----------
    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump([asdict(x) for x in self._items], f, indent=1)
        os.replace(tmp, self.path)

    def all(self) -> list[Lesson]:
        return list(self._items)

    def get(self, id_: str) -> Lesson:
        for x in self._items:
            if x.id == id_:
                return x
        raise KeyError(id_)

    @staticmethod
    def _validate(step, scope, project, surface):
        if step != "*" and step not in STEPS:
            raise ValueError(f"unknown step {step!r}")
        if scope not in SCOPES:
            raise ValueError(f"scope must be one of {SCOPES}")
        if scope in ("project", "surface") and not project:
            raise ValueError(f"scope {scope!r} needs a project")
        if scope == "surface" and not surface:
            raise ValueError("scope 'surface' needs a surface (roof or wall id)")

    # ---------- write ----------
    def add(self, rule: str, step: str, scope: str, project: str | None = None, surface: str | None = None,
            source: str = "", setting: dict | None = None, kind: str = "lesson", created: str | None = None,
            seed_id: str | None = None, detail: dict | None = None) -> Lesson:
        self._validate(step, scope, project, surface)
        x = Lesson(id=uuid.uuid4().hex[:10], rule=rule.strip(), step=step, scope=scope,
                   project=project if scope != "all" else None, surface=surface if scope == "surface" else None,
                   created=created or dt.datetime.now().isoformat(timespec="seconds"), source=source,
                   kind=kind, setting=setting, seed_id=seed_id, detail=detail or {})
        with self._lock:
            self._items.append(x)
            self._save()
        if setting and self.corrections_path is not None:
            self._write_setting(x)
        return x

    def _write_setting(self, x: Lesson) -> None:
        import corrections as corr
        if x.setting.get("key") not in corr.SETTINGS:
            return
        corr.add_correction(self.corrections_path, x.project or "", x.setting.get("roof") or x.surface or "",
                            x.setting["key"], x.setting["value"], TO_SHEET_SCOPE[x.scope],
                            f"ProjectBuilder lesson {x.id}: {x.rule}")

    def record_failure(self, step: str, project: str, fix_prompt: str, diff: str, test_output: str) -> Lesson:
        rule = f"Fix request \"{fix_prompt.strip()}\" was tried and failed the tests; do not repeat that change."
        return self.add(rule, step, "project", project=project, source=fix_prompt, kind="failed_attempt",
                        detail={"diff": diff[-6000:], "test_output": test_output[-4000:]})

    def update(self, id_: str, **fields) -> Lesson:
        with self._lock:
            x = self.get(id_)
            new = {**asdict(x), **fields}
            self._validate(new["step"], new["scope"], new["project"], new["surface"])
            for k, v in fields.items():
                setattr(x, k, v)
            self._save()
            return x

    def rename_project(self, old: str, new: str) -> int:
        """Lessons kept for project old now belong to project new; returns how many moved."""
        with self._lock:
            moved = [x for x in self._items if x.project == old]
            for x in moved:
                x.project = new
            if moved:
                self._save()
            return len(moved)

    def retire(self, id_: str) -> None:
        self.update(id_, retired=True)

    def ensure_seeded(self, seed_path: Path = SEED_PATH) -> int:
        seeds = json.loads(Path(seed_path).read_text(encoding="utf-8"))
        have = {x.seed_id for x in self._items if x.seed_id}
        n = 0
        for s in seeds:
            if s["seed_id"] in have:
                continue
            self.add(s["rule"], s.get("step", "*"), "all", source="seed (Maitri build history)",
                     seed_id=s["seed_id"], created="2026-12-06T00:00:00")
            n += 1
        return n

    # ---------- read ----------
    def match(self, step: str, project: str | None) -> list[Lesson]:
        out = [x for x in self._items if not x.retired and x.step in (step, "*")
               and (x.scope == "all" or (project and x.project == project))]
        out.sort(key=lambda x: x.created, reverse=True)
        out.sort(key=lambda x: RANK[x.scope], reverse=True)
        return out

    @staticmethod
    def conflicts(lessons: list[Lesson]) -> list[tuple[Lesson, Lesson]]:
        out = []
        withset = [x for x in lessons if x.setting and x.setting.get("key")]
        for i, a in enumerate(withset):
            for b in withset[i + 1:]:
                same = (a.setting["key"], a.setting.get("roof") or "") == (b.setting["key"], b.setting.get("roof") or "")
                if same and a.setting.get("value") != b.setting.get("value"):
                    out.append((a, b))
        return out

    def prompt_block(self, step: str, project: str | None, budget_tokens: int = 4000) -> tuple[str, list[str]]:
        found = self.match(step, project)
        if not found:
            return "", []
        newest = sorted(found, key=lambda x: x.created, reverse=True)
        lessons, failed, ids, size = [], [], [], 0
        for x in newest:
            where = {"all": "all projects", "project": "this project", "surface": f"surface {x.surface}"}[x.scope]
            line = f"- [{where}] {x.rule}"
            if size + len(line) / 4 > budget_tokens:
                break
            size += len(line) / 4
            ids.append(x.id)
            (failed if x.kind == "failed_attempt" else lessons).append(line)
        parts = []
        if lessons:
            parts.append("## Lessons from earlier reviews (more specific scope wins; newer wins at the same scope)\n"
                         + "\n".join(lessons))
        if failed:
            parts.append("## Tried before and failed\n" + "\n".join(failed))
        conflicts = self.conflicts([x for x in found if x.id in ids])
        if conflicts:
            parts.append("## Conflicting lessons (use the more specific, then the newer)\n" + "\n".join(
                f"- {a.rule}  VERSUS  {b.rule}" for a, b in conflicts))
        with self._lock:
            for x in self._items:
                if x.id in ids:
                    x.used += 1
            self._save()
        return "\n\n".join(parts), ids
