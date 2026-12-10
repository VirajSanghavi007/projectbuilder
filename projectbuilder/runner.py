"""The pipeline for one project: run a step's agent, check its output, stop at the review gate, and handle the
reviewer's answer, approval, re-run or fix prompt. Fixes may edit scripts through CodeEdit (kept only if the
full test suite passes, at most 3 attempts); a fix that keeps failing is saved as a failed attempt.

Every public method validates at once and then runs its work on the project's single worker thread, returning a
Future, so one project never runs two things at the same time. Projects run side by side (a batch): each has its
own worker; Revit runs one job at a time across them (revit_job) and one fix edits the scripts at a time (a fix
waits for another project's fix to let go of them). cancel() stops the running step at its next model or tool call,
or drops a waiting question; the step becomes "cancelled" (Re-run starts it again).
"""

from __future__ import annotations

import importlib
import json
import re
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from projectbuilder import agent
from projectbuilder.code_edit import ClaimHeld, CodeEdit
from projectbuilder.project import STEPS, Project, _now
from projectbuilder.steps import PROMPTS, ROOT, SPECS, StepContext

MAX_CHECK_RETRIES = 2
MAX_FIX_ATTEMPTS = 3
NOT_POSSIBLE = "The requested change is not possible or did not work: tests failed. Nothing was changed."
LESSON_ASK = ("Write the reusable rule this fix teaches, one line, and its scope: surface, project or all. "
              'Answer only with JSON: {"rule": "...", "scope": "surface|project|all"}.')
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
CANCELLED = "Cancelled by you. Press Re-run to start this step again."
CLAIM_POLL_S = 2.0


LOADED_NOTE = ("Your edit passed the full test suite and is committed ({commit}). {how} Now re-run the step's tools "
               "that the change affects, so the outputs come from the fixed code, then call finish_step.")


def changed_files(diff: str) -> list[str]:
    """Paths of the files in a git diff, in order."""
    return [line.split(" b/", 1)[1] for line in diff.splitlines()
            if line.startswith("diff --git a/") and " b/" in line]


def reload_changed(files: list[str], root: Path) -> dict:
    """Load a kept script edit into this process. tools/*.py modules already imported are reloaded (the steps
    import them inside their functions, so the next call uses the new code). dynamo/ scripts run in Revit's own
    process and need nothing. Specialised modules (projectbuilder/special/<name>.py) are loaded again. Other
    projectbuilder/ code cannot be swapped safely while the app runs: it is listed under "restart"."""
    out = {"reloaded": [], "restart": []}
    tools_dir = (Path(root) / "tools").resolve()
    for f in files:
        parts = Path(f).parts
        if (len(parts) == 3 and parts[:2] == ("projectbuilder", "special") and f.endswith(".py")
                and parts[2] != "__init__.py"):
            from projectbuilder import special
            special.reload()
            out["reloaded"].append(f"special.{Path(f).stem}")
        elif parts and parts[0] == "projectbuilder" and f.endswith(".py"):
            out["restart"].append(f)
        elif len(parts) == 2 and parts[0] == "tools" and f.endswith(".py"):
            name = Path(f).stem
            mod = sys.modules.get(name)
            if mod is not None and Path(getattr(mod, "__file__", "") or "").resolve().parent == tools_dir:
                importlib.reload(mod)
                out["reloaded"].append(name)
    return out


class Pipeline:
    def __init__(self, project: Project, client, lessons, revit, on_event, specs=SPECS,
                 code_edit_factory=CodeEdit, root: Path = ROOT):
        self.project = project
        self.client = client
        self.lessons = lessons
        self.revit = revit
        self.on_event = on_event
        self.specs = specs
        self.code_edit_factory = code_edit_factory
        self.root = Path(root)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"pb-{project.name}")
        self._lock = threading.RLock()
        self._usage: dict[str, dict] = {}
        self._cancel = threading.Event()
        self.models: dict | None = None     # {"step": ..., "fix": ...}: this project's models; None = defaults

    # ---------- plumbing ----------
    def _submit(self, fn, *args) -> Future:
        def job():
            step = args[0]
            self._cancel.clear()        # a cancel is for the job running when it was pressed, never a later one
            try:
                fn(*args)
            except agent.Cancelled:
                running = next((s for s in STEPS if self.project.step(s)["status"] == "running"), step)
                self._stop(running, "cancelled", [CANCELLED])
            except Exception as e:   # never leave a step stuck in "running"
                self._stop(step, "failed", [f"internal error: {type(e).__name__}: {e}"])
        return self._pool.submit(job)

    def _stop(self, step, status, problems) -> None:
        """End a step that did not finish: a fix's unverified script edits are undone first."""
        if self.project.step(step).get("mode") == "fix":
            try:
                self.code_edit_factory(self.root).abort(self._owner(step))
            except Exception as e2:
                problems = problems + [f"its script edits could not be undone: {e2}"]
        self._status(step, status, problems=problems, question=None)

    def _owner(self, step: str) -> str:
        """Who holds the scripts during a fix (code_edit's claim)."""
        return f"{self.project.name}/{step}"

    def _event(self, step: str):
        def on(kind, data):
            if kind == "usage":
                u = self._usage.setdefault(step, {k: 0 for k in USAGE_KEYS})
                for k in USAGE_KEYS:
                    u[k] += data.get(k, 0)
                if data.get("cost_usd") is not None:   # None: a model without a price
                    u["cost_usd"] = u.get("cost_usd", 0.0) + data["cost_usd"]
                with open(self.project.root / "log" / "usage.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": _now(), "step": step, **data}) + "\n")
            self.project.log_event(step, kind, data)
            self.on_event(kind, {"step": step, **data})
        return on

    def _status(self, step, status, **info):
        with self._lock:
            self.project.set_status(step, status, **info)
            # The page's activity feed starts a run at a "running" line with mode run or fix (activity.py).
            mode = info.get("mode", "answer") if status == "running" else None
            self.project.log_event(step, "status", {"status": status, **({"mode": mode} if mode else {})})
        self.on_event("status", {"step": step, "status": status})

    def _ctx(self, step) -> StepContext:
        return StepContext(project=self.project, revit=self.revit, on_event=self._event(step))

    def _messages_path(self, step) -> Path:
        return self.project.step_dir(step) / "agent.json"

    def _save_messages(self, step, messages) -> None:
        self._messages_path(step).write_text(json.dumps(messages, indent=1, default=str), encoding="utf-8")

    def build_system(self, step: str) -> tuple[str, list[str]]:
        block, ids = self.lessons.prompt_block(step, self.project.name)
        parts = [(PROMPTS / "system.md").read_text(encoding="utf-8"),
                 "# Step brief\n\n" + self.specs[step].brief()]
        if block:
            parts.append("# Lessons\n\n" + block)
        parts.append("# Project prompt\n\n" + self.project.state["prompt"])
        return "\n\n".join(parts), ids

    def _start_message(self, step: str) -> str:
        done = [f"- {self.specs[s].title}: {self.project.step(s).get('summary', '')}"
                for s in STEPS[:STEPS.index(step)] if self.project.step(s)["status"] == "approved"]
        msg = f"Run the step \"{self.specs[step].title}\" now."
        if done:
            msg += "\n\nEarlier steps (approved by the reviewer):\n" + "\n".join(done)
        msg += "\n\nProject parameters so far: " + json.dumps(self.project.params, default=str)
        return msg

    @staticmethod
    def _reply_to_last(messages: list, text: str) -> None:
        """Answer every tool call of the last assistant turn (finish_step gets the text), so the next request
        is valid: each tool_use needs a tool_result in the following user message."""
        uses = [b for b in messages[-1]["content"] if isinstance(b, dict) and b.get("type") == "tool_use"]
        messages[-1].pop("_pending_results", None)
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": b["id"],
             "content": text if b["name"] == "finish_step" else "not run: the turn ended with finish_step"}
            for b in uses] or text})

    def _tools(self, step, ctx, mode, edit=None):
        tools = self.specs[step].tools(ctx)
        if mode == "fix" and edit is not None:
            tools = tools + edit.tools()
        return tools

    # ---------- run a step ----------
    def run_step(self, step: str) -> Future:
        self._check_step(step)
        return self._submit(self._run, step)

    def _check_step(self, step):
        if step not in STEPS:
            raise KeyError(step)

    def _run(self, step: str) -> None:
        self._usage.pop(step, None)
        system, ids = self.build_system(step)
        self._status(step, "running", problems=[], question=None, fix_result=None, proposed_lesson=None,
                     lessons_used=ids, mode="run", fix=None)
        ctx = self._ctx(step)
        tools = self._tools(step, ctx, "run")
        messages = [{"role": "user", "content": self._start_message(step)}]
        res = agent.run_agent(self.client, system, messages, tools, ctx.on_event, model=self._model("step"),
                              cancel=self._cancel)
        self._after(step, ctx, system, tools, res)

    def _after(self, step, ctx, system, tools, res, retries=MAX_CHECK_RETRIES) -> agent.AgentResult | None:
        """Common tail: save the transcript, then question / failure / checks (with retries) / gate.
        Returns the finished result once at the gate, else None."""
        while True:
            self._save_messages(step, res.messages)
            if res.status == "asked":
                self._status(step, "waiting_human", question=res.question)
                return None
            if res.status == "failed":
                self._status(step, "failed", problems=[res.summary])
                return None
            problems = self.specs[step].check(ctx)
            if problems and retries > 0:
                retries -= 1
                self._reply_to_last(res.messages, "Checks failed:\n- " + "\n- ".join(problems)
                                    + "\nFix what you can with the tools, then call finish_step again. If a problem "
                                      "cannot be fixed by you, explain it in the summary.")
                res = agent.run_agent(self.client, system, res.messages, tools, ctx.on_event,
                                      model=self._model("step"), cancel=self._cancel)
                continue
            self._to_gate(step, ctx, res.summary, problems)
            return res

    def _to_gate(self, step, ctx, summary, problems, **extra):
        with self._lock:
            st = self.project.step(step)
            st["summary"] = summary
            gate = self.specs[step].gate(ctx)
            gate["usage"] = dict(self._usage.get(step, {k: 0 for k in USAGE_KEYS}))
            st["runs"].append({"t": _now(), "mode": st.get("mode", "run"), "problems": len(problems),
                               "usage": gate["usage"]})
        self._status(step, "at_gate", summary=summary, problems=problems, gate=gate, question=None, **extra)

    # ---------- answer / approve / rerun ----------
    def answer(self, step: str, text: str) -> Future:
        self._check_step(step)
        if self.project.step(step)["status"] != "waiting_human":
            raise ValueError(f"step {step} is not waiting for an answer")
        return self._submit(self._answer, step, text)

    def _answer(self, step, text):
        st = self.project.step(step)
        mode = st.get("mode", "run")
        messages = json.loads(self._messages_path(step).read_text(encoding="utf-8"))
        self._status(step, "running", question=None)
        ctx = self._ctx(step)
        if mode == "fix":
            edit = self.code_edit_factory(self.root)
            system = self._fix_system(step)
            tools = self._tools(step, ctx, "fix", edit)
            res = agent.resume_agent(self.client, system, messages, tools, text, ctx.on_event,
                                     model=self._fix_model(), cancel=self._cancel)
            self._fix_loop(step, ctx, system, tools, edit, res, st["fix"]["text"], st["fix"].get("attempt", 0),
                           st["fix"].get("was_approved", False), st["fix"].get("kept"))
        else:
            system, _ = self.build_system(step)
            tools = self._tools(step, ctx, "run")
            res = agent.resume_agent(self.client, system, messages, tools, text, ctx.on_event,
                                     model=self._model("step"), cancel=self._cancel)
            self._after(step, ctx, system, tools, res)

    def approve(self, step: str) -> Future:
        """Check now, change state on the worker (every state change happens there, so saves never race)."""
        self._check_step(step)
        if self.project.step(step)["status"] != "at_gate":
            raise ValueError(f"step {step} can be approved only at_gate, it is "
                             f"{self.project.step(step)['status']}")
        return self._submit(self._approve, step)

    def _approve(self, step: str) -> None:
        if self.project.step(step)["status"] != "at_gate":   # a second click queued behind the first
            return
        self._status(step, "approved")
        i = STEPS.index(step)
        if i + 1 < len(STEPS):
            self._run(STEPS[i + 1])

    def rerun(self, step: str) -> Future:
        self._check_step(step)
        if self.project.step(step)["status"] == "running":
            raise ValueError(f"step {step} is running")
        return self._submit(self._rerun, step)

    def _rerun(self, step: str) -> None:
        self.project.mark_stale_after(step)
        self._run(step)

    # ---------- cancel ----------
    def cancel(self, step: str) -> Future | None:
        """Stop a running step (at its next model or tool call) or drop a step's waiting question."""
        self._check_step(step)
        status = self.project.step(step)["status"]
        if status == "running":
            self._cancel.set()
            return None
        if status == "waiting_human":
            return self._submit(self._cancel_waiting, step)
        raise ValueError(f"step {step} is not running or waiting for an answer, it is {status}")

    def _cancel_waiting(self, step: str) -> None:
        if self.project.step(step)["status"] == "waiting_human":
            self._stop(step, "cancelled", [CANCELLED])

    # ---------- fix ----------
    def _fix_system(self, step):
        system, _ = self.build_system(step)
        return system + "\n\n# Fix mode\n\n" + (PROMPTS / "fix.md").read_text(encoding="utf-8")

    def fix(self, step: str, text: str) -> Future:
        self._check_step(step)
        st = self.project.step(step)
        status = st["status"]
        # A step's own question can be skipped for a fix (the step agent cannot start the fixer, only the
        # reviewer can). A question from a fix in progress cannot: that fix holds the scripts until answered.
        asking = status == "waiting_human" and st.get("mode", "run") != "fix"
        if status not in ("at_gate", "approved", "failed", "cancelled") and not asking:
            if status == "waiting_human":
                raise ValueError("this fix is waiting for your answer; answer it first")
            raise ValueError("a fix needs the step at its gate, approved, failed, cancelled or asking a question; "
                             f"it is {status}")
        return self._submit(self._fix, step, text, status == "approved")

    def _fix(self, step, text, was_approved):
        self._usage.pop(step, None)
        st = self.project.step(step)
        skipped_question = st.get("question") if st["status"] == "waiting_human" else None
        edit = self.code_edit_factory(self.root)
        if not self._claim(step, edit):
            return
        system = self._fix_system(step)
        _, ids = self.build_system(step)
        self._status(step, "running", mode="fix", fix={"text": text, "attempt": 0, "was_approved": was_approved},
                     lessons_used=ids, fix_result=None, proposed_lesson=None, question=None)
        ctx = self._ctx(step)
        tools = self._tools(step, ctx, "fix", edit)
        gate = st.get("gate") or {}
        first = (f"Fix request from the reviewer:\n{text}\n\nThe step's current result: {st.get('summary', '')}\n"
                 f"Problems at the gate: {json.dumps(st.get('problems', []))}\nGate metrics: "
                 f"{json.dumps(gate.get('metrics', {}), default=str)}")
        if skipped_question:
            first += ("\n\nThe step had stopped to ask the reviewer this question, which the reviewer answered with "
                      f"this fix request instead:\n{skipped_question}")
        messages = [{"role": "user", "content": first}]
        res = agent.run_agent(self.client, system, messages, tools, ctx.on_event, model=self._fix_model(),
                              cancel=self._cancel)
        self._fix_loop(step, ctx, system, tools, edit, res, text, 0, was_approved)

    def _claim(self, step, edit) -> bool:
        """Take the scripts for this fix. While another project's fix holds them the step shows "running" and
        waits (cancel stops the wait); any other refusal fails the step."""
        said = False
        while True:
            try:
                edit.start(self._owner(step))
                return True
            except ClaimHeld as e:
                if not said:
                    said = True
                    self._status(step, "running", mode="fix", question=None)
                    self._event(step)("text", {"text": f"Waiting: {e.owner}'s fix is editing the scripts. This fix "
                                                       "starts when that one is done (one fix at a time)."})
                if self._cancel.wait(CLAIM_POLL_S):
                    raise agent.Cancelled() from None
            except RuntimeError as e:
                self._status(step, "failed", problems=[f"cannot start a fix: {e}"])
                return False

    def _fix_loop(self, step, ctx, system, tools, edit, res, text, attempt, was_approved, kept=None):
        """kept: the committed edit of this fix ({diff, commit, restart}) once the suite passed; the agent then
        re-runs the step's tools on the loaded code before the gate."""
        while True:
            self._save_messages(step, res.messages)
            if res.status == "asked":
                self.project.step(step)["fix"] = {"text": text, "attempt": attempt, "was_approved": was_approved,
                                                  "kept": kept}
                self._status(step, "waiting_human", question=res.question)
                return
            if res.status == "failed":
                if edit.changed():
                    edit.revert()
                edit.release()
                self._status(step, "failed", problems=[res.summary])
                return
            outcome = edit.finish(f"fix({step}): {text}") if edit.changed() else None
            if outcome is not None and not outcome.kept:
                attempt += 1
                if attempt < MAX_FIX_ATTEMPTS:
                    self._reply_to_last(res.messages, "The full test suite failed, so your edit was reverted "
                                        f"(attempt {attempt} of {MAX_FIX_ATTEMPTS}). Test output:\n"
                                        f"{outcome.test_output[-3000:]}\nTry a different change, or call finish_step "
                                        "and say plainly why the request is not possible.")
                    res = agent.run_agent(self.client, system, res.messages, tools, ctx.on_event,
                                          model=self._fix_model(), cancel=self._cancel)
                    continue
                self.lessons.record_failure(step, self.project.name, text, outcome.diff, outcome.test_output)
                fix_result = {"ok": False, "message": NOT_POSSIBLE, "test_output": outcome.test_output}
                if kept:
                    fix_result["kept_commit"] = kept["commit"]
                edit.release()
                self._to_gate(step, ctx, res.summary, self.specs[step].check(ctx), fix_result=fix_result,
                              proposed_lesson=None)
                return
            if outcome is not None and outcome.commit:
                loaded = reload_changed(changed_files(outcome.diff), self.root)
                kept = {"diff": ((kept or {}).get("diff", "") + outcome.diff), "commit": outcome.commit,
                        "restart": (kept or {}).get("restart", []) + loaded["restart"]}
                how = "The changed tool modules are loaded now."
                if loaded["restart"]:
                    how += (" These app files only take effect after ProjectBuilder is restarted: "
                            + ", ".join(loaded["restart"]) + "; say so in your summary.")
                self._reply_to_last(res.messages, LOADED_NOTE.format(commit=outcome.commit, how=how))
                res = agent.run_agent(self.client, system, res.messages, tools, ctx.on_event, model=self._fix_model(),
                                      cancel=self._cancel)
                continue
            edit.release()
            problems = self.specs[step].check(ctx)
            fix_result = {"ok": True, "diff": kept["diff"] if kept else ""}
            if kept:
                fix_result["commit"] = kept["commit"]
                if kept["restart"]:
                    fix_result["restart"] = kept["restart"]
            lesson = self._propose_lesson(text, res.summary, ctx.on_event)
            self._to_gate(step, ctx, res.summary, problems, fix_result=fix_result, proposed_lesson=lesson)
            if was_approved:
                self.project.mark_stale_after(step)
            return

    def _model(self, role: str) -> str:
        return (self.models or {}).get(role) or agent.model_for(self.client, role)

    def _fix_model(self) -> str:
        return self._model("fix")

    def _propose_lesson(self, fix_text: str, summary: str, on_event=None) -> dict:
        fallback = {"rule": fix_text.strip(), "scope": "project"}
        try:
            txt = agent.complete_text(self.client, "You turn a reviewer's fix into a short reusable rule.",
                                      f"Fix request: {fix_text}\nWhat was done: {summary}\n\n" + LESSON_ASK,
                                      on_event, model=self._model("step"), cancel=self._cancel)
        except agent.Cancelled:
            raise
        except Exception:
            return fallback
        m = re.search(r"\{.*\}", txt, re.S)
        try:
            d = json.loads(m.group(0)) if m else None
        except json.JSONDecodeError:
            d = None
        if not isinstance(d, dict) or not isinstance(d.get("rule"), str) or not d["rule"].strip():
            return fallback
        scope = d.get("scope") if d.get("scope") in ("surface", "project", "all") else "project"
        return {"rule": d["rule"].strip(), "scope": scope}

    def save_lesson(self, step: str, rule: str, scope: str, surface: str | None = None, setting: dict | None = None):
        self._check_step(step)
        fix = self.project.step(step).get("fix") or {}
        x = self.lessons.add(rule, step, scope, project=self.project.name,  # the store drops it for scope "all"
                             surface=surface, source=fix.get("text", ""), setting=setting)
        self._submit(self._clear_proposal, step)
        return x

    def _clear_proposal(self, step: str) -> None:
        self.project.step(step)["proposed_lesson"] = None
        self.project.save()
