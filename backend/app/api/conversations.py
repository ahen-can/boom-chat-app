"""Conversations: threads of runs on one dataset (D62, contracts/http-api.md).

  GET /api/conversations         newest activity first: title (the first question),
                                 dataset, number of turns, and the last turn as a run object
  GET /api/conversations/{id}    the conversation and its turns in order, each with its trace

New turns are made through POST /api/runs with conversation_id (api/runs.py).
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from app.api.runs import _error, _public, router

# For each conversation, its last turn (LATERAL: one lookup per conversation, using the
# (conversation_id, turn) index). Ordered by that turn's creation time.
_LIST_SQL = """
SELECT c.id, c.dataset, c.title, c.created_at, to_jsonb(last) AS last_run
FROM conversations c
CROSS JOIN LATERAL (
    SELECT r.* FROM runs r
    WHERE r.conversation_id = c.id ORDER BY r.turn DESC LIMIT 1
) last
ORDER BY last.created_at DESC, c.id
LIMIT %s
"""


@router.get("/conversations")
async def list_conversations(request: Request, limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    async with request.app.state.ctx.pool.connection() as conn:
        rows = await (await conn.execute(_LIST_SQL, (limit,))).fetchall()
    out = []
    for row in rows:
        last = _public(row.pop("last_run"))
        out.append({**row, "turns": last["turn"], "last_activity": last["created_at"], "last_run": last})
    return jsonable_encoder({"conversations": out})


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: uuid.UUID, request: Request) -> JSONResponse:
    async with request.app.state.ctx.pool.connection() as conn:
        cur = await conn.execute("SELECT id, dataset, title, created_at FROM conversations WHERE id = %s",
                                 (conversation_id,))
        conversation = await cur.fetchone()
        if not conversation:
            return _error(404, "conversation_not_found", f"No conversation with id {conversation_id}.")
        runs = await (await conn.execute(
            "SELECT * FROM runs WHERE conversation_id = %s ORDER BY turn", (conversation_id,))).fetchall()
        events = await (await conn.execute(
            "SELECT run_id, seq, type, payload, created_at FROM run_events "
            "WHERE run_id = ANY(%s) ORDER BY run_id, seq", ([r["id"] for r in runs],))).fetchall()
    by_run: dict[Any, list[dict[str, Any]]] = {}
    for e in events:
        by_run.setdefault(e.pop("run_id"), []).append(e)
    turns = [{**_public(r), "events": by_run.get(r["id"], [])} for r in runs]
    return JSONResponse(jsonable_encoder({**conversation, "runs": turns}))
