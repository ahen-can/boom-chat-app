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

The thinking (`_think`, step 4g): open the run's MCP session, read the dataset's schema,
build the prompts, then run the agent loop (agent/loop.py) with the real parts: every
model call through the gate with retries, the MCP session as tools, append_event as the
trace, verify_playlist as the rule check. If the session can't open or the schema can't
be read, the run fails as `tools_unavailable` before any model call (D43). Claiming, the
gate, statuses and the trace are unchanged from Phase 3 (D34).

Clarification (Phase 6, D54): the schema gives the ambiguity flags (datasets/profile.py),
saved in dataset_profiles for GET /api/datasets. The prompt lists them with the user's
stored answers. A run paused in `needs_clarification` holds no model slot; the answer
(api/clarifications.py) adds the tool reply, sets it back to `queued` and starts it here
again, and `_think` resumes the saved conversation. A stored unit for the duration column
replaces the model's `duration_unit` in the rule check.

Every trace event goes through append_event (redacted). Status changes are written
before the matching event, so the stored status is never behind the trace.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.agent.gate import ModelGate
from app.agent.loop import LoopResult, run_loop
from app.agent.model import Model, ModelError, ModelReply
from app.agent.prompts import MAX_CONTEXT_TURNS, load_schema, render_schema, system_prompt, user_message
from app.agent.retry import call_model
from app.agent.tools import McpTools, ToolsUnavailable
from app.config import Settings
from app.datasets.profile import ambiguous_fields, fingerprint, unit_from_meaning
from app.messages import failure
from app.redact import Redactor
from app.runs.events import append_event
from app.rules.verify import verify_playlist

log = logging.getLogger(__name__)

_UPDATABLE = {"status", "started_at", "finished_at", "answer", "rule_check", "failure", "messages", "model_calls",
              "tokens"}


class Executor:
    def __init__(self, pool: AsyncConnectionPool, model: Model, gate: ModelGate, redact: Redactor, *,
                 settings: Settings, tools_factory: Callable[[], Any] | None = None,
                 check_rule: Callable[..., Awaitable[dict[str, Any]]] = verify_playlist):
        self.pool = pool
        self.model = model
        self.gate = gate
        self.redact = redact
        self.settings = settings
        # Opens one MCP session per run (an async context manager). Tests pass FakeMcp's.
        self.tools_factory = tools_factory or (lambda: McpTools.connect(settings.mcp_url))
        self.check_rule = check_rule
        self._tasks: set[asyncio.Task] = set()
        self.closing = False  # set when the server begins to stop: no new run starts (D59)

    @property
    def active(self) -> int:
        return len(self._tasks)

    def start(self, run_id: Any) -> None:
        """Start the run in the background. Call only after the run's row is committed."""
        if self.closing:
            return  # stays `queued`; recovery starts it when the backend is back (D58)
        task = asyncio.create_task(self._run(run_id), name=f"run-{run_id}")
        self._tasks.add(task)  # keep a reference, or asyncio may garbage-collect it mid-run
        task.add_done_callback(self._tasks.discard)

    async def stop_now(self) -> int:
        """The server is stopping (D59, called by app.serve.AppServer within 0.1 s of the
        signal): start nothing new, cancel every run (a model call in flight is cut off, not
        awaited), then mark the interrupted runs failed while the database and the live
        streams are still open, so watching clients get the message. Returns how many."""
        self.closing = True
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        from app.runs.recovery import fail_interrupted
        return await fail_interrupted(self.pool, self.redact, "the backend was stopping while this run was in progress")

    async def shutdown(self) -> None:
        """On server stop: cancel unfinished runs. runs/recovery.py marks them
        `failed (interrupted_by_restart)` on the next start (D58)."""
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
        """MCP session -> schema -> prompts -> agent loop -> stored outcome."""
        run_id, dataset, s = run["id"], run["dataset"], self.settings

        async def call(messages: list, schemas: list, step: int) -> ModelReply:
            reply, attempts = await self._call_model(run_id, messages, schemas, step=step)
            await self._record_usage(run_id, reply, attempts)
            return reply

        async def emit(type_: str, payload: dict[str, Any]) -> None:
            await self._event(run_id, type_, payload)

        try:
            async with self.tools_factory() as tools:
                try:
                    tables = await load_schema(tools, dataset)
                except Exception as e:  # a tool error, or an unexpected reply shape
                    raise ToolsUnavailable(f"the schema of dataset {dataset!r} could not be read ({e})") from None
                flags = ambiguous_fields(tables)
                answers = await self._profile(dataset, tables, flags)
                prompt = system_prompt(dataset, render_schema(dataset, tables),
                                       max_tool_calls=s.max_tool_calls_per_reply,
                                       ambiguous=flags,
                                       clarifications=sorted(answers.items()))
                resume = None
                if run["messages"]:  # paused for a clarification, now answered
                    resume = (run["messages"], await self._last_step(run_id))
                # A follow-up carries the conversation so far (D62). On a resume the saved
                # messages already hold it.
                earlier = await self._earlier_turns(run) if resume is None else None

                async def check_rule(**kwargs: Any) -> dict[str, Any]:
                    mapping = dict(kwargs.get("field_mapping") or {})
                    told = answers.get(f"{mapping.get('tracks_table')}.{mapping.get('duration')}")
                    if told and (unit := unit_from_meaning(told)):
                        mapping["duration_unit"] = unit  # the user said so; the model's guess loses
                    return await self.check_rule(**{**kwargs, "field_mapping": mapping})

                result = await run_loop(
                    question=user_message(run["question"], run["rule"], earlier), system_prompt=prompt,
                    dataset=dataset, rule=run["rule"], call_model=call, tools=tools,
                    tool_schemas=tools.schemas, emit=emit, check_rule=check_rule,
                    max_steps=s.max_steps, resend_reasoning=s.resend_reasoning,
                    max_tool_calls_per_reply=s.max_tool_calls_per_reply, resume=resume)
        except ToolsUnavailable as e:
            await self._fail(run_id, "tools_unavailable", str(e))
            return
        await self._store(run_id, result)

    async def _store(self, run_id: Any, result: LoopResult) -> None:
        messages = Jsonb(self.redact(result.messages))
        if result.status in ("succeeded", "succeeded_rule_failed"):
            rule_check = None
            if result.rule_check is not None:
                rule_check = Jsonb(self.redact({**result.rule_check,
                                                "checked_at": datetime.now(timezone.utc).isoformat()}))
            await self._update(run_id, status=result.status, answer=Jsonb(self.redact(result.answer)),
                               rule_check=rule_check, messages=messages, finished_at=_NOW,
                               event=("status", {"status": result.status}))
        elif result.status == "needs_clarification":
            # Paused, not finished: the conversation is kept so the answer can resume it (T043).
            await self._update(run_id, status="needs_clarification", messages=messages,
                               event=("status", {"status": "needs_clarification"}))
        else:
            await self._update(run_id, messages=messages)
            type_, detail = result.failure or ("internal_error", "the loop ended without an outcome")
            await self._fail(run_id, type_, detail)

    async def _call_model(self, run_id: Any, messages: list, tools: list, *, step: int) -> tuple[ModelReply, int]:
        async def on_wait():
            await self._update(run_id, status="waiting_for_model", event=(
                "waiting_for_model",
                {"limit": self.gate.limit, "in_flight": self.gate.in_flight, "waiting": self.gate.waiting + 1}))

        async def on_acquire():
            await self._update(run_id, status="running", event=("status", {"status": "running"}))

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

    async def _profile(self, dataset: str, tables: list, flags: list) -> dict[str, str]:
        """Save the flags for GET /api/datasets (rewritten when the structure or the flags
        changed: a new flag rule changes the flags without changing any table, D61),
        and return the user's stored answers for this dataset: {field: meaning}."""
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO dataset_profiles (dataset, fingerprint, profile) VALUES (%s, %s, %s) "
                "ON CONFLICT (dataset) DO UPDATE SET fingerprint = EXCLUDED.fingerprint, "
                "profile = EXCLUDED.profile, built_at = now() "
                "WHERE dataset_profiles.fingerprint <> EXCLUDED.fingerprint "
                "OR dataset_profiles.profile <> EXCLUDED.profile",
                (dataset, fingerprint(tables), Jsonb({"ambiguous_fields": flags})))
            rows = await (await conn.execute(
                "SELECT field, meaning FROM clarifications WHERE dataset = %s", (dataset,))).fetchall()
        return {r["field"]: r["meaning"] for r in rows}

    async def _last_step(self, run_id: Any) -> int:
        async with self.pool.connection() as conn:
            row = await (await conn.execute(
                "SELECT coalesce(max((payload->>'step')::int), 0) AS step FROM run_events "
                "WHERE run_id = %s AND payload ? 'step'", (run_id,))).fetchone()
        return row["step"]

    async def _earlier_turns(self, run: dict[str, Any]) -> list[dict[str, Any]]:
        """The last MAX_CONTEXT_TURNS turns before this one, oldest first (D62). Earlier turns
        are all finished: a new turn is only accepted once the last one is."""
        if not run.get("conversation_id") or (run.get("turn") or 1) <= 1:
            return []
        async with self.pool.connection() as conn:
            rows = await (await conn.execute(
                "SELECT turn, question, status, answer, failure, created_at FROM runs "
                "WHERE conversation_id = %s AND turn < %s ORDER BY turn DESC LIMIT %s",
                (run["conversation_id"], run["turn"], MAX_CONTEXT_TURNS))).fetchall()
        return list(reversed(rows))

    async def _claim(self, run_id: Any) -> dict[str, Any] | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE runs SET status = 'running', started_at = coalesce(started_at, now()) "
                "WHERE id = %s AND status = 'queued' RETURNING *", (run_id,))
            return await cur.fetchone()

    async def _update(self, run_id: Any, *, event: tuple[str, dict[str, Any]] | None = None, **fields: Any) -> None:
        """Change the run's row. With `event`, the matching trace event is written in the same
        transaction, so nobody can read the new status while its event is still missing."""
        assert fields.keys() <= _UPDATABLE, fields.keys() - _UPDATABLE
        sets = [sql.SQL("{} = {}").format(sql.Identifier(k), sql.SQL("now()") if v is _NOW else sql.Placeholder(k))
                for k, v in fields.items()]
        params = {k: v for k, v in fields.items() if v is not _NOW} | {"_id": run_id}
        query = sql.SQL("UPDATE runs SET {} WHERE id = %(_id)s").format(sql.SQL(", ").join(sets))
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(query, params)
            if event:
                await append_event(conn, run_id, event[0], event[1], redact=self.redact)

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
        await self._update(run_id, status="failed", failure=Jsonb(record), finished_at=_NOW,
                           event=("error", {"type": record["type"], "message": record["message"],
                                            "detail": record["detail"]}))


class _Now:
    """Marker: set this column to the database's now()."""


_NOW = _Now()
