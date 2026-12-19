"""The agent loop: model -> tools -> model ... until a valid submit_answer, or the step cap.

run_loop gets everything outside it as arguments, so these tests need no database, no
network and no key:
  call_model(messages, tools, step)  the gate + retries + model in production; here FakeModel
  tools.call(name, arguments)        the MCP client in production; here FakeTools
  emit(type, payload)                append_event in production; here a list
  check_rule(...)                    verify_playlist in production; here a stub

One step is one model call. Broken replies (raw tool-call text, a reply cut off by
max_tokens, text with no tool call, an invalid submit_answer) cost a step and get one
corrective message; the same problem a second time fails the run.
"""

import json

import pytest

from app.agent.loop import run_loop
from app.agent.model import ModelError, ModelReply, ToolCall, Usage
from fakes import FakeModel, FakeTools, answer_reply, text_reply, tool_reply

SYSTEM = "You answer questions about the music dataset."
QUESTION = "How many tracks are there?"
SCHEMAS = [{"type": "function", "function": {"name": "run_query", "parameters": {"type": "object"}}}]
RULE = {"type": "playlist", "listener": "asha_commutes", "window_days": 30,
        "min_minutes": 28, "max_minutes": 30, "unique_by": "artist"}
MAPPING = {"tracks_table": "tracks", "track_id": "id", "artist": "artist_id", "duration": "length",
           "duration_unit": "ms", "plays_table": "plays", "plays_track": "track_id", "played_at": "played_at",
           "listener_column": "listener_id", "listeners_table": "listeners", "listener_id_column": "id",
           "listener_handle_column": "handle"}


def call(name, arguments=None, id_=None):
    return ToolCall(id=id_ or f"c-{name}", name=name, arguments=json.dumps(arguments or {}))


def reply(*calls, content=None, reasoning=None, finish="tool_calls"):
    return ModelReply(content=content, tool_calls=list(calls), reasoning_content=reasoning,
                      finish_reason=finish, usage=Usage(prompt_tokens=100, completion_tokens=20))


RAW_TOOL_TEXT = ModelReply(content="<｜tool▁calls▁begin｜>run_query ...", finish_reason="stop",
                           malformed="raw tool-call text in content")
CUT_OFF = ModelReply(content=None, finish_reason="length", usage=Usage(prompt_tokens=100, completion_tokens=64,
                                                                       reasoning_tokens=64))
PLAYLIST_ANSWER = {"headline": "Here is a 29-minute playlist.", "kind": "recommendation",
                   "selections": [{"id": "101", "label": "A - Song", "reason": "played last week"}],
                   "field_mapping": MAPPING}


class Run:
    """One loop run with fakes, and what it recorded."""

    def __init__(self, script, *, tools=None, rule=None, rule_result=None, max_steps=12, resend_reasoning=True,
                 max_tool_calls=8):
        self.model = FakeModel(script)
        self.tools = tools or FakeTools({"run_query": {"columns": ["count"], "rows": [[1556]], "row_count": 1,
                                                       "truncated": False}})
        self.events: list[tuple[str, dict]] = []
        self.steps: list[int] = []
        self.rule_calls: list[dict] = []
        self.rule = rule
        self.rule_result = rule_result or {"passed": True, "violations": [], "data": {}}
        self.max_steps = max_steps
        self.resend_reasoning = resend_reasoning
        self.max_tool_calls = max_tool_calls

    async def call_model(self, messages, tools, step):
        self.steps.append(step)
        return await self.model.complete(messages, tools)

    async def emit(self, type_, payload):
        self.events.append((type_, payload))

    async def check_rule(self, **kwargs):
        self.rule_calls.append(kwargs)
        return self.rule_result

    async def go(self):
        self.result = await run_loop(
            question=QUESTION, system_prompt=SYSTEM, dataset="music", rule=self.rule,
            call_model=self.call_model, tools=self.tools, tool_schemas=SCHEMAS, emit=self.emit,
            check_rule=self.check_rule, max_steps=self.max_steps, resend_reasoning=self.resend_reasoning,
            max_tool_calls_per_reply=self.max_tool_calls)
        return self.result

    def types(self):
        return [t for t, _ in self.events]

    def sent(self, n):
        """The messages the model received on call n (0-based)."""
        return self.model.calls[n]


# --- the happy path ----------------------------------------------------------------------

async def test_a_query_then_an_answer():
    run = Run([tool_reply("run_query", {"dataset": "music", "sql": "SELECT count(*) FROM tracks"}),
               answer_reply("There are 1,556 tracks.")])
    result = await run.go()
    assert result.status == "succeeded"
    assert result.answer["headline"] == "There are 1,556 tracks."
    assert run.steps == [1, 2]
    assert run.tools.calls == [("run_query", {"dataset": "music", "sql": "SELECT count(*) FROM tracks"})]
    first = run.sent(0)
    assert first[0] == {"role": "system", "content": SYSTEM}
    assert first[1] == {"role": "user", "content": QUESTION}
    second = run.sent(1)
    assert second[-1]["role"] == "tool"
    assert "1556" in second[-1]["content"]


async def test_the_tool_schemas_are_offered_to_the_model():
    seen = []

    def capture(messages, tools):
        seen.append(tools)
        return answer_reply()
    run = Run([capture])
    await run.go()
    assert seen[0] == SCHEMAS


# --- several tool calls in one reply -------------------------------------------------------

async def test_parallel_tool_calls_each_get_a_tool_message_in_order():
    both = reply(call("run_query", {"sql": "SELECT 1"}, "c-1"), call("run_query", {"sql": "SELECT 2"}, "c-2"))
    run = Run([both, answer_reply()])
    await run.go()
    sent = run.sent(1)
    assistant = sent[-3]
    assert assistant["role"] == "assistant"
    assert [c["id"] for c in assistant["tool_calls"]] == ["c-1", "c-2"]
    assert [(m["role"], m["tool_call_id"]) for m in sent[-2:]] == [("tool", "c-1"), ("tool", "c-2")]
    assert [args["sql"] for _, args in run.tools.calls] == ["SELECT 1", "SELECT 2"]


async def test_each_tool_call_is_traced_with_its_inputs_and_outcome():
    run = Run([tool_reply("run_query", {"sql": "SELECT count(*) FROM tracks"}), answer_reply()])
    await run.go()
    started = [p for t, p in run.events if t == "tool_call_started"]
    finished = [p for t, p in run.events if t == "tool_call_finished"]
    assert started[0]["tool"] == "run_query" and started[0]["arguments"]["sql"] == "SELECT count(*) FROM tracks"
    assert finished[0]["tool"] == "run_query" and finished[0]["ok"] is True
    assert "summary" in finished[0]


async def test_a_tool_error_goes_back_to_the_model_and_the_run_continues():
    def broken(args):
        raise RuntimeError('column "lenght" does not exist')
    run = Run([tool_reply("run_query", {"sql": "SELECT lenght FROM tracks"}), answer_reply()],
              tools=FakeTools({"run_query": broken}))
    result = await run.go()
    assert result.status == "succeeded"
    assert 'column "lenght" does not exist' in run.sent(1)[-1]["content"]
    finished = [p for t, p in run.events if t == "tool_call_finished"]
    assert finished[0]["ok"] is False and "lenght" in finished[0]["error"]


async def test_an_unknown_tool_is_reported_to_the_model():
    run = Run([tool_reply("drop_everything", {}), answer_reply()])
    result = await run.go()
    assert result.status == "succeeded"
    assert "unknown tool" in run.sent(1)[-1]["content"]
    assert run.tools.calls == []


# --- narration -------------------------------------------------------------------------------

async def test_text_alongside_a_tool_call_is_recorded_as_a_model_note():
    run = Run([tool_reply("run_query", {"sql": "SELECT 1"}, note="I'll count the tracks first."), answer_reply()])
    await run.go()
    assert ("model_note", {"step": 1, "text": "I'll count the tracks first."}) in run.events


# --- an invalid submit_answer ------------------------------------------------------------------

async def test_an_invalid_answer_is_sent_back_once_and_can_be_fixed():
    bad = tool_reply("submit_answer", {"kind": "other"})  # no headline
    run = Run([bad, answer_reply("Fixed.")])
    result = await run.go()
    assert result.status == "succeeded"
    assert result.answer["headline"] == "Fixed."
    back = run.sent(1)[-1]
    assert back["role"] == "tool" and "headline" in back["content"]


async def test_an_invalid_answer_twice_fails_the_run():
    bad = tool_reply("submit_answer", {"kind": "other"})
    run = Run([bad, tool_reply("submit_answer", {"headline": "", "kind": "other"})])
    result = await run.go()
    assert result.status == "failed"
    assert result.failure[0] == "no_valid_answer"
    assert len(run.steps) == 2


@pytest.mark.parametrize("answer, problem", [
    ({"headline": "x", "kind": "maybe"}, "kind"),
    ({"headline": "x", "kind": "comparison"}, "table"),
    ({"headline": "x", "kind": "recommendation"}, "selections"),
    ({"headline": "x", "kind": "recommendation", "selections": [{"id": "1", "label": "a"}]}, "reason"),
])
async def test_the_answer_schema_is_enforced(answer, problem):
    run = Run([tool_reply("submit_answer", answer), answer_reply()])
    await run.go()
    assert problem in run.sent(1)[-1]["content"]


async def test_a_rule_run_needs_a_field_mapping():
    answer = {k: v for k, v in PLAYLIST_ANSWER.items() if k != "field_mapping"}
    run = Run([tool_reply("submit_answer", answer), tool_reply("submit_answer", PLAYLIST_ANSWER)], rule=RULE)
    result = await run.go()
    assert "field_mapping" in run.sent(1)[-1]["content"]
    assert result.status == "succeeded"


async def test_answer_arguments_that_are_not_json_are_sent_back():
    bad = ModelReply(content=None, finish_reason="tool_calls",
                     tool_calls=[ToolCall(id="c-x", name="submit_answer", arguments="{headline: oops")])
    run = Run([bad, answer_reply()])
    result = await run.go()
    assert result.status == "succeeded"
    assert "JSON" in run.sent(1)[-1]["content"]


# --- broken replies ------------------------------------------------------------------------------

async def test_raw_tool_call_text_is_a_failed_step_with_one_nudge():
    run = Run([RAW_TOOL_TEXT, answer_reply()])
    result = await run.go()
    assert result.status == "succeeded"
    assert run.steps == [1, 2]
    nudge = run.sent(1)[-1]
    assert nudge["role"] == "user" and "tool" in nudge["content"].lower()
    assert all("tool▁calls▁begin" not in (m.get("content") or "") for m in run.sent(1))  # never fed back
    assert any(t == "error" and p["kind"] == "raw_tool_text" for t, p in run.events)


async def test_raw_tool_call_text_twice_fails_the_run():
    run = Run([RAW_TOOL_TEXT, RAW_TOOL_TEXT])
    result = await run.go()
    assert result.status == "failed"
    assert result.failure[0] == "no_valid_answer"
    assert "raw tool-call text" in result.failure[1]


async def test_a_reply_cut_off_by_max_tokens_is_never_an_answer():
    # Found in the Phase 2 laptop check: finish_reason "length", no text, no tool call, billed.
    run = Run([CUT_OFF, answer_reply()])
    result = await run.go()
    assert result.status == "succeeded"
    assert result.answer["headline"] == "Done."  # the answer came from the next step, not the cut-off one
    assert any(t == "error" and p["kind"] == "cut_off" for t, p in run.events)
    assert run.sent(1)[-1]["role"] == "user"


async def test_a_cut_off_reply_twice_fails_with_the_reason():
    run = Run([CUT_OFF, CUT_OFF])
    result = await run.go()
    assert result.status == "failed"
    assert result.failure[0] == "no_valid_answer"
    assert "finish_reason=length" in result.failure[1]


async def test_text_without_a_tool_call_gets_one_reminder_then_fails():
    run = Run([text_reply("There are about 1,500 tracks."), text_reply("Still about 1,500.")])
    result = await run.go()
    assert result.status == "failed"
    assert result.failure[0] == "no_valid_answer"
    reminder = run.sent(1)[-1]
    assert reminder["role"] == "user" and "submit_answer" in reminder["content"]


# --- the step cap ----------------------------------------------------------------------------------

async def test_the_step_cap_fails_the_run_after_exactly_max_steps_calls():
    run = Run([tool_reply("run_query", {"sql": f"SELECT {i}"}) for i in range(20)], max_steps=12)
    result = await run.go()
    assert result.status == "failed"
    assert result.failure[0] == "step_limit"
    assert run.steps == list(range(1, 13))


async def test_the_step_cap_is_configurable():
    run = Run([tool_reply("run_query", {"sql": f"SELECT {i}"}) for i in range(5)], max_steps=3)
    result = await run.go()
    assert result.failure[0] == "step_limit"
    assert len(run.steps) == 3


async def test_a_model_error_fails_the_run_with_its_type():
    run = Run([ModelError("auth_failed", "401", retryable=False)])
    result = await run.go()
    assert result.status == "failed"
    assert result.failure[0] == "auth_failed"


# --- reasoning_content within a run ------------------------------------------------------------------

async def test_reasoning_is_sent_back_within_the_run_when_resend_is_on():
    thinking = reply(call("run_query", {"sql": "SELECT 1"}), reasoning="Count rows in tracks.")
    run = Run([thinking, answer_reply()], resend_reasoning=True)
    await run.go()
    assistant = run.sent(1)[-2]
    assert assistant["role"] == "assistant"
    assert assistant["reasoning_content"] == "Count rows in tracks."


async def test_reasoning_is_not_sent_back_when_resend_is_off():
    thinking = reply(call("run_query", {"sql": "SELECT 1"}), reasoning="Count rows in tracks.")
    run = Run([thinking, answer_reply()], resend_reasoning=False)
    await run.go()
    assert all("reasoning_content" not in m for m in run.sent(1))


async def test_reasoning_is_kept_in_the_runs_messages_either_way():
    thinking = reply(call("run_query", {"sql": "SELECT 1"}), reasoning="Count rows in tracks.")
    run = Run([thinking, answer_reply()], resend_reasoning=False)
    result = await run.go()
    stored = [m for m in result.messages if m["role"] == "assistant"]
    assert stored[0]["reasoning_content"] == "Count rows in tracks."
    assert not any(p.get("text") == "Count rows in tracks." for t, p in run.events if t == "model_note")


# --- the rule check after a valid answer ---------------------------------------------------------------

async def test_a_passing_rule_check_ends_as_succeeded():
    run = Run([tool_reply("submit_answer", PLAYLIST_ANSWER)], rule=RULE,
              rule_result={"passed": True, "violations": [], "data": {"total_ms": 1_740_000}})
    result = await run.go()
    assert result.status == "succeeded"
    assert result.rule_check["passed"] is True
    assert run.rule_calls == [{"rule": RULE, "field_mapping": MAPPING,
                               "selections": PLAYLIST_ANSWER["selections"], "dataset": "music",
                               "tools": run.tools}]
    assert ("rule_check", {"passed": True, "violations": []}) in run.events


async def test_a_failing_rule_check_ends_as_succeeded_rule_failed_with_violations():
    violations = ["total 31:10 is outside 28-30 min"]
    run = Run([tool_reply("submit_answer", PLAYLIST_ANSWER)], rule=RULE,
              rule_result={"passed": False, "violations": violations, "data": {}})
    result = await run.go()
    assert result.status == "succeeded_rule_failed"
    assert result.answer["headline"] == PLAYLIST_ANSWER["headline"]  # the answer is still shown
    assert result.rule_check["violations"] == violations


async def test_no_rule_means_no_rule_check():
    run = Run([answer_reply()])
    result = await run.go()
    assert run.rule_calls == []
    assert result.rule_check is None
    assert "rule_check" not in run.types()


# --- clarification (the full flow comes in a later phase) ---------------------------------------------

async def test_ask_user_clarification_stops_the_run_cleanly():
    question = {"field": "tracks.length", "question": "Is tracks.length in seconds or milliseconds?",
                "options": ["seconds", "milliseconds"], "why": "Needed to total the playlist."}
    run = Run([tool_reply("ask_user_clarification", question)])
    result = await run.go()
    assert result.status == "needs_clarification"
    assert result.clarification == question
    assert ("clarification_requested", question) in run.events
    assert len(run.steps) == 1


# --- the cap on tool calls per reply (D42, provisional) -------------------------------------------

async def test_tool_calls_beyond_the_cap_are_refused_but_each_gets_a_reply():
    many = reply(*[call("run_query", {"sql": f"SELECT {i}"}, f"c-{i}") for i in range(10)])
    run = Run([many, answer_reply()], max_tool_calls=8)
    result = await run.go()
    assert result.status == "succeeded"
    assert len(run.tools.calls) == 8
    tool_msgs = [m for m in run.sent(1) if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == [f"c-{i}" for i in range(10)]  # the API needs all 10
    assert all("too many tool calls in one reply (max 8)" in m["content"] for m in tool_msgs[8:])
    assert any(t == "error" and p["kind"] == "too_many_tool_calls" for t, p in run.events)


async def test_the_tool_call_cap_is_configurable():
    many = reply(*[call("run_query", {"sql": f"SELECT {i}"}, f"c-{i}") for i in range(3)])
    run = Run([many, answer_reply()], max_tool_calls=2)
    await run.go()
    assert len(run.tools.calls) == 2


async def test_submit_answer_is_never_refused_by_the_cap():
    calls = [call("run_query", {"sql": f"SELECT {i}"}, f"c-{i}") for i in range(3)]
    calls.append(call("submit_answer", {"headline": "Done.", "kind": "other"}, "c-ans"))
    run = Run([reply(*calls)], max_tool_calls=2)
    result = await run.go()
    assert result.status == "succeeded"


# --- tool_error_unrecovered (D43) -----------------------------------------------------------------

def failing_tools():
    def broken(args):
        raise RuntimeError('relation "trakcs" does not exist')
    return FakeTools({"run_query": broken})


async def test_queries_that_keep_failing_end_as_tool_error_unrecovered():
    run = Run([tool_reply("run_query", {"sql": "SELECT * FROM trakcs"}) for _ in range(5)],
              tools=failing_tools(), max_steps=5)
    result = await run.go()
    assert result.status == "failed"
    assert result.failure[0] == "tool_error_unrecovered"
    assert 'relation "trakcs" does not exist' in result.failure[1]


async def test_a_step_cap_after_working_queries_is_still_step_limit():
    script = [tool_reply("run_query", {"sql": "SELECT * FROM trakcs"}) for _ in range(2)]
    script += [tool_reply("run_query", {"sql": "SELECT 1"}) for _ in range(3)]
    run = Run(script, max_steps=5)

    def sometimes(args):
        if "trakcs" in args["sql"]:
            raise RuntimeError('relation "trakcs" does not exist')
        return {"columns": ["x"], "rows": [[1]], "row_count": 1, "truncated": False}
    run.tools = FakeTools({"run_query": sometimes})
    result = await run.go()
    assert result.failure[0] == "step_limit"
