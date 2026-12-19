"""POST /api/runs/{id}/clarifications: the user's answer to the model's question (T043).

    {"field": "tracks.length", "meaning": "milliseconds"}     field defaults to the one asked

In one transaction, with the run's row locked (so two answers at once resume it once):
  - the run must be in `needs_clarification` (else 409) and the field must be the one the
    model asked about (else 422)
  - the answer is stored for the dataset (newest wins), so later runs get it in their prompt
  - every tool call of the paused reply gets its `tool` reply: the answer for the question,
    "not run" for any call after it. The API may reject a conversation with an unanswered
    tool call (Phase 4 review note 1).
  - the run goes back to `queued`, with `clarification_answered` and `status` events
Then the executor starts it again and resumes the saved conversation. 202 {id, status}.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from app.api.runs import router
from app.runs.events import append_event


class ClarificationAnswer(BaseModel):
    field: str | None = Field(default=None, max_length=200)
    meaning: str = Field(max_length=500)

    @field_validator("meaning")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("the meaning is empty: say what the field means, e.g. \"milliseconds\"")
        return v


def _error(status: int, error: str, message: str) -> JSONResponse:
    return JSONResponse({"error": error, "message": message}, status_code=status)


def _pending_calls(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The last assistant reply's tool calls that have no `tool` reply yet."""
    last = next((m for m in reversed(messages) if m.get("role") == "assistant"), None)
    answered = {m.get("tool_call_id") for m in messages if m.get("role") == "tool"}
    return [c for c in (last or {}).get("tool_calls") or [] if c.get("id") not in answered]


def _asked_field(call: dict[str, Any]) -> str | None:
    try:
        return json.loads(call["function"]["arguments"]).get("field")
    except (ValueError, KeyError, AttributeError, TypeError):
        return None


@router.post("/runs/{run_id}/clarifications")
async def answer_clarification(run_id: uuid.UUID, body: ClarificationAnswer, request: Request) -> JSONResponse:
    ctx = request.app.state.ctx
    async with ctx.pool.connection() as conn, conn.transaction():
        run = await (await conn.execute(
            "SELECT status, dataset, messages FROM runs WHERE id = %s FOR UPDATE", (run_id,))).fetchone()
        if run is None:
            return _error(404, "run_not_found", f"No run with id {run_id}.")
        if run["status"] != "needs_clarification":
            return _error(409, "not_waiting_for_clarification",
                          f"Run {run_id} is {run['status']}, not waiting for an answer.")
        messages = list(run["messages"] or [])
        pending = _pending_calls(messages)
        ask = next((c for c in pending if c["function"]["name"] == "ask_user_clarification"), None)
        asked = _asked_field(ask) if ask else None
        field = body.field or asked
        if not field:
            return _error(422, "field_required", "Say which field the answer is about (table.column).")
        if asked and field != asked:
            return _error(422, "wrong_field", f"This run asked about {asked}, not {field}.")
        await conn.execute(
            "INSERT INTO clarifications (dataset, field, meaning) VALUES (%s, %s, %s) "
            "ON CONFLICT (dataset, field) DO UPDATE SET meaning = EXCLUDED.meaning, answered_at = now()",
            (run["dataset"], field, body.meaning))
        for call in pending:
            if call is ask:
                content = (f"The user answered: {field} means {body.meaning}. This is stored for the dataset. "
                           "Continue with the question.")
            else:
                content = ("Not run: the run paused to ask the user. "
                           "Call this tool again if you still need it.")
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
        await conn.execute("UPDATE runs SET messages = %s, status = 'queued' WHERE id = %s",
                           (Jsonb(ctx.redact(messages)), run_id))
        await append_event(conn, run_id, "clarification_answered", {"field": field, "meaning": body.meaning},
                           redact=ctx.redact)
        await append_event(conn, run_id, "status", {"status": "queued"}, redact=ctx.redact)
    ctx.executor.start(run_id)
    return JSONResponse({"id": str(run_id), "status": "queued"}, status_code=202)
