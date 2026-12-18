"""ModelGate on its own: the limit, the counters, the callbacks, and that a slot is always
given back. No database, no network: FakeModel holds calls open so the test can look.

The graded test (test_concurrency.py) proves the same limit end to end, through the API."""

import asyncio

import pytest

from app.agent.gate import ModelGate
from app.agent.model import ModelError
from app.agent.retry import RetryPolicy, call_model
from fakes import FakeModel, text_reply


async def through_gate(gate: ModelGate, model: FakeModel, log: list | None = None, name: str = ""):
    """One model call that takes a slot first, recording the callbacks."""
    async def on_wait():
        log.append(f"{name} waits")

    async def on_acquire():
        log.append(f"{name} gets a slot")

    kwargs = {"on_wait": on_wait, "on_acquire": on_acquire} if log is not None else {}
    async with gate.slot(**kwargs):
        if log is not None:
            log.append(f"{name} calls")
        return await model.complete([], [])


async def test_never_more_than_the_limit():
    gate, model = ModelGate(2), FakeModel(default=text_reply("ok"), hold=True)
    tasks = [asyncio.create_task(through_gate(gate, model)) for _ in range(5)]

    await model.wait_until(lambda: model.held == 2 and gate.waiting == 3)
    assert gate.snapshot() == {"limit": 2, "in_flight": 2, "waiting": 3, "peak": 2}

    model.release(1)  # one finishes, so one waiting call gets its slot
    await model.wait_until(lambda: model.started == 3 and model.held == 2)
    assert gate.in_flight == 2 and gate.waiting == 2

    while not all(t.done() for t in tasks):
        model.release_all()
        await asyncio.sleep(0.01)
    assert model.peak == 2 and gate.peak == 2
    assert gate.snapshot() == {"limit": 2, "in_flight": 0, "waiting": 0, "peak": 2}


async def test_callbacks_fire_only_for_a_call_that_had_to_wait():
    gate, model, log = ModelGate(1), FakeModel(default=text_reply("ok"), hold=True), []
    a = asyncio.create_task(through_gate(gate, model, log, "A"))
    await model.wait_until(lambda: model.held == 1)
    b = asyncio.create_task(through_gate(gate, model, log, "B"))
    await model.wait_until(lambda: gate.waiting == 1)

    model.release(1)
    await model.wait_until(lambda: model.held == 1)
    model.release(1)
    await asyncio.gather(a, b)
    # A found a free slot: no callbacks. B waited: told before waiting, and once it got in.
    assert log == ["A calls", "B waits", "B gets a slot", "B calls"]


async def test_first_come_first_served():
    gate, model, order = ModelGate(1), FakeModel(default=text_reply("ok"), hold=True), []

    async def call(name):
        async with gate.slot():
            order.append(name)
            await model.complete([], [])

    first = asyncio.create_task(call("first"))
    await model.wait_until(lambda: model.held == 1)
    rest = []
    for name in ["second", "third", "fourth"]:
        rest.append(asyncio.create_task(call(name)))
        await model.wait_until(lambda n=len(rest): gate.waiting == n)

    while not all(t.done() for t in [first, *rest]):
        model.release_all()
        await asyncio.sleep(0.01)
    assert order == ["first", "second", "third", "fourth"]


async def test_a_run_cancelled_while_waiting_leaves_nothing_behind():
    gate, model = ModelGate(1), FakeModel(default=text_reply("ok"), hold=True)
    a = asyncio.create_task(through_gate(gate, model))
    await model.wait_until(lambda: model.held == 1)
    b = asyncio.create_task(through_gate(gate, model))
    await model.wait_until(lambda: gate.waiting == 1)

    b.cancel()
    with pytest.raises(asyncio.CancelledError):
        await b
    assert gate.waiting == 0 and gate.in_flight == 1

    model.release(1)
    await a
    assert gate.in_flight == 0
    # The slot came back: a new call goes straight through.
    model.hold = False
    assert (await through_gate(gate, model)).content == "ok"


async def test_an_error_during_the_call_still_gives_the_slot_back():
    gate = ModelGate(1)
    model = FakeModel([ModelError("auth_failed", "401", retryable=False)])
    with pytest.raises(ModelError):
        await through_gate(gate, model)
    assert gate.in_flight == 0
    assert (await through_gate(gate, FakeModel([text_reply("ok")]))).content == "ok"


async def test_a_call_waiting_to_retry_lets_another_run_use_its_slot():
    """Decision D21 with the real gate: limit 1. A's first attempt fails with a retryable
    error. While A sleeps before retrying, B takes the free slot and finishes."""
    gate = ModelGate(1)
    model_a = FakeModel([ModelError("provider_rate_limited", "429", retryable=True), text_reply("A done")])
    model_b = FakeModel([text_reply("B done")])
    a_sleeping, wake_a, finished = asyncio.Event(), asyncio.Event(), []

    async def controlled_sleep(seconds):
        a_sleeping.set()
        await wake_a.wait()

    async def run_a():
        reply, attempts = await call_model(model_a, [], [], slot=gate.slot, policy=RetryPolicy(),
                                           sleep=controlled_sleep)
        finished.append((reply.content, attempts))

    a = asyncio.create_task(run_a())
    await a_sleeping.wait()
    assert gate.in_flight == 0, "A gave its slot back before sleeping"

    reply, _ = await call_model(model_b, [], [], slot=gate.slot)  # B goes straight in
    finished.append((reply.content, 1))

    wake_a.set()
    await a
    assert finished == [("B done", 1), ("A done", 2)]
    assert gate.peak == 1


def test_the_limit_must_be_at_least_one():
    with pytest.raises(ValueError):
        ModelGate(0)
