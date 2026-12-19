"""Clarification (T041, user story 4): the model asks what a column means, the run pauses
without holding a model slot, the user's answer is stored for the dataset and resumes that
same run, and later runs get the answer instead of asking again.

FakeModel and FakeMcp (whose one table has an integer `tracks.length`, which the flag rules
catch). Needs the Compose database: `docker compose run --rm backend pytest tests/test_clarification.py`
"""

import asyncio
import os
import uuid

import pytest

from app.agent.model import ModelReply, ToolCall, Usage
from fakes import FakeModel, answer_reply, tool_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

ASK = {"field": "tracks.length", "question": "Is tracks.length in seconds or milliseconds?",
       "options": ["seconds", "milliseconds"], "why": "Needed to total the playlist."}
PAUSED = ("needs_clarification", "failed", "succeeded")
QUERY = tool_reply("run_query", {"dataset": "music", "sql": "SELECT count(*) FROM tracks"})


def ask_reply():
    return tool_reply("ask_user_clarification", ASK)


def ask_then_query_reply():
    """One reply with two tool calls: the clarification, then a query the loop never ran."""
    return ModelReply(content=None, finish_reason="tool_calls", usage=Usage(100, 20), tool_calls=[
        ToolCall(id=f"ask-{uuid.uuid4().hex[:6]}", name="ask_user_clarification",
                 arguments='{"field": "tracks.length", "question": "Seconds or milliseconds?"}'),
        ToolCall(id=f"q-{uuid.uuid4().hex[:6]}", name="run_query",
                 arguments='{"dataset": "music", "sql": "SELECT 1"}')])


async def start(client, question="How long are the tracks?"):
    r = await client.post("/api/runs", json={"question": question, "dataset": "music", "origin": "web"},
                          headers={"Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 202, r.text
    return r.json()["id"]


async def answer(client, run_id, meaning="milliseconds", field="tracks.length"):
    return await client.post(f"/api/runs/{run_id}/clarifications", json={"field": field, "meaning": meaning})


def unanswered_tool_calls(messages):
    """Tool-call ids the conversation never answered (the API may reject such a conversation)."""
    asked = [c["id"] for m in messages if m.get("role") == "assistant" for c in m.get("tool_calls") or []]
    answered = {m["tool_call_id"] for m in messages if m.get("role") == "tool"}
    return [i for i in asked if i not in answered]


# ------------------------------------------------------------------ pausing


async def test_asking_pauses_the_run_without_holding_a_model_slot(fresh_schema):
    model = FakeModel([ask_reply(), answer_reply("Other run done.")])
    async with running_app(model, schema=fresh_schema, max_model_calls=1) as (client, app):
        paused = await wait_for_status(client, await start(client), PAUSED)
        assert paused["status"] == "needs_clarification"
        assert paused["finished_at"] is None
        asked = [e["payload"] for e in paused["events"] if e["type"] == "clarification_requested"]
        assert asked == [ASK]
        assert app.state.ctx.gate.in_flight == 0
        # With a limit of 1, another run still gets the only slot.
        other = await wait_for_status(client, await start(client, "Another question"))
    assert other["status"] == "succeeded"


# ------------------------------------------------------------------ answering


async def test_the_answer_is_stored_and_resumes_the_same_run(fresh_schema):
    model = FakeModel([ask_reply(), QUERY, answer_reply("The tracks total 12 minutes.")])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        await wait_for_status(client, run_id, PAUSED)
        r = await answer(client, run_id)
        assert r.status_code == 202, r.text
        assert r.json()["status"] == "queued"
        done = await wait_for_status(client, run_id)
        datasets = (await client.get("/api/datasets")).json()
    assert done["status"] == "succeeded" and done["answer"]["headline"] == "The tracks total 12 minutes."
    types = [e["type"] for e in done["events"]]
    assert types.index("clarification_requested") < types.index("clarification_answered") < types.index("tool_call_started")
    answered = next(e["payload"] for e in done["events"] if e["type"] == "clarification_answered")
    assert answered == {"field": "tracks.length", "meaning": "milliseconds"}
    # The resumed call continued the same conversation, with the answer as the tool's reply.
    resumed = model.calls[1]
    assert resumed[:2] == model.calls[0][:2]  # same system prompt and question
    assert "milliseconds" in resumed[-1]["content"] and resumed[-1]["role"] == "tool"
    music = next(d for d in datasets if d["name"] == "music")
    assert music["clarifications"] == [{"field": "tracks.length", "meaning": "milliseconds",
                                        "answered_at": music["clarifications"][0]["answered_at"]}]


async def test_every_tool_call_of_the_paused_reply_gets_a_reply_before_resuming(fresh_schema):
    model = FakeModel([ask_then_query_reply(), answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        await wait_for_status(client, run_id, PAUSED)
        await answer(client, run_id)
        done = await wait_for_status(client, run_id)
    assert done["status"] == "succeeded"
    assert unanswered_tool_calls(model.calls[1]) == []
    skipped = [m for m in model.calls[1] if m.get("role") == "tool" and m["tool_call_id"].startswith("q-")]
    assert len(skipped) == 1 and "not run" in skipped[0]["content"].lower()


async def test_later_runs_get_the_answer_in_their_prompt(fresh_schema):
    model = FakeModel([ask_reply(), answer_reply(), answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = await start(client)
        await wait_for_status(client, first, PAUSED)
        await answer(client, first)
        await wait_for_status(client, first)
        before = len(model.calls)
        await wait_for_status(client, await start(client, "Again"))
    system = model.calls[before][0]["content"]
    assert "# Possibly ambiguous" in system
    assert "tracks.length means: milliseconds" in system


async def test_the_flags_reach_the_prompt_and_the_datasets_list(fresh_schema):
    model = FakeModel([answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        await wait_for_status(client, await start(client))
        datasets = (await client.get("/api/datasets")).json()
    system = model.calls[0][0]["content"]
    assert "## Units: ask before using" in system and "- tracks.length:" in system
    music = next(d for d in datasets if d["name"] == "music")
    assert [f["field"] for f in music["ambiguous_fields"]] == ["tracks.length"]
    assert music["clarifications"] == []


async def test_the_stored_unit_overrides_the_models_unit_in_the_rule_check(fresh_schema):
    seen = []

    async def check(**kwargs):
        seen.append(kwargs["field_mapping"])
        return {"passed": True, "violations": [], "data": {}}

    mapping = {"tracks_table": "tracks", "duration": "length", "duration_unit": "ms"}
    playlist = tool_reply("submit_answer", {"headline": "A playlist.", "kind": "recommendation", "field_mapping": mapping,
                                            "selections": [{"id": "1", "reason": "played"}]})
    model = FakeModel([ask_reply(), playlist])
    async with running_app(model, schema=fresh_schema, check_rule=check) as (client, _):
        r = await client.post("/api/questions/1/runs", json={"origin": "web"},
                              headers={"Idempotency-Key": str(uuid.uuid4())})
        run_id = r.json()["id"]
        await wait_for_status(client, run_id, PAUSED)
        await answer(client, run_id, meaning="seconds")
        done = await wait_for_status(client, run_id)
    assert done["status"] == "succeeded"
    assert seen[-1]["duration_unit"] == "s"  # the user's answer, not the model's "ms"


async def test_a_resumed_run_gets_a_fresh_correction_allowance(fresh_schema):
    no_tool = ModelReply(content="Thinking out loud.", finish_reason="stop", usage=Usage(100, 20))
    model = FakeModel([no_tool, ask_reply(), no_tool, answer_reply("Done after all.")])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        await wait_for_status(client, run_id, PAUSED)
        await answer(client, run_id)
        done = await wait_for_status(client, run_id)
    assert done["status"] == "succeeded", done.get("failure")


# ------------------------------------------------------------------ refusals


async def test_answering_a_run_that_is_not_waiting_is_a_409(fresh_schema):
    model = FakeModel([answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        await wait_for_status(client, run_id)
        r = await answer(client, run_id)
        missing = await answer(client, str(uuid.uuid4()))
    assert r.status_code == 409 and r.json()["error"] == "not_waiting_for_clarification"
    assert missing.status_code == 404 and missing.json()["error"] == "run_not_found"


async def test_two_answers_at_once_resume_the_run_once(fresh_schema):
    model = FakeModel([ask_reply(), answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        await wait_for_status(client, run_id, PAUSED)
        a, b = await asyncio.gather(answer(client, run_id), answer(client, run_id))
        done = await wait_for_status(client, run_id)
    assert sorted([a.status_code, b.status_code]) == [202, 409]
    assert done["status"] == "succeeded"
    assert sum(e["type"] == "clarification_answered" for e in done["events"]) == 1


@pytest.mark.parametrize("body, words", [
    ({"field": "tracks.length", "meaning": "  "}, "meaning"),
    ({"field": "tracks.id", "meaning": "milliseconds"}, "tracks.length"),  # not the field asked about
])
async def test_a_bad_answer_is_a_422_and_the_run_stays_paused(fresh_schema, body, words):
    model = FakeModel([ask_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        await wait_for_status(client, run_id, PAUSED)
        r = await client.post(f"/api/runs/{run_id}/clarifications", json=body)
        still = (await client.get(f"/api/runs/{run_id}")).json()
    assert r.status_code == 422, r.text
    assert words in r.text
    assert still["status"] == "needs_clarification"
