"""The MCP client: the backend's only way to the datasets.

The model never touches the database. It asks for a tool in its reply; the loop calls
`tools.call(name, arguments)` here; this sends a `tools/call` request to the MCP server
(the `mcp` container), which runs the query as the read-only `reader` role behind its
SQL guard.

Protocol (MCP over streamable HTTP, SDK 2.x): each JSON-RPC message is an HTTP POST to
MCP_URL. A session starts with `initialize` (agree on the protocol version), then
`tools/list` (names, descriptions, input schemas), then any number of `tools/call`.

One session per run: opened before the run's first model call and closed when the run
ends. If it can't be opened, the run fails with `tools_unavailable` before any model call,
so nothing is billed (D43).

`schemas` is what the model is offered: the MCP tools converted to the Chat Completions
tool format, sorted by name, then the two local tools. The list is identical on every
run, so the start of every prompt stays byte-stable and cacheable (research R2).
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, AsyncIterator

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent, Tool

log = logging.getLogger(__name__)


class ToolsUnavailable(Exception):
    """The MCP server couldn't be reached or the session couldn't start."""


class ToolCallError(Exception):
    """A tool ran and reported an error (a refused query, an SQL error, a timeout). The loop
    sends the message back to the model, which can correct itself."""


# ---------------------------------------------------------------- local tools (contracts/answer-schema.md)

_FIELD_MAPPING = {
    "type": "object",
    "description": ("Which table and column holds each thing the rule check needs. Names only: "
                    "the check reads the values itself."),
    "properties": {
        "tracks_table": {"type": "string"}, "track_id": {"type": "string"},
        "artist": {"type": "string", "description": "column in tracks_table identifying the artist"},
        "duration": {"type": "string", "description": "column in tracks_table holding the length"},
        "duration_unit": {"type": "string", "enum": ["ms", "s", "min"]},
        "plays_table": {"type": "string"}, "plays_track": {"type": "string"},
        "played_at": {"type": "string"}, "listener_column": {"type": "string"},
        "listener_value": {"type": "string", "description": "optional: the listener id you used"},
        "listeners_table": {"type": "string"}, "listener_id_column": {"type": "string"},
        "listener_handle_column": {"type": "string", "description": "column holding the listener's handle"},
    },
}

SUBMIT_ANSWER = {
    "type": "function",
    "function": {
        "name": "submit_answer",
        "description": ("Submit the final answer and end the run. The headline states the result first, "
                        "in one or two sentences, with units."),
        "parameters": {
            "type": "object",
            "properties": {
                "headline": {"type": "string", "description": "the answer in one or two sentences, stated first"},
                "kind": {"type": "string", "enum": ["recommendation", "comparison", "other"]},
                "table": {
                    "type": "object", "description": "required when kind is comparison",
                    "properties": {
                        "columns": {"type": "array", "items": {
                            "type": "object", "properties": {"label": {"type": "string"}, "unit": {"type": "string"}},
                            "required": ["label"]}},
                        "rows": {"type": "array", "items": {"type": "array"}},
                    },
                    "required": ["columns", "rows"],
                },
                "selections": {
                    "type": "array", "description": "required when kind is recommendation",
                    "items": {"type": "object", "properties": {
                        "id": {"type": "string", "description": "the id as returned by a tool"},
                        "label": {"type": "string"}, "reason": {"type": "string"},
                        "values": {"type": "object"}}, "required": ["id", "reason"]},
                },
                "field_mapping": _FIELD_MAPPING,
                "notes": {"type": "string", "description": "optional caveats, e.g. no valid answer exists and why"},
                "standalone_question": {"type": "string", "description": (
                    "only for a follow-up question: the question rewritten so it makes sense without "
                    "the earlier turns")},
            },
            "required": ["headline", "kind"],
        },
    },
}

ASK_USER_CLARIFICATION = {
    "type": "function",
    "function": {
        "name": "ask_user_clarification",
        "description": ("Ask the user about a field whose meaning is unclear (for example its unit) "
                        "instead of guessing. The run pauses until they answer."),
        "parameters": {
            "type": "object",
            "properties": {
                "field": {"type": "string", "description": "table.column, as listed by the tools"},
                "question": {"type": "string"},
                "options": {"type": "array", "items": {"type": "string"}},
                "why": {"type": "string"},
            },
            "required": ["field", "question"],
        },
    },
}

LOCAL_TOOL_SCHEMAS = [SUBMIT_ANSWER, ASK_USER_CLARIFICATION]


def to_model_tool(tool: Tool) -> dict[str, Any]:
    """MCP's {name, description, input_schema} -> Chat Completions' {"type": "function", ...}."""
    return {"type": "function", "function": {
        "name": tool.name,
        "description": tool.description or tool.title or tool.name,
        "parameters": tool.input_schema,
    }}


def _first_error(e: BaseException) -> str:
    """The MCP client raises exception groups; report the innermost real error."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


def _text(result: CallToolResult) -> str:
    return "\n".join(c.text for c in result.content if isinstance(c, TextContent)).strip()


class McpTools:
    def __init__(self, session: ClientSession, tools: list[Tool], timeout: float):
        self._session = session
        self._timeout = timeout
        self._tools = {t.name: t for t in tools}
        self.schemas = [to_model_tool(t) for t in sorted(tools, key=lambda t: t.name)] + LOCAL_TOOL_SCHEMAS

    @classmethod
    @asynccontextmanager
    async def connect(cls, url: str, *, timeout: float = 15.0) -> AsyncIterator["McpTools"]:
        stack = AsyncExitStack()
        try:
            async with asyncio.timeout(timeout):
                read, write, *_ = await stack.enter_async_context(streamable_http_client(url))
                session = await stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                listed = await session.list_tools()
        except BaseException as e:
            try:
                await stack.aclose()
            except BaseException:
                pass
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            raise ToolsUnavailable(f"the MCP server at {url} could not be reached ({_first_error(e)})") from None
        try:
            yield cls(session, listed.tools, timeout)
        finally:
            try:
                await stack.aclose()
            except BaseException as e:  # closing a finished session must not hide the run's outcome
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    raise
                if not isinstance(e, asyncio.CancelledError):  # a run cancelled at shutdown (D59) is expected
                    log.warning("closing the MCP session failed: %s", _first_error(e))

    async def call(self, name: str, arguments: dict[str, Any]) -> Any:
        if name not in self._tools:
            raise ToolCallError(f"unknown tool {name!r}")
        try:
            result = await self._session.call_tool(name, arguments, read_timeout_seconds=self._timeout)
        except Exception as e:
            raise ToolCallError(f"the {name} call did not complete ({_first_error(e)})") from None
        if not isinstance(result, CallToolResult):
            raise ToolCallError(f"the {name} call returned an unexpected result ({type(result).__name__})")
        if result.is_error:
            raise ToolCallError(_text(result) or f"{name} failed")
        data = result.structured_content
        if data is None:
            text = _text(result)
            try:
                return json.loads(text)
            except ValueError:
                return text
        # A tool that returns a list (list_datasets, list_tables) has its value wrapped as
        # {"result": [...]}, because MCP output schemas must be objects. The server's output
        # schema says so: its only property is a required "result". Tools that return a dict
        # (run_query, describe_table) declare no properties, so they are never unwrapped.
        schema = self._tools[name].output_schema or {}
        wrapped = set(schema.get("properties", {})) == {"result"} and schema.get("required") == ["result"]
        if wrapped and isinstance(data, dict) and set(data) == {"result"}:
            return data["result"]
        return data
