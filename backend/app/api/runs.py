"""HTTP routes for runs (contracts/http-api.md).

  POST /api/runs                  ask a question, or a follow-up in a conversation
                                  202 new | 200 repeat | 422 | 400 | 404 | 409
  POST /api/questions/{id}/runs   run a saved question       same responses
  GET  /api/runs                  history, newest first
  GET  /api/runs/{id}             one run, with its whole trace

Both POSTs require an Idempotency-Key header (see runs/service.py for why). They answer
straight away; the run itself happens in the background (runs/executor.py). The run is
started only after its row is committed, so the background task is sure to find it.

Every run belongs to a conversation (D62): a question without conversation_id starts
one, a saved question's run always starts one, and conversation_id adds the next turn.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from app.datasets import registry
from app.runs.service import (ConversationNotFound, DatasetMismatch, IdempotencyKeyReused, InvalidIdempotencyKey,
                              TurnInProgress, create_run)

router = APIRouter(prefix="/api")

# What a client sees of a run. Internal columns (the key, the hash, the model
# conversation) stay out.
RUN_FIELDS = ["id", "status", "origin", "question", "dataset", "saved_question_id", "rule", "created_at",
              "started_at", "finished_at", "answer", "rule_check", "failure", "model_calls", "tokens",
              "conversation_id", "turn"]


class RunRequest(BaseModel):
    # The longest real question is 179 characters; 2,000 (about 500 tokens) leaves room for a
    # pasted detail without letting one request crowd the model's context (D65).
    question: str = Field(min_length=1, max_length=2000)
    dataset: str | None = Field(default=None, min_length=1, max_length=100)  # a follow-up takes its conversation's
    rule: dict[str, Any] | None = None
    origin: Literal["web", "cli", "api"] = "api"
    conversation_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _dataset_for_new_conversations(self) -> "RunRequest":
        if self.conversation_id is None and self.dataset is None:
            raise ValueError("dataset is required unless conversation_id is given")
        return self

    def client_body(self) -> dict[str, Any]:
        """What the request hash covers. conversation_id is left out when absent, so a plain
        question hashes as it did before conversations existed."""
        body = self.model_dump(mode="json")
        if body["conversation_id"] is None:
            del body["conversation_id"]
        return body


class SavedRunRequest(BaseModel):
    origin: Literal["web", "cli"] = "web"


def _error(status: int, error: str, message: str) -> JSONResponse:
    return JSONResponse({"error": error, "message": message}, status_code=status)


def _public(run: dict[str, Any]) -> dict[str, Any]:
    return {k: run.get(k) for k in RUN_FIELDS}


async def _create(request: Request, key: str | None, client_body: dict[str, Any], **fields: Any) -> JSONResponse:
    ctx = request.app.state.ctx
    try:
        async with ctx.pool.connection() as conn:
            result = await create_run(conn, idempotency_key=key, request=client_body, **fields)
    except InvalidIdempotencyKey as e:
        return _error(400, "missing_idempotency_key", str(e))
    except IdempotencyKeyReused as e:
        return _error(422, "idempotency_key_reused", str(e))
    except ConversationNotFound as e:
        return _error(404, "conversation_not_found", str(e))
    except DatasetMismatch as e:
        return _error(422, "dataset_mismatch", str(e))
    except TurnInProgress as e:
        return JSONResponse({"error": "turn_in_progress", "run_id": str(e.run_id),
                             "message": "Wait for the previous answer, or answer its question, before asking the next."},
                            status_code=409)
    # The connection block above has ended, so the new row is committed. Now start it.
    if result.created:
        ctx.executor.start(result.run["id"])
    return JSONResponse(jsonable_encoder(_public(result.run)), status_code=202 if result.created else 200)


@router.post("/runs")
async def post_run(body: RunRequest, request: Request,
                   idempotency_key: str | None = Header(default=None)) -> JSONResponse:
    ctx = request.app.state.ctx
    if body.conversation_id is not None:
        if body.rule is not None:  # D62: only a saved question's run is rule-checked
            return _error(422, "rule_on_follow_up", "A follow-up can't carry a rule. Save it as a question to add one.")
    elif not await registry.is_ready(ctx.pool, ctx.executor.tools_factory, body.dataset):  # D60
        return _error(422, "unknown_dataset", f"No dataset called {body.dataset!r}. GET /api/datasets lists them.")
    return await _create(request, idempotency_key, body.client_body(), question=body.question,
                         dataset=body.dataset, rule=body.rule, origin=body.origin,
                         conversation_id=body.conversation_id)


@router.post("/questions/{question_id}/runs")
async def post_saved_question_run(question_id: int, request: Request, body: SavedRunRequest | None = None,
                                  idempotency_key: str | None = Header(default=None)) -> JSONResponse:
    body = body or SavedRunRequest()
    async with request.app.state.ctx.pool.connection() as conn:
        cur = await conn.execute("SELECT id, text, dataset, rule FROM saved_questions WHERE id = %s", (question_id,))
        saved = await cur.fetchone()
    if not saved:
        return _error(404, "question_not_found", f"No saved question with id {question_id}.")
    # The hash covers what the client sent, so a retry still matches if the text was edited meanwhile.
    client_body = {"saved_question_id": question_id, **body.model_dump()}
    return await _create(request, idempotency_key, client_body, question=saved["text"], dataset=saved["dataset"],
                         rule=saved["rule"], origin=body.origin, saved_question_id=question_id)


@router.get("/runs")
async def list_runs(request: Request, limit: int = Query(50, ge=1, le=500),
                    question_id: int | None = None) -> dict[str, Any]:
    async with request.app.state.ctx.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT * FROM runs WHERE (%(q)s::int IS NULL OR saved_question_id = %(q)s) "
            "ORDER BY created_at DESC, id LIMIT %(limit)s", {"q": question_id, "limit": limit})
        runs = await cur.fetchall()
    return jsonable_encoder({"runs": [_public(r) for r in runs]})


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, request: Request) -> JSONResponse:
    async with request.app.state.ctx.pool.connection() as conn:
        run = await (await conn.execute("SELECT * FROM runs WHERE id = %s", (run_id,))).fetchone()
        if not run:
            return _error(404, "run_not_found", f"No run with id {run_id}.")
        cur = await conn.execute(
            "SELECT seq, type, payload, created_at FROM run_events WHERE run_id = %s ORDER BY seq", (run_id,))
        events = await cur.fetchall()
    return JSONResponse(jsonable_encoder({**_public(run), "events": events}))
