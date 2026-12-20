"""On start-up, deal with the runs a previous process left unfinished (T045, FR-025, D58).

    running, waiting_for_model  -> failed `interrupted_by_restart`
    queued                      -> started again
    needs_clarification         -> left as it is

Why fail rather than retry a run that was mid-way: its last model call may have reached the
provider and been billed, and we never saw the reply. Running it again would pay a second
time without the user asking. The failure message says so; the user re-runs it if they want
(a new click is a new Idempotency-Key, so a client's automatic retry of the old request gets
this failed run back, not a new one).

Why start queued runs again: a queued run has made no model call yet, so starting it costs
nothing twice. Runs waiting for an answer hold nothing and resume when it comes.

Runs in the lifespan before the app serves requests, and makes no model call. It assumes it
is the only backend: a second instance starting would fail the first one's live runs.
"""

from __future__ import annotations

import logging
from typing import Any

from psycopg.types.json import Jsonb

from app.messages import failure
from app.runs.events import append_event

log = logging.getLogger(__name__)

INTERRUPTED = ("running", "waiting_for_model")


async def fail_interrupted(pool: Any, redact: Any, detail: str) -> int:
    """Mark every running or waiting run failed `interrupted_by_restart`. Used at start-up
    (below) and by the shutdown hook (Executor.stop_now, D59). Returns how many."""
    record = redact(failure("interrupted_by_restart", detail))
    async with pool.connection() as conn, conn.transaction():
        rows = await (await conn.execute(
            "SELECT id FROM runs WHERE status = ANY(%s) ORDER BY created_at FOR UPDATE", (list(INTERRUPTED),))).fetchall()
        for row in rows:
            # The status and its event in one transaction, as everywhere else (D45).
            await conn.execute("UPDATE runs SET status = 'failed', failure = %s, finished_at = now() WHERE id = %s",
                               (Jsonb(record), row["id"]))
            await append_event(conn, row["id"], "error", {"type": record["type"], "message": record["message"],
                                                          "detail": record["detail"]}, redact=redact)
    return len(rows)


async def recover(pool: Any, executor: Any, redact: Any) -> dict[str, int]:
    """Returns how many runs were failed and restarted, for the log."""
    failed = await fail_interrupted(pool, redact, "found unfinished when the backend started")
    async with pool.connection() as conn:
        queued = await (await conn.execute(
            "SELECT id FROM runs WHERE status = 'queued' ORDER BY created_at")).fetchall()
    for row in queued:
        executor.start(row["id"])  # claimed with the usual WHERE status = 'queued', so never twice
    counts = {"failed": failed, "restarted": len(queued)}
    if failed or queued:
        log.warning("recovery after restart: %(failed)d interrupted runs failed, %(restarted)d queued runs restarted",
                    counts)
    return counts
