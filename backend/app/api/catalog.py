"""Read-only lists for the web page (contracts/http-api.md):

  GET /api/datasets    the attached datasets: name, title, status
  GET /api/questions   the saved questions, each with its latest run

Brought forward from T037 and T048 for the page (step 4i). Creating questions (POST) and
the dataset profile and ambiguity fields come with those tasks.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder

from app.api.runs import router


@router.get("/datasets")
async def list_datasets(request: Request) -> list[dict[str, Any]]:
    async with request.app.state.ctx.pool.connection() as conn:
        rows = await (await conn.execute("SELECT name, title, status FROM datasets ORDER BY name")).fetchall()
    return rows


@router.get("/questions")
async def list_questions(request: Request) -> dict[str, Any]:
    async with request.app.state.ctx.pool.connection() as conn:
        rows = await (await conn.execute(
            """
            SELECT q.id, q.text, q.dataset, q.rule, q.created_at,
                   CASE WHEN r.id IS NULL THEN NULL ELSE jsonb_build_object(
                       'id', r.id, 'status', r.status, 'created_at', r.created_at,
                       'headline', r.answer->>'headline') END AS latest_run
              FROM saved_questions q
              LEFT JOIN LATERAL (
                   SELECT id, status, created_at, answer FROM runs
                    WHERE saved_question_id = q.id
                    ORDER BY created_at DESC, id DESC LIMIT 1) r ON true
             ORDER BY q.id
            """)).fetchall()
    return jsonable_encoder({"questions": rows})
