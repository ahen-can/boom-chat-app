"""Test stand-ins: a fake model and fake tools. No network, no credits.

FakeModel has the same `complete(messages, tools)` method as SarvamModel, so the agent
loop, the retry code and the limiter can't tell them apart. Instead of asking Sarvam, it
returns replies the test wrote in advance (a "script").

It can also HOLD calls open: each call then waits until the test says `release()`. That
lets a test freeze the system mid-call, look at it ("are exactly 2 calls in flight? are
the other 3 runs queued and visible?"), then let calls finish one at a time. This is what
the brief's limit test asks for: "use a fake model to hold two calls open".

It counts as it goes:
  in_flight  calls currently inside complete()
  peak       the most that were ever inside at the same moment
  started    calls that have begun;  finished  calls that have ended
  calls      the messages each call received (to check what the loop sent)
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
from collections import deque
from typing import Any, Callable, Union

from app.agent.model import ModelError, ModelReply, ToolCall, Usage

ScriptItem = Union[ModelReply, ModelError, Callable[[list, list], ModelReply]]
_ids = itertools.count(1)


# ---------------------------------------------------------------- reply builders


def text_reply(content: str) -> ModelReply:
    """The model just writes text (no tool call)."""
    return ModelReply(content=content, finish_reason="stop", usage=Usage(prompt_tokens=100, completion_tokens=10))


def tool_reply(name: str, arguments: dict[str, Any] | None = None, *, note: str = "") -> ModelReply:
    """The model asks for one tool call, optionally with a line of narration."""
    call = ToolCall(id=f"call-{next(_ids)}", name=name, arguments=json.dumps(arguments or {}))
    return ModelReply(
        content=note or None, tool_calls=[call], finish_reason="tool_calls",
        usage=Usage(prompt_tokens=100, completion_tokens=20),
    )


def answer_reply(headline: str = "Done.") -> ModelReply:
    """The model ends the run by calling submit_answer (contracts/answer-schema.md)."""
    return tool_reply("submit_answer", {"headline": headline, "kind": "other"})


# ---------------------------------------------------------------- the fake model


class FakeModel:
    def __init__(self, script: list[ScriptItem] | None = None, *, default: ScriptItem | None = None,
                 hold: bool = False):
        self.script: deque[ScriptItem] = deque(script or [])
        self.default = default  # returned once the script is used up (handy when many runs share one fake)
        self.hold = hold
        self.calls: list[list[dict[str, Any]]] = []
        self.in_flight = 0
        self.peak = 0
        self.started = 0
        self.finished = 0
        self._held: deque[asyncio.Event] = deque()

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelReply:
        self.calls.append(copy.deepcopy(messages))
        self.started += 1
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            if self.hold:
                gate = asyncio.Event()
                self._held.append(gate)
                await gate.wait()  # frozen here until the test calls release()
            item = self.script.popleft() if self.script else self.default
            if item is None:
                raise AssertionError("FakeModel: the script ran out of replies")
            if callable(item) and not isinstance(item, (ModelReply, ModelError)):
                item = item(messages, tools)
            if isinstance(item, ModelError):
                raise item
            return item
        finally:
            self.in_flight -= 1
            self.finished += 1

    # -------- controls for the test

    @property
    def held(self) -> int:
        """Calls currently frozen, waiting for release()."""
        return len(self._held)

    def release(self, n: int = 1) -> None:
        """Let the n oldest frozen calls finish."""
        for _ in range(n):
            self._held.popleft().set()

    def release_all(self) -> None:
        while self._held:
            self._held.popleft().set()

    async def wait_until(self, condition: Callable[[], bool], timeout: float = 2.0) -> None:
        """Wait (briefly) until `condition()` is true, e.g. lambda: model.held == 2."""
        deadline = asyncio.get_running_loop().time() + timeout
        while not condition():
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(
                    f"timed out: held={self.held} in_flight={self.in_flight} started={self.started}"
                )
            await asyncio.sleep(0.005)


# ---------------------------------------------------------------- fake tools


class FakeTools:
    """Canned tool results instead of the MCP server. `results` maps a tool name to a
    result (dict/list) or to a function of the arguments. Records every call."""

    def __init__(self, results: dict[str, Any] | None = None):
        self.results = results or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        if name not in self.results:
            raise KeyError(f"FakeTools has no result for {name!r}")
        result = self.results[name]
        return result(arguments) if callable(result) else result


# ---------------------------------------------------------------- a fake MCP session

FAKE_TABLES = [{"table": "tracks", "row_count": 3, "columns": [{"name": "id", "type": "integer"},
                                                                {"name": "length", "type": "integer"}]}]
FAKE_TRACKS = {"table": "tracks", "row_count": 3, "foreign_keys": [],
               "columns": [{"name": "id", "type": "integer", "nullable": False, "samples": [1, 2, 3]},
                           {"name": "length", "type": "integer", "nullable": False, "samples": [245000]}]}
RUN_QUERY_SCHEMA = {"type": "function", "function": {
    "name": "run_query", "description": "Run one read-only SELECT.",
    "parameters": {"type": "object", "properties": {"dataset": {"type": "string"}, "sql": {"type": "string"}},
                   "required": ["dataset", "sql"]}}}


class FakeMcp(FakeTools):
    """Stands in for McpTools: a fixed one-table schema, run_query plus the local tools,
    and whatever extra results the test gives. `factory()` is what the executor calls to
    open a session; `opened` counts how often it did."""

    def __init__(self, results: dict[str, Any] | None = None, *, unavailable: bool = False):
        from app.agent.tools import LOCAL_TOOL_SCHEMAS
        super().__init__({"list_datasets": [{"name": "music", "database": "ds_music", "title": None}],
                          "list_tables": FAKE_TABLES, "describe_table": FAKE_TRACKS,
                          "run_query": {"columns": ["n"], "rows": [[3]], "row_count": 1, "truncated": False},
                          **(results or {})})
        self.schemas = [RUN_QUERY_SCHEMA, *LOCAL_TOOL_SCHEMAS]
        self.unavailable = unavailable
        self.opened = 0

    def factory(self):
        from contextlib import asynccontextmanager
        from app.agent.tools import ToolsUnavailable

        @asynccontextmanager
        async def connect():
            if self.unavailable:
                raise ToolsUnavailable("the MCP server at http://mcp:9/mcp could not be reached (ConnectError)")
            self.opened += 1
            yield self
        return connect
