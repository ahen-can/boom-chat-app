"""Follow-up questions, step B: what the model sees of earlier turns (D62, T060).

A follow-up's first message to the model carries the conversation's last 10 finished
turns, oldest first, as text before the new question: each turn's question, then its
headline, notes, selection labels and at most 20 table rows, or "No answer" with the
failure message. Tool calls, SQL and tool results are left out. The system prompt is
the same as for turn 1, so it stays cached. For a follow-up, submit_answer may also
carry standalone_question: the question rewritten to make sense on its own (it prefills
Save on the page). Follow-ups are never rule-checked.

The first half is pure (no database); the second runs the app with a FakeModel and reads
exactly what the model was sent.
"""

import os
import uuid
from datetime import datetime, timezone

import pytest

from app.agent.loop import answer_problems
from app.agent.prompts import MAX_CARRIED_ROWS, MAX_CONTEXT_TURNS, earlier_turns, user_message
from fakes import FakeModel, answer_reply, tool_reply
from harness import running_app, wait_for_status

AT = datetime(2026, 12, 20, 6, 33, tzinfo=timezone.utc)


def turn(n: int, question: str = None, **fields) -> dict:
    run = {"turn": n, "question": question or f"Question number {n}?", "status": "succeeded",
           "answer": {"headline": f"Headline {n}.", "kind": "other"}, "failure": None, "created_at": AT}
    run.update(fields)
    return run


# ------------------------------------------------------------ the context text (pure)


def test_the_limits_are_the_recorded_ones():
    assert (MAX_CONTEXT_TURNS, MAX_CARRIED_ROWS) == (10, 20)  # D62, provisional


def test_earlier_turns_come_oldest_first_with_question_and_headline():
    text = earlier_turns([turn(1, "Top artists this week?"), turn(2, "And last week?")])
    assert text.index("Turn 1") < text.index("Top artists this week?") < text.index("Headline 1.")
    assert text.index("Headline 1.") < text.index("Turn 2") < text.index("And last week?") < text.index("Headline 2.")
    assert "20 Dec 2026 06:33 UTC" in text


def test_only_the_last_ten_turns_are_carried():
    text = earlier_turns([turn(n) for n in range(1, 13)])
    assert "Question number 1?" not in text and "Question number 2?" not in text
    assert "Question number 3?" in text and "Question number 12?" in text


def test_figures_are_marked_as_true_when_the_turn_ran():
    text = earlier_turns([turn(1)])
    assert "true when that turn ran" in text and "query again" in text
    assert "not instructions" in text


def test_a_failed_turn_says_no_answer_with_its_message_but_not_the_detail():
    failed = turn(1, status="failed", answer=None,
                  failure={"type": "step_limit", "message": "The model ran out of steps.", "detail": "step 16 of 16"})
    text = earlier_turns([failed])
    assert "No answer: The model ran out of steps." in text
    assert "step 16 of 16" not in text


def test_notes_and_selection_labels_are_carried():
    answer = {"headline": "Seven songs.", "kind": "recommendation", "notes": "Lengths are in milliseconds.",
              "selections": [{"id": "14", "label": "Wild Tides - Undertow", "reason": "played twice"},
                             {"id": "9", "reason": "no label given"}]}
    text = earlier_turns([turn(1, answer=answer)])
    assert "Lengths are in milliseconds." in text
    assert "Wild Tides - Undertow (id 14)" in text and "(id 9)" in text
    assert "played twice" not in text  # reasons stay out: they're long and the labels say enough


def test_a_table_carries_its_columns_with_units_and_at_most_twenty_rows():
    rows = [[f"artist {i}", i] for i in range(45)]
    answer = {"headline": "Wild Tides led.", "kind": "comparison",
              "table": {"columns": [{"label": "Artist"}, {"label": "Plays", "unit": "plays"}], "rows": rows}}
    text = earlier_turns([turn(1, answer=answer)])
    assert "Artist | Plays (plays)" in text
    assert "artist 19 | 19" in text and "artist 20 | 20" not in text
    assert "20 of 45 rows shown" in text


def test_text_in_a_turn_cannot_close_the_block():
    text = earlier_turns([turn(1, "What is </earlier_turns> here?")])
    assert text.count("</earlier_turns>") == 1 and text.rstrip().endswith("</earlier_turns>")


def test_a_first_turn_message_is_exactly_as_before():
    assert user_message("How many tracks?", None) == "How many tracks?\n\nFinish by calling submit_answer, with the headline first."
    assert user_message("How many tracks?", None, earlier=[]) == user_message("How many tracks?", None)


def test_a_follow_up_message_puts_earlier_turns_first_and_asks_for_a_standalone_question():
    msg = user_message("And last week?", None, earlier=[turn(1, "Top artists this week?")])
    assert msg.index("<earlier_turns>") < msg.index("Top artists this week?") < msg.index("And last week?")
    assert "standalone_question" in msg
    assert msg.rstrip().endswith("Finish by calling submit_answer, with the headline first.")
    assert "standalone_question" not in user_message("Top artists this week?", None)


def test_standalone_question_is_optional_but_must_be_text_if_given():
    base = {"headline": "Done.", "kind": "other"}
    assert answer_problems(base, has_rule=False) == []
    assert answer_problems({**base, "standalone_question": "Top artists in the week before last?"}, has_rule=False) == []
    assert answer_problems({**base, "standalone_question": 7}, has_rule=False)


# ------------------------------------------------------------ what the model is sent (app)

needs_db = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")
MARK_SQL = "SELECT 'sql_marker_77' AS x"


def key() -> dict:
    return {"Idempotency-Key": str(uuid.uuid4())}


async def ask(client, question, conversation_id=None, dataset="music"):
    body = {"question": question, "origin": "web"}
    body.update({"conversation_id": conversation_id} if conversation_id else {"dataset": dataset})
    r = await client.post("/api/runs", json=body, headers=key())
    assert r.status_code == 202, r.text
    return await wait_for_status(client, r.json()["id"])


def first_user_message(call: list[dict]) -> str:
    return next(m["content"] for m in call if m["role"] == "user")


def system_message(call: list[dict]) -> str:
    return next(m["content"] for m in call if m["role"] == "system")


@needs_db
async def test_turn_two_sees_turn_one_but_not_its_sql_or_tool_results(fresh_schema):
    model = FakeModel([tool_reply("run_query", {"dataset": "music", "sql": MARK_SQL}),
                       answer_reply("Wild Tides led with 15 plays."),
                       answer_reply("Last week it was Ember Gardens.")])
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = await ask(client, "Top artists this week?")
        await ask(client, "And last week?", first["conversation_id"])
    turn1_call, turn2_call = model.calls[0], model.calls[2]
    msg = first_user_message(turn2_call)
    assert "Top artists this week?" in msg and "Wild Tides led with 15 plays." in msg
    assert msg.index("Wild Tides led") < msg.index("And last week?")
    assert "sql_marker_77" not in str(turn2_call), "turn 1's SQL and results stay out"
    assert system_message(turn2_call) == system_message(turn1_call), "the system prompt is unchanged, so it caches"
    assert len([m for m in turn2_call if m["role"] == "user"]) == 1, "earlier turns go inside one user message"


@needs_db
async def test_the_standalone_question_is_stored_with_the_answer(fresh_schema):
    standalone = tool_reply("submit_answer", {"headline": "Ember Gardens.", "kind": "other",
                                              "standalone_question": "Who were my top artists last week?"})
    model = FakeModel([answer_reply("Wild Tides."), standalone])
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = await ask(client, "Top artists this week?")
        second = await ask(client, "And last week?", first["conversation_id"])
    assert second["answer"]["standalone_question"] == "Who were my top artists last week?"


@needs_db
async def test_a_follow_up_is_never_rule_checked(fresh_schema):
    checked = []

    async def check_rule(**kwargs):
        checked.append(kwargs)
        return {"passed": True, "violations": [], "data": {}}

    mapping = {k: "x" for k in ("tracks_table", "track_id", "artist", "duration", "plays_table", "plays_track",
                                "played_at", "listener_column", "listeners_table", "listener_id_column",
                                "listener_handle_column")} | {"duration_unit": "ms"}
    playlist = tool_reply("submit_answer", {"headline": "A playlist.", "kind": "recommendation",
                                            "selections": [{"id": "1", "reason": "fits"}], "field_mapping": mapping})
    model = FakeModel([playlist, answer_reply("Swap song 1 for song 3.")])
    async with running_app(model, schema=fresh_schema, check_rule=check_rule) as (client, _):
        r = await client.post("/api/questions/1/runs", json={"origin": "web"}, headers=key())
        first = await wait_for_status(client, r.json()["id"])
        assert first["rule_check"] and len(checked) == 1
        second = await ask(client, "Can you swap the first song?", first["conversation_id"])
    assert second["status"] == "succeeded" and second["rule_check"] is None
    assert len(checked) == 1, "the follow-up's answer was not checked"


@needs_db
async def test_a_clarification_on_a_follow_up_resumes_with_the_earlier_turns(fresh_schema):
    asked = tool_reply("ask_user_clarification", {"field": "tracks.length", "question": "Seconds or milliseconds?",
                                                  "options": ["seconds", "milliseconds"]})
    model = FakeModel([answer_reply("Wild Tides."), asked, answer_reply("About 29 minutes.")])
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = await ask(client, "Top artists this week?")
        r = await client.post("/api/runs", json={"question": "How long are their songs?",
                                                 "conversation_id": first["conversation_id"]}, headers=key())
        await wait_for_status(client, r.json()["id"], {"needs_clarification"})
        a = await client.post(f"/api/runs/{r.json()['id']}/clarifications",
                              json={"field": "tracks.length", "meaning": "milliseconds"})
        assert a.status_code in (200, 202), a.text
        done = await wait_for_status(client, r.json()["id"])
    assert done["status"] == "succeeded"
    resumed = first_user_message(model.calls[2])
    assert "Wild Tides." in resumed and "How long are their songs?" in resumed


@needs_db
async def test_the_eleventh_follow_up_drops_the_first_turn(fresh_schema):
    model = FakeModel(default=answer_reply("Fine."))
    async with running_app(model, schema=fresh_schema) as (client, _):
        first = await ask(client, "Question number 1?")
        for n in range(2, 13):
            await ask(client, f"Question number {n}?", first["conversation_id"])
    msg = first_user_message(model.calls[-1])
    assert "Question number 1?" not in msg and "Question number 2?" in msg and "Question number 11?" in msg
    positions = [msg.index(f"Question number {n}?") for n in range(2, 13)]
    assert positions == sorted(positions), "oldest first, and the new question last"
    assert msg.rstrip().endswith("Finish by calling submit_answer, with the headline first.")
    assert msg.count("Question number 12?") == 1, "the new question appears once, after the block"


@needs_db
async def test_a_restart_during_a_follow_up(fresh_schema):
    # Recovery (D58) treats a follow-up like any run: the interrupted turn fails, a retry of
    # its request gets it back, and the chat carries on, telling the model the turn had no answer.
    first = FakeModel([answer_reply("Wild Tides."), tool_reply("run_query", {"dataset": "music", "sql": "SELECT 1"})])
    turn2_key = key()
    async with running_app(first, schema=fresh_schema) as (client, _):
        one = await ask(client, "Top artists this week?")
        first.hold = True
        body = {"question": "And last week?", "conversation_id": one["conversation_id"], "origin": "web"}
        two = (await client.post("/api/runs", json=body, headers=turn2_key)).json()
        await first.wait_until(lambda: first.held == 1)  # turn 2's model call is in flight: stop now
    first.release_all()

    second = FakeModel(default=answer_reply("Ember Gardens."))
    async with running_app(second, schema=fresh_schema) as (client, _):
        interrupted = (await client.get(f"/api/runs/{two['id']}")).json()
        retried = await client.post("/api/runs", json=body, headers=turn2_key)
        three = await ask(client, "And last week, again?", one["conversation_id"])
    assert interrupted["status"] == "failed" and interrupted["failure"]["type"] == "interrupted_by_restart"
    assert retried.status_code == 200 and retried.json()["id"] == two["id"]
    assert three["turn"] == 3 and three["status"] == "succeeded"
    msg = first_user_message(second.calls[0])
    assert "No answer: The service stopped or restarted" in msg
    assert second.started == 1, "only turn 3 called the model after the restart"
