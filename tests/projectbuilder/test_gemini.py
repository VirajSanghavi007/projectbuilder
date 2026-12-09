"""The Gemini provider: llm settings and defaults, the agent's Gemini adapter (contents, tool calls, thought
signatures, stop reasons, usage, errors) and a live round trip when a Gemini key with quota is present."""

import json
import os

import pytest
from fakes_gemini import SIG, FakeGemini, call, resp, say
from google.genai import errors, types

from projectbuilder import agent, llm
from projectbuilder.agent import GEN_ID, GRAW, Tool, obj_schema, run_agent

ECHO_SEEN = []
ECHO = Tool("echo", "Echo text back.", obj_schema(text={"type": "string"}, note={"type": ["string", "null"]}),
            lambda i: ECHO_SEEN.append(i) or f"echo:{i['text']}")


def run(client, tools=(ECHO,), **kw):
    events = []
    r = run_agent(client, "SYSTEM", [{"role": "user", "content": "go"}], list(tools),
                  lambda k, d: events.append((k, d)), **kw)
    return r, events


# ---------- llm ----------
def test_gemini_defaults_neon_for_steps_carbon_for_fixes():
    assert llm.model_for("step", "gemini") == "gemini-4-neon" and llm.model_for("fix", "gemini") == "gemini-4-carbon"
    assert llm.KEY_FOR["gemini"] == "GEMINI_API_KEY" and "GEMINI_API_KEY" in llm.KEY_NAMES


def test_provider_falls_back_to_gemini_when_it_is_the_only_key():
    assert llm.provider({"GEMINI_API_KEY": "g"}) == "gemini"
    assert llm.provider({"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "a"}) == "claude"
    assert llm.provider({"PB_PROVIDER": "GEMINI"}) == "gemini"


def test_settings_fill_blank_models_with_defaults_and_check_ids():
    assert llm.settings("gemini") == {"provider": "gemini", "step": "gemini-4-neon", "fix": "gemini-4-carbon"}
    assert llm.settings("claude", "claude-sonnet-5-5", " ") == {"provider": "claude", "step": "claude-sonnet-5-5",
                                                               "fix": llm.CLAUDE_MODEL}
    for bad in ("x y", "../etc", "-flag", "a" * 101):
        with pytest.raises(ValueError):
            llm.settings("openai", bad)
    with pytest.raises(ValueError):
        llm.settings("mistral")


def test_every_provider_offers_its_defaults():
    for p in llm.PROVIDERS:
        assert set(llm.DEFAULTS[p].values()) <= set(llm.MODELS[p]) and llm.MODELS[p][0] == llm.DEFAULTS[p]["step"]


def test_client_for_gemini_is_a_genai_client(monkeypatch):
    from google import genai
    monkeypatch.setenv("GEMINI_API_KEY", "test-not-a-key")
    c = llm.client_for("gemini")
    assert isinstance(c, genai.Client)
    assert agent.provider_of(c) == "gemini" and agent.model_for(c, "fix") == "gemini-4-carbon"


# ---------- contents ----------
def test_contents_convert_the_transcript_and_keep_ids_only_when_gemini_gave_them():
    msgs = [{"role": "user", "content": "go"},
            {"role": "assistant", "content": [{"type": "text", "text": "ok"},
                                              {"type": "tool_use", "id": "real1", "name": "echo", "input": {"a": 1}},
                                              {"type": "tool_use", "id": GEN_ID + "x", "name": "look", "input": None}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "real1", "content": "r1"},
                                         {"type": "tool_result", "tool_use_id": GEN_ID + "x", "content": "bad",
                                          "is_error": True},
                                         {"type": "text", "text": "more"}]}]
    out = agent._gemini_contents(msgs)
    assert out[0] == {"role": "user", "parts": [{"text": "go"}]}
    assert out[1]["role"] == "model" and out[1]["parts"][0] == {"text": "ok"}
    assert out[1]["parts"][1] == {"function_call": {"name": "echo", "args": {"a": 1}, "id": "real1"}}
    assert out[1]["parts"][2] == {"function_call": {"name": "look", "args": {}}}
    assert out[2]["parts"][0] == {"function_response": {"name": "echo", "response": {"result": "r1"}, "id": "real1"}}
    assert out[2]["parts"][1] == {"function_response": {"name": "look", "response": {"error": "bad"}}}
    assert out[2]["parts"][2] == {"text": "more"}


def test_raw_model_content_is_replayed_exactly():
    raw = {"role": "model", "parts": [{"text": "hi", "thought_signature": "c2ln"}]}
    msgs = [{"role": "assistant", "content": [{"type": "text", "text": "different"}], GRAW: raw}]
    assert agent._gemini_contents(msgs) == [raw]


# ---------- the loop ----------
def test_tool_call_then_finish_with_signature_replay_and_usage():
    ECHO_SEEN.clear()
    c = FakeGemini([resp(say("planning", thought=True), call("echo", {"text": "ping", "note": None}, id_="c1")),
                    resp(call("finish_step", {"summary": "done"}, id_=None))])
    r, events = run(c, model="gemini-4-neon")
    assert r.status == "finished" and r.summary == "done" and ECHO_SEEN == [{"text": "ping", "note": None}]
    first = c.calls[0]
    cfg = first["config"]
    assert first["model"] == "gemini-4-neon" and cfg["system_instruction"] == "SYSTEM"
    assert cfg["thinking_config"] == {"thinking_level": "high"} and cfg["automatic_function_calling"] == {"disable": True}
    decls = cfg["tools"][0]["function_declarations"]
    assert {d["name"] for d in decls} == {"echo", "finish_step", "ask_human"}
    assert decls[0]["parameters_json_schema"]["additionalProperties"] is False
    # second call: the model's turn comes back with its signature (bytes), then the tool result by name and id
    second = c.calls[1]["contents"]
    assert second[1].parts[1].thought_signature == SIG and second[1].parts[1].function_call.id == "c1"
    fr = second[2].parts[0].function_response
    assert fr.name == "echo" and fr.id == "c1" and fr.response == {"result": "echo:ping"}
    # thoughts are not shown as text; usage maps cached and thinking tokens
    assert ("text", {"text": "planning"}) not in events
    u = [d for k, d in events if k == "usage"][0]
    assert u["input_tokens"] == 1000 and u["output_tokens"] == 50 and u["cost_usd"] is None
    json.dumps(r.messages)                       # the transcript is saved as JSON (agent.json)
    assert all(GRAW in m for m in r.messages if m["role"] == "assistant")


def test_a_call_without_an_id_gets_one_and_its_result_goes_back_without_id():
    c = FakeGemini([resp(call("echo", {"text": "a", "note": "n"}, id_=None)),
                    resp(call("finish_step", {"summary": "ok"}))])
    r, _ = run(c)
    use = r.messages[1]["content"][0]
    assert use["id"].startswith(GEN_ID)
    fr = c.calls[1]["contents"][2].parts[0].function_response
    assert fr.name == "echo" and fr.id is None


def test_text_only_turn_gets_one_reminder():
    c = FakeGemini([resp(say("I think I am done")), resp(call("finish_step", {"summary": "ok"}))])
    r, events = run(c)
    assert r.status == "finished" and ("text", {"text": "I think I am done"}) in events
    assert c.calls[1]["contents"][-1].parts[0].text == agent.REMINDER


@pytest.mark.parametrize("finish,blocked,why", [
    ("SAFETY", False, "refused"), ("PROHIBITED_CONTENT", False, "refused"), ("STOP", True, "refused"),
    ("MAX_TOKENS", False, "max_tokens")])
def test_stop_reasons(finish, blocked, why):
    r, _ = run(FakeGemini([resp(say("x"), finish=finish, blocked=blocked)]))
    assert r.status == "failed" and why in r.summary


def test_ask_human_pauses():
    c = FakeGemini([resp(call("ask_human", {"question": "Which way is north?"}, id_="q1"))])
    r, _ = run(c)
    assert r.status == "asked" and r.question == "Which way is north?"


def test_a_tool_free_call_sends_no_tools():
    c = FakeGemini([resp(say("Hello"))])
    assert agent.complete_text(c, "sys", "hi") == "Hello"
    assert "tools" not in c.calls[0]["config"] and c.calls[0]["model"] == "gemini-4-neon"


@pytest.mark.parametrize("code,status,want", [
    (429, "RESOURCE_EXHAUSTED", "Gemini API error 429"),
    (400, "INVALID_ARGUMENT", "API key"),
    (403, "PERMISSION_DENIED", "GEMINI_API_KEY"),
])
def test_api_errors_fail_the_run_with_a_plain_reason(code, status, want):
    msg = "API key not valid" if code == 400 else "quota"
    e = errors.ClientError(code, {"error": {"code": code, "message": msg, "status": status}})
    r, _ = run(FakeGemini([e]))
    assert r.status == "failed" and want in r.summary


def test_other_exceptions_still_raise():
    with pytest.raises(KeyError):
        run(FakeGemini([KeyError("bug")]))


def test_genai_client_is_not_mistaken_for_openai(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-not-a-key")
    c = llm.client_for("gemini")
    assert agent._turn_for(c) is agent._gemini_turn
    assert agent._turn_for(FakeGemini([])) is agent._gemini_turn


# ---------- integration: the real API ----------
LIVE_MODEL = "gemini-3.5-flash-lite"    # free-tier quota; the Gemini 4 models need a paid plan


@pytest.fixture(scope="module")
def gemini_available():
    env = dict(os.environ)
    llm.load_saved_keys(env)
    if not env.get("GEMINI_API_KEY"):
        pytest.skip("no GEMINI_API_KEY")
    os.environ.setdefault("GEMINI_API_KEY", env["GEMINI_API_KEY"])
    c = llm.client_for("gemini")
    try:
        c.models.generate_content(model=LIVE_MODEL, contents="Say ok")
    except Exception as e:      # no quota, no network, model busy
        pytest.skip(f"Gemini not usable now: {type(e).__name__}")
    return c


def test_live_gemini_tool_round_trip(gemini_available):
    events = []
    r = run_agent(gemini_available, "You test tools. Call echo once with text 'ping' and note null, then call "
                  "finish_step with summary 'done'. Never call ask_human.", [{"role": "user", "content": "Start."}],
                  [ECHO], lambda k, d: events.append((k, d)), model=LIVE_MODEL)
    if r.status == "failed" and ("503" in r.summary or "429" in r.summary):
        pytest.skip(f"Gemini busy: {r.summary[:80]}")
    assert r.status == "finished", r.summary
    assert any(k == "usage" for k, _ in events)
