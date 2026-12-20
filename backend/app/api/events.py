"""The live trace: GET /api/runs/{id}/events, as Server-Sent Events (research R7, D47).

Each stored event of the run becomes one message: `id` is its seq, `event` its type,
`data` its payload. Events are stored already redacted (runs/events.py), so nothing here
can leak what the trace doesn't.

  start after = Last-Event-ID header (a browser reconnecting), else ?after=, else 0
  loop:  1. read the run's status
         2. send every event with seq > after, and move `after` forward
         3. if the status read in 1 ends the stream, send `end` and stop
         4. wait POLL_SECONDS

The order of 1 and 2 matters. A status that ends the stream is written in the same
transaction as its event (D45), and every earlier event before it. So if step 1 sees the
run finished, step 2 is sure to find every event, and `end` never comes before the last
one. Reading the events first could miss an event written between the two reads.

Each poll borrows a pool connection and gives it straight back, so a page left open
doesn't hold one. FastAPI sends a ": ping" comment after 15 s of silence (fastapi/sse.py,
_PING_INTERVAL), which keeps proxies from closing a run that waits for a model slot.
`end` carries no id, so a reconnect after it never skips a stored event.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, AsyncIterator

from fastapi import Depends, Header, Query, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent

from app.api.runs import router

POLL_SECONDS = 0.25  # R7; provisional (D47): feels live, and is 4 small queries a second per viewer
ENDS_STREAM = {"succeeded", "succeeded_rule_failed", "failed", "needs_clarification"}


class ApiError(Exception):
    """An error answered as {"error", "message"} (contracts/http-api.md), raised where a
    route can't return a response itself, such as in a dependency."""

    def __init__(self, status: int, error: str, message: str):
        super().__init__(message)
        self.status, self.error, self.message = status, error, message


async def _start(run_id: uuid.UUID, request: Request,
                 after: int | None = Query(None, ge=0),
                 last_event_id: str | None = Header(None)) -> tuple[uuid.UUID, int]:
    """Runs before the stream opens, so a bad request still gets a normal error status."""
    if last_event_id is not None:
        if not last_event_id.strip().isdigit():
            raise ApiError(422, "bad_last_event_id", f"Last-Event-ID must be an event number, not {last_event_id!r}.")
        after = int(last_event_id)
    async with request.app.state.ctx.pool.connection() as conn:
        found = await (await conn.execute("SELECT 1 FROM runs WHERE id = %s", (run_id,))).fetchone()
    if not found:
        raise ApiError(404, "run_not_found", f"No run with id {run_id}.")
    return run_id, after or 0


@router.get("/runs/{run_id}/events", response_class=EventSourceResponse)
async def run_events(request: Request, start: tuple[uuid.UUID, int] = Depends(_start)) -> AsyncIterator[ServerSentEvent]:
    run_id, after = start
    pool = request.app.state.ctx.pool
    last_pass = False
    while True:
        async with pool.connection() as conn:
            run: dict[str, Any] = await (await conn.execute(
                "SELECT status FROM runs WHERE id = %s", (run_id,))).fetchone()
            events = await (await conn.execute(
                "SELECT seq, type, payload FROM run_events WHERE run_id = %s AND seq > %s ORDER BY seq",
                (run_id, after))).fetchall()
        for e in events:
            yield ServerSentEvent(id=str(e["seq"]), event=e["type"], data=e["payload"])
            after = e["seq"]
        if run["status"] in ENDS_STREAM:
            yield ServerSentEvent(event="end", data={"status": run["status"]})
            return
        if request.app.state.stopping:
            # The server is stopping (D59). The runs were marked failed before the flag was
            # set, but the status above may have been read just before that, so read once
            # more: an interrupted run then gets its failure and `end`. A run that is still
            # unfinished after that pass (queued) closes without `end`, so the page and the
            # CLI reconnect to the next server and resume from the last id they saw.
            if last_pass:
                return
            last_pass = True
            continue
        await asyncio.sleep(POLL_SECONDS)
