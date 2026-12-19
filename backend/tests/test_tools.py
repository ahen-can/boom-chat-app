"""The MCP client (agent/tools.py), against the real MCP server in Compose.

Credit-free: no model is involved. These tests speak the real protocol (streamable HTTP,
initialize, tools/list, tools/call) to the `mcp` container, so they also prove that the
server's guard and the read-only role sit behind every query the backend sends.
"""

import os

import pytest

from app.agent.loop import run_loop
from app.agent.tools import LOCAL_TOOL_SCHEMAS, McpTools, ToolCallError, ToolsUnavailable
from app.rules.verify import verify_playlist
from fakes import FakeModel, answer_reply, tool_reply
from test_verify import REAL_MAPPING, RULE, a_valid_playlist_from_the_data, picks

MCP_URL = os.environ.get("MCP_URL")
pytestmark = pytest.mark.skipif(not MCP_URL or not os.environ.get("READER_DSN_TEMPLATE"),
                                reason="needs the Compose mcp and db services")


def names(schemas):
    return [s["function"]["name"] for s in schemas]


async def test_the_four_mcp_tools_then_the_two_local_ones_in_a_fixed_order():
    async with McpTools.connect(MCP_URL) as tools:
        assert names(tools.schemas) == ["describe_table", "list_datasets", "list_tables", "run_query",
                                        "submit_answer", "ask_user_clarification"]
        for s in tools.schemas:
            assert s["type"] == "function"
            assert s["function"]["description"]
            assert s["function"]["parameters"]["type"] == "object"
        run_query = tools.schemas[3]["function"]["parameters"]
        assert set(run_query["required"]) == {"dataset", "sql"}


async def test_the_schema_list_is_identical_on_every_connection():
    # Byte-identical tool lists keep the start of every prompt cacheable (research R2).
    async with McpTools.connect(MCP_URL) as a:
        first = a.schemas
    async with McpTools.connect(MCP_URL) as b:
        assert b.schemas == first


def test_the_local_tools_follow_the_answer_schema():
    submit, ask = LOCAL_TOOL_SCHEMAS
    sp = submit["function"]["parameters"]
    assert submit["function"]["name"] == "submit_answer"
    assert set(sp["required"]) == {"headline", "kind"}
    assert sp["properties"]["kind"]["enum"] == ["recommendation", "comparison", "other"]
    for field in ("table", "selections", "field_mapping", "notes"):
        assert field in sp["properties"]
    mapping = sp["properties"]["field_mapping"]["properties"]
    for key in ("listeners_table", "listener_id_column", "listener_handle_column", "duration_unit"):
        assert key in mapping
    ap = ask["function"]["parameters"]
    assert ask["function"]["name"] == "ask_user_clarification"
    assert set(ap["required"]) == {"field", "question"}


async def test_run_query_returns_structured_rows():
    async with McpTools.connect(MCP_URL) as tools:
        result = await tools.call("run_query", {"dataset": "music", "sql": "SELECT count(*) AS n FROM tracks"})
    assert result["columns"] == ["n"]
    assert result["row_count"] == 1
    assert result["rows"][0][0] >= 1550


async def test_a_tool_that_returns_a_list_comes_back_as_a_list():
    async with McpTools.connect(MCP_URL) as tools:
        datasets = await tools.call("list_datasets", {})
    assert isinstance(datasets, list)
    assert any(d["name"] == "music" for d in datasets)


async def test_a_write_is_refused_by_the_guard_as_a_tool_error():
    async with McpTools.connect(MCP_URL) as tools:
        with pytest.raises(ToolCallError, match="only a single read-only SELECT is allowed"):
            await tools.call("run_query", {"dataset": "music", "sql": "UPDATE tracks SET length = 0"})
        # The session is still usable afterwards.
        ok = await tools.call("run_query", {"dataset": "music", "sql": "SELECT 1 AS one"})
        assert ok["rows"] == [[1]]


async def test_an_sql_error_carries_the_postgres_message():
    async with McpTools.connect(MCP_URL) as tools:
        with pytest.raises(ToolCallError, match="does not exist"):
            await tools.call("run_query", {"dataset": "music", "sql": "SELECT * FROM trakcs"})


async def test_an_unreachable_server_is_tools_unavailable():
    with pytest.raises(ToolsUnavailable):
        async with McpTools.connect("http://mcp:9/mcp", timeout=3):
            pass


async def test_the_rule_check_through_the_real_client():
    ids = await a_valid_playlist_from_the_data()
    async with McpTools.connect(MCP_URL) as tools:
        result = await verify_playlist(rule=RULE, field_mapping=REAL_MAPPING, selections=picks(*ids),
                                       dataset="music", tools=tools)
    assert result["passed"], result["violations"]


async def test_the_loop_with_the_real_tools_and_a_fake_model():
    model = FakeModel([tool_reply("run_query", {"dataset": "music", "sql": "SELECT count(*) AS n FROM tracks"}),
                       answer_reply("Counted.")])
    events = []

    async def emit(t, p):
        events.append((t, p))

    async def call_model(messages, schemas, step):
        return await model.complete(messages, schemas)

    async with McpTools.connect(MCP_URL) as tools:
        result = await run_loop(question="How many tracks?", system_prompt="test", dataset="music", rule=None,
                                call_model=call_model, tools=tools, tool_schemas=tools.schemas, emit=emit,
                                check_rule=verify_playlist)
    assert result.status == "succeeded"
    tool_msg = model.calls[1][-1]
    assert tool_msg["role"] == "tool" and '"row_count": 1' in tool_msg["content"]
    assert ("tool_call_finished", {"step": 1, "tool": "run_query", "ok": True, "summary": "1 rows"}) in events
