"""The fake model itself: scripted replies, and holding calls open until released.
These tests double as a worked example of how the limit test (step 3a) will use it."""

import asyncio

import pytest

from app.agent.model import ModelError
from fakes import FakeModel, FakeTools, text_reply, tool_reply


async def test_replays_the_script_in_order_and_records_what_it_was_sent():
    model = FakeModel([tool_reply("list_tables", {"dataset": "music"}), text_reply("4 tables")])
    first = await model.complete([{"role": "user", "content": "hi"}], [])
    second = await model.complete([{"role": "user", "content": "hi"}, first.as_message()], [])
    assert first.tool_calls[0].name == "list_tables" and second.content == "4 tables"
    assert len(model.calls) == 2 and model.calls[1][1]["role"] == "assistant"


async def test_a_scripted_error_is_raised():
    model = FakeModel([ModelError("out_of_credits", "HTTP 402", retryable=False)])
    with pytest.raises(ModelError):
        await model.complete([], [])


async def test_running_out_of_script_is_a_loud_test_failure():
    with pytest.raises(AssertionError, match="ran out"):
        await FakeModel([]).complete([], [])


async def test_hold_open_then_release_one_at_a_time():
    model = FakeModel(default=text_reply("ok"), hold=True)

    # Five calls start at once. With hold=True each one freezes inside complete().
    tasks = [asyncio.create_task(model.complete([], [])) for _ in range(5)]
    await model.wait_until(lambda: model.held == 5)
    assert model.in_flight == 5 and model.finished == 0

    model.release(1)  # let the oldest one finish
    await model.wait_until(lambda: model.finished == 1)
    assert model.in_flight == 4

    model.release_all()
    results = await asyncio.gather(*tasks)
    assert [r.content for r in results] == ["ok"] * 5
    assert model.peak == 5  # nothing limited them here: limiting is the gate's job (step 3a)


async def test_fake_tools_return_canned_results_and_record_calls():
    tools = FakeTools({"run_query": {"columns": ["n"], "rows": [[6005]]},
                       "describe_table": lambda args: {"table": args["table"]}})
    assert (await tools.call("run_query", {"sql": "select 1"}))["rows"] == [[6005]]
    assert await tools.call("describe_table", {"table": "plays"}) == {"table": "plays"}
    assert tools.calls[0] == ("run_query", {"sql": "select 1"})
