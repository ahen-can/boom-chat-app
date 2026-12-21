"""The command-line client (app/cli.py, contracts/cli.md), through the real routes and
database with FakeModel and FakeMcp. The CLI gets its HTTP client as an argument, so these
tests wire it straight into the app and wrap it to drop connections on purpose.

Needs the Compose database: `docker compose run --rm backend pytest tests/test_cli.py`
"""

import io
import os

import httpx
import pytest

from app import cli
from fakes import FakeModel, answer_reply, tool_reply
from harness import running_app, wait_for_status

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

QUERY = tool_reply("run_query", {"dataset": "music", "sql": "SELECT count(*) FROM tracks"}, note="Counting.")
MAPPING = {"tracks_table": "tracks", "track_id": "id", "artist": "artist_id", "duration": "length",
           "duration_unit": "ms", "plays_table": "plays", "plays_track": "track_id", "played_at": "played_at",
           "listener_column": "listener_id", "listeners_table": "listeners", "listener_id_column": "id",
           "listener_handle_column": "handle"}
PLAIN = 2  # seeded question without a rule: a plain answer ends it (question 1 has the playlist rule)
PLAYLIST = tool_reply("submit_answer", {
    "headline": "A 29-minute playlist.", "kind": "recommendation", "field_mapping": MAPPING,
    "selections": [{"id": "101", "label": "Arcade Club - Half Hours", "reason": "played last week"}]})


async def no_wait(_seconds):
    pass


class Drops(httpx.AsyncBaseTransport):
    """Passes requests to the app, but loses the response of the first `post_drops` POSTs
    after the app has handled them, and cuts the first `stream_cuts` event streams after
    `keep` messages."""

    def __init__(self, inner, *, post_drops=0, stream_cuts=0, keep=3):
        self.inner, self.post_drops, self.stream_cuts, self.keep = inner, post_drops, stream_cuts, keep
        self.posts, self.streams = 0, []

    async def handle_async_request(self, request):
        response = await self.inner.handle_async_request(request)
        if request.method == "POST":
            self.posts += 1
            if self.posts <= self.post_drops:
                await response.aread()
                raise httpx.ConnectError("connection lost after the request was sent")
        if request.url.path.endswith("/events"):
            self.streams.append(request.headers.get("last-event-id"))
            if len(self.streams) <= self.stream_cuts:
                body = (await response.aread()).decode()
                kept = "".join(m + "\n\n" for m in body.split("\n\n")[: self.keep])
                return httpx.Response(200, headers=response.headers, stream=_Cut(kept.encode()))
        return response


class _Cut(httpx.AsyncByteStream):
    def __init__(self, data):
        self.data = data

    async def __aiter__(self):
        yield self.data
        raise httpx.ReadError("stream cut")


def client_for(app, **drops):
    transport = Drops(httpx.ASGITransport(app=app), **drops)
    return httpx.AsyncClient(transport=transport, base_url="http://test", timeout=10), transport


async def runs_in(client):
    return (await client.get("/api/runs")).json()["runs"]


async def test_a_lost_response_is_retried_with_the_same_key_and_makes_one_run(fresh_schema):
    model = FakeModel([QUERY, answer_reply("There are 3 tracks.")])
    async with running_app(model, schema=fresh_schema) as (plain, app):
        client, transport = client_for(app, post_drops=2)
        out = io.StringIO()
        code = await cli.run_question(PLAIN, client=client, out=out, sleep=no_wait)
        runs = await runs_in(plain)
    assert transport.posts == 3          # two lost responses, then the answer
    assert len(runs) == 1                # but only one run
    assert model.started == 2            # and one run's worth of model calls
    assert code == 0
    assert "There are 3 tracks." in out.getvalue()


async def test_it_gives_up_after_five_tries(fresh_schema):
    async with running_app(FakeModel(default=answer_reply()), schema=fresh_schema) as (plain, app):
        client, transport = client_for(app, post_drops=99)
        out = io.StringIO()
        code = await cli.run_question(1, client=client, out=out, sleep=no_wait)
    assert transport.posts == 5 and code == 1
    assert "could not reach the backend" in out.getvalue().lower()
    assert len(cli.RETRY_DELAYS) == 4


async def test_a_cut_stream_resumes_without_missing_or_repeating_a_line(fresh_schema):
    model = FakeModel([QUERY, answer_reply("There are 3 tracks.")] * 2)  # two runs: whole, then cut
    async with running_app(model, schema=fresh_schema) as (plain, app):
        whole = io.StringIO()
        await cli.run_question(PLAIN, client=client_for(app)[0], out=whole, sleep=no_wait)
        client, transport = client_for(app, stream_cuts=1, keep=3)
        cut = io.StringIO()
        code = await cli.run_question(PLAIN, client=client, out=cut, sleep=no_wait)
    assert transport.streams == [None, "3"]   # reconnected after the 3rd event
    strip = lambda text: [l for l in text.splitlines() if not l.startswith("run ")]  # run ids differ
    assert strip(cut.getvalue()) == strip(whole.getvalue())
    assert code == 0


async def test_the_trace_and_the_answer_are_printed(fresh_schema):
    model = FakeModel([QUERY, answer_reply("There are 3 tracks.")])
    async with running_app(model, schema=fresh_schema) as (plain, app):
        out = io.StringIO()
        await cli.run_question(PLAIN, client=client_for(app)[0], out=out, sleep=no_wait)
        run_id = (await runs_in(plain))[0]["id"]
    text = out.getvalue()
    assert "Counting." in text
    assert "run_query" in text and "SELECT count(*) FROM tracks" in text
    assert text.index("run_query") < text.index("There are 3 tracks.")
    assert f"run {run_id}" in text


async def check_passes(**kwargs):
    return {"passed": True, "violations": [],
            "data": {"listener_id": 1, "total_ms": 1_740_000, "items": [{"track": 101, "duration": 245_000}],
                     "db_now": "2026-12-19T16:00:00+00:00", "queries": ["SELECT 1"]}}


async def check_fails(**kwargs):
    return {"passed": False, "violations": ["total 31:10 is outside 28-30 min"], "data": {}}


@pytest.mark.parametrize("script, check, expected, words", [
    ([PLAYLIST], check_passes, 0, ["rule check: passed", "29 min 0 s", "asha_commutes = listener id 1",
                                   "Arcade Club - Half Hours", "4 min 5 s"]),
    ([PLAYLIST], check_fails, 2, ["rule check: FAILED", "total 31:10 is outside 28-30 min"]),
    ([tool_reply("ask_user_clarification", {"field": "tracks.length", "question": "Seconds or milliseconds?"})],
     None, 3, ["Open the app and answer: Seconds or milliseconds?", "http://test/#run="]),
    ([], None, 1, ["step"]),  # the default reply below loops until the step cap
])
async def test_exit_codes_follow_the_contract(fresh_schema, script, check, expected, words, monkeypatch):
    monkeypatch.delenv("PAGE_URL", raising=False)  # Compose sets it in the container; here the link uses the API's address
    model = FakeModel(script, default=QUERY)
    async with running_app(model, schema=fresh_schema, check_rule=check, max_steps=3) as (plain, app):
        out = io.StringIO()
        code = await cli.run_question(1, client=client_for(app)[0], out=out, sleep=no_wait)
    assert code == expected, out.getvalue()
    for w in words:
        assert w in out.getvalue(), (w, out.getvalue())


async def test_the_answer_link_uses_the_page_address_when_set(fresh_schema, monkeypatch):
    # The CLI runs inside the container, where the backend is on 8000; the browser may use
    # another port (APP_PORT), which Compose passes as PAGE_URL (D63).
    monkeypatch.setenv("PAGE_URL", "http://localhost:8090")
    ask = tool_reply("ask_user_clarification", {"field": "tracks.length", "question": "Seconds or milliseconds?"})
    async with running_app(FakeModel([ask], default=QUERY), schema=fresh_schema, max_steps=3) as (plain, app):
        out = io.StringIO()
        code = await cli.run_question(1, client=client_for(app)[0], out=out, sleep=no_wait)
    assert code == 3 and "http://localhost:8090/#run=" in out.getvalue(), out.getvalue()


async def test_a_failure_leads_with_the_message_and_keeps_the_detail_in_the_trace(fresh_schema):
    """T046: the catalogue message is the result; the status code and request id appear once, in the trace."""
    from app.agent.model import ModelError
    model = FakeModel([ModelError("auth_failed", "HTTP 403 request_id=req_7f3a", retryable=False)])
    async with running_app(model, schema=fresh_schema) as (plain, app):
        out = io.StringIO()
        code = await cli.run_question(PLAIN, client=client_for(app)[0], out=out, sleep=no_wait)
    text = out.getvalue()
    assert code == 1
    result = text[text.index("FAILED: "):]
    assert "API key" in result.splitlines()[0]          # the catalogue message, first
    assert "req_7f3a" not in result                      # no technical detail in the result
    assert text.count("req_7f3a") == 1 and text.index("req_7f3a") < text.index("FAILED: ")  # once, in the trace


async def test_an_unknown_question_exits_1_with_the_reason(fresh_schema):
    async with running_app(FakeModel([answer_reply()]), schema=fresh_schema) as (plain, app):
        out = io.StringIO()
        code = await cli.run_question(999, client=client_for(app)[0], out=out, sleep=no_wait)
    assert code == 1 and "999" in out.getvalue()


async def test_no_follow_prints_the_run_and_returns_at_once(fresh_schema):
    model = FakeModel([answer_reply()], hold=True)
    async with running_app(model, schema=fresh_schema) as (plain, app):
        out = io.StringIO()
        code = await cli.run_question(PLAIN, client=client_for(app)[0], out=out, follow=False, sleep=no_wait)
        model.release_all()
    assert code == 0 and "run " in out.getvalue()


async def test_show_run_names_the_conversation_and_turn(fresh_schema):
    # D62: every run belongs to a conversation; a follow-up says which turn it is.
    model = FakeModel(default=answer_reply("Done."))
    async with running_app(model, schema=fresh_schema) as (plain, app):
        client = client_for(app)[0]
        await cli.run_question(PLAIN, client=client, out=io.StringIO(), sleep=no_wait)
        first = (await runs_in(plain))[0]
        r = await plain.post("/api/runs", json={"question": "And before that?", "conversation_id": first["conversation_id"]},
                             headers={"Idempotency-Key": "follow-up-1"})
        second = await wait_for_status(plain, r.json()["id"])
        one, two = io.StringIO(), io.StringIO()
        assert await cli.show_run(first["id"], client=client, out=one) == 0
        assert await cli.show_run(second["id"], client=client, out=two) == 0
    short = first["conversation_id"][:8]
    assert f"turn 1 of conversation {short}" in one.getvalue()
    assert f"turn 2 of conversation {short}" in two.getvalue()


async def test_list_show_and_questions(fresh_schema):
    model = FakeModel([QUERY, answer_reply("There are 3 tracks.")])
    async with running_app(model, schema=fresh_schema) as (plain, app):
        client = client_for(app)[0]
        await cli.run_question(PLAIN, client=client, out=io.StringIO(), sleep=no_wait)
        run_id = (await runs_in(plain))[0]["id"]
        listed, shown, questions, missing = io.StringIO(), io.StringIO(), io.StringIO(), io.StringIO()
        assert await cli.list_runs(client=client, out=listed) == 0
        assert await cli.show_run(run_id, client=client, out=shown) == 0
        assert await cli.list_questions(client=client, out=questions) == 0
        assert await cli.show_run("00000000-0000-0000-0000-000000000000", client=client, out=missing) == 1
    assert " UTC " in listed.getvalue()
    assert run_id[:8] in listed.getvalue() and "succeeded" in listed.getvalue() and "There are 3 tracks." in listed.getvalue()
    assert "There are 3 tracks." in shown.getvalue() and "run_query" in shown.getvalue()
    assert "commute" in questions.getvalue() and "never run" in questions.getvalue()  # question 1
    assert "last run: succeeded" in questions.getvalue()                                 # question 2
    assert "No run" in missing.getvalue()
