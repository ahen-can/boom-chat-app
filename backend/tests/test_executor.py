"""The executor runs the real agent loop (step 4g): MCP session, schema, prompts, loop,
outcome stored. Through the HTTP routes and the database, with FakeModel and FakeMcp.

Needs the Compose database: `docker compose run --rm backend pytest tests/test_executor.py`
"""

import os
import uuid

import psycopg
import pytest

from fakes import FakeMcp, FakeModel, answer_reply, tool_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

BODY = {"question": "How many tracks are there?", "dataset": "music", "rule": None, "origin": "api"}
MAPPING = {"tracks_table": "tracks", "track_id": "id", "artist": "artist_id", "duration": "length",
           "duration_unit": "ms", "plays_table": "plays", "plays_track": "track_id", "played_at": "played_at",
           "listener_column": "listener_id", "listeners_table": "listeners", "listener_id_column": "id",
           "listener_handle_column": "handle"}
PLAYLIST = {"headline": "A 29-minute playlist.", "kind": "recommendation",
            "selections": [{"id": "101", "label": "A - Song", "reason": "played last week"}],
            "field_mapping": MAPPING}


def key():
    return {"Idempotency-Key": str(uuid.uuid4())}


async def start(client, body=BODY):
    r = await client.post("/api/runs", json=body, headers=key())
    assert r.status_code == 202
    return r.json()["id"]


def types(run):
    return [e["type"] for e in run["events"]]


async def test_a_tool_call_then_an_answer_is_stored_with_its_trace(fresh_schema):
    model = FakeModel([tool_reply("run_query", {"dataset": "music", "sql": "SELECT count(*) FROM tracks"},
                                  note="Counting the tracks."),
                       answer_reply("There are 3 tracks.")])
    tools = FakeMcp()
    async with running_app(model, schema=fresh_schema, tools=tools) as (client, _):
        run = await wait_for_status(client, await start(client))
    assert run["status"] == "succeeded"
    assert run["answer"]["headline"] == "There are 3 tracks."
    assert run["model_calls"] == 2
    assert tools.opened == 1
    t = types(run)
    for expected in ("model_call_started", "model_note", "tool_call_started", "tool_call_finished",
                     "model_call_finished"):
        assert expected in t
    assert t.index("tool_call_started") < t.index("tool_call_finished") < len(t) - 1
    assert t[-1] == "status" and run["events"][-1]["payload"] == {"status": "succeeded"}


async def test_the_model_gets_the_schema_prompt_and_the_question(fresh_schema):
    model = FakeModel([answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        await wait_for_status(client, await start(client))
    system, user = model.calls[0][0], model.calls[0][1]
    assert system["role"] == "system" and "CREATE TABLE tracks" in system["content"]
    assert "PostgreSQL 16" in system["content"]
    assert user["role"] == "user" and user["content"].startswith("How many tracks are there?")


async def test_tokens_add_up_across_steps(fresh_schema):
    model = FakeModel([tool_reply("run_query", {"dataset": "music", "sql": "SELECT 1"}), answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run = await wait_for_status(client, await start(client))
    assert run["tokens"]["prompt"] == 200 and run["tokens"]["completion"] == 40  # 2 calls x (100, 20)


async def test_a_saved_question_with_a_passing_rule_check(fresh_schema):
    seen = []

    async def passes(**kwargs):
        seen.append(kwargs)
        return {"passed": True, "violations": [], "data": {"total_ms": 1_740_000}}
    model = FakeModel([tool_reply("submit_answer", PLAYLIST)])
    async with running_app(model, schema=fresh_schema, check_rule=passes) as (client, _):
        r = await client.post("/api/questions/1/runs", json={"origin": "web"}, headers=key())
        run = await wait_for_status(client, r.json()["id"])
    assert run["status"] == "succeeded"
    assert run["rule_check"]["passed"] is True and "checked_at" in run["rule_check"]
    assert seen[0]["rule"]["listener"] == "asha_commutes" and seen[0]["field_mapping"] == MAPPING
    user = model.calls[0][1]["content"]
    assert 'handle "asha_commutes"' in user  # the rule's numbers reached the model


async def test_a_failing_rule_check_is_stored_with_the_answer(fresh_schema):
    async def fails(**kwargs):
        return {"passed": False, "violations": ["total 31:10 is outside 28-30 min"], "data": {}}
    model = FakeModel([tool_reply("submit_answer", PLAYLIST)])
    async with running_app(model, schema=fresh_schema, check_rule=fails) as (client, _):
        r = await client.post("/api/questions/1/runs", json={"origin": "web"}, headers=key())
        run = await wait_for_status(client, r.json()["id"])
    assert run["status"] == "succeeded_rule_failed"
    assert run["answer"]["headline"] == PLAYLIST["headline"]
    assert run["rule_check"]["violations"] == ["total 31:10 is outside 28-30 min"]
    assert run["finished_at"] is not None


async def test_unreachable_tools_fail_the_run_before_any_model_call(fresh_schema):
    model = FakeModel([answer_reply()])
    async with running_app(model, schema=fresh_schema, tools=FakeMcp(unavailable=True)) as (client, _):
        run = await wait_for_status(client, await start(client))
    assert run["status"] == "failed"
    assert run["failure"]["type"] == "tools_unavailable"
    assert "nothing was billed" in run["failure"]["message"]
    assert model.started == 0 and run["model_calls"] == 0


async def test_a_schema_that_cannot_be_read_is_tools_unavailable(fresh_schema):
    def broken(args):
        raise RuntimeError("permission denied for table tracks")
    model = FakeModel([answer_reply()])
    async with running_app(model, schema=fresh_schema, tools=FakeMcp({"list_tables": broken})) as (client, _):
        run = await wait_for_status(client, await start(client))
    assert run["failure"]["type"] == "tools_unavailable"
    assert "permission denied" in run["failure"]["detail"]
    assert model.started == 0


async def test_the_step_cap_from_settings(fresh_schema):
    model = FakeModel(default=tool_reply("run_query", {"dataset": "music", "sql": "SELECT 1"}))
    async with running_app(model, schema=fresh_schema, max_steps=3) as (client, _):
        run = await wait_for_status(client, await start(client))
    assert run["status"] == "failed" and run["failure"]["type"] == "step_limit"
    assert run["model_calls"] == 3


async def test_a_clarification_pauses_the_run_and_frees_the_slot(fresh_schema):
    question = {"field": "tracks.length", "question": "Is tracks.length in seconds or milliseconds?"}
    model = FakeModel([tool_reply("ask_user_clarification", question)])
    async with running_app(model, schema=fresh_schema) as (client, app):
        run = await wait_for_status(client, await start(client), statuses={"needs_clarification"})
        assert app.state.ctx.gate.in_flight == 0
    assert "clarification_requested" in types(run)
    assert run["finished_at"] is None  # paused, not finished


async def test_the_conversation_is_stored_for_resuming(fresh_schema):
    model = FakeModel([tool_reply("run_query", {"dataset": "music", "sql": "SELECT 1"}), answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, app):
        run_id = await start(client)
        await wait_for_status(client, run_id)
        async with app.state.ctx.pool.connection() as conn:
            row = await (await conn.execute("SELECT messages FROM runs WHERE id = %s", (run_id,))).fetchone()
    roles = [m["role"] for m in row["messages"]]
    assert roles[:2] == ["system", "user"] and "tool" in roles


@pytest.mark.skipif("MCP_URL" not in os.environ, reason="needs the Compose mcp container")
async def test_the_production_path_with_the_real_mcp_server(fresh_schema):
    """No fakes except the model: the real MCP client, schema and tools, and the real rule
    check against ds_music. The model's playlist is wrong on purpose (an unknown track id),
    so the check must fail it."""
    sql = "SELECT count(*) AS n FROM tracks"
    bad = {**PLAYLIST, "selections": [{"id": "999999", "label": "Nobody - Nothing", "reason": "x"}]}
    model = FakeModel([tool_reply("run_query", {"dataset": "music", "sql": sql}), tool_reply("submit_answer", bad)])
    async with running_app(model, schema=fresh_schema, tools="real") as (client, _):
        r = await client.post("/api/questions/1/runs", json={"origin": "web"}, headers=key())
        run = await wait_for_status(client, r.json()["id"], timeout=30)
    assert "CREATE TABLE plays" in model.calls[0][0]["content"]
    finished = [e["payload"] for e in run["events"] if e["type"] == "tool_call_finished"]
    assert finished[0]["ok"] is True
    # The real count went back to the model. Read it live: the demo batch adds 6 tracks (1,550 -> 1,556).
    async with await psycopg.AsyncConnection.connect(os.environ["READER_DSN_TEMPLATE"].format(db="ds_music")) as conn:
        tracks = (await (await conn.execute("SELECT count(*) FROM tracks")).fetchone())[0]
    assert f"[[{tracks}]]" in model.calls[1][-1]["content"]
    assert run["status"] == "succeeded_rule_failed"
    assert any("999999" in v for v in run["rule_check"]["violations"])
