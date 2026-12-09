"""One agent run: a manual tool-use loop on the Claude Messages API, the OpenAI Responses API or Gemini.

The step's tools run locally (AutoCAD, Revit, Python tools), so the loop runs here. Two tools are always
added: finish_step (ends the run) and ask_human (pauses it until the reviewer answers in the page).
The provider follows the client passed in (projectbuilder.llm builds it). The transcript is always kept in
Claude's message shape; the OpenAI adapter converts it per call and keeps OpenAI's raw output items
(reasoning included) under a private key so they are replayed exactly; the Gemini adapter does the same with the
model's content (its thought signatures must be sent back).

A run can be cancelled: pass a threading.Event as cancel. The loop checks it before every model call and every
tool call, and stops waiting for a model call already in flight (its answer is dropped); it raises Cancelled.
A tool already running is left to finish (it may hold Revit or AutoCAD).
"""

from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass, field
from typing import Callable

import anthropic
import openai

from . import llm

MODEL = llm.CLAUDE_MODEL
MAX_TOKENS = 64000
RAW = "_openai_output"        # private key: OpenAI output items of an assistant message
GRAW = "_gemini_content"      # private key: Gemini's content of an assistant message (JSON form)
GEMINI_MAX_TOKENS = 32768     # the smallest output limit among the offered Gemini models
GEN_ID = "pbgem_"             # a tool call id made here, for a Gemini function call that came without one
REMINDER = ("You ended your turn without calling a tool. When the step is done call finish_step with a "
            "summary; if you need a decision from the human call ask_human.")


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    fn: Callable[[dict], object]

    def __post_init__(self):
        s = self.input_schema
        if s.get("additionalProperties") is not False:
            raise ValueError(f"tool {self.name}: schema needs additionalProperties: false (strict mode)")
        if set(s.get("properties", {})) != set(s.get("required", [])):
            raise ValueError(f"tool {self.name}: every property must be required (strict mode); "
                             "use a nullable type for optional ones")

    def to_api(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema,
                "strict": True}


def obj_schema(**props) -> dict:
    """{"a": {"type": "string"}} style properties -> strict object schema."""
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


FINISH = Tool("finish_step", "Call when the step is done and its checks are met. The summary is shown to the "
              "human reviewer: a one-sentence verdict, then short labelled bullet groups (Made, Decisions, "
              "Skipped or blocked), under 150 words.",
              obj_schema(summary={"type": "string"}), lambda i: "ok")
ASK = Tool("ask_human", "Ask the human reviewer a judgment question you cannot answer from the drawing or the "
           "tools (north, drain direction, cladding, unclear layers, site location). The run pauses until "
           "they answer.", obj_schema(question={"type": "string"}), lambda i: "ok")


class Cancelled(Exception):
    """The reviewer cancelled the run."""


def _wait(fn, cancel):
    """fn() on a helper thread, given up on (its result dropped) as soon as cancel is set."""
    if cancel is None:
        return fn()
    if cancel.is_set():
        raise Cancelled()
    box, done = {}, threading.Event()

    def work():
        try:
            box["v"] = fn()
        except BaseException as e:      # handed back to the caller below
            box["e"] = e
        finally:
            done.set()
    threading.Thread(target=work, daemon=True, name="pb-model-call").start()
    while not done.wait(0.1):
        if cancel.is_set():
            raise Cancelled()
    if cancel.is_set():                 # pressed while the answer arrived: the cancel wins
        raise Cancelled()
    if "e" in box:
        raise box["e"]
    return box["v"]


@dataclass
class AgentResult:
    status: str                 # "finished" | "asked" | "failed"
    summary: str = ""
    question: str | None = None
    messages: list = field(default_factory=list)


def _dump(block) -> dict:
    if isinstance(block, dict):
        return block
    return block.model_dump(mode="json", exclude_none=True)


def _result_text(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, default=str)


def _call(client, model, system, messages, tools):
    clean = [{k: v for k, v in m.items() if not k.startswith("_")} for m in messages]
    kwargs = dict(model=model, max_tokens=MAX_TOKENS, system=[{"type": "text", "text": system}],
                  messages=clean, thinking={"type": "adaptive"},
                  output_config={"effort": "high"}, cache_control={"type": "ephemeral"},
                  betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    if tools:                       # a tool-free call (the runner's lesson proposal) sends no tools key
        kwargs["tools"] = [t.to_api() for t in tools]
    with client.beta.messages.stream(**kwargs) as stream:
        return stream.get_final_message()


def _is_gemini(client) -> bool:
    if getattr(client, "pb_provider", None) == "gemini":
        return True
    try:
        from google import genai
    except ImportError:
        return False
    return isinstance(client, genai.Client)


def _is_openai(client) -> bool:          # callers check _is_gemini first
    return isinstance(client, openai.OpenAI) or (hasattr(client, "responses") and not hasattr(client, "beta"))


def provider_of(client) -> str:
    return "gemini" if _is_gemini(client) else "openai" if _is_openai(client) else "claude"


def _claude_turn(client, model, system, messages, tools):
    resp = _call(client, model, system, messages, tools)
    u = getattr(resp, "usage", None)
    usage = None if u is None else {k: getattr(u, k, 0) or 0 for k in
                                    ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                     "cache_creation_input_tokens")}
    return [_dump(b) for b in resp.content], resp.stop_reason, usage, None


def _openai_input(messages) -> list:
    items = []
    for m in messages:
        c = m["content"]
        if m["role"] == "assistant":
            if RAW in m:
                items.extend(m[RAW])
                continue
            for b in c if isinstance(c, list) else [{"type": "text", "text": c}]:
                if b.get("type") == "text":
                    items.append({"role": "assistant", "content": b["text"]})
                elif b.get("type") == "tool_use":
                    items.append({"type": "function_call", "call_id": b["id"], "name": b["name"],
                                  "arguments": json.dumps(b["input"])})
        elif isinstance(c, str):
            items.append({"role": "user", "content": c})
        else:
            for b in c:
                if b.get("type") == "tool_result":
                    items.append({"type": "function_call_output", "call_id": b["tool_use_id"],
                                  "output": b["content"]})
                elif b.get("type") == "text":
                    items.append({"role": "user", "content": b["text"]})
    return items


def _openai_turn(client, model, system, messages, tools):
    kwargs = dict(model=model, instructions=system, input=_openai_input(messages), max_output_tokens=MAX_TOKENS,
                  reasoning={"effort": "high"}, store=False, include=["reasoning.encrypted_content"])
    if tools:                       # a tool-free call (the runner's lesson proposal) sends no tools key
        kwargs["tools"] = [{"type": "function", "name": t.name, "description": t.description,
                            "parameters": t.input_schema, "strict": True} for t in tools]
    resp = client.responses.create(**kwargs)
    raw = [_dump(i) for i in resp.output]
    content, refused = [], False
    for i in raw:
        if i.get("type") == "message":
            for part in i.get("content", []):
                if part.get("type") == "output_text":
                    content.append({"type": "text", "text": part.get("text", "")})
                elif part.get("type") == "refusal":
                    refused = True
                    content.append({"type": "text", "text": part.get("refusal", "")})
        elif i.get("type") == "function_call":
            try:
                args = json.loads(i.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = None
            content.append({"type": "tool_use", "id": i["call_id"], "name": i["name"], "input": args})
    reason = getattr(getattr(resp, "incomplete_details", None), "reason", None)
    if refused or reason == "content_filter":
        stop = "refusal"
    elif reason == "max_output_tokens":
        stop = "max_tokens"
    elif any(b["type"] == "tool_use" for b in content):
        stop = "tool_use"
    else:
        stop = "end_turn"
    u = getattr(resp, "usage", None)
    usage = None
    if u is not None:
        cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0
        usage = {"input_tokens": (u.input_tokens or 0) - cached, "output_tokens": u.output_tokens or 0,
                 "cache_read_input_tokens": cached, "cache_creation_input_tokens": 0}
    return content, stop, usage, raw


def _gemini_contents(messages) -> list:
    """The transcript as Gemini contents (JSON form). A tool result needs its call's name, kept from the calls."""
    names, out = {}, []
    for m in messages:
        c = m["content"]
        if m["role"] == "assistant":
            blocks = c if isinstance(c, list) else [{"type": "text", "text": c}]
            for b in blocks:
                if b.get("type") == "tool_use":
                    names[b["id"]] = b["name"]
            if GRAW in m:
                out.append(m[GRAW])
                continue
            parts = []
            for b in blocks:
                if b.get("type") == "text":
                    parts.append({"text": b["text"]})
                elif b.get("type") == "tool_use":
                    call = {"name": b["name"], "args": b["input"] or {}}
                    if not b["id"].startswith(GEN_ID):
                        call["id"] = b["id"]
                    parts.append({"function_call": call})
            out.append({"role": "model", "parts": parts})
        elif isinstance(c, str):
            out.append({"role": "user", "parts": [{"text": c}]})
        else:
            parts = []
            for b in c:
                if b.get("type") == "tool_result":
                    key = "error" if b.get("is_error") else "result"
                    fr = {"name": names.get(b["tool_use_id"], "unknown"), "response": {key: b["content"]}}
                    if not b["tool_use_id"].startswith(GEN_ID):
                        fr["id"] = b["tool_use_id"]
                    parts.append({"function_response": fr})
                elif b.get("type") == "text":
                    parts.append({"text": b["text"]})
            out.append({"role": "user", "parts": parts})
    return out


def _name(v) -> str:
    return str(getattr(v, "name", v) or "")


def _gemini_turn(client, model, system, messages, tools):
    from google.genai import types
    contents = [types.Content.model_validate_json(json.dumps(c)) for c in _gemini_contents(messages)]
    config = {"system_instruction": system, "max_output_tokens": GEMINI_MAX_TOKENS,
              "thinking_config": {"thinking_level": "high"}, "automatic_function_calling": {"disable": True}}
    if tools:                       # a tool-free call (the runner's lesson proposal) sends no tools key
        config["tools"] = [{"function_declarations": [
            {"name": t.name, "description": t.description, "parameters_json_schema": t.input_schema}
            for t in tools]}]
    resp = client.models.generate_content(model=model, contents=contents, config=config)
    cands = getattr(resp, "candidates", None) or []
    cand = cands[0] if cands else None
    raw = {"role": "model", "parts": []}
    if cand is not None and getattr(cand, "content", None) is not None:
        raw = cand.content.model_dump(mode="json", exclude_none=True)
        raw["role"] = "model"
    content = []
    for part in (getattr(getattr(cand, "content", None), "parts", None) or []):
        fc = getattr(part, "function_call", None)
        if fc is not None:
            content.append({"type": "tool_use", "id": fc.id or f"{GEN_ID}{uuid.uuid4().hex[:12]}", "name": fc.name,
                            "input": dict(fc.args) if fc.args is not None else {}})
        elif getattr(part, "text", None) and not getattr(part, "thought", False):
            content.append({"type": "text", "text": part.text})
    reason = _name(getattr(cand, "finish_reason", None)) if cand is not None else "BLOCKED"
    if reason in ("BLOCKED", "SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION", "SPII"):
        stop = "refusal"
    elif reason == "MAX_TOKENS":
        stop = "max_tokens"
    elif any(b["type"] == "tool_use" for b in content):
        stop = "tool_use"
    else:
        stop = "end_turn"
    u = getattr(resp, "usage_metadata", None)
    usage = None
    if u is not None:
        cached = getattr(u, "cached_content_token_count", 0) or 0
        usage = {"input_tokens": (getattr(u, "prompt_token_count", 0) or 0) - cached,
                 "output_tokens": (getattr(u, "candidates_token_count", 0) or 0)
                 + (getattr(u, "thoughts_token_count", 0) or 0),
                 "cache_read_input_tokens": cached, "cache_creation_input_tokens": 0}
    return content, stop, usage, raw


def _gemini_failure(e) -> str | None:
    try:
        from google.genai import errors
    except ImportError:
        return None
    if not isinstance(e, errors.APIError):
        return None
    msg = str(getattr(e, "message", "") or e)
    if getattr(e, "code", None) in (401, 403) or "API_KEY" in msg or "API key" in msg:
        return "Gemini API key missing or rejected: set GEMINI_API_KEY (user environment variable)"
    return f"Gemini API error {getattr(e, 'code', '?')}: {msg}"


def _turn_for(client):
    return _gemini_turn if _is_gemini(client) else _openai_turn if _is_openai(client) else _claude_turn


def _api_failure(e) -> str | None:
    if isinstance(e, anthropic.AuthenticationError):
        return "no Claude API credentials: run 'ant auth login' or set ANTHROPIC_API_KEY"
    if isinstance(e, anthropic.APIConnectionError):
        return "Claude API not reachable: check the internet connection"
    if isinstance(e, anthropic.APIStatusError):
        return f"Claude API error {e.status_code}: {e.message}"
    if isinstance(e, openai.AuthenticationError):
        return "OpenAI API key missing or rejected: set OPENAI_API_KEY (user environment variable)"
    if isinstance(e, openai.APIConnectionError):
        return "OpenAI API not reachable: check the internet connection"
    if isinstance(e, openai.APIStatusError):
        return f"OpenAI API error {e.status_code}: {e.message}"
    if isinstance(e, ConnectionError):
        return "the model's API is not reachable: check the internet connection"
    return _gemini_failure(e)


def _check(cancel) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def _loop(client, system, messages, tools, on_event, model, max_turns, cancel=None) -> AgentResult:
    all_tools = [t for t in tools if t.name not in ("finish_step", "ask_human")] + [FINISH, ASK]
    by_name = {t.name: t for t in all_tools}
    reminded = False
    turn = _turn_for(client)
    for _ in range(max_turns):
        try:
            content, stop, usage, raw = _wait(lambda: turn(client, model, system, messages, all_tools), cancel)
        except Cancelled:
            raise
        except Exception as e:
            why = _api_failure(e)
            if why is None:
                raise
            return AgentResult("failed", why, messages=messages)
        if usage is not None:
            on_event("usage", {**usage, "model": model, "cost_usd": llm.cost_usd(model, usage)})
        messages.append({"role": "assistant", "content": content})
        if raw is not None:
            messages[-1][GRAW if turn is _gemini_turn else RAW] = raw
        for b in content:
            if b.get("type") == "text" and b.get("text", "").strip():
                on_event("text", {"text": b["text"]})
        if stop == "refusal":
            return AgentResult("failed", "the model refused this request", messages=messages)
        if stop == "max_tokens":
            return AgentResult("failed", "the answer hit max_tokens before finishing", messages=messages)
        uses = [b for b in content if b.get("type") == "tool_use"]
        if not uses:
            if reminded:
                return AgentResult("failed", "the agent stopped without calling finish_step", messages=messages)
            reminded = True
            messages.append({"role": "user", "content": REMINDER})
            continue
        for b in uses:
            if b["name"] == "finish_step":
                return AgentResult("finished", (b["input"] or {}).get("summary", ""), messages=messages)
        for b in uses:
            if b["name"] == "ask_human":
                # Run every other call now; their results wait in the assistant message (a private key,
                # stripped before sending) and go back together with the human's answer.
                messages[-1]["_pending_results"] = [_run_tool(by_name, x, on_event, cancel) for x in uses
                                                    if x is not b]
                return AgentResult("asked", question=(b["input"] or {}).get("question", ""), messages=messages)
        messages.append({"role": "user", "content": [_run_tool(by_name, b, on_event, cancel) for b in uses]})
    return AgentResult("failed", f"stopped after {max_turns} turns without finishing", messages=messages)


def _run_tool(by_name, b, on_event, cancel=None) -> dict:
    _check(cancel)
    on_event("tool", {"name": b["name"], "input": b["input"]})
    t = by_name.get(b["name"])
    try:
        if t is None:
            raise KeyError(f"no tool named {b['name']}")
        if b["input"] is None:
            raise ValueError("the tool arguments were not valid JSON; call the tool again")
        out = _result_text(t.fn(b["input"]))
        on_event("tool_result", {"name": b["name"], "result": out[:2000]})
        return {"type": "tool_result", "tool_use_id": b["id"], "content": out}
    except Exception as e:  # tool errors go back to the model, not up
        on_event("tool_error", {"name": b["name"], "error": f"{type(e).__name__}: {e}"})
        return {"type": "tool_result", "tool_use_id": b["id"], "content": f"{type(e).__name__}: {e}",
                "is_error": True}


def model_for(client, role: str) -> str:
    """The pinned model for a role ("step" or "fix") on the client's provider."""
    return llm.model_for(role, provider_of(client))


def _default_model(client) -> str:
    return model_for(client, "step")


def complete_text(client, system: str, user: str, on_event: Callable[[str, dict], None] | None = None,
                  model: str | None = None, cancel=None) -> str:
    """One tool-free call on any provider; returns the answer's text and reports its usage."""
    model = model or _default_model(client)
    turn = _turn_for(client)
    content, _, usage, _ = _wait(lambda: turn(client, model, system, [{"role": "user", "content": user}], []),
                                 cancel)
    if usage is not None and on_event is not None:
        on_event("usage", {**usage, "model": model, "cost_usd": llm.cost_usd(model, usage)})
    return "".join(b.get("text", "") for b in content if b.get("type") == "text")


def run_agent(client, system: str, messages: list, tools: list[Tool], on_event: Callable[[str, dict], None],
              model: str | None = None, max_turns: int = 40, cancel=None) -> AgentResult:
    model = model or _default_model(client)
    return _loop(client, system, messages, tools, on_event, model, max_turns, cancel)


def resume_agent(client, system: str, messages: list, tools: list[Tool], answer: str,
                 on_event: Callable[[str, dict], None], model: str | None = None,
                 max_turns: int = 40, cancel=None) -> AgentResult:
    model = model or _default_model(client)
    last = messages[-1]["content"] if messages else []
    pending = [b for b in last if isinstance(b, dict) and b.get("type") == "tool_use" and b["name"] == "ask_human"]
    if messages[-1]["role"] != "assistant" or not pending:
        raise ValueError("no pending ask_human call to answer")
    earlier = messages[-1].pop("_pending_results", [])
    messages.append({"role": "user", "content": earlier + [{"type": "tool_result", "tool_use_id": pending[0]["id"],
                                                            "content": answer}]})
    return _loop(client, system, messages, tools, on_event, model, max_turns, cancel)
