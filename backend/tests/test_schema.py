"""The app schema: safe to re-apply, seeds once, and the database enforces the rules
the rest of the app relies on (one run per idempotency key, valid statuses, ordered trace)."""

import psycopg
import pytest

from app.db import apply_schema


async def count(conn, sql, *args):
    return (await (await conn.execute(sql, args)).fetchone())["n"]


async def new_run(conn, key, **overrides):
    values = {"key": key, "hash": "h1", "origin": "web", "question": "q", "dataset": "music", **overrides}
    return await conn.execute(
        """INSERT INTO runs (idempotency_key, request_hash, origin, question, dataset, status)
           VALUES (%(key)s, %(hash)s, %(origin)s, %(question)s, %(dataset)s, %(status)s)
           ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
        {"status": "queued", **values},
    )


async def test_reapplying_the_schema_changes_nothing(app_conn):
    await apply_schema(app_conn)
    await apply_schema(app_conn)
    assert await count(app_conn, "SELECT count(*) AS n FROM datasets") == 1
    assert await count(app_conn, "SELECT count(*) AS n FROM saved_questions") == 2  # the two seeds (D53)


async def test_seed_question_carries_its_rule(app_conn):
    row = await (await app_conn.execute("SELECT * FROM saved_questions WHERE id = 1")).fetchone()
    assert row["dataset"] == "music"
    assert row["rule"]["type"] == "playlist" and row["rule"]["max_minutes"] == 30


async def test_next_saved_question_gets_id_3(app_conn):
    cur = await app_conn.execute(
        "INSERT INTO saved_questions (text, dataset) VALUES ('another', 'music') RETURNING id"
    )
    assert (await cur.fetchone())["id"] == 3  # after the two seeds


async def test_same_idempotency_key_gives_one_run(app_conn):
    first = await (await new_run(app_conn, "click-1")).fetchone()
    second = await (await new_run(app_conn, "click-1")).fetchone()
    assert first is not None and second is None  # the second insert did nothing
    assert await count(app_conn, "SELECT count(*) AS n FROM runs") == 1


async def test_plain_duplicate_insert_is_refused(app_conn):
    await app_conn.execute(
        "INSERT INTO runs (idempotency_key, request_hash, origin, question, dataset) "
        "VALUES ('k', 'h', 'cli', 'q', 'music')"
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        await app_conn.execute(
            "INSERT INTO runs (idempotency_key, request_hash, origin, question, dataset) "
            "VALUES ('k', 'h', 'cli', 'q', 'music')"
        )


async def test_a_new_key_for_the_same_question_is_a_new_run(app_conn):
    await new_run(app_conn, "click-1")
    await new_run(app_conn, "click-2")
    assert await count(app_conn, "SELECT count(*) AS n FROM runs") == 2


async def test_unknown_status_is_refused(app_conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        await new_run(app_conn, "k", status="done-ish")


async def test_trace_steps_are_unique_per_run(app_conn):
    run_id = (await (await new_run(app_conn, "k")).fetchone())["id"]
    await app_conn.execute("INSERT INTO run_events (run_id, seq, type) VALUES (%s, 1, 'status')", (run_id,))
    with pytest.raises(psycopg.errors.UniqueViolation):
        await app_conn.execute("INSERT INTO run_events (run_id, seq, type) VALUES (%s, 1, 'status')", (run_id,))
