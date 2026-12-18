"""call_model(): retries with full-jitter backoff, and the in-flight slot is held only
while an attempt is actually out. Uses FakeModel and an instant fake sleep."""

import random
from contextlib import asynccontextmanager

import pytest

from app.agent.model import ModelError
from app.agent.retry import RetryPolicy, call_model
from fakes import FakeModel, text_reply


class CountingSlot:
    """Stands in for the limiter: records how many slots are taken at any moment."""

    def __init__(self):
        self.in_use = 0
        self.taken = 0

    @asynccontextmanager
    async def __call__(self):
        self.in_use += 1
        self.taken += 1
        try:
            yield
        finally:
            self.in_use -= 1


def rate_limited(retry_after=None):
    return ModelError("provider_rate_limited", "HTTP 429", retryable=True, retry_after=retry_after)


async def test_retries_then_succeeds_and_frees_the_slot_while_waiting():
    model = FakeModel([rate_limited(), rate_limited(), text_reply("done")])
    slot = CountingSlot()
    waits, slots_during_wait, events = [], [], []

    async def fake_sleep(seconds):
        waits.append(seconds)
        slots_during_wait.append(slot.in_use)

    async def on_retry(attempt, wait, err):
        events.append((attempt, err.type))

    reply, attempts = await call_model(model, [], [], slot=slot, sleep=fake_sleep, on_retry=on_retry,
                                       rng=random.Random(7))
    assert reply.content == "done" and attempts == 3
    assert slot.taken == 3  # one slot per attempt
    assert slots_during_wait == [0, 0]  # nothing held while sleeping
    assert events == [(1, "provider_rate_limited"), (2, "provider_rate_limited")]
    assert 0 <= waits[0] <= 1.0 and 0 <= waits[1] <= 2.0  # ceilings 1 s, then 2 s


async def test_non_retryable_errors_stop_immediately():
    model = FakeModel([ModelError("out_of_credits", "HTTP 402", retryable=False), text_reply("never")])
    with pytest.raises(ModelError) as e:
        await call_model(model, [], [], sleep=pytest.fail)
    assert e.value.type == "out_of_credits" and model.started == 1


async def test_gives_up_after_max_attempts_with_the_last_error():
    model = FakeModel(default=rate_limited())
    waits = []

    async def fake_sleep(s):
        waits.append(s)

    with pytest.raises(ModelError) as e:
        await call_model(model, [], [], policy=RetryPolicy(max_attempts=4), sleep=fake_sleep)
    assert e.value.type == "provider_rate_limited"
    assert model.started == 4 and len(waits) == 3  # no wait after the last attempt


def test_backoff_ceiling_doubles_and_is_capped():
    p = RetryPolicy(base_delay=1, max_delay=20)
    rng = random.Random(0)
    for attempt, ceiling in [(1, 1), (2, 2), (3, 4), (4, 8), (5, 16), (6, 20), (9, 20)]:
        samples = [p.delay(attempt, None, rng) for _ in range(200)]
        assert 0 <= min(samples) and max(samples) <= ceiling
        assert max(samples) > ceiling * 0.8  # it really spreads across the range (jitter)


def test_retry_after_is_respected_but_capped():
    p = RetryPolicy(max_retry_after=60)
    assert p.delay(1, 7.5, random.Random(0)) >= 7.5
    assert p.delay(1, 3600, random.Random(0)) == 60
