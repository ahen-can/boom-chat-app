"""Restarts (T044, user story 6). When the backend starts, runs a previous process left
unfinished are dealt with before any request is served:

  running, waiting_for_model  -> failed `interrupted_by_restart` (a call in flight may have
                                 been billed; nothing is retried, so no second paid call)
  queued                      -> started again (no model call had been made)
  needs_clarification         -> left waiting for the user's answer
  finished runs               -> untouched; their answers and traces are all still there

Needs the Compose database: `docker compose run --rm backend pytest tests/test_recovery.py`
"""

import os
import uuid

import pytest
from psycopg.types.json import Jsonb

from fakes import FakeModel, answer_reply, tool_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

BODY = {"question": "How many tracks?", "dataset": "music", "origin": "web"}


async def plant(conn, status, **extra):
    """A run row as a previous process might have left it."""
    row = await (await conn.execute(
        "INSERT INTO runs (idempotency_key, request_hash, origin, question, dataset, status, started_at, messages) "
        "VALUES (%s, 'h', 'web', 'q', 'music', %s, CASE WHEN %s THEN now() END, %s) RETURNING id",
        (str(uuid.uuid4()), status, status != "queued", Jsonb(extra.get("messages"))))).fetchone()
    return str(row["id"])


async def events_of(conn, run_id):
    rows = await (await conn.execute(
        "SELECT type, payload FROM run_events WHERE run_id = %s ORDER BY seq", (run_id,))).fetchall()
    return [(r["type"], r["payload"]) for r in rows]


async def test_interrupted_runs_fail_with_the_catalogue_message_and_no_model_call(fresh_schema, connect):
    conn = await connect()
    running, waiting = await plant(conn, "running"), await plant(conn, "waiting_for_model")
    model = FakeModel(default=answer_reply())
    async with running_app(model, schema=fresh_schema) as (client, _):
        runs = [(await client.get(f"/api/runs/{i}")).json() for i in (running, waiting)]
    for run in runs:
        assert run["status"] == "failed"
        assert run["failure"]["type"] == "interrupted_by_restart"
        assert "restarted" in run["failure"]["message"] and "No call was made for this run after that" in run["failure"]["message"]
        assert run["finished_at"] is not None
        assert run["events"][-1]["type"] == "error"
        assert run["events"][-1]["payload"]["type"] == "interrupted_by_restart"
    assert model.started == 0


async def test_queued_runs_are_started_again(fresh_schema, connect):
    conn = await connect()
    queued = await plant(conn, "queued")
    model = FakeModel([answer_reply("Picked up after the restart.")])
    async with running_app(model, schema=fresh_schema) as (client, _):
        done = await wait_for_status(client, queued)
    assert done["status"] == "succeeded" and done["answer"]["headline"] == "Picked up after the restart."
    assert model.started == 1


async def test_runs_waiting_for_an_answer_are_left_waiting(fresh_schema, connect):
    conn = await connect()
    paused = await plant(conn, "needs_clarification", messages=[{"role": "system", "content": "s"}])
    before = await events_of(conn, paused)
    model = FakeModel(default=answer_reply())
    async with running_app(model, schema=fresh_schema) as (client, _):
        run = (await client.get(f"/api/runs/{paused}")).json()
    assert run["status"] == "needs_clarification" and run["finished_at"] is None
    assert await events_of(conn, paused) == before
    assert model.started == 0


async def test_finished_runs_are_untouched(fresh_schema, connect):
    conn = await connect()
    done, failed = await plant(conn, "succeeded"), await plant(conn, "failed")
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        statuses = [(await client.get(f"/api/runs/{i}")).json()["status"] for i in (done, failed)]
    assert statuses == ["succeeded", "failed"]
    assert await events_of(conn, done) == [] and await events_of(conn, failed) == []


async def test_a_restart_during_a_model_call(fresh_schema):
    """The real sequence: a model call is in flight, the backend stops, a new one starts."""
    first = FakeModel([tool_reply("run_query", {"dataset": "music", "sql": "SELECT 1"})], hold=True)
    key = {"Idempotency-Key": str(uuid.uuid4())}
    async with running_app(first, schema=fresh_schema) as (client, _):
        run_id = (await client.post("/api/runs", json=BODY, headers=key)).json()["id"]
        await first.wait_until(lambda: first.held == 1)  # the call is in flight: stop now
        before = (await client.get(f"/api/runs/{run_id}")).json()["events"]
    first.release_all()

    second = FakeModel(default=answer_reply())
    async with running_app(second, schema=fresh_schema) as (client, _):
        run = (await client.get(f"/api/runs/{run_id}")).json()
        retried = await client.post("/api/runs", json=BODY, headers=key)  # the client retries its request
    assert run["status"] == "failed" and run["failure"]["type"] == "interrupted_by_restart"
    assert run["events"][:len(before)] == before  # the trace up to the restart is kept
    assert [e["type"] for e in before].count("model_call_started") == 1
    assert retried.status_code == 200 and retried.json()["id"] == run_id  # same run, not a new one
    assert first.started == 1 and second.started == 0  # no second paid call


async def test_history_and_traces_survive_a_restart(fresh_schema):
    model = FakeModel([tool_reply("run_query", {"dataset": "music", "sql": "SELECT 1"}), answer_reply("Kept.")])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = (await client.post("/api/runs", json=BODY, headers={"Idempotency-Key": str(uuid.uuid4())})).json()["id"]
        before = await wait_for_status(client, run_id)
    async with running_app(FakeModel(), schema=fresh_schema) as (client, _):
        after = (await client.get(f"/api/runs/{run_id}")).json()
        listed = (await client.get("/api/runs")).json()["runs"]
    assert after == before
    assert [r["id"] for r in listed] == [run_id]
