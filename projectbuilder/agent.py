"""One agent run: a manual tool-use loop on the Claude Messages API or the OpenAI Responses API.

The step's tools run locally (AutoCAD, Revit, Python tools), so the loop runs here. Two tools are always
added: finish_step (ends the run) and ask_human (pauses it until the reviewer answers in the page).
The provider follows the client passed in (projectbuilder.llm builds it). The transcript is always kept in
Claude's message shape; the OpenAI adapter converts it per call and keeps OpenAI's raw output items
(reasoning included) under a private key so they are replayed exactly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

import anthropic
import openai

from . import llm

MODEL = llm.CLAUDE_MODEL
MAX_TOKENS = 64000
RAW = "_openai_output"        # private key: OpenAI output items of an assistant message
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
              "human reviewer: counts, decisions you made, anything assumed or skipped.",
              obj_schema(summary={"type": "string"}), lambda i: "ok")
ASK = Tool("ask_human", "Ask the human reviewer a judgment question you cannot answer from the drawing or the "
           "tools (north, drain direction, cladding, unclear layers, site location). The run pauses until "
           "they answer.", obj_schema(question={"type": "string"}), lambda i: "ok")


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


def _is_openai(client) -> bool:
    return isinstance(client, openai.OpenAI) or (hasattr(client, "responses") and not hasattr(client, "beta"))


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
    return None


def _loop(client, system, messages, tools, on_event, model, max_turns) -> AgentResult:
    all_tools = [t for t in tools if t.name not in ("finish_step", "ask_human")] + [FINISH, ASK]
    by_name = {t.name: t for t in all_tools}
    reminded = False
    turn = _openai_turn if _is_openai(client) else _claude_turn
    for _ in range(max_turns):
        try:
            content, stop, usage, raw = turn(client, model, system, messages, all_tools)
        except Exception as e:
            why = _api_failure(e)
            if why is None:
                raise
            return AgentResult("failed", why, messages=messages)
        if usage is not None:
            on_event("usage", {**usage, "model": model, "cost_usd": llm.cost_usd(model, usage)})
        messages.append({"role": "assistant", "content": content})
        if raw is not None:
            messages[-1][RAW] = raw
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
                messages[-1]["_pending_results"] = [_run_tool(by_name, x, on_event) for x in uses if x is not b]
                return AgentResult("asked", question=(b["input"] or {}).get("question", ""), messages=messages)
        messages.append({"role": "user", "content": [_run_tool(by_name, b, on_event) for b in uses]})
    return AgentResult("failed", f"stopped after {max_turns} turns without finishing", messages=messages)


def _run_tool(by_name, b, on_event) -> dict:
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
    return llm.model_for(role, "openai" if _is_openai(client) else "claude")


def _default_model(client) -> str:
    return model_for(client, "step")


def complete_text(client, system: str, user: str, on_event: Callable[[str, dict], None] | None = None,
                  model: str | None = None) -> str:
    """One tool-free call on either provider; returns the answer's text and reports its usage."""
    model = model or _default_model(client)
    turn = _openai_turn if _is_openai(client) else _claude_turn
    content, _, usage, _ = turn(client, model, system, [{"role": "user", "content": user}], [])
    if usage is not None and on_event is not None:
        on_event("usage", {**usage, "model": model, "cost_usd": llm.cost_usd(model, usage)})
    return "".join(b.get("text", "") for b in content if b.get("type") == "text")


def run_agent(client, system: str, messages: list, tools: list[Tool], on_event: Callable[[str, dict], None],
              model: str | None = None, max_turns: int = 40) -> AgentResult:
    model = model or _default_model(client)
    return _loop(client, system, messages, tools, on_event, model, max_turns)


def resume_agent(client, system: str, messages: list, tools: list[Tool], answer: str,
                 on_event: Callable[[str, dict], None], model: str | None = None,
                 max_turns: int = 40) -> AgentResult:
    model = model or _default_model(client)
    last = messages[-1]["content"] if messages else []
    pending = [b for b in last if isinstance(b, dict) and b.get("type") == "tool_use" and b["name"] == "ask_human"]
    if messages[-1]["role"] != "assistant" or not pending:
        raise ValueError("no pending ask_human call to answer")
    earlier = messages[-1].pop("_pending_results", [])
    messages.append({"role": "user", "content": earlier + [{"type": "tool_result", "tool_use_id": pending[0]["id"],
                                                            "content": answer}]})
    return _loop(client, system, messages, tools, on_event, model, max_turns)
