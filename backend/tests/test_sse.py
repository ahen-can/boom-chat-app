"""The live trace: GET /api/runs/{id}/events streams a run's events as Server-Sent Events
(contracts/http-api.md, research R7). Through the real routes and database, with FakeModel
and FakeMcp.

httpx's in-process test transport collects a whole response before returning it, so most
tests read streams that have already ended. The live test runs the app on a real local
port, to see messages arrive while the run is still going.

Needs the Compose database: `docker compose run --rm backend pytest tests/test_sse.py`
"""

import asyncio
import json
import os
import socket
import uuid
from contextlib import asynccontextmanager

import httpx
import pytest
import uvicorn

from fakes import FakeModel, answer_reply, tool_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

BODY = {"question": "How many tracks are there?", "dataset": "music", "rule": None, "origin": "api"}
QUERY = tool_reply("run_query", {"dataset": "music", "sql": "SELECT count(*) FROM tracks"}, note="Counting.")


def key():
    return {"Idempotency-Key": str(uuid.uuid4())}


def parse(text: str) -> list[dict]:
    """Split an event stream into messages: {"id", "event", "data"}. Comments (": ping") are skipped."""
    messages = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        msg = {}
        for line in block.split("\n"):
            if not line or line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            msg[field] = value[1:] if value.startswith(" ") else value
        if msg:
            msg["data"] = json.loads(msg["data"]) if "data" in msg else None
            messages.append(msg)
    return messages


async def start(client, body=BODY):
    r = await client.post("/api/runs", json=body, headers=key())
    assert r.status_code == 202
    return r.json()["id"]


async def stream(client, run_id, **kwargs):
    r = await client.get(f"/api/runs/{run_id}/events", timeout=10, **kwargs)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    return parse(r.text)


async def test_a_finished_run_streams_its_whole_trace_then_end(fresh_schema):
    model = FakeModel([QUERY, answer_reply("There are 3 tracks.")])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        run = await wait_for_status(client, run_id)
        messages = await stream(client, run_id)
    *trace, end = messages
    assert [(int(m["id"]), m["event"], m["data"]) for m in trace] == \
           [(e["seq"], e["type"], e["payload"]) for e in run["events"]]
    assert end["event"] == "end" and end["data"] == {"status": "succeeded"}
    assert "id" not in end  # not a stored event, so a reconnect never skips past it


async def test_last_event_id_and_after_replay_only_what_was_missed(fresh_schema):
    model = FakeModel([QUERY, answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        run = await wait_for_status(client, run_id)
        by_header = await stream(client, run_id, headers={"Last-Event-ID": "5"})
        by_param = await stream(client, run_id, params={"after": 5})
        everything = await stream(client, run_id, params={"after": 0})
    expected = [e["seq"] for e in run["events"] if e["seq"] > 5]
    assert expected  # the run has more than 5 events, or this test proves nothing
    assert [int(m["id"]) for m in by_header if "id" in m] == expected
    assert [int(m["id"]) for m in by_param if "id" in m] == expected
    assert len(everything) == len(run["events"]) + 1


async def test_the_header_wins_over_the_parameter(fresh_schema):
    """A browser reconnecting sends Last-Event-ID but keeps the URL it first opened."""
    model = FakeModel([answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        run = await wait_for_status(client, run_id)
        last = run["events"][-1]["seq"]
        messages = await stream(client, run_id, params={"after": 0}, headers={"Last-Event-ID": str(last - 1)})
    assert [int(m["id"]) for m in messages if "id" in m] == [last]


async def test_a_bad_cursor_is_rejected(fresh_schema):
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (client, _):
        run_id = await start(client)
        r = await client.get(f"/api/runs/{run_id}/events", headers={"Last-Event-ID": "seven"})
    assert r.status_code == 422


async def test_a_stream_opened_before_the_events_exist_still_gets_them(fresh_schema):
    """It polls, not just replays: opened while the model call is held, it ends with
    events that were written after it connected."""
    model = FakeModel([QUERY, answer_reply()], hold=True)
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        await model.wait_until(lambda: model.held == 1)
        reading = asyncio.create_task(stream(client, run_id))
        await asyncio.sleep(0.6)  # a few polls with nothing new
        assert not reading.done()
        model.release_all()
        model.hold = False
        messages = await asyncio.wait_for(reading, 10)
    events = [m["event"] for m in messages]
    assert "tool_call_finished" in events and events[-1] == "end"


async def test_clarification_ends_the_stream(fresh_schema):
    question = {"field": "tracks.length", "question": "Seconds or milliseconds?"}
    model = FakeModel([tool_reply("ask_user_clarification", question)])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        messages = await asyncio.wait_for(stream(client, run_id), 10)
    assert "clarification_requested" in [m["event"] for m in messages]
    assert messages[-1]["event"] == "end" and messages[-1]["data"] == {"status": "needs_clarification"}


async def test_an_unknown_run_is_404(fresh_schema):
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (client, _):
        r = await client.get(f"/api/runs/{uuid.uuid4()}/events")
    assert r.status_code == 404 and r.json()["error"] == "run_not_found"


async def test_secrets_arrive_redacted(fresh_schema):
    secret = "sk_test_" + "a1b2c3d4e5f6g7h8i9j0"
    leaky = tool_reply("run_query", {"dataset": "music", "sql": f"SELECT '{secret}'"})
    model = FakeModel([leaky, answer_reply()])
    async with running_app(model, schema=fresh_schema) as (client, _):
        run_id = await start(client)
        await wait_for_status(client, run_id)
        r = await client.get(f"/api/runs/{run_id}/events")
    assert secret not in r.text
    assert "tool_call_started" in r.text


async def test_the_stream_never_ends_before_the_final_event(fresh_schema):
    """Read while the run finishes, many times: the last message before `end` must be the
    final status event. Timing-based, so it repeats."""
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (client, _):
        for _ in range(15):
            run_id = await start(client)
            messages = await asyncio.wait_for(stream(client, run_id), 10)
            assert messages[-1]["event"] == "end"
            assert messages[-2]["event"] == "status" and messages[-2]["data"] == {"status": "succeeded"}



class FinishBetweenReads:
    """Stands in for the pool while a stream reads. Right after the stream's first read of
    a poll (whichever it is), it finishes the run from another connection: the final
    status and its event, in one transaction as the executor does (D45). That's the worst
    moment for the stream, made certain instead of left to luck."""

    def __init__(self, pool, run_id):
        self.pool, self.run_id, self.armed = pool, run_id, True

    @asynccontextmanager
    async def connection(self):
        async with self.pool.connection() as conn:
            yield _Conn(conn, self)

    async def finish(self):
        from app.runs.events import append_event
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE runs SET status = 'succeeded', finished_at = now() WHERE id = %s",
                               (self.run_id,))
            await append_event(conn, self.run_id, "status", {"status": "succeeded"}, redact=lambda x: x)


class _Conn:
    def __init__(self, conn, owner):
        self.conn, self.owner = conn, owner

    async def execute(self, query, params=None):
        result = await self.conn.execute(query, params)
        if self.owner.armed and ("SELECT status" in query or "FROM run_events" in query):
            self.owner.armed = False
            await self.owner.finish()
        return result


async def test_a_run_finishing_between_the_two_reads_loses_no_event(fresh_schema):
    model = FakeModel([answer_reply()], hold=True)  # held forever: the test finishes the run itself
    async with running_app(model, schema=fresh_schema) as (client, app):
        run_id = await start(client)
        await model.wait_until(lambda: model.held == 1)
        ctx = app.state.ctx
        real = ctx.pool
        ctx.pool = FinishBetweenReads(real, run_id)
        try:
            messages = await asyncio.wait_for(stream(client, run_id), 10)
        finally:
            ctx.pool = real
            model.release_all()
    assert messages[-1] == {"event": "end", "data": {"status": "succeeded"}}
    assert messages[-2]["event"] == "status" and messages[-2]["data"] == {"status": "succeeded"}

# ------------------------------------------------------------ live, over a real port

@asynccontextmanager
async def served(app):
    """Run the (already started) app on a free local port with uvicorn."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        await task


async def test_messages_arrive_while_the_run_is_still_going(fresh_schema):
    model = FakeModel([QUERY, answer_reply()], hold=True)
    async with running_app(model, schema=fresh_schema) as (client, app), served(app) as url:
        run_id = await start(client)
        await model.wait_until(lambda: model.held == 1)
        seen = []
        async with httpx.AsyncClient(base_url=url, timeout=10) as live:
            async with live.stream("GET", f"/api/runs/{run_id}/events") as r:
                buffer = ""
                async for chunk in r.aiter_text():
                    buffer += chunk
                    seen = parse(buffer)
                    if any(m["event"] == "model_call_started" for m in seen) and model.held == 1:
                        # A message arrived while the model call is still frozen: live.
                        run = (await client.get(f"/api/runs/{run_id}")).json()
                        assert run["status"] == "running"
                        model.hold = False
                        model.release_all()
                    if seen and seen[-1]["event"] == "end":
                        break
    assert seen[-1]["data"] == {"status": "succeeded"}
    assert "tool_call_finished" in [m["event"] for m in seen]
