"""Pipeline: step runs, check retries, questions, approve, rerun, fixes with code edits, lessons, failures."""

import json
from pathlib import Path

import anthropic
import httpx
import pytest

from fakes import FakeClient, msg, text, tool
from projectbuilder.agent import Tool, obj_schema
from projectbuilder.code_edit import EditOutcome
from projectbuilder.lessons import LessonStore
from projectbuilder.project import STEPS, Project
from projectbuilder.runner import Pipeline
from projectbuilder.steps import StepSpec


class FakeSteps:
    """Five fake step specs. problems[step] is a list of problem lists, one per check call (last one repeats)."""

    def __init__(self):
        self.problems = {s: [[]] for s in STEPS}
        self.tool_calls = []
        self.checks = {s: 0 for s in STEPS}

    def spec(self, name):
        def tools(ctx):
            return [Tool("echo", "echo", obj_schema(x={"type": "string"}),
                         lambda i: self.tool_calls.append((name, i["x"])) or {"echo": i["x"]})]

        def check(ctx):
            seq = self.problems[name]
            self.checks[name] += 1
            return list(seq[min(self.checks[name] - 1, len(seq) - 1)])

        def gate(ctx):
            return {"summary": ctx.project.step(name)["summary"], "metrics": {"n": 1}, "images": [], "glb": None,
                    "tables": [], "notes": []}
        return StepSpec(name=name, title=name.title(), tools=tools, check=check, gate=gate)

    def specs(self):
        return {s: self.spec(s) for s in STEPS}


class FakeEdit:
    """Stands in for CodeEdit: write_file marks a change; finish() returns the next scripted outcome."""
    instances = []

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.dirty = False
        self.started = False
        self.messages = []
        FakeEdit.instances.append(self)

    def start(self, owner=None):
        self.started = True
        self.owner = owner
        self.released = False
        self.aborted = []

    def release(self):
        self.released = True

    def abort(self, owner):
        self.aborted = getattr(self, "aborted", []) + [owner]

    def tools(self):
        def write(i):
            self.dirty = True
            return "written"
        return [Tool("write_file", "write", obj_schema(path={"type": "string"}, content={"type": "string"}), write)]

    def changed(self):
        return self.dirty

    def finish(self, message):
        self.messages.append(message)
        self.dirty = False
        return self.outcomes.pop(0)


@pytest.fixture
def env(tmp_path):
    dwg = tmp_path / "plan.dxf"
    dwg.write_text("0\nEOF\n")
    project = Project.create(tmp_path / "projects", "p1", dwg, "Maitri house, Ahmedabad")
    lessons = LessonStore(tmp_path / "lessons.json", corrections_path=None)
    steps = FakeSteps()
    events = []
    return project, lessons, steps, events


def make(env, script, edits=()):
    project, lessons, steps, events = env
    client = FakeClient(script)
    FakeEdit.instances.clear()
    pipe = Pipeline(project, client, lessons, None, lambda k, d: events.append((k, d)), specs=steps.specs(),
                    code_edit_factory=lambda root: FakeEdit(edits))
    return pipe, client


def st(env, step):
    return env[0].step(step)


def finish(summary="done"):
    return msg(tool("finish_step", {"summary": summary}))


def test_finished_step_with_clean_check_goes_to_gate_with_lessons_used(env):
    project, lessons, steps, events = env
    l1 = lessons.add("never invent geometry", "*", "all")
    pipe, client = make(env, [msg(tool("echo", {"x": "a"})), finish("4 roofs")])
    pipe.run_step("drawing").result()
    s = st(env, "drawing")
    assert s["status"] == "at_gate" and s["summary"] == "4 roofs" and s["problems"] == []
    assert s["lessons_used"] == [l1.id] and s["gate"]["metrics"] == {"n": 1}
    assert "never invent geometry" in client.calls[0]["system"][0]["text"]
    assert "Maitri house, Ahmedabad" in client.calls[0]["system"][0]["text"]
    saved = json.loads((project.step_dir("drawing") / "agent.json").read_text())
    assert saved[0]["role"] == "user" and len(saved) >= 3
    assert any(k == "status" and d["status"] == "at_gate" for k, d in events)


def test_system_prompt_has_brief_and_lessons_block(env):
    pipe, _ = make(env, [])
    text_, ids = pipe.build_system("drawing")
    assert "Step 1" in text_ or "drawing" in text_.lower()
    assert "You are the ProjectBuilder agent" in text_ and ids == []


def test_failed_check_gets_two_retries_then_gate_shows_problems(env):
    project, lessons, steps, events = env
    steps.problems["model"] = [["readback: 2 problems"]]
    pipe, client = make(env, [finish("a"), finish("b"), finish("c")])
    pipe.run_step("model").result()
    s = st(env, "model")
    assert s["status"] == "at_gate" and s["problems"] == ["readback: 2 problems"] and s["summary"] == "c"
    assert len(client.calls) == 3
    last_user = client.calls[1]["messages"][-1]
    assert last_user["role"] == "user" and last_user["content"][0]["type"] == "tool_result"
    assert "Checks failed" in last_user["content"][0]["content"]


def test_check_fixed_on_retry_goes_to_gate_clean(env):
    project, lessons, steps, events = env
    steps.problems["model"] = [["x"], []]
    pipe, client = make(env, [finish("a"), finish("b")])
    pipe.run_step("model").result()
    assert st(env, "model")["problems"] == [] and len(client.calls) == 2


def test_ask_then_answer_resumes(env):
    pipe, client = make(env, [msg(tool("ask_human", {"question": "Which way is north?"})), finish("north up")])
    pipe.run_step("drawing").result()
    s = st(env, "drawing")
    assert s["status"] == "waiting_human" and s["question"] == "Which way is north?"
    pipe.answer("drawing", "north is up").result()
    s = st(env, "drawing")
    assert s["status"] == "at_gate" and s["summary"] == "north up" and s["question"] is None
    tr = client.calls[1]["messages"][-1]["content"][0]
    assert tr["type"] == "tool_result" and tr["content"] == "north is up"


def test_answer_only_when_waiting(env):
    pipe, _ = make(env, [])
    with pytest.raises(ValueError, match="not waiting"):
        pipe.answer("drawing", "x")


def test_approve_only_from_gate_and_starts_next(env):
    project, lessons, steps, events = env
    pipe, client = make(env, [finish("one"), finish("two")])
    with pytest.raises(ValueError, match="at_gate"):
        pipe.approve("drawing")
    pipe.run_step("drawing").result()
    pipe.approve("drawing").result()
    assert st(env, "drawing")["status"] == "approved"
    assert st(env, "model")["status"] == "at_gate" and st(env, "model")["summary"] == "two"
    assert "Earlier steps" in client.calls[1]["messages"][0]["content"] and "one" in client.calls[1]["messages"][0]["content"]


def test_approve_last_step_starts_nothing(env):
    project = env[0]
    for s in STEPS[:-1]:
        project.set_status(s, "approved")
    project.set_status("costing", "at_gate")
    pipe, client = make(env, [])
    pipe.approve("costing").result()
    assert st(env, "costing")["status"] == "approved" and client.calls == []


def test_rerun_marks_later_steps_stale(env):
    project = env[0]
    for s in STEPS[:3]:
        project.set_status(s, "approved")
    pipe, _ = make(env, [finish("again")])
    pipe.rerun("model").result()
    assert st(env, "drawing")["status"] == "approved" and st(env, "model")["status"] == "at_gate"
    assert st(env, "bipv")["status"] == "stale" and st(env, "sun")["status"] == "pending"


def test_fix_data_only_goes_to_gate_with_proposed_lesson(env):
    project, lessons, steps, events = env
    project.set_status("drawing", "at_gate", summary="first")
    lesson_reply = msg(text('{"rule": "R1 drains south on this project", "scope": "project"}'))
    pipe, client = make(env, [msg(tool("echo", {"x": "set slope"})), finish("R1 now drains S"), lesson_reply],
                        edits=[])
    pipe.fix("drawing", "R1 drains south, not north").result()
    s = st(env, "drawing")
    assert s["status"] == "at_gate" and s["fix_result"]["ok"] is True and s["fix_result"]["diff"] == ""
    assert s["proposed_lesson"] == {"rule": "R1 drains south on this project", "scope": "project"}
    assert "R1 drains south, not north" in client.calls[0]["messages"][0]["content"]
    sys_text = client.calls[0]["system"][0]["text"]
    assert "Fix" in sys_text and "never change existing tests" in sys_text.lower()
    assert {t["name"] for t in client.calls[0]["tools"]} >= {"echo", "write_file", "finish_step", "ask_human"}
    assert "tools" not in client.calls[2] or client.calls[2]["tools"] == []
    assert FakeEdit.instances[0].started


def test_fix_bad_lesson_reply_falls_back_to_the_fix_text(env):
    project = env[0]
    project.set_status("drawing", "at_gate")
    pipe, _ = make(env, [finish("ok"), msg(text("sorry, no JSON here"))])
    pipe.fix("drawing", "use 20 mm cladding").result()
    assert st(env, "drawing")["proposed_lesson"] == {"rule": "use 20 mm cladding", "scope": "project"}


def _write_then_finish(summary):
    return [msg(tool("write_file", {"path": "tools/x.py", "content": "x"})), finish(summary)]


def test_fix_code_failing_three_times_reverts_records_failure_and_says_not_possible(env):
    project, lessons, steps, events = env
    project.set_status("model", "at_gate")
    bad = EditOutcome(False, "diff --git a/tools/x.py", "1 failed: test_x", None)
    pipe, client = make(env, _write_then_finish("t1") + _write_then_finish("t2") + _write_then_finish("t3"),
                        edits=[bad, bad, bad])
    pipe.fix("model", "make walls 10 mm thicker in the script").result()
    s = st(env, "model")
    assert s["status"] == "at_gate" and s["fix_result"]["ok"] is False
    assert s["fix_result"]["message"] == ("The requested change is not possible or did not work: tests failed. "
                                          "Nothing was changed.")
    assert "1 failed" in s["fix_result"]["test_output"]
    assert len(FakeEdit.instances[0].messages) == 3
    fails = [x for x in lessons.all() if x.kind == "failed_attempt"]
    assert len(fails) == 1 and fails[0].source == "make walls 10 mm thicker in the script"
    retry = client.calls[2]["messages"][-1]["content"][0]
    assert retry["type"] == "tool_result" and "1 failed: test_x" in retry["content"]
    assert s["proposed_lesson"] is None


def test_fix_code_passing_commits_and_shows_diff(env, monkeypatch):
    project, lessons, steps, events = env
    project.set_status("model", "at_gate")
    monkeypatch.setattr(runner_mod, "reload_changed", lambda files, root: {"reloaded": [], "restart": []})
    good = EditOutcome(True, "diff --git a/tools/x.py\n+fixed", "600 passed", "abc1234")
    pipe, client = make(env, _write_then_finish("fixed") + [finish("re-ran"),
                                                            msg(text('{"rule": "r", "scope": "all"}'))],
                        edits=[good])
    pipe.fix("model", "fix the roof attach").result()
    s = st(env, "model")
    assert s["fix_result"] == {"ok": True, "diff": "diff --git a/tools/x.py\n+fixed", "commit": "abc1234"}
    assert FakeEdit.instances[0].messages == ["fix(model): fix the roof attach"]


def test_fix_on_approved_step_marks_later_stale(env):
    project = env[0]
    project.set_status("drawing", "approved")
    project.set_status("model", "approved")
    project.set_status("bipv", "at_gate")
    pipe, _ = make(env, [finish("ok"), msg(text('{"rule": "r", "scope": "project"}'))])
    pipe.fix("model", "x").result()
    assert st(env, "model")["status"] == "at_gate" and st(env, "bipv")["status"] == "stale"
    assert st(env, "drawing")["status"] == "approved"


def test_failed_attempt_appears_in_next_fix_prompt(env):
    project, lessons, steps, events = env
    lessons.record_failure("model", "p1", "thicker walls", "diff", "1 failed")
    project.set_status("model", "at_gate")
    pipe, client = make(env, [finish("ok"), msg(text('{"rule": "r", "scope": "project"}'))])
    pipe.fix("model", "another try").result()
    sys_text = client.calls[0]["system"][0]["text"]
    assert "Tried before and failed" in sys_text and "thicker walls" in sys_text


def test_save_lesson_uses_fix_text_as_source(env):
    project, lessons, steps, events = env
    project.set_status("drawing", "at_gate")
    pipe, _ = make(env, [finish("ok"), msg(text('{"rule": "r", "scope": "project"}'))])
    pipe.fix("drawing", "north is 12 degrees").result()
    x = pipe.save_lesson("drawing", "north is 12 degrees here", "project")
    pipe._pool.submit(lambda: None).result()
    assert x.source == "north is 12 degrees" and x.project == "p1" and x.step == "drawing"
    assert st(env, "drawing")["proposed_lesson"] is None
    y = pipe.save_lesson("drawing", "general rule", "all")
    assert y.project is None


def test_api_unreachable_sets_failed_with_message(env):
    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    pipe, _ = make(env, [err])
    pipe.run_step("drawing").result()
    s = st(env, "drawing")
    assert s["status"] == "failed" and "not reachable" in s["problems"][0]


def test_internal_error_sets_failed_not_stuck(env):
    project, lessons, steps, events = env
    specs = steps.specs()

    def boom(ctx):
        raise RuntimeError("check exploded")
    specs["drawing"] = StepSpec("drawing", "D", specs["drawing"].tools, boom, specs["drawing"].gate)
    pipe = Pipeline(project, FakeClient([finish("x")]), lessons, None, lambda k, d: None, specs=specs)
    pipe.run_step("drawing").result()
    s = st(env, "drawing")
    assert s["status"] == "failed" and "check exploded" in s["problems"][0]


def test_usage_logged_per_step(env):
    project = env[0]
    pipe, _ = make(env, [finish("x")])
    pipe.run_step("drawing").result()
    rows = [json.loads(x) for x in (project.root / "log" / "usage.jsonl").read_text().splitlines()]
    assert rows[0]["step"] == "drawing" and rows[0]["input_tokens"] == 100
    assert st(env, "drawing")["gate"]["usage"]["input_tokens"] == 100


def test_steps_run_one_at_a_time_per_project(env):
    pipe, _ = make(env, [finish("a"), finish("b")])
    f1 = pipe.run_step("drawing")
    try:                                   # queued behind the run, or refused once the worker marks it running
        f2 = pipe.rerun("drawing")
    except ValueError as e:
        assert "running" in str(e)
        f1.result()
        f2 = pipe.rerun("drawing")
    f1.result()
    f2.result()
    assert st(env, "drawing")["summary"] == "b"


def test_fix_on_running_step_refused(env):
    env[0].set_status("drawing", "running")
    pipe, _ = make(env, [])
    with pytest.raises(ValueError):
        pipe.fix("drawing", "x")


def test_lesson_proposal_call_sends_no_tools(env):
    env[0].set_status("drawing", "at_gate")
    pipe, client = make(env, [finish("ok"), msg(text('{"rule": "r", "scope": "all"}'))])
    pipe.fix("drawing", "x").result()
    assert "tools" not in client.calls[-1] and st(env, "drawing")["proposed_lesson"]["scope"] == "all"


def test_failed_fix_agent_reverts_its_edit(env):
    env[0].set_status("model", "at_gate")
    reverted = []
    FakeEdit.revert = lambda self: reverted.append(True) or setattr(self, "dirty", False)
    try:
        pipe, _ = make(env, [msg(tool("write_file", {"path": "tools/x.py", "content": "x"})),
                             msg(text("..."), stop="refusal")])
        pipe.fix("model", "x").result()
    finally:
        del FakeEdit.revert
    assert reverted == [True] and st(env, "model")["status"] == "failed"


def test_usage_adds_up_over_calls_and_reaches_listener(env):
    events = env[3]
    pipe, _ = make(env, [msg(tool("echo", {"x": "a"})), finish("x")])
    pipe.run_step("drawing").result()
    assert st(env, "drawing")["gate"]["usage"]["input_tokens"] == 200
    assert any(k == "usage" and d["step"] == "drawing" for k, d in events)


@pytest.mark.parametrize("reply", ['{"rule": 5, "scope": "all"}', '{"rule": "  ", "scope": "all"}'])
def test_lesson_reply_without_a_usable_rule_falls_back(env, reply):
    env[0].set_status("drawing", "at_gate")
    pipe, _ = make(env, [finish("ok"), msg(text(reply))])
    pipe.fix("drawing", "north is 12 degrees").result()
    assert st(env, "drawing")["proposed_lesson"] == {"rule": "north is 12 degrees", "scope": "project"}


def test_answer_shows_running_before_the_result(env):
    events = env[3]
    pipe, _ = make(env, [msg(tool("ask_human", {"question": "q?"})), finish("ok")])
    pipe.run_step("drawing").result()
    n = len(events)
    pipe.answer("drawing", "a").result()
    after = [d["status"] for k, d in events[n:] if k == "status"]
    assert after[0] == "running" and after[-1] == "at_gate"


def test_start_message_carries_project_parameters(env):
    env[0].params["north_deg"] = 12
    pipe, client = make(env, [finish("x")])
    pipe.run_step("drawing").result()
    first = client.calls[0]["messages"][0]["content"]
    first = first if isinstance(first, str) else json.dumps(first)
    assert "Project parameters so far" in first and "north_deg" in first


def test_jobs_never_overlap(env):
    import threading
    import time
    pipe, _ = make(env, [])
    active, peak, lock = [0], [0], threading.Lock()

    def job(step):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        with lock:
            active[0] -= 1
    futs = [pipe._submit(job, "drawing") for _ in range(4)]
    for f in futs:
        f.result()
    assert peak[0] == 1


def _busy(pipe):
    """Hold the worker; returns the release event. State changes queued behind it must wait."""
    import threading
    gate, started = threading.Event(), threading.Event()
    pipe._submit(lambda step: (started.set(), gate.wait(5)), "drawing")
    started.wait(5)
    return gate


def test_rerun_changes_state_only_on_the_worker(env):
    project = env[0]
    project.set_status("drawing", "at_gate")
    project.set_status("model", "at_gate")
    pipe, _ = make(env, [finish("again")])
    gate = _busy(pipe)
    fut = pipe.rerun("drawing")
    assert st(env, "model")["status"] == "at_gate"
    gate.set()
    fut.result()
    assert st(env, "model")["status"] == "stale" and st(env, "drawing")["summary"] == "again"


def test_approve_changes_state_only_on_the_worker(env):
    env[0].set_status("drawing", "at_gate")
    pipe, _ = make(env, [finish("two")])
    gate = _busy(pipe)
    fut = pipe.approve("drawing")
    assert st(env, "drawing")["status"] == "at_gate"
    gate.set()
    fut.result()
    assert st(env, "drawing")["status"] == "approved" and st(env, "model")["summary"] == "two"


def test_double_approve_runs_the_next_step_once(env):
    env[0].set_status("drawing", "at_gate")
    pipe, client = make(env, [finish("two"), finish("three")])
    gate = _busy(pipe)
    f1, f2 = pipe.approve("drawing"), pipe.approve("drawing")
    gate.set()
    f1.result()
    f2.result()
    assert len(client.calls) == 1 and st(env, "model")["summary"] == "two"


def test_save_lesson_clears_the_proposal_on_the_worker(env):
    env[0].set_status("drawing", "at_gate")
    env[0].step("drawing")["proposed_lesson"] = {"rule": "r", "scope": "project"}
    pipe, _ = make(env, [])
    gate = _busy(pipe)
    x = pipe.save_lesson("drawing", "r", "project")
    assert x.rule == "r" and st(env, "drawing")["proposed_lesson"] is not None
    gate.set()
    pipe._pool.submit(lambda: None).result()
    assert st(env, "drawing")["proposed_lesson"] is None


def test_gate_shows_estimated_cost_of_the_step(env):
    pipe, _ = make(env, [msg(tool("echo", {"x": "a"})), finish("x")])
    pipe.run_step("drawing").result()
    u = st(env, "drawing")["gate"]["usage"]
    # two calls of 100 input + 20 output tokens on claude-opus-5-5 ($4 in, $20 out per million)
    assert u["cost_usd"] == pytest.approx(2 * (100 * 4 + 20 * 20) / 1e6)


# ---------- audit fixes: models per role and the lesson proposal on OpenAI ----------
from fakes_openai import FakeOpenAI, call as oa_call, resp as oa_resp, say as oa_say  # noqa: E402
from projectbuilder import llm  # noqa: E402


def make_openai(env, script, edits=()):
    project, lessons, steps, events = env
    client = FakeOpenAI(script)
    FakeEdit.instances.clear()
    pipe = Pipeline(project, client, lessons, None, lambda k, d: events.append((k, d)), specs=steps.specs(),
                    code_edit_factory=lambda root: FakeEdit(edits))
    return pipe, client


def oa_finish(summary="done"):
    return oa_resp(oa_call("finish_step", {"summary": summary}))


def test_step_runs_on_the_step_model_and_fix_on_the_fix_model(env):
    project = env[0]
    pipe, client = make_openai(env, [oa_finish("ran"), oa_finish("fixed"),
                                     oa_resp(oa_say('{"rule": "r", "scope": "all"}'))])
    pipe.run_step("drawing").result()
    pipe.fix("drawing", "R1 drains south").result()
    assert client.calls[0]["model"] == llm.OPENAI_STEP_MODEL
    assert client.calls[1]["model"] == llm.OPENAI_FIX_MODEL


def test_fix_answer_resumes_on_the_fix_model(env):
    project = env[0]
    project.set_status("drawing", "at_gate")
    pipe, client = make_openai(env, [oa_resp(oa_call("ask_human", {"question": "which roof?"})),
                                     oa_finish("fixed"), oa_resp(oa_say('{"rule": "r", "scope": "all"}'))])
    pipe.fix("drawing", "fix the drain").result()
    assert st(env, "drawing")["status"] == "waiting_human"
    pipe.answer("drawing", "R1").result()
    assert [c["model"] for c in client.calls[:2]] == [llm.OPENAI_FIX_MODEL] * 2
    assert st(env, "drawing")["status"] == "at_gate"


def test_lesson_proposal_works_on_openai_and_counts_its_usage(env):
    project = env[0]
    project.set_status("drawing", "at_gate")
    pipe, client = make_openai(env, [oa_finish("R1 now drains S"),
                                     oa_resp(oa_say('{"rule": "R1 drains south here", "scope": "surface"}'))])
    pipe.fix("drawing", "R1 drains south, not north").result()
    s = st(env, "drawing")
    assert s["proposed_lesson"] == {"rule": "R1 drains south here", "scope": "surface"}
    assert not client.calls[1].get("tools")
    assert client.calls[1]["model"] == llm.OPENAI_STEP_MODEL
    assert s["gate"]["usage"]["output_tokens"] == 100      # 50 for the fix turn + 50 for the proposal


def test_lesson_proposal_usage_counted_on_claude(env):
    project = env[0]
    project.set_status("drawing", "at_gate")
    pipe, _ = make(env, [finish("ok"), msg(text('{"rule": "r", "scope": "all"}'))])
    pipe.fix("drawing", "x").result()
    assert st(env, "drawing")["gate"]["usage"]["output_tokens"] == 40


# ---------- audit fix A3: a kept script edit is loaded and the step's tools re-run ----------
from projectbuilder import runner as runner_mod  # noqa: E402


def test_changed_files_from_a_git_diff():
    diff = ("diff --git a/tools/fit_tiles.py b/tools/fit_tiles.py\n+x\n"
            "diff --git a/tests/test_new.py b/tests/test_new.py\n+y\n"
            "diff --git a/projectbuilder/steps/model.py b/projectbuilder/steps/model.py\n")
    assert runner_mod.changed_files(diff) == ["tools/fit_tiles.py", "tests/test_new.py",
                                               "projectbuilder/steps/model.py"]
    assert runner_mod.changed_files("") == []


def test_reload_changed_reloads_a_tools_module_and_flags_app_code(tmp_path, monkeypatch):
    import importlib
    import sys
    (tmp_path / "tools").mkdir()
    mod = tmp_path / "tools" / "pb_probe_reload.py"
    mod.write_text("VALUE = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path / "tools"))
    importlib.invalidate_caches()
    import pb_probe_reload
    assert pb_probe_reload.VALUE == 1
    mod.write_text("VALUE = 2  # edited\n")
    out = runner_mod.reload_changed(["tools/pb_probe_reload.py", "tools/not_loaded.py", "tests/test_x.py"],
                                    tmp_path)
    assert sys.modules["pb_probe_reload"].VALUE == 2
    assert out == {"reloaded": ["pb_probe_reload"], "restart": []}
    out = runner_mod.reload_changed(["projectbuilder/steps/model.py", "dynamo/maitri_revit.py"], tmp_path)
    assert out == {"reloaded": [], "restart": ["projectbuilder/steps/model.py"]}
    sys.modules.pop("pb_probe_reload", None)


def test_kept_edit_is_loaded_then_the_agent_reruns_the_tools_before_the_gate(env, monkeypatch):
    project, lessons, steps, events = env
    project.set_status("model", "at_gate")
    loaded = []
    monkeypatch.setattr(runner_mod, "reload_changed",
                        lambda files, root: loaded.append(files) or {"reloaded": ["x"], "restart": []})
    good = EditOutcome(True, "diff --git a/tools/x.py b/tools/x.py\n+fixed", "600 passed", "abc1234")
    script = _write_then_finish("edited") + [msg(tool("echo", {"x": "rerun"})), finish("re-ran with the fix"),
                                             msg(text('{"rule": "r", "scope": "all"}'))]
    pipe, client = make(env, script, edits=[good])
    pipe.fix("model", "fix the roof attach").result()
    s = st(env, "model")
    assert loaded == [["tools/x.py"]]
    assert ("model", "rerun") in steps.tool_calls
    note = client.calls[2]["messages"][-1]["content"][0]["content"]
    assert "abc1234" in note and "re-run" in note
    assert s["status"] == "at_gate" and s["summary"] == "re-ran with the fix"
    assert s["fix_result"] == {"ok": True, "diff": "diff --git a/tools/x.py b/tools/x.py\n+fixed",
                               "commit": "abc1234"}
    assert client.script == []


def test_kept_edit_of_app_code_tells_the_reviewer_to_restart(env, monkeypatch):
    project = env[0]
    project.set_status("model", "at_gate")
    monkeypatch.setattr(runner_mod, "reload_changed",
                        lambda files, root: {"reloaded": [], "restart": ["projectbuilder/steps/model.py"]})
    good = EditOutcome(True, "diff --git a/projectbuilder/steps/model.py b/projectbuilder/steps/model.py\n+x",
                       "ok", "def5678")
    pipe, client = make(env, _write_then_finish("edited") + [finish("done"),
                                                             msg(text('{"rule": "r", "scope": "all"}'))],
                        edits=[good])
    pipe.fix("model", "change the step code").result()
    fr = st(env, "model")["fix_result"]
    assert fr["restart"] == ["projectbuilder/steps/model.py"]
    assert "restart" in client.calls[2]["messages"][-1]["content"][0]["content"].lower()


def test_kept_edit_survives_a_question_during_the_rerun(env, monkeypatch):
    project = env[0]
    project.set_status("model", "at_gate")
    monkeypatch.setattr(runner_mod, "reload_changed", lambda files, root: {"reloaded": [], "restart": []})
    good = EditOutcome(True, "diff --git a/tools/x.py b/tools/x.py\n+fixed", "ok", "abc1234")
    script = _write_then_finish("edited") + [msg(tool("ask_human", {"question": "which roof?"})),
                                             finish("done"), msg(text('{"rule": "r", "scope": "all"}'))]
    pipe, client = make(env, script, edits=[good])
    pipe.fix("model", "fix it").result()
    assert st(env, "model")["status"] == "waiting_human"
    pipe.answer("model", "R1").result()
    s = st(env, "model")
    assert s["status"] == "at_gate" and s["fix_result"]["commit"] == "abc1234"
    assert client.script == []


def test_changed_files_ignores_diff_body_lines():
    diff = "diff --git a/tools/a.py b/tools/a.py\n+# see a/old b/new for details\n--- a/tools/a.py\n"
    assert runner_mod.changed_files(diff) == ["tools/a.py"]


def test_reload_changed_needs_no_restart_for_static_files(tmp_path):
    out = runner_mod.reload_changed(["projectbuilder/static/app.js", "projectbuilder/prompts/fix.md"], tmp_path)
    assert out == {"reloaded": [], "restart": []}


def test_reload_changed_leaves_a_same_named_module_from_elsewhere(tmp_path, monkeypatch):
    import sys
    import types
    (tmp_path / "tools").mkdir()
    other = types.ModuleType("pb_probe_other")
    other.__file__ = str(tmp_path / "elsewhere" / "pb_probe_other.py")
    monkeypatch.setitem(sys.modules, "pb_probe_other", other)
    assert runner_mod.reload_changed(["tools/pb_probe_other.py"], tmp_path) == {"reloaded": [], "restart": []}


# ---------- final review #6: one fix holds the scripts; a crashed fix is undone ----------
def test_fix_claims_the_scripts_for_its_project_and_step_and_frees_them_at_the_gate(env):
    env[0].set_status("drawing", "at_gate")
    pipe, _ = make(env, [finish("ok"), msg(text('{"rule": "r", "scope": "all"}'))])
    pipe.fix("drawing", "x").result()
    e = FakeEdit.instances[0]
    assert e.owner == "p1/drawing" and e.released and st(env, "drawing")["status"] == "at_gate"


def test_a_failed_fix_frees_the_scripts(env):
    env[0].set_status("drawing", "at_gate")
    pipe, _ = make(env, [msg(text("..."), stop="refusal")])
    pipe.fix("drawing", "x").result()
    assert st(env, "drawing")["status"] == "failed" and FakeEdit.instances[0].released


def test_a_fix_waiting_for_an_answer_keeps_the_scripts(env):
    env[0].set_status("drawing", "at_gate")
    pipe, _ = make(env, [msg(tool("ask_human", {"question": "q?"}))])
    pipe.fix("drawing", "x").result()
    assert st(env, "drawing")["status"] == "waiting_human" and not FakeEdit.instances[0].released


def test_a_fix_that_crashes_undoes_its_edits(env):
    env[0].set_status("model", "at_gate")
    pipe, _ = make(env, [msg(tool("write_file", {"path": "tools/x.py", "content": "x"})), KeyError("boom")])
    pipe.fix("model", "x").result()
    s = st(env, "model")
    assert s["status"] == "failed" and "KeyError" in s["problems"][0]
    assert any(e.aborted == ["p1/model"] for e in FakeEdit.instances)


def test_a_run_that_crashes_touches_no_scripts(env):
    pipe, _ = make(env, [KeyError("boom")])
    pipe.run_step("drawing").result()
    assert st(env, "drawing")["status"] == "failed"
    assert not any(getattr(e, "aborted", []) for e in FakeEdit.instances)


# ---------- a step's question can be skipped for a fix (Yugee Run2, 2026-12-09) ----------
def test_fix_while_the_step_asks_a_question_starts_the_fixer_and_passes_the_question_on(env):
    lesson_reply = msg(text('{"rule": "D90 means a diameter", "scope": "all"}'))
    pipe, client = make(env, [msg(tool("ask_human", {"question": "A, B or C?"})), finish("check fixed"),
                              lesson_reply], edits=[])
    pipe.run_step("drawing").result()
    assert st(env, "drawing")["status"] == "waiting_human"
    pipe.fix("drawing", "the D90 check is wrong for diameters").result()
    s = st(env, "drawing")
    assert s["status"] == "at_gate" and s["question"] is None and s["fix_result"]["ok"] is True
    first = client.calls[1]["messages"][0]["content"]
    assert "the D90 check is wrong for diameters" in first and "A, B or C?" in first
    assert "Fix mode" in client.calls[1]["system"][0]["text"]
    assert FakeEdit.instances[-1].started


def test_a_fix_at_the_gate_does_not_mention_a_question(env):
    env[0].set_status("drawing", "at_gate", summary="first", question="old question")
    pipe, client = make(env, [finish("ok"), msg(text("{}"))], edits=[])
    pipe.fix("drawing", "use 20 mm cladding").result()
    assert "old question" not in client.calls[0]["messages"][0]["content"]


def test_a_question_from_a_fix_in_progress_must_be_answered(env):
    env[0].set_status("drawing", "waiting_human", mode="fix", question="which file?")
    pipe, client = make(env, [])
    with pytest.raises(ValueError, match="answer it first"):
        pipe.fix("drawing", "x")
    assert client.calls == []


@pytest.mark.parametrize("status", ["running", "pending", "stale"])
def test_no_fix_while_running_or_not_started(env, status):
    env[0].set_status("drawing", status)
    pipe, _ = make(env, [])
    with pytest.raises(ValueError, match="a fix needs the step"):
        pipe.fix("drawing", "x")


def test_system_prompt_says_the_agent_cannot_start_the_fixer(env):
    pipe, _ = make(env, [])
    system, _ = pipe.build_system("drawing")
    assert "You cannot start the fixer" in system and "never offer" in system


def test_the_skipped_question_is_gone_while_the_fixer_runs(env):
    seen = []

    def fixer_turn(kwargs):
        seen.append(dict(st(env, "drawing")))
        return finish("ok")
    pipe, client = make(env, [msg(tool("ask_human", {"question": "A, B or C?"})), fixer_turn, msg(text("{}"))],
                        edits=[])
    pipe.run_step("drawing").result()
    pipe.fix("drawing", "fix the check").result()
    assert seen[0]["status"] == "running" and seen[0]["question"] is None
