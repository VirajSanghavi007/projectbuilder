"""One agent run: a manual tool-use loop on the Claude Messages API.

The step's tools run locally (AutoCAD, Revit, Python tools), so the loop runs here. Two tools are always
added: finish_step (ends the run) and ask_human (pauses it until the reviewer answers in the page).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

import anthropic

MODEL = "claude-opus-5-5"
MAX_TOKENS = 64000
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
                  messages=clean, tools=[t.to_api() for t in tools], thinking={"type": "adaptive"},
                  output_config={"effort": "high"}, cache_control={"type": "ephemeral"},
                  betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    with client.beta.messages.stream(**kwargs) as stream:
        return stream.get_final_message()


def _loop(client, system, messages, tools, on_event, model, max_turns) -> AgentResult:
    all_tools = [t for t in tools if t.name not in ("finish_step", "ask_human")] + [FINISH, ASK]
    by_name = {t.name: t for t in all_tools}
    reminded = False
    for _ in range(max_turns):
        try:
            resp = _call(client, model, system, messages, all_tools)
        except anthropic.AuthenticationError:
            return AgentResult("failed", "no Claude API credentials: run 'ant auth login' or set ANTHROPIC_API_KEY",
                               messages=messages)
        except anthropic.APIConnectionError:
            return AgentResult("failed", "Claude API not reachable: check the internet connection", messages=messages)
        except anthropic.APIStatusError as e:
            return AgentResult("failed", f"Claude API error {e.status_code}: {e.message}", messages=messages)
        u = getattr(resp, "usage", None)
        if u is not None:
            on_event("usage", {k: getattr(u, k, 0) or 0 for k in
                               ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                "cache_creation_input_tokens")})
        content = [_dump(b) for b in resp.content]
        messages.append({"role": "assistant", "content": content})
        for b in content:
            if b.get("type") == "text" and b.get("text", "").strip():
                on_event("text", {"text": b["text"]})
        if resp.stop_reason == "refusal":
            return AgentResult("failed", "the model refused this request", messages=messages)
        if resp.stop_reason == "max_tokens":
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
                return AgentResult("finished", b["input"].get("summary", ""), messages=messages)
        for b in uses:
            if b["name"] == "ask_human":
                # Run every other call now; their results wait in the assistant message (a private key,
                # stripped before sending) and go back together with the human's answer.
                messages[-1]["_pending_results"] = [_run_tool(by_name, x, on_event) for x in uses if x is not b]
                return AgentResult("asked", question=b["input"].get("question", ""), messages=messages)
        messages.append({"role": "user", "content": [_run_tool(by_name, b, on_event) for b in uses]})
    return AgentResult("failed", f"stopped after {max_turns} turns without finishing", messages=messages)


def _run_tool(by_name, b, on_event) -> dict:
    on_event("tool", {"name": b["name"], "input": b["input"]})
    t = by_name.get(b["name"])
    try:
        if t is None:
            raise KeyError(f"no tool named {b['name']}")
        out = _result_text(t.fn(b["input"]))
        on_event("tool_result", {"name": b["name"], "result": out[:2000]})
        return {"type": "tool_result", "tool_use_id": b["id"], "content": out}
    except Exception as e:  # tool errors go back to the model, not up
        on_event("tool_error", {"name": b["name"], "error": f"{type(e).__name__}: {e}"})
        return {"type": "tool_result", "tool_use_id": b["id"], "content": f"{type(e).__name__}: {e}",
                "is_error": True}


def run_agent(client, system: str, messages: list, tools: list[Tool], on_event: Callable[[str, dict], None],
              model: str = MODEL, max_turns: int = 40) -> AgentResult:
    return _loop(client, system, messages, tools, on_event, model, max_turns)


def resume_agent(client, system: str, messages: list, tools: list[Tool], answer: str,
                 on_event: Callable[[str, dict], None], model: str = MODEL, max_turns: int = 40) -> AgentResult:
    last = messages[-1]["content"] if messages else []
    pending = [b for b in last if isinstance(b, dict) and b.get("type") == "tool_use" and b["name"] == "ask_human"]
    if messages[-1]["role"] != "assistant" or not pending:
        raise ValueError("no pending ask_human call to answer")
    earlier = messages[-1].pop("_pending_results", [])
    messages.append({"role": "user", "content": earlier + [{"type": "tool_result", "tool_use_id": pending[0]["id"],
                                                            "content": answer}]})
    return _loop(client, system, messages, tools, on_event, model, max_turns)
