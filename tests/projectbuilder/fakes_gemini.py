"""A scripted stand-in for google.genai.Client (models.generate_content) built from the SDK's real types."""

from __future__ import annotations

import copy
from types import SimpleNamespace

from google.genai import types

SIG = b"\x00\x01signature\xff"     # bytes on purpose: the replay must survive a JSON round trip


def say(t, thought=False):
    return types.Part(text=t, thought=thought or None)


def call(name, args, id_=None, sig=True):
    return types.Part(function_call=types.FunctionCall(name=name, args=args, id=id_),
                      thought_signature=SIG if sig else None)


def resp(*parts, finish="STOP", cached=0, blocked=False):
    usage = types.GenerateContentResponseUsageMetadata(prompt_token_count=1000, cached_content_token_count=cached,
                                                       candidates_token_count=40, thoughts_token_count=10)
    if blocked:
        return types.GenerateContentResponse(candidates=[], usage_metadata=usage)
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)), finish_reason=finish)],
        usage_metadata=usage)


class FakeGemini:
    """script: responses (or exceptions, or callables(kwargs) -> response) served in order."""
    pb_provider = "gemini"

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.models = SimpleNamespace(generate_content=self._generate, get=lambda model: SimpleNamespace(name=model))

    def _generate(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if not self.script:
            raise AssertionError("FakeGemini script exhausted")
        item = self.script.pop(0)
        if callable(item) and not isinstance(item, BaseException):
            item = item(kwargs)
        if isinstance(item, BaseException):
            raise item
        return item
