"""The agent loop on the OpenAI Responses API (same AgentResult behaviour as on Claude)."""
import os

import httpx
import openai
import pytest

from fakes_openai import FakeOpenAI, call, reasoning, refuse, resp, say
from projectbuilder import llm
from projectbuilder.agent import Tool, resume_agent, run_agent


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


def outputs(input_items):
    return [i for i in input_items if isinstance(i, dict) and i.get("type") == "function_call_output"]


def test_runs_tools_and_finishes_and_replays_reasoning():
    log, events = [], []
    c = FakeOpenAI([resp(reasoning("rs_a"), say("adding"), call("add", {"a": 1, "b": 2}, "c1")),
                    resp(call("finish_step", {"summary": "3 it is"}))])
    r = run(c, [add_tool(log)], events)
    assert r.status == "finished" and r.summary == "3 it is"
    assert log == [{"a": 1, "b": 2}]
    second = c.calls[1]["input"]
    assert second[0] == {"role": "user", "content": "go"}
    assert any(i.get("type") == "reasoning" and i.get("id") == "rs_a" for i in second)
    out = outputs(second)
    assert out[0]["call_id"] == "c1" and '"sum": 3' in out[0]["output"]
    assert ("text", {"text": "adding"}) in events


def test_request_uses_step_model_strict_tools_no_store():
    c = FakeOpenAI([resp(call("finish_step", {"summary": "x"}))])
    run(c, [add_tool([])])
    kw = c.calls[0]
    assert kw["model"] == llm.OPENAI_STEP_MODEL == "gpt-6.2-sol"
    assert kw["instructions"] == "SYSTEM"
    assert kw["reasoning"] == {"effort": "high"}
    assert kw["store"] is False and kw["include"] == ["reasoning.encrypted_content"]
    assert [t["name"] for t in kw["tools"]] == ["add", "finish_step", "ask_human"]
    assert all(t["type"] == "function" and t["strict"] is True for t in kw["tools"])
    assert kw["tools"][0]["parameters"]["additionalProperties"] is False
    assert "tool_choice" not in kw


def test_explicit_model_is_used():
    c = FakeOpenAI([resp(call("finish_step", {"summary": "x"}))])
    run(c, [], model=llm.OPENAI_FIX_MODEL)
    assert c.calls[0]["model"] == "gpt-6.2-astra"


def test_parallel_calls_answered_together():
    log = []
    c = FakeOpenAI([resp(call("add", {"a": 1, "b": 1}, "p1"), call("add", {"a": 2, "b": 2}, "p2")),
                    resp(call("finish_step", {"summary": "ok"}))])
    run(c, [add_tool(log)])
    assert [o["call_id"] for o in outputs(c.calls[1]["input"])] == ["p1", "p2"] and len(log) == 2


def test_tool_error_goes_back_as_output():
    def boom(_):
        raise RuntimeError("layer missing")
    c = FakeOpenAI([resp(call("boom", {}, "b1")), resp(call("finish_step", {"summary": "x"}))])
    run(c, [Tool("boom", "fails", schema(), boom)])
    assert "layer missing" in outputs(c.calls[1]["input"])[0]["output"]


def test_bad_json_arguments_become_tool_error_not_crash():
    log = []
    c = FakeOpenAI([resp(call("add", '{"a": 1, "b"', "j1")), resp(call("finish_step", {"summary": "x"}))])
    r = run(c, [add_tool(log)])
    assert r.status == "finished" and log == []
    assert "not valid JSON" in outputs(c.calls[1]["input"])[0]["output"]


def test_ask_human_with_parallel_tool_then_resume():
    log = []
    c = FakeOpenAI([resp(call("add", {"a": 1, "b": 1}, "a1"), call("ask_human", {"question": "Q?"}, "q2")),
                    resp(call("finish_step", {"summary": "ok"}))])
    r = run(c, [add_tool(log)])
    assert r.status == "asked" and r.question == "Q?" and log == [{"a": 1, "b": 1}]
    r2 = resume_agent(c, "SYSTEM", r.messages, [add_tool(log)], "East", lambda k, d: None)
    assert r2.status == "finished"
    out = outputs(c.calls[1]["input"])
    assert [o["call_id"] for o in out] == ["a1", "q2"] and out[1]["output"] == "East"


def test_max_output_tokens_returns_failed():
    r = run(FakeOpenAI([resp(say("..."), incomplete="max_output_tokens")]), [])
    assert r.status == "failed" and "max_tokens" in r.summary


@pytest.mark.parametrize("response", [resp(refuse()), resp(say("x"), incomplete="content_filter")])
def test_refusal_returns_failed(response):
    r = run(FakeOpenAI([response]), [])
    assert r.status == "failed" and "refus" in r.summary


def test_end_turn_reminder_then_fail():
    c = FakeOpenAI([resp(say("done I think")), resp(say("still done"))])
    r = run(c, [])
    assert r.status == "failed"
    assert c.calls[1]["input"][-1] == {"role": "user", "content": c.calls[1]["input"][-1]["content"]}
    assert "finish_step" in c.calls[1]["input"][-1]["content"]


def test_usage_event_splits_cached_and_names_model():
    events = []
    run(FakeOpenAI([resp(call("finish_step", {"summary": "x"}), cached=800)]), [], events)
    u = next(d for k, d in events if k == "usage")
    assert u["input_tokens"] == 200 and u["cache_read_input_tokens"] == 800 and u["output_tokens"] == 50
    assert u["model"] == "gpt-6.2-sol" and u["cost_usd"] == pytest.approx(llm.cost_usd("gpt-6.2-sol", u))


def _req():
    return httpx.Request("POST", "https://api.openai.com/v1/responses")


def test_auth_error_readable():
    err = openai.AuthenticationError("bad key", response=httpx.Response(401, request=_req()), body=None)
    r = run(FakeOpenAI([err]), [])
    assert r.status == "failed" and "OPENAI_API_KEY" in r.summary


def test_connection_error_readable():
    r = run(FakeOpenAI([openai.APIConnectionError(request=_req())]), [])
    assert r.status == "failed" and "OpenAI API not reachable" in r.summary


def test_status_error_readable():
    err = openai.BadRequestError("bad model", response=httpx.Response(400, request=_req()), body=None)
    r = run(FakeOpenAI([err]), [])
    assert r.status == "failed" and "OpenAI API error 400" in r.summary


# ---------- llm: provider and model choice ----------

def test_models_are_pinned():
    assert llm.OPENAI_STEP_MODEL == "gpt-6.2-sol" and llm.OPENAI_FIX_MODEL == "gpt-6.2-astra"
    assert llm.model_for("step", "openai") == "gpt-6.2-sol"
    assert llm.model_for("fix", "openai") == "gpt-6.2-astra"
    assert llm.model_for("step", "claude") == llm.model_for("fix", "claude") == "claude-opus-5-5"
    with pytest.raises(ValueError):
        llm.model_for("other", "openai")


@pytest.mark.parametrize("env,want", [
    ({"PB_PROVIDER": "claude", "OPENAI_API_KEY": "k"}, "claude"),
    ({"PB_PROVIDER": "OpenAI"}, "openai"),
    ({"OPENAI_API_KEY": "k", "ANTHROPIC_API_KEY": "k"}, "openai"),
    ({"ANTHROPIC_API_KEY": "k"}, "claude"),
    ({}, "openai"),
])
def test_provider_choice(env, want):
    assert llm.provider(env) == want


def test_bad_provider_name_rejected():
    with pytest.raises(ValueError):
        llm.provider({"PB_PROVIDER": "mistral"})


def test_cost_from_price_table():
    u = {"input_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000, "output_tokens": 1_000_000}
    assert llm.cost_usd("gpt-6.2-astra", u) == pytest.approx(8 + 0.40 + 40)
    assert llm.cost_usd("gpt-6.2-sol", u) == pytest.approx(2 + llm.PRICES["gpt-6.2-sol"][1] + 10)
    assert llm.cost_usd("unknown-model", u) is None


def test_client_for_builds_sdk_clients(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert isinstance(llm.client_for("openai"), openai.OpenAI)
    import anthropic
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    assert isinstance(llm.client_for("claude"), anthropic.Anthropic)


@pytest.fixture
def openai_available():
    """Live OpenAI tests cost money: they run only with PB_LIVE=1 and OPENAI_API_KEY set."""
    if os.environ.get("PB_LIVE") != "1":
        pytest.skip("live OpenAI tests need PB_LIVE=1")
    if not os.environ.get("OPENAI_API_KEY"):
        pytest.skip("no OPENAI_API_KEY")
    return True


@pytest.mark.parametrize("role", ["step", "fix"])
def test_live_openai_echo_tool_and_finish(openai_available, role):
    seen = []
    echo = Tool("echo", "Echo text back", schema(text="string"), lambda i: seen.append(i["text"]) or i)
    r = run_agent(llm.client_for("openai"), "You test tools. Call echo once with text 'ping', then finish_step.",
                  [{"role": "user", "content": "Start."}], [echo], lambda k, d: None,
                  model=llm.model_for(role, "openai"))
    assert r.status == "finished" and seen == ["ping"]


def test_claude_model_has_a_price():
    assert llm.cost_usd("claude-opus-5-5", {"input_tokens": 1e6, "output_tokens": 1e6,
                                            "cache_read_input_tokens": 1e6}) == pytest.approx(4 + 0.20 + 20)
