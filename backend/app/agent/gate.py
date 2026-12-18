"""The model-call gate: at most N model calls in flight across the whole backend.

Brief: "at most 2 model calls in flight, configurable". Every model call, from every run,
web or CLI, takes a slot here first. N comes from MAX_MODEL_CALLS.

How it works: an asyncio.Semaphore is a counter with N tokens. `acquire` takes one, or
waits in line (first come, first served) until another call gives one back. Around it the
gate keeps three numbers that tests and /api/status read:
  in_flight  calls holding a slot right now (never more than `limit`)
  waiting    calls in line for a slot
  peak       the highest in_flight ever reached

The gate knows nothing about runs or the database. Whoever asks for a slot can pass two
callbacks, and the executor (step 3c) uses them to record what happened:
  on_wait     called once, *before* waiting, only if no slot is free
              (the run's status becomes `waiting_for_model` and a trace event is written)
  on_acquire  called once the slot is taken, only if the caller had to wait
              (the status goes back to `running`)

It plugs into call_model() (agent/retry.py) as its `slot` factory:
    call_model(model, messages, tools, slot=lambda: gate.slot(on_wait=..., on_acquire=...))
call_model takes a slot per attempt and gives it back before sleeping for a retry, so a
call waiting to retry doesn't hold one (decision D21).
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator, Awaitable, Callable

Callback = Callable[[], Awaitable[None]]


class ModelGate:
    def __init__(self, limit: int):
        if limit < 1:
            raise ValueError("MAX_MODEL_CALLS must be at least 1")
        self.limit = limit
        self._sem = asyncio.Semaphore(limit)
        self.in_flight = 0
        self.waiting = 0
        self.peak = 0

    def snapshot(self) -> dict[str, int]:
        """The numbers for /api/status."""
        return {"limit": self.limit, "in_flight": self.in_flight, "waiting": self.waiting, "peak": self.peak}

    @asynccontextmanager
    async def slot(self, *, on_wait: Callback | None = None,
                   on_acquire: Callback | None = None) -> AsyncIterator[None]:
        """Hold one slot for the body of an `async with`. Always given back, even on error."""
        # locked() is true when no token is free, or others are already in line. In the
        # second case we queue too, so a newcomer can't jump ahead of runs already waiting.
        must_wait = self._sem.locked()
        if must_wait and on_wait:
            await on_wait()

        self.waiting += 1
        try:
            await self._sem.acquire()  # first come, first served
        finally:
            self.waiting -= 1  # also if the run was cancelled while in line

        try:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
            if must_wait and on_acquire:
                await on_acquire()
            yield
        finally:
            self.in_flight -= 1
            self._sem.release()
