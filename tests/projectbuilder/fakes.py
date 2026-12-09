"""A scripted stand-in for anthropic.Anthropic used by the ProjectBuilder tests."""

from __future__ import annotations

from types import SimpleNamespace


class Block(SimpleNamespace):
    def model_dump(self, **_):
        return {k: v for k, v in self.__dict__.items()}


def text(t):
    return Block(type="text", text=t)


def tool(name, input_, id_=None):
    tool.n = getattr(tool, "n", 0) + 1
    return Block(type="tool_use", id=id_ or f"tu_{tool.n}", name=name, input=input_)


def msg(*blocks, stop=None):
    stop = stop or ("tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn")
    return SimpleNamespace(content=list(blocks), stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=100, output_tokens=20,
                                                 cache_read_input_tokens=0, cache_creation_input_tokens=0))


class _Stream:
    def __init__(self, item):
        self.item = item

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        if isinstance(self.item, BaseException):
            raise self.item
        return self.item


class FakeClient:
    """script: list of messages (or exceptions, or callables(kwargs) -> message) served in order."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs):
        import copy
        self.calls.append(copy.deepcopy(kwargs))
        if not self.script:
            raise AssertionError("FakeClient script exhausted")
        item = self.script.pop(0)
        if callable(item) and not isinstance(item, BaseException):
            item = item(kwargs)
        return _Stream(item)


def local_client(app, **kw):
    """A TestClient that talks to the app as the browser does: Host 127.0.0.1:8765 (the server refuses other
    host names, see server.local_only)."""
    from fastapi.testclient import TestClient
    return TestClient(app, base_url="http://127.0.0.1:8765", **kw)
