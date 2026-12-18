"""The trace: every step of a run is appended to run_events, in order, redacted first.

Brief: tool calls are shown live and stored in history for UI and CLI runs alike, "with
credentials redacted". This function is the single door every trace event goes through
on its way into the database, so redaction happens in exactly one place and can't be
forgotten by a new caller.

Each event gets the next sequence number for its run (1, 2, 3, ...). The live view
(Phase 4) uses it to resume after a dropped connection: "send me everything after 17".

Two writers can append to the same run at once (the executor, and later a clarification
answer arriving over HTTP). To stop both from taking the same number, the run's row is
locked (SELECT ... FOR UPDATE) for the instant it takes to insert. The primary key
(run_id, seq) is the backstop: a duplicate number would be refused, never stored.
"""

from __future__ import annotations

from typing import Any, Callable

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb


async def append_event(conn: AsyncConnection, run_id: Any, type: str, payload: dict[str, Any] | None,
                       *, redact: Callable[[Any], Any]) -> dict[str, Any]:
    """Redact `payload`, store it as the run's next event, and return the stored row."""
    clean = redact(payload or {})
    async with conn.transaction():
        await conn.execute("SELECT 1 FROM runs WHERE id = %s FOR UPDATE", (run_id,))
        cur = await conn.execute(
            """
            INSERT INTO run_events (run_id, seq, type, payload)
            SELECT %(run)s, COALESCE(MAX(seq), 0) + 1, %(type)s, %(payload)s
              FROM run_events WHERE run_id = %(run)s
            RETURNING run_id, seq, type, payload, created_at
            """,
            {"run": run_id, "type": type, "payload": Jsonb(clean)},
        )
        return await cur.fetchone()
