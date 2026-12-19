"""Read-only lists the web page needs (step 4i, brought forward from T037 and T048):
GET /api/datasets and GET /api/questions. Creating questions stays in T037.

Needs the Compose database: `docker compose run --rm backend pytest tests/test_reads.py`
"""

import os
import uuid

import pytest

from fakes import FakeModel, answer_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")


async def test_datasets_lists_the_attached_datasets(fresh_schema):
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (client, _):
        r = await client.get("/api/datasets")
    assert r.status_code == 200
    # No flags before a run has read the schema, and no answers yet (test_clarification.py covers both).
    assert r.json() == [{"name": "music", "title": "Listening history (bundled)", "status": "ready",
                         "ambiguous_fields": [], "clarifications": []}]


async def test_questions_lists_the_saved_questions_with_their_rule(fresh_schema):
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (client, _):
        r = await client.get("/api/questions")
    assert r.status_code == 200
    questions = r.json()["questions"]
    assert [x["id"] for x in questions] == [1, 2]  # both seeded; 2 has no rule (test_questions.py)
    q = questions[0]
    assert q["id"] == 1 and q["dataset"] == "music"
    assert q["text"].startswith("I'm Asha")
    assert q["rule"]["listener"] == "asha_commutes" and q["rule"]["max_minutes"] == 30
    assert q["latest_run"] is None


async def test_a_question_shows_its_latest_run(fresh_schema):
    model = FakeModel(default=answer_reply("A 29-minute playlist."))
    async with running_app(model, schema=fresh_schema) as (client, _):
        ids = []
        for _ in range(2):
            r = await client.post("/api/questions/1/runs", json={"origin": "web"},
                                  headers={"Idempotency-Key": str(uuid.uuid4())})
            ids.append(r.json()["id"])
            await wait_for_status(client, ids[-1])
        q = (await client.get("/api/questions")).json()["questions"][0]
    latest = q["latest_run"]
    assert latest["id"] == ids[-1]
    assert set(latest) == {"id", "status", "created_at", "headline"}
    assert latest["status"] in ("failed", "succeeded", "succeeded_rule_failed")


async def test_the_page_and_its_scripts_are_served(fresh_schema):
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (client, _):
        page = await client.get("/")
        js = await client.get("/app.js")
        view = await client.get("/view.js")
    assert page.status_code == 200 and '<script type="module" src="app.js">' in page.text
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert view.status_code == 200
