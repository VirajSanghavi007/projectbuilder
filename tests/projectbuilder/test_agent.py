import anthropic
import httpx
import pytest

from fakes import FakeClient, msg, text, tool
from projectbuilder.agent import MODEL, Tool, resume_agent, run_agent


def schema(**props):
    return {"type": "object", "properties": {k: {"type": v} for k, v in props.items()},
            "required": list(props), "additionalProperties": False}


def add_tool(log):
    def fn(inp):
        log.append(inp)
        return {"sum": inp["a"] + inp["b"]}
    return Tool("add", "Add two numbers", schema(a="number", b="number"), fn)


def run(client, tools, events=None, **kw):
    ev = events if events is not None else []
    return run_agent(client, "SYSTEM", [{"role": "user", "content": "go"}], tools,
                     lambda k, d: ev.append((k, d)), **kw)


def test_runs_tools_and_finishes():
    log, events = [], []
    c = FakeClient([msg(text("adding"), tool("add", {"a": 1, "b": 2})),
                    msg(tool("finish_step", {"summary": "3 it is"}))])
    r = run(c, [add_tool(log)], events)
    assert r.status == "finished" and r.summary == "3 it is"
    assert log == [{"a": 1, "b": 2}]
    second = c.calls[1]["messages"]
    assert second[-1]["role"] == "user"
    res = second[-1]["content"][0]
    assert res["type"] == "tool_result" and '"sum": 3' in res["content"]
    assert ("text", {"text": "adding"}) in events
    assert any(k == "tool" and d["name"] == "add" for k, d in events)


def test_parallel_tool_results_in_one_user_message():
    log = []
    c = FakeClient([msg(tool("add", {"a": 1, "b": 1}), tool("add", {"a": 2, "b": 2})),
                    msg(tool("finish_step", {"summary": "ok"}))])
    run(c, [add_tool(log)])
    last = c.calls[1]["messages"][-1]
    assert [b["type"] for b in last["content"]] == ["tool_result", "tool_result"]
    assert len(log) == 2


def test_tool_exception_becomes_is_error_result():
    def boom(_):
        raise RuntimeError("layer missing")
    c = FakeClient([msg(tool("boom", {})), msg(tool("finish_step", {"summary": "x"}))])
    run(c, [Tool("boom", "fails", schema(), boom)])
    res = c.calls[1]["messages"][-1]["content"][0]
    assert res["is_error"] is True and "layer missing" in res["content"]


def test_unknown_tool_is_error_not_crash():
    c = FakeClient([msg(tool("nope", {})), msg(tool("finish_step", {"summary": "x"}))])
    r = run(c, [])
    assert r.status == "finished"
    assert c.calls[1]["messages"][-1]["content"][0]["is_error"] is True


def test_ask_human_pauses_then_resume_answers_pending_call():
    c = FakeClient([msg(tool("ask_human", {"question": "Which way does R2 drain?"}, id_="q1")),
                    msg(tool("finish_step", {"summary": "R2 east"}))])
    r = run(c, [])
    assert r.status == "asked" and r.question == "Which way does R2 drain?"
    r2 = resume_agent(c, "SYSTEM", r.messages, [], "East", lambda k, d: None)
    assert r2.status == "finished" and r2.summary == "R2 east"
    last = c.calls[1]["messages"][-1]["content"][0]
    assert last == {"type": "tool_result", "tool_use_id": "q1", "content": "East"}


def test_ask_human_with_parallel_tool_sends_all_results_together():
    log = []
    c = FakeClient([msg(tool("add", {"a": 1, "b": 1}, id_="a1"), tool("ask_human", {"question": "Q?"}, id_="q2")),
                    msg(tool("finish_step", {"summary": "ok"}))])
    r = run(c, [add_tool(log)])
    assert r.status == "asked" and log == [{"a": 1, "b": 1}]
    resume_agent(c, "SYSTEM", r.messages, [add_tool(log)], "yes", lambda k, d: None)
    sent = c.calls[1]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert [b["tool_use_id"] for b in sent[-1]["content"]] == ["a1", "q2"]
    assert all(not k.startswith("_") for m in sent for k in m)


def test_resume_without_pending_question_raises():
    with pytest.raises(ValueError):
        resume_agent(FakeClient([]), "S", [{"role": "user", "content": "x"}], [], "a", lambda k, d: None)


def test_refusal_returns_failed():
    r = run(FakeClient([msg(text("no"), stop="refusal")]), [])
    assert r.status == "failed" and "refus" in r.summary


def test_max_tokens_returns_failed():
    r = run(FakeClient([msg(text("..."), stop="max_tokens")]), [])
    assert r.status == "failed" and "max_tokens" in r.summary


def test_end_turn_without_finish_gets_one_reminder_then_fails():
    c = FakeClient([msg(text("done I think")), msg(text("still done"))])
    r = run(c, [])
    assert r.status == "failed"
    reminder = c.calls[1]["messages"][-1]
    assert reminder["role"] == "user" and "finish_step" in reminder["content"]


def test_end_turn_reminder_then_finish_succeeds():
    c = FakeClient([msg(text("done")), msg(tool("finish_step", {"summary": "ok"}))])
    assert run(c, []).status == "finished"


def test_max_turns_stops():
    c = FakeClient([msg(tool("add", {"a": 1, "b": 1})) for _ in range(5)])
    r = run(c, [add_tool([])], max_turns=3)
    assert r.status == "failed" and "turns" in r.summary


def _req():
    return httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def test_auth_error_returns_readable_failure():
    err = anthropic.AuthenticationError("bad key", response=httpx.Response(401, request=_req()), body=None)
    r = run(FakeClient([err]), [])
    assert r.status == "failed" and "no Claude API credentials" in r.summary


def test_connection_error_returns_readable_failure():
    r = run(FakeClient([anthropic.APIConnectionError(request=_req())]), [])
    assert r.status == "failed" and "Claude API not reachable" in r.summary


def test_request_kwargs_have_model_cache_fallback_no_forced_tool_choice():
    c = FakeClient([msg(tool("finish_step", {"summary": "x"}))])
    run(c, [add_tool([])])
    kw = c.calls[0]
    assert kw["model"] == MODEL == "claude-opus-5-5"
    assert kw["cache_control"] == {"type": "ephemeral"}
    assert kw["fallbacks"] == "default" and kw["betas"] == ["server-side-fallback-2026-07-01"]
    assert kw["thinking"] == {"type": "adaptive"} and kw["output_config"] == {"effort": "high"}
    assert "tool_choice" not in kw
    names = [t["name"] for t in kw["tools"]]
    assert names == ["add", "finish_step", "ask_human"]
    assert all(t["strict"] is True for t in kw["tools"])
    assert kw["system"] == [{"type": "text", "text": "SYSTEM"}]


def test_usage_event_reported():
    events = []
    run(FakeClient([msg(tool("finish_step", {"summary": "x"}))]), [], events)
    assert any(k == "usage" and d["input_tokens"] == 100 for k, d in events)


def test_tool_schema_without_additional_properties_false_rejected():
    with pytest.raises(ValueError):
        Tool("t", "d", {"type": "object", "properties": {}}, lambda i: "x")
    with pytest.raises(ValueError):
        Tool("t", "d", {"type": "object", "properties": {"a": {"type": "string"}}, "required": [],
                        "additionalProperties": False}, lambda i: "x")


def test_live_agent_calls_echo_tool_and_finishes(anthropic_available):
    seen = []
    echo = Tool("echo", "Echo text back", schema(text="string"), lambda i: seen.append(i["text"]) or i)
    r = run_agent(anthropic.Anthropic(), "You test tools. Call echo once with text 'ping', then finish_step.",
                  [{"role": "user", "content": "Start."}], [echo], lambda k, d: None)
    assert r.status == "finished" and seen == ["ping"]
