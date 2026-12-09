"""Cancel: agent._wait / Cancelled, and Pipeline.cancel for a running step (mid model call, between tools), a
waiting question, a fix (its edits undone), a fix waiting for another project's fix, and what is refused."""

import threading
import time

import pytest
from fakes import FakeClient, msg, tool
from test_runner import FakeEdit, env, finish, make, st  # noqa: F401  (env is a fixture)

from projectbuilder import agent, runner
from projectbuilder.code_edit import ClaimHeld
from projectbuilder.runner import CANCELLED, Pipeline


# ---------- agent._wait ----------
def test_wait_returns_the_value_and_raises_the_error():
    ev = threading.Event()
    assert agent._wait(lambda: 7, ev) == 7 and agent._wait(lambda: 8, None) == 8
    with pytest.raises(ZeroDivisionError):
        agent._wait(lambda: 1 / 0, ev)


def test_wait_raises_cancelled_at_once_when_already_set():
    ev = threading.Event()
    ev.set()
    called = []
    with pytest.raises(agent.Cancelled):
        agent._wait(lambda: called.append(1), ev)
    assert called == []


def test_wait_stops_waiting_for_a_slow_call():
    ev, release = threading.Event(), threading.Event()
    threading.Timer(0.2, ev.set).start()
    t0 = time.monotonic()
    with pytest.raises(agent.Cancelled):
        agent._wait(lambda: release.wait(10), ev)
    assert time.monotonic() - t0 < 3
    release.set()


def test_a_cancel_pressed_as_the_answer_arrives_wins():
    ev = threading.Event()

    def answer_and_cancel():
        ev.set()
        return "answer"
    with pytest.raises(agent.Cancelled):
        agent._wait(answer_and_cancel, ev)


def test_run_agent_checks_cancel_before_a_tool():
    ev = threading.Event()
    ran = []
    t = agent.Tool("echo", "e", agent.obj_schema(x={"type": "string"}), lambda i: ran.append(i))
    c = FakeClient([msg(tool("echo", {"x": "a"}))])
    ev.set()
    with pytest.raises(agent.Cancelled):
        agent.run_agent(c, "s", [{"role": "user", "content": "go"}], [t], lambda *a: None, cancel=ev)
    assert ran == [] and c.calls == []


# ---------- Pipeline.cancel ----------
def blocking(started, release):
    def item(kwargs):
        started.set()
        release.wait(10)
        return finish("too late")
    return item


def test_cancel_a_running_step_mid_model_call(env):
    started, release = threading.Event(), threading.Event()
    pipe, client = make(env, [blocking(started, release)])
    fut = pipe.run_step("drawing")
    assert started.wait(5)
    assert st(env, "drawing")["status"] == "running"
    pipe.cancel("drawing")
    fut.result(timeout=5)
    release.set()
    s = st(env, "drawing")
    assert s["status"] == "cancelled" and s["problems"] == [CANCELLED] and s.get("summary", "") != "too late"


def test_cancel_between_tool_calls_stops_before_the_next_tool(env):
    project, lessons, steps, events = env
    holder = {}

    def first_tool_then_cancel(kwargs):
        return msg(tool("echo", {"x": "1"}), tool("echo", {"x": "2"}))
    pipe, client = make(env, [first_tool_then_cancel, finish()])
    real = pipe.specs["drawing"].tools

    def tools(ctx):
        ts = real(ctx)
        fn = ts[0].fn

        def wrapped(i):
            out = fn(i)
            holder["p"].cancel("drawing")
            return out
        ts[0] = agent.Tool(ts[0].name, ts[0].description, ts[0].input_schema, wrapped)
        return ts
    pipe.specs["drawing"].tools = tools
    holder["p"] = pipe
    pipe.run_step("drawing").result(timeout=5)
    assert steps.tool_calls == [("drawing", "1")] and st(env, "drawing")["status"] == "cancelled"


def test_cancel_a_waiting_question(env):
    pipe, _ = make(env, [msg(tool("ask_human", {"question": "North?"}))])
    pipe.run_step("drawing").result()
    assert st(env, "drawing")["status"] == "waiting_human"
    pipe.cancel("drawing").result()
    s = st(env, "drawing")
    assert s["status"] == "cancelled" and s["question"] is None and s["problems"] == [CANCELLED]


def test_cancel_a_waiting_fix_question_undoes_its_edits(env):
    pipe, _ = make(env, [finish("gate"), msg(tool("ask_human", {"question": "Sure?"}))])
    pipe.run_step("drawing").result()
    pipe.fix("drawing", "make it better").result()
    assert st(env, "drawing")["status"] == "waiting_human" and st(env, "drawing")["mode"] == "fix"
    pipe.cancel("drawing").result()
    assert st(env, "drawing")["status"] == "cancelled"
    assert any(e.aborted == ["p1/drawing"] for e in FakeEdit.instances)


def test_cancel_a_running_fix_undoes_its_edits(env):
    started, release = threading.Event(), threading.Event()
    pipe, _ = make(env, [finish("gate"), blocking(started, release)])
    pipe.run_step("drawing").result()
    fut = pipe.fix("drawing", "change it")
    assert started.wait(5)
    pipe.cancel("drawing")
    fut.result(timeout=5)
    release.set()
    assert st(env, "drawing")["status"] == "cancelled"
    assert any(e.aborted == ["p1/drawing"] for e in FakeEdit.instances)


@pytest.mark.parametrize("status", ["pending", "at_gate", "approved", "failed", "cancelled"])
def test_nothing_to_cancel_is_refused(env, status):
    pipe, _ = make(env, [])
    env[0].set_status("drawing", status)
    with pytest.raises(ValueError):
        pipe.cancel("drawing")


def test_a_cancel_does_not_leak_into_the_next_run(env):
    pipe, _ = make(env, [msg(tool("ask_human", {"question": "?"})), finish("again")])
    pipe.run_step("drawing").result()
    pipe._cancel.set()                   # a stray cancel left over
    pipe.cancel("drawing").result()
    pipe.rerun("drawing").result()
    assert st(env, "drawing")["status"] == "at_gate" and st(env, "drawing")["summary"] == "again"


def test_a_cancelled_step_can_be_fixed(env):
    pipe, _ = make(env, [msg(tool("ask_human", {"question": "?"})), finish("fixed")])
    pipe.run_step("drawing").result()
    pipe.cancel("drawing").result()
    pipe.fix("drawing", "go on").result()
    assert st(env, "drawing")["status"] == "at_gate"


# ---------- a fix waits for another project's fix ----------
class HeldEdit(FakeEdit):
    def __init__(self, outcomes, held_times):
        super().__init__(outcomes)
        self.held_times = held_times

    polls = 0

    def start(self, owner=None):
        HeldEdit.polls += 1
        if self.held_times[0] > 0:
            self.held_times[0] -= 1
            raise ClaimHeld("other/model")
        super().start(owner)


def make_held(env, script, held):
    project, lessons, steps, events = env
    counter = [held]
    pipe = Pipeline(project, FakeClient(script), lessons, None, lambda k, d: events.append((k, d)),
                    specs=steps.specs(), code_edit_factory=lambda root: HeldEdit([], counter))
    return pipe


def test_a_fix_waits_while_another_project_holds_the_scripts(env, monkeypatch):
    monkeypatch.setattr(runner, "CLAIM_POLL_S", 0.01)
    pipe = make_held(env, [finish("gate"), finish("fixed")], held=3)
    pipe.run_step("drawing").result()
    pipe.fix("drawing", "x").result(timeout=5)
    assert st(env, "drawing")["status"] == "at_gate" and st(env, "drawing")["summary"] == "fixed"
    texts = [d["text"] for k, d in env[3] if k == "text"]
    assert sum("other/model" in t and "Waiting" in t for t in texts) == 1


def test_the_wait_for_the_scripts_can_be_cancelled(env, monkeypatch):
    monkeypatch.setattr(runner, "CLAIM_POLL_S", 0.01)
    pipe = make_held(env, [finish("gate")], held=10 ** 6)
    pipe.run_step("drawing").result()
    fut = pipe.fix("drawing", "x")
    deadline = time.monotonic() + 5
    while not any(k == "text" for k, _ in env[3]) and time.monotonic() < deadline:
        time.sleep(0.01)
    polls = HeldEdit.polls
    pipe.cancel("drawing")
    fut.result(timeout=5)
    assert st(env, "drawing")["status"] == "cancelled"
    assert HeldEdit.polls - polls <= 2          # the wait ended at the cancel, it did not keep asking


def test_another_refusal_still_fails_the_fix(env):
    project, lessons, steps, events = env

    class Dirty(FakeEdit):
        def start(self, owner=None):
            raise RuntimeError("uncommitted changes in editable folders")
    pipe = Pipeline(project, FakeClient([finish("gate")]), lessons, None, lambda *a: None, specs=steps.specs(),
                    code_edit_factory=lambda root: Dirty([]))
    pipe.run_step("drawing").result()
    pipe.fix("drawing", "x").result()
    s = st(env, "drawing")
    assert s["status"] == "failed" and "uncommitted" in s["problems"][0]


# ---------- per-project models ----------
def test_pipeline_models_override_the_client_defaults(env):
    pipe, client = make(env, [finish("a")])
    pipe.models = {"step": "claude-sonnet-5-5", "fix": "claude-haiku-5-5"}
    pipe.run_step("drawing").result()
    assert client.calls[0]["model"] == "claude-sonnet-5-5" and pipe._fix_model() == "claude-haiku-5-5"
