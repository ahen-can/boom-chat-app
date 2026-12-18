"""create_run(): one run per Idempotency-Key, even when copies race on separate
connections. Needs the Compose database. The graded test (test_idempotency.py) proves the
same through the HTTP API; this one goes straight at the database logic."""

import asyncio
import os
import uuid

import pytest

from app.runs.service import IdempotencyKeyReused, InvalidIdempotencyKey, create_run, request_hash

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

REQUEST = {"question": "How many tracks?", "dataset": "music", "rule": None, "origin": "api"}


async def create(conn, key, request=REQUEST, **overrides):
    fields = {"question": request["question"], "dataset": request["dataset"],
              "rule": request["rule"], "origin": request["origin"], **overrides}
    return await create_run(conn, idempotency_key=key, request=request, **fields)


async def count_runs(conn) -> int:
    return (await (await conn.execute("SELECT count(*) AS n FROM runs")).fetchone())["n"]


async def test_a_new_key_creates_a_queued_run(connect):
    conn = await connect()
    result = await create(conn, "key-1")
    assert result.created is True
    assert result.run["status"] == "queued"
    assert result.run["request_hash"] == request_hash(REQUEST)


async def test_the_same_key_and_request_returns_the_same_run(connect):
    conn = await connect()
    first = await create(conn, "key-1")
    again = await create(conn, "key-1")
    assert again.created is False and again.run["id"] == first.run["id"]
    assert await count_runs(conn) == 1


async def test_key_order_in_the_body_does_not_matter(connect):
    conn = await connect()
    first = await create(conn, "key-1")
    reordered = dict(reversed(list(REQUEST.items())))
    assert (await create(conn, "key-1", reordered)).run["id"] == first.run["id"]


async def test_the_same_key_with_a_different_request_is_refused(connect):
    conn = await connect()
    first = await create(conn, "key-1")
    with pytest.raises(IdempotencyKeyReused) as err:
        await create(conn, "key-1", {**REQUEST, "question": "Something else?"})
    assert err.value.run_id == first.run["id"]
    assert await count_runs(conn) == 1


@pytest.mark.parametrize("bad_key", [None, "", "   ", "x" * 201])
async def test_a_missing_or_bad_key_is_refused_and_nothing_is_stored(connect, bad_key):
    conn = await connect()
    with pytest.raises(InvalidIdempotencyKey):
        await create(conn, bad_key)
    assert await count_runs(conn) == 0


async def test_ten_copies_racing_on_ten_connections_make_one_run(connect):
    conns = [await connect() for _ in range(10)]
    key = str(uuid.uuid4())
    results = await asyncio.gather(*(create(c, key) for c in conns))
    assert sum(r.created for r in results) == 1
    assert len({r.run["id"] for r in results}) == 1
    assert await count_runs(conns[0]) == 1


async def test_a_saved_question_run_snapshots_its_text_and_rule(connect):
    conn = await connect()
    rule = {"type": "playlist", "listener": "asha_commutes"}
    result = await create_run(
        conn, idempotency_key="key-1", request={"saved_question_id": 1, "origin": "web"},
        question="Make me a playlist", dataset="music", rule=rule, origin="web", saved_question_id=1,
    )
    assert result.run["saved_question_id"] == 1
    assert result.run["question"] == "Make me a playlist"
    assert result.run["rule"] == rule
