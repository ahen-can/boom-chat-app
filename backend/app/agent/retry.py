"""Call a model with retries, holding an in-flight slot only while a request is out.

    for each attempt (at most `max_attempts`):
        take a slot            <- the limiter (agent/gate.py, step 3a) decides when
        make ONE attempt       <- model.complete(): Sarvam in production, FakeModel in tests
        give the slot back
        success                -> return the reply
        error, not retryable   -> stop now (e.g. 402 out of credits, 403 bad key, and any
                                  failure after the request may have reached Sarvam: a
                                  timeout, a 504, a lost reply, since it may be billed, D64)
        error, retryable       -> wait a random time, then try again (e.g. 429, 503, could
                                  not connect)

Why the slot is released during the wait: the brief limits model calls *in flight*. A
request that is sleeping before a retry is not in flight, and holding its slot would leave
capacity idle exactly when the provider is busy (decision log D21).

The wait uses "full jitter" (Marc Brooker, AWS): a random time between 0 and a ceiling
that doubles each attempt (1 s, 2 s, 4 s, ... capped at 20 s). Randomness stops many
clients retrying at the same instant. If the provider sends Retry-After, we wait at least
that long.
"""

from __future__ import annotations

import asyncio
import random
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from app.agent.model import Model, ModelError, ModelReply

SlotFactory = Callable[[], AbstractAsyncContextManager]
OnRetry = Callable[[int, float, ModelError], Awaitable[None]]


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 4
    base_delay: float = 1.0
    max_delay: float = 20.0
    max_retry_after: float = 60.0  # don't let a provider header park a run for longer

    def delay(self, attempt: int, retry_after: float | None, rng: random.Random) -> float:
        """Seconds to wait after failed attempt number `attempt` (1-based)."""
        ceiling = min(self.max_delay, self.base_delay * 2 ** (attempt - 1))
        wait = rng.uniform(0, ceiling)
        if retry_after is not None:
            wait = max(wait, min(retry_after, self.max_retry_after))
        return wait


def _no_slot() -> AbstractAsyncContextManager:
    return nullcontext()


async def call_model(
    model: Model,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    slot: SlotFactory = _no_slot,
    policy: RetryPolicy = RetryPolicy(),
    on_retry: OnRetry | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rng: random.Random | None = None,
) -> tuple[ModelReply, int]:
    """Return (reply, attempts made). Raise the last ModelError if every attempt failed.

    `sleep` and `rng` can be replaced in tests so they run instantly and predictably.
    `on_retry(attempt, wait_seconds, error)` lets the caller add a trace event.
    """
    rng = rng or random.Random()
    for attempt in range(1, policy.max_attempts + 1):
        try:
            async with slot():
                reply = await model.complete(messages, tools)
            return reply, attempt
        except ModelError as e:
            if not e.retryable or attempt == policy.max_attempts:
                raise
            wait = policy.delay(attempt, e.retry_after, rng)
            if on_retry is not None:
                await on_retry(attempt, wait, e)
            await sleep(wait)  # the slot is already released here
    raise AssertionError("unreachable")
