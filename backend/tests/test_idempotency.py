"""Graded test: duplicate requests (brief: "retries are safe: clicking twice, or a client
retrying after a timeout, must not create two runs or bill the model twice").

How it works: every run-creation request carries an Idempotency-Key header, a random id
the client picks once per user action and repeats on every retry. The database holds a
UNIQUE constraint on that key, so however many copies arrive, and however close
together, exactly one row is created. Later copies get the original run back.

Credit-free: the model is FakeModel, which answers at once with submit_answer.
Needs the Compose database: `docker compose run --rm backend pytest tests/test_idempotency.py`
"""

import asyncio
import os
import uuid

import pytest

from fakes import FakeModel, answer_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

BODY = {"question": "How many tracks are there?", "dataset": "music", "rule": None, "origin": "api"}


def key() -> dict:
    return {"Idempotency-Key": str(uuid.uuid4())}


async def test_simultaneous_duplicates_create_one_run_and_one_model_call(fresh_schema):
    model = FakeModel(default=answer_reply("There are 1,200 tracks."))
    async with running_app(model, schema=fresh_schema) as (client, _):
        headers = key()
        # Ten copies of the same request, sent at the same moment (a double click, plus retries).
        replies = await asyncio.gather(*(client.post("/api/runs", json=BODY, headers=headers) for _ in range(10)))

        assert {r.status_code for r in replies} <= {200, 202}
        assert [r.status_code for r in replies].count(202) == 1, "exactly one copy creates the run"
        assert len({r.json()["id"] for r in replies}) == 1, "every copy gets the same run back"

        await wait_for_status(client, replies[0].json()["id"])
        assert len((await client.get("/api/runs")).json()["runs"]) == 1
        assert model.started == 1, "the model was called once, not once per copy"


async def test_retry_after_completion_returns_the_finished_run(fresh_schema):
    model = FakeModel(default=answer_reply("There are 1,200 tracks."))
    async with running_app(model, schema=fresh_schema) as (client, _):
        headers = key()
        first = await client.post("/api/runs", json=BODY, headers=headers)
        assert first.status_code == 202 and first.json()["status"] == "queued"
        await wait_for_status(client, first.json()["id"])

        again = await client.post("/api/runs", json=BODY, headers=headers)
        assert again.status_code == 200
        assert again.json()["id"] == first.json()["id"]
        assert again.json()["status"] == "succeeded"
        assert again.json()["answer"]["headline"] == "There are 1,200 tracks."
        assert model.started == 1


async def test_same_key_with_a_different_body_is_rejected(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        headers = key()
        assert (await client.post("/api/runs", json=BODY, headers=headers)).status_code == 202
        other = await client.post("/api/runs", json={**BODY, "question": "Something else?"}, headers=headers)
        assert other.status_code == 422
        assert other.json()["error"] == "idempotency_key_reused"
        assert len((await client.get("/api/runs")).json()["runs"]) == 1


async def test_a_new_key_for_the_same_saved_question_is_a_new_run(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        # Saved question 1 (the playlist question) is seeded by schema.sql.
        a = await client.post("/api/questions/1/runs", json={"origin": "web"}, headers=key())
        b = await client.post("/api/questions/1/runs", json={"origin": "web"}, headers=key())
        assert a.status_code == b.status_code == 202
        assert a.json()["id"] != b.json()["id"]
        assert a.json()["saved_question_id"] == b.json()["saved_question_id"] == 1


async def test_a_missing_key_is_rejected(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        r = await client.post("/api/runs", json=BODY)
        assert r.status_code == 400
        assert (await client.get("/api/runs")).json()["runs"] == []


async def test_the_guarantee_survives_a_restart(fresh_schema):
    """The key lives in the database, not in memory, so a retry after a restart is still safe."""
    headers = key()
    model = FakeModel(default=answer_reply())
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = await client.post("/api/runs", json=BODY, headers=headers)
        await wait_for_status(client, first.json()["id"])

    async with running_app(model, schema=fresh_schema) as (client, _):  # a new app, same history
        again = await client.post("/api/runs", json=BODY, headers=headers)
        assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
    assert model.started == 1
