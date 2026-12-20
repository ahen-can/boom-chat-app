"""Follow-up questions: conversations and turns (D62, step A: the data and the API).

A conversation is a thread of runs on one dataset. Each turn is an ordinary run, so
retries, the model-call limit, the live trace and restarts work as before.

  POST /api/runs without conversation_id    starts a conversation; the run is turn 1
  POST /api/runs with conversation_id       adds the next turn (the dataset is the conversation's)
  GET  /api/conversations                   newest activity first
  GET  /api/conversations/{id}              the conversation and its turns, in order

A new turn is refused (409 turn_in_progress) while the previous turn is unfinished:
queued, running, waiting for a model slot, or waiting for the user's clarification.
A retry of a request (same Idempotency-Key) is recognised before that check, so it gets
its own run back and never a 409.

Credit-free (FakeModel). Needs the Compose database.
"""

import asyncio
import os
import uuid

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from app.agent.model import ModelError
from fakes import FakeModel, answer_reply, tool_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

FIRST = {"question": "Which artists did Asha play most this week?", "dataset": "music", "origin": "web"}
ASK = {"question": "What unit is tracks.length stored in?", "options": ["milliseconds", "seconds"],
       "field": "tracks.length"}


def key() -> dict:
    return {"Idempotency-Key": str(uuid.uuid4())}


def follow_up(conversation_id: str, question: str = "And last week?") -> dict:
    return {"question": question, "conversation_id": conversation_id, "origin": "web"}


async def start_finished(client) -> dict:
    """Turn 1 of a new conversation, run to the end."""
    first = await client.post("/api/runs", json=FIRST, headers=key())
    assert first.status_code == 202, first.text
    return await wait_for_status(client, first.json()["id"])


# ------------------------------------------------------------ starting and continuing


async def test_a_question_without_a_conversation_starts_one(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        run = await start_finished(client)
        assert run["conversation_id"] and run["turn"] == 1

        listed = (await client.get("/api/conversations")).json()["conversations"]
        assert len(listed) == 1
        c = listed[0]
        assert c["id"] == run["conversation_id"]
        assert c["title"] == FIRST["question"] and c["dataset"] == "music"
        assert c["turns"] == 1 and c["last_activity"] == run["created_at"]
        # The last turn as a run object, so History can show its headline or failure.
        last = c["last_run"]
        assert last["id"] == run["id"] and last["status"] == "succeeded" and last["origin"] == "web"
        assert last["answer"]["headline"] == run["answer"]["headline"] and "events" not in last


async def test_a_follow_up_is_the_next_turn_on_the_same_dataset(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        first = await start_finished(client)
        r = await client.post("/api/runs", json=follow_up(first["conversation_id"]), headers=key())
        assert r.status_code == 202, r.text
        second = await wait_for_status(client, r.json()["id"])
        assert second["conversation_id"] == first["conversation_id"]
        assert second["turn"] == 2 and second["dataset"] == "music"

        thread = (await client.get(f"/api/conversations/{first['conversation_id']}")).json()
        assert thread["title"] == FIRST["question"]
        assert [t["turn"] for t in thread["runs"]] == [1, 2]
        assert [t["id"] for t in thread["runs"]] == [first["id"], second["id"]]
        assert thread["runs"][1]["events"], "each turn comes with its trace"


async def test_a_failed_turn_does_not_block_the_next(fresh_schema):
    model = FakeModel([ModelError("auth_failed", "HTTP 403", retryable=False)], default=answer_reply())
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = await start_finished(client)
        assert first["status"] == "failed"
        r = await client.post("/api/runs", json=follow_up(first["conversation_id"]), headers=key())
        assert r.status_code == 202 and r.json()["turn"] == 2


async def test_each_saved_question_run_starts_its_own_conversation(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        a = (await client.post("/api/questions/1/runs", json={"origin": "cli"}, headers=key())).json()
        b = (await client.post("/api/questions/1/runs", json={"origin": "cli"}, headers=key())).json()
        assert a["conversation_id"] != b["conversation_id"]
        assert a["turn"] == b["turn"] == 1
        await wait_for_status(client, a["id"])
        # A CLI run can be continued on the page.
        r = await client.post("/api/runs", json=follow_up(a["conversation_id"]), headers=key())
        assert r.status_code == 202 and r.json()["turn"] == 2


async def test_conversations_are_listed_by_latest_activity(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        older = await start_finished(client)
        newer = await start_finished(client)
        ids = [c["id"] for c in (await client.get("/api/conversations")).json()["conversations"]]
        assert ids == [newer["conversation_id"], older["conversation_id"]]

        r = await client.post("/api/runs", json=follow_up(older["conversation_id"]), headers=key())
        await wait_for_status(client, r.json()["id"])
        listed = (await client.get("/api/conversations")).json()["conversations"]
        assert [c["id"] for c in listed] == [older["conversation_id"], newer["conversation_id"]]
        assert listed[0]["turns"] == 2


# ------------------------------------------------------------ refused requests


async def test_a_follow_up_waits_for_the_running_turn(fresh_schema):
    model = FakeModel(default=answer_reply(), hold=True)
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = (await client.post("/api/runs", json=FIRST, headers=key())).json()
        await model.wait_until(lambda: model.held == 1)

        early = await client.post("/api/runs", json=follow_up(first["conversation_id"]), headers=key())
        assert early.status_code == 409
        assert early.json()["error"] == "turn_in_progress"
        assert early.json()["run_id"] == first["id"]

        model.release_all()
        await wait_for_status(client, first["id"])
        model.hold = False
        later = await client.post("/api/runs", json=follow_up(first["conversation_id"]), headers=key())
        assert later.status_code == 202


async def test_a_follow_up_waits_for_an_unanswered_clarification(fresh_schema):
    model = FakeModel([tool_reply("ask_user_clarification", ASK)], default=answer_reply())
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = (await client.post("/api/runs", json=FIRST, headers=key())).json()
        await wait_for_status(client, first["id"], {"needs_clarification"})
        r = await client.post("/api/runs", json=follow_up(first["conversation_id"]), headers=key())
        assert r.status_code == 409 and r.json()["error"] == "turn_in_progress"


async def test_a_follow_up_to_an_unknown_conversation_is_404(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        r = await client.post("/api/runs", json=follow_up(str(uuid.uuid4())), headers=key())
        assert r.status_code == 404 and r.json()["error"] == "conversation_not_found"
        assert (await client.get(f"/api/conversations/{uuid.uuid4()}")).status_code == 404


async def test_a_follow_up_cannot_change_the_dataset(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        first = await start_finished(client)
        body = {**follow_up(first["conversation_id"]), "dataset": "pagila"}
        r = await client.post("/api/runs", json=body, headers=key())
        assert r.status_code == 422 and r.json()["error"] == "dataset_mismatch"
        # Naming the conversation's own dataset is fine.
        same = {**follow_up(first["conversation_id"]), "dataset": "music"}
        assert (await client.post("/api/runs", json=same, headers=key())).status_code == 202


async def test_a_follow_up_cannot_carry_a_rule(fresh_schema):
    # Only a saved question's run is rule-checked (D62, choice 3a).
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        first = await start_finished(client)
        body = {**follow_up(first["conversation_id"]), "rule": {"type": "playlist"}}
        r = await client.post("/api/runs", json=body, headers=key())
        assert r.status_code == 422 and r.json()["error"] == "rule_on_follow_up"


async def test_a_new_conversation_needs_a_dataset(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        r = await client.post("/api/runs", json={"question": "Hi?", "origin": "web"}, headers=key())
        assert r.status_code == 422


# ------------------------------------------------------------ retries and races


async def test_a_retried_follow_up_gets_its_run_back_not_a_409(fresh_schema):
    model = FakeModel(default=answer_reply(), hold=False)
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = await start_finished(client)
        model.hold = True
        headers = key()
        body = follow_up(first["conversation_id"])
        sent = await client.post("/api/runs", json=body, headers=headers)
        assert sent.status_code == 202
        await model.wait_until(lambda: model.held == 1)
        # The turn it created is now running, which would block any *other* follow-up.
        again = await client.post("/api/runs", json=body, headers=headers)
        assert again.status_code == 200 and again.json()["id"] == sent.json()["id"]
        model.release_all()


async def test_simultaneous_copies_of_a_new_question_make_one_conversation(fresh_schema):
    # Counted in the table itself: an empty conversation would not show in the list.
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        headers = key()
        replies = await asyncio.gather(*(client.post("/api/runs", json=FIRST, headers=headers) for _ in range(10)))
        assert [r.status_code for r in replies].count(202) == 1
        await wait_for_status(client, replies[0].json()["id"])
    dsn = make_conninfo(os.environ["APP_DSN"], options=f"-c search_path={fresh_schema}")
    async with await psycopg.AsyncConnection.connect(dsn) as conn:
        assert (await (await conn.execute("SELECT count(*) FROM conversations")).fetchone())[0] == 1


async def test_simultaneous_copies_of_one_follow_up_make_one_turn(fresh_schema):
    model = FakeModel(default=answer_reply())
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = await start_finished(client)
        headers = key()
        body = follow_up(first["conversation_id"])
        replies = await asyncio.gather(*(client.post("/api/runs", json=body, headers=headers) for _ in range(10)))
        assert [r.status_code for r in replies].count(202) == 1
        assert {r.status_code for r in replies} <= {200, 202}, [r.text for r in replies if r.status_code >= 300]
        assert len({r.json()["id"] for r in replies}) == 1


async def test_simultaneous_different_follow_ups_make_one_turn(fresh_schema):
    model = FakeModel(default=answer_reply(), hold=False)
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = await start_finished(client)
        model.hold = True
        replies = await asyncio.gather(*(
            client.post("/api/runs", json=follow_up(first["conversation_id"], f"Variant {i}?"), headers=key())
            for i in range(5)))
        codes = sorted(r.status_code for r in replies)
        assert codes == [202, 409, 409, 409, 409], [r.text for r in replies]
        thread = (await client.get(f"/api/conversations/{first['conversation_id']}")).json()
        assert [t["turn"] for t in thread["runs"]] == [1, 2]
        model.release_all()


# ------------------------------------------------------------ history from before conversations


async def test_runs_from_before_conversations_each_get_one_on_start(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema):
        pass
    dsn = make_conninfo(os.environ["APP_DSN"], options=f"-c search_path={fresh_schema}")
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        await conn.execute(
            "INSERT INTO runs (idempotency_key, request_hash, origin, question, dataset, status, finished_at) "
            "VALUES ('old-1', 'h', 'web', 'An old question?', 'music', 'succeeded', now())")
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        listed = (await client.get("/api/conversations")).json()["conversations"]
        assert [c["title"] for c in listed] == ["An old question?"]
        run = (await client.get("/api/runs")).json()["runs"][0]
        assert run["conversation_id"] == listed[0]["id"] and run["turn"] == 1
