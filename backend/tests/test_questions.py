"""Saving questions (T037): POST /api/questions, with dataset and rule checks
(contracts/http-api.md). Creating needs no Idempotency-Key: the brief's retry guarantee is
about runs, and the page disables Save while a save is in flight (decision 3a, D53).

Needs the Compose database: `docker compose run --rm backend pytest tests/test_questions.py`
"""

import os
import uuid

import pytest

from fakes import FakeModel, answer_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

RULE = {"type": "playlist", "listener": "asha_commutes", "window_days": 30,
        "min_minutes": 28, "max_minutes": 30, "unique_by": "artist"}


async def test_a_saved_question_is_listed_and_can_be_run(fresh_schema):
    async with running_app(FakeModel(default=answer_reply("Done.")), schema=fresh_schema) as (client, _):
        r = await client.post("/api/questions", json={"text": "  How many tracks are there?  ", "dataset": "music"})
        assert r.status_code == 201, r.text
        q = r.json()["question"]
        assert q["text"] == "How many tracks are there?" and q["dataset"] == "music" and q["rule"] is None
        assert q["latest_run"] is None
        listed = (await client.get("/api/questions")).json()["questions"]
        assert [x["id"] for x in listed][-1] == q["id"]
        run = await client.post(f"/api/questions/{q['id']}/runs", json={"origin": "web"},
                                headers={"Idempotency-Key": str(uuid.uuid4())})
        assert run.status_code == 202
        done = await wait_for_status(client, run.json()["id"])
    assert done["question"] == "How many tracks are there?" and done["saved_question_id"] == q["id"]


async def test_a_question_with_a_playlist_rule(fresh_schema):
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (client, _):
        r = await client.post("/api/questions", json={"text": "A playlist please", "dataset": "music", "rule": RULE})
    assert r.status_code == 201 and r.json()["question"]["rule"] == RULE


async def test_an_unknown_dataset_is_refused(fresh_schema):
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (client, _):
        r = await client.post("/api/questions", json={"text": "Hi", "dataset": "nope"})
    assert r.status_code == 422 and r.json()["error"] == "unknown_dataset"
    assert "nope" in r.json()["message"]


@pytest.mark.parametrize("change, words", [
    ({"min_minutes": 31}, "min_minutes"),
    ({"window_days": 0}, "window_days"),
    ({"listener": ""}, "listener"),
    ({"type": "budget"}, "type"),
    ({"unique_by": "album"}, "unique_by"),
    ({"max_minutes": "thirty"}, "max_minutes"),
])
async def test_a_rule_that_cannot_be_checked_is_refused(fresh_schema, change, words):
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (client, _):
        r = await client.post("/api/questions", json={"text": "Hi", "dataset": "music", "rule": {**RULE, **change}})
        listed = (await client.get("/api/questions")).json()["questions"]
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "invalid_rule" and words in r.json()["message"]
    assert len(listed) == 2  # nothing saved beyond the two seeded questions


async def test_empty_text_is_refused(fresh_schema):
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (client, _):
        r = await client.post("/api/questions", json={"text": "   ", "dataset": "music"})
    assert r.status_code == 422


async def test_the_second_seeded_question_has_no_rule(fresh_schema):
    """Seeded for the demo (decision 2a, D53): its answer must change after the batch."""
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (client, _):
        listed = (await client.get("/api/questions")).json()["questions"]
    q2 = next(q for q in listed if q["id"] == 2)
    assert "last 2 days" in q2["text"] and "asha_commutes" in q2["text"] and q2["rule"] is None
