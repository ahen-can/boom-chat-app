"""The failure catalogue: one plain-language message per kind of failure (brief:
"its answer or a useful failure message").

Every entry answers four questions, in this order:
  1. What happened?
  2. Was an answer produced?
  3. Could a model call have been billed?
  4. What should the user do next?

A failed run stores {type, message, detail}. The message is shown in history, the client
and the CLI. The detail (status code, provider request id) is technical and is shown only
in the trace, after redaction.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Failure:
    type: str
    what_happened: str
    answer_produced: str  # one sentence; never empty
    billing: str  # one sentence on whether a paid model call may have happened
    next_step: str
    run_status: str = "failed"  # the run status this outcome leads to

    @property
    def message(self) -> str:
        return f"{self.what_happened} {self.answer_produced} {self.billing} {self.next_step}"


_NO_ANSWER = "No answer was produced."
_EARLIER_CALLS = "Model calls made earlier in this run were billed as usual."

CATALOGUE: dict[str, Failure] = {
    f.type: f
    for f in [
        Failure(
            "missing_api_key",
            "The model can't be called because no Sarvam API key is configured.",
            _NO_ANSWER,
            "No model call was made, so nothing was billed.",
            "Put SARVAM_API_KEY in the .env file, restart with `docker compose up`, then run the question again.",
        ),
        Failure(
            "auth_failed",
            "Sarvam rejected the API key (HTTP 403).",
            _NO_ANSWER,
            "Rejected calls are not billed.",
            "Check that SARVAM_API_KEY in .env is correct and active, restart, then run the question again.",
        ),
        Failure(
            "out_of_credits",
            "The Sarvam account has run out of credits (HTTP 402).",
            _NO_ANSWER,
            f"The refused call was not billed. {_EARLIER_CALLS}",
            "Add credits to the Sarvam account, then run the question again.",
        ),
        Failure(
            "provider_rate_limited",
            "Sarvam kept refusing requests because of its rate limit, even after several retries with increasing waits.",
            _NO_ANSWER,
            f"Refused requests are not billed. {_EARLIER_CALLS}",
            "Wait a minute, then run the question again.",
        ),
        Failure(
            "provider_unavailable",
            "Sarvam's service was overloaded or unavailable, even after several retries.",
            _NO_ANSWER,
            f"Failed requests are normally not billed. {_EARLIER_CALLS}",
            "Wait a few minutes, then run the question again.",
        ),
        Failure(
            "provider_timeout",
            "The model did not reply in time (120 s), so the run stopped. It was not sent again, because Sarvam may already have processed it.",
            _NO_ANSWER,
            f"The call that timed out may still have been processed and billed by Sarvam; there is no way to tell from our side. {_EARLIER_CALLS}",
            "Run the question again. If it keeps timing out, try a simpler question.",
        ),
        Failure(
            "provider_reply_lost",
            "The connection to Sarvam broke after the request was sent, or its reply could not be read, so the run stopped. It was not sent again, because Sarvam may already have processed it.",
            _NO_ANSWER,
            f"That call may have been processed and billed by Sarvam; there is no way to tell from our side. {_EARLIER_CALLS}",
            "Run the question again.",
        ),
        Failure(
            "provider_rejected_request",
            "Sarvam rejected the request as invalid. This is a problem in this app, not in your question.",
            _NO_ANSWER,
            f"Rejected requests are not billed. {_EARLIER_CALLS}",
            "Run the question again; if it fails the same way, report it with the run id (the trace has the details).",
        ),
        Failure(
            "step_limit",
            "The model used its maximum number of steps without finishing an answer.",
            _NO_ANSWER,
            "Every step was a model call, and each was billed.",
            "Try a more specific question, or run it again.",
        ),
        Failure(
            "tool_error_unrecovered",
            "The model's database queries kept failing, and it could not work around the errors.",
            _NO_ANSWER,
            "The model calls in this run were billed.",
            "Check the trace for the query errors, then rephrase the question or run it again.",
        ),
        Failure(
            "no_valid_answer",
            "The model's final answer did not have the required structure, even after it was asked to fix it.",
            "No usable answer was produced.",
            "The model calls in this run were billed.",
            "Run the question again.",
        ),
        Failure(
            "tools_unavailable",
            "The database tools could not be reached, so the question could not be worked on.",
            _NO_ANSWER,
            "No model call was made, so nothing was billed.",
            "Try again in a minute. If it keeps happening, check that the mcp container is running (`docker compose ps`).",
        ),
        Failure(
            "interrupted_by_restart",
            "The service stopped or restarted while this run was in progress.",
            _NO_ANSWER,
            # D59: true for a planned stop (tests/test_shutdown.py) and for a crash (the process is gone).
            "The model call in flight when it stopped may have been billed. No call was made for this run after that, and it won't be retried automatically.",
            "Run the question again.",
        ),
        Failure(
            "internal_error",
            "Something unexpected went wrong inside this app.",
            _NO_ANSWER,
            "Any model calls already made in this run were billed.",
            "Run the question again; if it fails the same way, report it with the run id (the trace has the details).",
        ),
        # Not failures, but outcomes that need the same clear wording.
        Failure(
            "needs_clarification",
            "The question depends on a field whose meaning is unclear, so the model asked you about it.",
            "No answer yet: the run is paused, not failed.",
            "The model calls made so far were billed; answering does not repeat them.",
            "Answer the question in the client (open this run); the run then continues. From the CLI, answer in the client and run the question again.",
            run_status="needs_clarification",
        ),
        Failure(
            "rule_failed",
            "The model produced an answer, but it does not satisfy the question's rule (see the violations listed).",
            "The answer is shown for reference, marked as failing the rule.",
            "The model calls in this run were billed.",
            "Run the question again, or check whether a valid answer exists in the current data.",
            run_status="succeeded_rule_failed",
        ),
    ]
}


def failure(type_: str, detail: str | None = None) -> dict:
    """The record stored in runs.failure. Unknown types fall back to internal_error."""
    entry = CATALOGUE.get(type_) or CATALOGUE["internal_error"]
    return {"type": entry.type, "message": entry.message, "detail": detail}
