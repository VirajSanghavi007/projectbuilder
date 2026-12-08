"""A scripted stand-in for openai.OpenAI (Responses API) used by the ProjectBuilder tests."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace


class Item(SimpleNamespace):
    def model_dump(self, **_):
        return copy.deepcopy(self.__dict__)


def reasoning(id_="rs_1"):
    return Item(type="reasoning", id=id_, summary=[], encrypted_content="ENC")


def say(t):
    return Item(type="message", role="assistant", id="msg_1", status="completed",
                content=[{"type": "output_text", "text": t, "annotations": []}])


def refuse(t="I can't help with that."):
    return Item(type="message", role="assistant", id="msg_r", status="completed",
                content=[{"type": "refusal", "refusal": t}])


def call(name, args, call_id=None):
    call.n = getattr(call, "n", 0) + 1
    raw = args if isinstance(args, str) else json.dumps(args)
    return Item(type="function_call", id=f"fc_{call.n}", call_id=call_id or f"call_{call.n}", name=name,
                arguments=raw, status="completed")


def resp(*items, incomplete=None, cached=0):
    return SimpleNamespace(
        id="resp_1", status="incomplete" if incomplete else "completed", output=list(items),
        incomplete_details=SimpleNamespace(reason=incomplete) if incomplete else None,
        usage=SimpleNamespace(input_tokens=1000, output_tokens=50,
                              input_tokens_details=SimpleNamespace(cached_tokens=cached, cache_write_tokens=0),
                              output_tokens_details=SimpleNamespace(reasoning_tokens=10)))


class FakeOpenAI:
    """script: list of responses (or exceptions) served in order by responses.create."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.responses = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if not self.script:
            raise AssertionError("FakeOpenAI script exhausted")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item
