"""HTTP routes for runs (contracts/http-api.md).

  POST /api/runs                  ask a question             202 new | 200 repeat | 422 | 400
  POST /api/questions/{id}/runs   run a saved question       same responses
  GET  /api/runs                  history, newest first
  GET  /api/runs/{id}             one run, with its whole trace

Both POSTs require an Idempotency-Key header (see runs/service.py for why). They answer
straight away; the run itself happens in the background (runs/executor.py). The run is
started only after its row is committed, so the background task is sure to find it.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.runs.service import IdempotencyKeyReused, InvalidIdempotencyKey, create_run

router = APIRouter(prefix="/api")

# What a client sees of a run. Internal columns (the key, the hash, the model
# conversation) stay out.
RUN_FIELDS = ["id", "status", "origin", "question", "dataset", "saved_question_id", "rule", "created_at",
              "started_at", "finished_at", "answer", "rule_check", "failure", "model_calls", "tokens"]


class RunRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    dataset: str = Field(min_length=1, max_length=100)
    rule: dict[str, Any] | None = None
    origin: Literal["web", "cli", "api"] = "api"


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
    # The connection block above has ended, so the new row is committed. Now start it.
    if result.created:
        ctx.executor.start(result.run["id"])
    return JSONResponse(jsonable_encoder(_public(result.run)), status_code=202 if result.created else 200)


@router.post("/runs")
async def post_run(body: RunRequest, request: Request,
                   idempotency_key: str | None = Header(default=None)) -> JSONResponse:
    async with request.app.state.ctx.pool.connection() as conn:
        known = await (await conn.execute("SELECT 1 FROM datasets WHERE name = %s", (body.dataset,))).fetchone()
    if not known:
        return _error(422, "unknown_dataset", f"No dataset called {body.dataset!r}. GET /api/datasets lists them.")
    return await _create(request, idempotency_key, body.model_dump(), question=body.question,
                         dataset=body.dataset, rule=body.rule, origin=body.origin)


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
