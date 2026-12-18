"""Graded test: the model-call limit (brief: at most 2 model calls in flight, configurable;
5 simultaneous requests must all be accepted. "Use a fake model to hold two calls open":
all 5 runs visible, another call starts when one finishes, all 5 complete, never more
than 2 at once).

How it works: every model call goes through one shared gate (app/agent/gate.py), a
counter with a fixed number of slots. A run that finds no free slot waits at the gate
with status `waiting_for_model`; it is still accepted and visible, just not calling the
model yet. FakeModel is told to HOLD each call open until the test releases it, so the
test can freeze the system with calls in flight and look.

Two counters are checked, from two sides:
  app.state.ctx.gate   the gate's own view: in_flight, waiting, peak
  model                FakeModel's view: calls actually inside complete() (peak, started)
If the gate were bypassed anywhere, the model's own peak would show it.

Credit-free. Needs the Compose database: `docker compose run --rm backend pytest tests/test_concurrency.py`
"""

import asyncio
import os
import uuid
from collections import Counter

import pytest

from fakes import FakeModel, answer_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")


async def submit_five(client) -> list[str]:
    """Five different questions, sent at the same moment. Returns the run ids."""
    replies = await asyncio.gather(*(
        client.post(
            "/api/runs",
            json={"question": f"Question {i}?", "dataset": "music", "rule": None, "origin": "api"},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        for i in range(5)
    ))
    # All five accepted at once: the reply doesn't wait for the model.
    assert [r.status_code for r in replies] == [202] * 5
    return [r.json()["id"] for r in replies]


async def statuses(client) -> Counter:
    runs = (await client.get("/api/runs")).json()["runs"]
    return Counter(r["status"] for r in runs)


async def test_limit_of_two_with_five_runs(fresh_schema):
    model = FakeModel(default=answer_reply(), hold=True)
    async with running_app(model, schema=fresh_schema, max_model_calls=2) as (client, app):
        gate = app.state.ctx.gate
        ids = await submit_five(client)

        # 1. Two calls are held open in the model; the other three wait at the gate.
        await model.wait_until(lambda: model.held == 2 and gate.waiting == 3)
        assert gate.limit == 2 and gate.in_flight == 2

        # 2. All five runs are visible, none finished: 2 calling the model, 3 waiting.
        assert await statuses(client) == Counter({"running": 2, "waiting_for_model": 3})

        # Nobody sneaks past the gate while nothing changes.
        await asyncio.sleep(0.2)
        assert model.started == 2 and model.in_flight == 2

        # 3. Release one call: that run finishes, and a waiting run starts its call within 1 s.
        model.release(1)
        await model.wait_until(lambda: model.started == 3 and model.held == 2, timeout=1.0)
        assert gate.in_flight == 2 and gate.waiting == 2

        # 4. Release the rest one at a time; never more than 2 at once.
        while model.finished < 5:
            await model.wait_until(lambda: model.held >= 1 or model.finished == 5)
            assert model.in_flight <= 2
            if model.held:
                model.release(1)
            await asyncio.sleep(0.01)

        finished = [await wait_for_status(client, i) for i in ids]
        assert [r["status"] for r in finished] == ["succeeded"] * 5
        assert model.peak == 2 and gate.peak == 2
        assert gate.in_flight == 0 and gate.waiting == 0

        # The trace shows the wait: the three runs that queued each logged it.
        waited = [r for r in finished if any(e["type"] == "waiting_for_model" for e in r["events"])]
        assert len(waited) == 3


async def test_the_limit_is_configurable(fresh_schema):
    """Same five runs with MAX_MODEL_CALLS=3: three in flight, two waiting, peak 3."""
    model = FakeModel(default=answer_reply(), hold=True)
    async with running_app(model, schema=fresh_schema, max_model_calls=3) as (client, app):
        gate = app.state.ctx.gate
        ids = await submit_five(client)

        await model.wait_until(lambda: model.held == 3 and gate.waiting == 2)
        assert await statuses(client) == Counter({"running": 3, "waiting_for_model": 2})

        while model.finished < 5:
            await model.wait_until(lambda: model.held >= 1 or model.finished == 5)
            model.release_all()
            await asyncio.sleep(0.01)

        finished = [await wait_for_status(client, i) for i in ids]
        assert [r["status"] for r in finished] == ["succeeded"] * 5
        assert model.peak == 3 and gate.peak == 3
