"""Every failure message is useful (SC-009): it says what happened, whether an answer
was produced, whether a model call may have been billed, and what to do next."""

import pytest

from app.messages import CATALOGUE, failure

# The types research.md R9 commits to, plus missing_api_key, provider_rejected_request
# and internal_error (decision log D18), and tools_unavailable (D43).
REQUIRED = {
    "provider_timeout", "provider_rate_limited", "out_of_credits", "auth_failed",
    "provider_unavailable", "step_limit", "tool_error_unrecovered", "interrupted_by_restart",
    "needs_clarification", "rule_failed", "no_valid_answer",
    "missing_api_key", "provider_rejected_request", "internal_error",
    "tools_unavailable",  # D43: the MCP server can't be reached when a run starts
}
STATUSES = {"failed", "needs_clarification", "succeeded_rule_failed"}


def test_catalogue_covers_every_planned_type():
    assert REQUIRED <= set(CATALOGUE)


@pytest.mark.parametrize("entry", CATALOGUE.values(), ids=lambda e: e.type)
def test_each_message_answers_all_four_questions(entry):
    for part in (entry.what_happened, entry.answer_produced, entry.billing, entry.next_step):
        assert part.strip() and part.strip()[-1] in ".!)"  # a full sentence, not a fragment
    assert "answer" in entry.answer_produced.lower()
    assert "bill" in entry.billing.lower()
    assert entry.run_status in STATUSES
    # In that order, as one readable message.
    m = entry.message
    assert m.index(entry.what_happened) < m.index(entry.answer_produced) < m.index(entry.billing) < m.index(entry.next_step)


@pytest.mark.parametrize("entry", CATALOGUE.values(), ids=lambda e: e.type)
def test_no_bare_error_codes_or_jargon_lead_the_message(entry):
    assert not entry.message.lower().startswith(("error", "exception", "http"))
    assert "traceback" not in entry.message.lower()


def test_restart_message_answers_the_design_question():
    m = CATALOGUE["interrupted_by_restart"].message
    # D59: accurate in every case, which test_shutdown.py proves for a planned stop.
    assert "in flight when it stopped may have been billed" in m
    assert "No call was made for this run after that" in m and "won't be retried automatically" in m
    assert "second paid call" not in m  # the old wording; the real restart showed it misled


def test_failure_record_and_unknown_type_fallback():
    rec = failure("auth_failed", detail="HTTP 403 request_id=abc")
    assert rec == {"type": "auth_failed", "message": CATALOGUE["auth_failed"].message, "detail": "HTTP 403 request_id=abc"}
    assert failure("something_new")["type"] == "internal_error"
