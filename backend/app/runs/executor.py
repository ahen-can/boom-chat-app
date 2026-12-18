"""Runs each accepted run in the background, one asyncio task per run.

Why a background task: the brief asks that 5 simultaneous requests are all *accepted*.
So POST /api/runs answers at once (202, status `queued`) and the work happens here, while
the client watches the run's status and trace.

What a run goes through (the state machine in data-model.md):

    queued --claim--> running <--> waiting_for_model --> succeeded | failed

  claim         UPDATE ... SET status='running' WHERE status='queued'. Only one task can
                win this, so a run is never executed twice, whoever calls start().
  model call    through the shared ModelGate. If no slot is free, the gate's on_wait
                callback sets `waiting_for_model` and logs it; on_acquire sets `running`.
                Retries go through call_model, which gives the slot back while it waits.
  outcome       submit_answer -> `succeeded` with the answer stored. A model error ->
                `failed`, with the failure catalogue's message (messages.py).

Phase 3 scope: the "thinking" in the middle is ONE model call that must end in
submit_answer. That is enough to prove retries and the limit with the fake model.
Phase 4 replaces `_think()` with the real loop (MCP tools, up to MAX_STEPS calls, answer
validation, the rule check); claiming, the gate, statuses and the trace stay as they are.

Every trace event goes through append_event (redacted). Status changes are written
before the matching event, so the stored status is never behind the trace.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.agent.gate import ModelGate
from app.agent.model import Model, ModelError, ModelReply
from app.agent.retry import call_model
from app.messages import failure
from app.redact import Redactor
from app.runs.events import append_event

log = logging.getLogger(__name__)

# The local tool that ends a run (contracts/answer-schema.md). Phase 4 adds the MCP tools
# and ask_user_clarification, and the full answer schema.
SUBMIT_ANSWER = {
    "type": "function",
    "function": {
        "name": "submit_answer",
        "description": "Submit the final answer. The headline states the result first.",
        "parameters": {
            "type": "object",
            "properties": {
                "headline": {"type": "string"},
                "kind": {"type": "string", "enum": ["recommendation", "comparison", "other"]},
            },
            "required": ["headline", "kind"],
        },
    },
}

_UPDATABLE = {"status", "started_at", "finished_at", "answer", "failure", "messages", "model_calls", "tokens"}


class Executor:
    def __init__(self, pool: AsyncConnectionPool, model: Model, gate: ModelGate, redact: Redactor):
        self.pool = pool
        self.model = model
        self.gate = gate
        self.redact = redact
        self._tasks: set[asyncio.Task] = set()

    @property
    def active(self) -> int:
        return len(self._tasks)

    def start(self, run_id: Any) -> None:
        """Start the run in the background. Call only after the run's row is committed."""
        task = asyncio.create_task(self._run(run_id), name=f"run-{run_id}")
        self._tasks.add(task)  # keep a reference, or asyncio may garbage-collect it mid-run
        task.add_done_callback(self._tasks.discard)

    async def shutdown(self) -> None:
        """On server stop: cancel unfinished runs. Phase 7's recovery marks them
        `failed (interrupted_by_restart)` on the next start."""
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # ------------------------------------------------------------------ one run

    async def _run(self, run_id: Any) -> None:
        try:
            run = await self._claim(run_id)
            if run is None:
                return  # already claimed by another task, or not queued any more
            await self._event(run_id, "status", {"status": "running"})
            await self._think(run)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # a bug, not a model failure: record it, never leave the run hanging
            log.exception("run %s crashed", run_id)
            await self._fail(run_id, "internal_error", f"{type(e).__name__}: {e}")

    async def _think(self, run: dict[str, Any]) -> None:
        """Phase 3: one model call that should end in submit_answer. Replaced in Phase 4."""
        run_id = run["id"]
        messages = [{"role": "user", "content": run["question"]}]
        try:
            reply, attempts = await self._call_model(run_id, messages, [SUBMIT_ANSWER], step=1)
        except ModelError as e:
            await self._fail(run_id, e.type, e.detail)
            return

        await self._record_usage(run_id, reply, attempts)
        answer = _submitted_answer(reply)
        if answer is None:
            await self._fail(run_id, "no_valid_answer",
                             f"the model replied without calling submit_answer (finish_reason={reply.finish_reason})")
            return
        await self._update(run_id, status="succeeded", answer=Jsonb(self.redact(answer)),
                           messages=Jsonb(self.redact(messages + [reply.as_message()])), finished_at=_NOW)
        await self._event(run_id, "status", {"status": "succeeded"})

    async def _call_model(self, run_id: Any, messages: list, tools: list, *, step: int) -> tuple[ModelReply, int]:
        async def on_wait():
            await self._update(run_id, status="waiting_for_model")
            await self._event(run_id, "waiting_for_model",
                              {"limit": self.gate.limit, "in_flight": self.gate.in_flight, "waiting": self.gate.waiting + 1})

        async def on_acquire():
            await self._update(run_id, status="running")
            await self._event(run_id, "status", {"status": "running"})

        async def on_retry(attempt: int, wait: float, err: ModelError):
            await self._event(run_id, "model_retry",
                              {"attempt": attempt, "wait_seconds": round(wait, 2), "error": err.type, "detail": err.detail})

        await self._event(run_id, "model_call_started", {"step": step})
        reply, attempts = await call_model(
            self.model, messages, tools,
            slot=lambda: self.gate.slot(on_wait=on_wait, on_acquire=on_acquire),
            on_retry=on_retry,
        )
        await self._event(run_id, "model_call_finished", {
            "step": step, "attempts": attempts, "finish_reason": reply.finish_reason,
            "prompt_tokens": reply.usage.prompt_tokens, "completion_tokens": reply.usage.completion_tokens,
        })
        return reply, attempts

    # ------------------------------------------------------------------ database helpers

    async def _claim(self, run_id: Any) -> dict[str, Any] | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE runs SET status = 'running', started_at = now() "
                "WHERE id = %s AND status = 'queued' RETURNING *", (run_id,))
            return await cur.fetchone()

    async def _update(self, run_id: Any, **fields: Any) -> None:
        assert fields.keys() <= _UPDATABLE, fields.keys() - _UPDATABLE
        sets = [sql.SQL("{} = {}").format(sql.Identifier(k), sql.SQL("now()") if v is _NOW else sql.Placeholder(k))
                for k, v in fields.items()]
        params = {k: v for k, v in fields.items() if v is not _NOW} | {"_id": run_id}
        query = sql.SQL("UPDATE runs SET {} WHERE id = %(_id)s").format(sql.SQL(", ").join(sets))
        async with self.pool.connection() as conn:
            await conn.execute(query, params)

    async def _event(self, run_id: Any, type_: str, payload: dict[str, Any]) -> None:
        async with self.pool.connection() as conn:
            await append_event(conn, run_id, type_, payload, redact=self.redact)

    async def _record_usage(self, run_id: Any, reply: ModelReply, attempts: int) -> None:
        u = reply.usage
        async with self.pool.connection() as conn:
            await conn.execute(
                """UPDATE runs SET model_calls = model_calls + %(n)s,
                       tokens = jsonb_build_object(
                           'prompt',     COALESCE((tokens->>'prompt')::int, 0) + %(p)s,
                           'completion', COALESCE((tokens->>'completion')::int, 0) + %(c)s,
                           'cached',     COALESCE((tokens->>'cached')::int, 0) + %(k)s)
                   WHERE id = %(id)s""",
                {"n": attempts, "p": u.prompt_tokens, "c": u.completion_tokens, "k": u.cached_tokens, "id": run_id})

    async def _fail(self, run_id: Any, type_: str, detail: str | None) -> None:
        record = self.redact(failure(type_, detail))
        await self._update(run_id, status="failed", failure=Jsonb(record), finished_at=_NOW)
        await self._event(run_id, "error", {"type": record["type"], "message": record["message"],
                                            "detail": record["detail"]})


class _Now:
    """Marker: set this column to the database's now()."""


_NOW = _Now()


def _submitted_answer(reply: ModelReply) -> dict[str, Any] | None:
    if reply.malformed:
        return None
    for call in reply.tool_calls:
        if call.name == "submit_answer":
            try:
                args = json.loads(call.arguments or "{}")
            except json.JSONDecodeError:
                return None
            return args if isinstance(args, dict) and args.get("headline") else None
    return None
