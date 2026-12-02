from __future__ import annotations

import pytest

from people_ops import db


def pytest_addoption(parser):
    parser.addoption("--live", action="store_true", default=False,
                     help="run smoke tests against a local Ollama server")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--live"):
        return
    skip = pytest.mark.skip(reason="needs --live and a running Ollama with qwen2.5:3b")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    db.init_db(path)
    return path


class ScriptedClient:
    """Fake Ollama client that replays a list of assistant messages and counts calls."""

    def __init__(self, *responses: dict):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []

    def chat(self, messages, tools):
        self.calls.append(list(messages))
        if not self.responses:
            return {"content": "I'm done."}
        return self.responses.pop(0)

    @property
    def call_count(self) -> int:
        return len(self.calls)


def tool_call(name: str, **arguments) -> dict:
    return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": arguments}}]}


def text(content: str) -> dict:
    return {"content": content}
