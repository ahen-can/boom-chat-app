"""Read-only lists for the web page (contracts/http-api.md):

  GET  /api/datasets    the attached datasets: name, title, status
  GET  /api/questions   the saved questions, each with its latest run
  POST /api/questions   save a question, with an optional rule (T037)

The GETs were brought forward for the page (step 4i, D48). The dataset profile and
ambiguity fields come with T042 and T048. Saving takes no Idempotency-Key (D53): the brief's
retry guarantee is about runs, and the page disables Save while a save is in flight.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from app.api.runs import router
from app.datasets import registry

RULE_TYPES = {"playlist"}


class QuestionRequest(BaseModel):
    text: str = Field(max_length=2000)  # same limit as a question (D65)
    dataset: str = Field(min_length=1, max_length=100)
    rule: dict[str, Any] | None = None

    @field_validator("text")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("the question is empty")
        return v


def rule_problem(rule: dict[str, Any]) -> str | None:
    """Why the app couldn't check this rule, or None. Only the playlist rule exists today."""
    if rule.get("type") not in RULE_TYPES:
        return f"type must be one of {sorted(RULE_TYPES)}, got {rule.get('type')!r}"
    if not isinstance(rule.get("listener"), str) or not rule["listener"].strip():
        return "listener must be a listener's handle, e.g. \"asha_commutes\""
    for key, low in (("window_days", 1), ("min_minutes", 0), ("max_minutes", 0)):
        v = rule.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < low or (key == "window_days" and v != int(v)):
            kind = "a whole number of days, at least 1" if key == "window_days" else "a number of minutes"
            return f"{key} must be {kind}, got {v!r}"
    if rule["min_minutes"] > rule["max_minutes"]:
        return f"min_minutes ({rule['min_minutes']}) must not be more than max_minutes ({rule['max_minutes']})"
    if rule.get("unique_by", "artist") != "artist":
        return f"unique_by must be \"artist\", got {rule.get('unique_by')!r}"
    return None


@router.get("/datasets")
async def list_datasets(request: Request) -> list[dict[str, Any]]:
    """Each dataset with its ambiguity flags (from the last run's schema, D54) and the
    user's stored answers. Flags are empty until a run has read the dataset's schema.
    First refreshes the list from the MCP server, so a newly attached dataset appears (D60)."""
    ctx = request.app.state.ctx
    await registry.sync(ctx.pool, ctx.executor.tools_factory)
    async with ctx.pool.connection() as conn:
        rows = await (await conn.execute("""
            SELECT d.name, d.title, d.status,
                   coalesce(p.profile->'ambiguous_fields', '[]'::jsonb) AS ambiguous_fields,
                   coalesce((SELECT jsonb_agg(jsonb_build_object('field', c.field, 'meaning', c.meaning,
                                                                 'answered_at', c.answered_at) ORDER BY c.field)
                               FROM clarifications c WHERE c.dataset = d.name), '[]'::jsonb) AS clarifications
              FROM datasets d LEFT JOIN dataset_profiles p ON p.dataset = d.name
             ORDER BY d.name""")).fetchall()
    return jsonable_encoder(rows)


def _error(status: int, error: str, message: str) -> JSONResponse:
    return JSONResponse({"error": error, "message": message}, status_code=status)


@router.post("/questions")
async def save_question(body: QuestionRequest, request: Request) -> JSONResponse:
    if body.rule is not None and (problem := rule_problem(body.rule)):
        return _error(422, "invalid_rule", f"The rule can't be checked: {problem}.")
    ctx = request.app.state.ctx
    if not await registry.is_ready(ctx.pool, ctx.executor.tools_factory, body.dataset):  # D60
        return _error(422, "unknown_dataset", f"No dataset named {body.dataset!r} is attached.")
    async with ctx.pool.connection() as conn:
        row = await (await conn.execute(
            "INSERT INTO saved_questions (text, dataset, rule) VALUES (%s, %s, %s) "
            "RETURNING id, text, dataset, rule, created_at",
            (body.text, body.dataset, Jsonb(body.rule) if body.rule is not None else None))).fetchone()
    return JSONResponse(jsonable_encoder({"question": {**row, "latest_run": None}}), status_code=201)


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
