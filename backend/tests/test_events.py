"""append_event(): trace events are numbered 1, 2, 3 per run, never twice, and stored
redacted. Needs the Compose database."""

import asyncio
import os

import pytest

from app.redact import Redactor
from app.runs.events import append_event
from app.runs.service import create_run

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

SECRET = "sk_test_events_0123456789abcdef"
redact = Redactor([SECRET])


async def new_run(conn, key="key-1"):
    request = {"question": "q", "dataset": "music", "rule": None, "origin": "api"}
    result = await create_run(conn, idempotency_key=key, request=request, question="q", dataset="music",
                              rule=None, origin="api")
    return result.run["id"]


async def stored(conn, run_id):
    cur = await conn.execute("SELECT seq, type, payload FROM run_events WHERE run_id = %s ORDER BY seq", (run_id,))
    return await cur.fetchall()


async def test_events_are_numbered_in_order_per_run(connect):
    conn = await connect()
    run_a, run_b = await new_run(conn, "a"), await new_run(conn, "b")
    for t in ["status", "model_call_started", "model_call_finished"]:
        await append_event(conn, run_a, t, {}, redact=redact)
    await append_event(conn, run_b, "status", {}, redact=redact)

    assert [(e["seq"], e["type"]) for e in await stored(conn, run_a)] == [
        (1, "status"), (2, "model_call_started"), (3, "model_call_finished")]
    assert [e["seq"] for e in await stored(conn, run_b)] == [1], "each run counts from 1"


async def test_credentials_never_reach_the_database(connect):
    conn = await connect()
    run_id = await new_run(conn)
    returned = await append_event(conn, run_id, "error", {
        "detail": f"401 from provider, key {SECRET}",
        "dsn": "postgresql://reader:hunter22@db:5432/ds_music",
        "headers": {"api-subscription-key": "another-secret-value"},
    }, redact=redact)

    row = (await stored(conn, run_id))[0]  # read back what was actually stored
    text = str(row["payload"])
    assert SECRET not in text and "hunter22" not in text and "another-secret-value" not in text
    assert "[REDACTED]" in text
    assert returned["payload"] == row["payload"]


async def test_simultaneous_appends_get_distinct_numbers(connect):
    conns = [await connect() for _ in range(10)]
    run_id = await new_run(conns[0])
    await asyncio.gather(*(append_event(c, run_id, "model_note", {"i": i}, redact=redact)
                           for i, c in enumerate(conns)))
    assert [e["seq"] for e in await stored(conns[0], run_id)] == list(range(1, 11))
