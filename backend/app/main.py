"""The backend web server (FastAPI, run by uvicorn on port 8000).

On start (the "lifespan"):
  1. open the connection pool to the app database
  2. apply schema.sql (safe to repeat)
  3. create the Sarvam model client
  4. create the model-call gate (MAX_MODEL_CALLS slots) and the run executor
On stop: cancel unfinished runs, then close the rest.

Routes so far:
  /api/runs, /api/questions/{id}/runs   runs (api/runs.py)
  GET /api/status   a health report (database, MCP server, model key, limits, gate, runs)
  GET /             the web client (static files from app/static)
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from importlib import metadata, resources
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from psycopg_pool import AsyncConnectionPool

from app.agent.gate import ModelGate
from app.agent.model import Model, SarvamModel
from app.runs.recovery import recover
from app.api import catalog  # noqa: F401  (adds the read-only list routes to the runs router)
from app.api import clarifications  # noqa: F401  (adds the clarification answer route to the runs router)
from app.api import conversations  # noqa: F401  (adds the conversation routes to the runs router)
from app.api.events import ApiError  # also adds the events route to the runs router
from app.api.runs import router as runs_router
from app.config import Settings, load_settings
from app.db import apply_schema, make_pool
from app.redact import Redactor
from app.runs.executor import Executor

STATUS_CHECK_TIMEOUT = 3.0  # seconds; the status page must answer quickly even if a part is down


def _version() -> str:
    try:
        return metadata.version("boom-backend")
    except metadata.PackageNotFoundError:
        return "dev"


log = logging.getLogger(__name__)


@dataclass
class AppContext:
    """Everything the routes need, created once at start-up."""

    settings: Settings
    pool: AsyncConnectionPool
    model: Model
    redact: Redactor
    gate: ModelGate
    executor: Executor


def make_model(settings: Settings) -> SarvamModel:
    """The real model client, built from the settings."""
    return SarvamModel(settings.sarvam_api_key, settings.model_id, base_url=settings.sarvam_base_url,
                       max_tokens=settings.max_tokens_per_reply)


def create_app(settings: Settings | None = None, *, model: Model | None = None,
               tools_factory: Callable[[], Any] | None = None,
               check_rule: Callable[..., Awaitable[dict[str, Any]]] | None = None) -> FastAPI:
    """Build the app. Tests pass their own settings, a FakeModel, and a fake MCP session
    factory and rule check (dependency injection)."""
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = make_pool(settings.app_dsn)
        await pool.open(wait=True, timeout=30)
        async with pool.connection() as conn:
            await apply_schema(conn)
        owns_model = model is None
        the_model = model or make_model(settings)
        redact = Redactor.from_settings(settings)
        gate = ModelGate(settings.max_model_calls)  # one gate for the whole backend: web and CLI runs share it
        extra = {"check_rule": check_rule} if check_rule else {}
        executor = Executor(pool, the_model, gate, redact, settings=settings, tools_factory=tools_factory, **extra)
        app.state.ctx = AppContext(settings, pool, the_model, redact, gate, executor)
        await recover(pool, executor, redact)  # before serving: unfinished runs from a previous process (D58)

        async def begin_stop() -> None:
            """Called by app.serve.AppServer as soon as uvicorn begins to stop (D59), long
            before the lifespan shutdown below, which waits for open streams to close."""
            stopped = await executor.stop_now()
            app.state.stopping = True  # after the runs are marked, so streams deliver that first
            log.warning("stopping: %d running run(s) ended as interrupted", stopped)

        app.state.begin_stop = begin_stop
        app.state.stopping = False
        try:
            yield
        finally:
            await executor.shutdown()
            if owns_model:
                await the_model.aclose()
            await pool.close()

    app = FastAPI(title="boom chat over datasets", version=_version(), lifespan=lifespan)
    app.include_router(runs_router)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse({"error": exc.error, "message": exc.message}, status_code=exc.status)

    @app.get("/api/status")
    async def status(request: Request) -> dict[str, Any]:
        ctx: AppContext = request.app.state.ctx
        database, mcp = await asyncio.gather(_check_database(ctx), _check_mcp(ctx))
        body = {
            "status": "ok" if database["ok"] and mcp["ok"] and ctx.settings.has_api_key else "degraded",
            "version": _version(),
            "database": database,
            "mcp": mcp,
            "model": {
                # "scripted" for any stand-in model (tests, demo/scripted.py), so nothing
                # scripted is ever presented as Sarvam's (D56).
                "provider": "sarvam" if isinstance(ctx.model, SarvamModel) else "scripted",
                "id": ctx.settings.model_id,
                "api_key_configured": ctx.settings.has_api_key,  # yes/no only, never the key
            },
            "limits": {
                "max_model_calls": ctx.settings.max_model_calls,
                "max_steps_per_run": ctx.settings.max_steps,
                "max_tool_calls_per_reply": ctx.settings.max_tool_calls_per_reply,
                "max_tokens_per_reply": ctx.settings.max_tokens_per_reply,
                "resend_reasoning": ctx.settings.resend_reasoning,
            },
            "model_gate": ctx.gate.snapshot(),
            "runs": database.pop("runs", {}),
        }
        if not ctx.settings.has_api_key:
            body["hint"] = "Put SARVAM_API_KEY in .env and restart with `docker compose up`."
        return ctx.redact(body)

    # Last, so the API routes above take precedence over the static files.
    static_dir = resources.files("app").joinpath("static")
    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="client")
    return app


async def _check_database(ctx: AppContext) -> dict[str, Any]:
    try:
        async with asyncio.timeout(STATUS_CHECK_TIMEOUT):
            async with ctx.pool.connection() as conn:
                cur = await conn.execute("SELECT count(*) AS n FROM saved_questions")
                n = (await cur.fetchone())["n"]
                cur = await conn.execute(
                    "SELECT status, count(*) AS n FROM runs WHERE status IN "
                    "('queued', 'running', 'waiting_for_model', 'needs_clarification') GROUP BY status")
                active = {r["status"]: r["n"] for r in await cur.fetchall()}
        runs = {s: active.get(s, 0) for s in ("queued", "running", "waiting_for_model", "needs_clarification")}
        return {"ok": True, "saved_questions": n, "runs": runs}
    except Exception as e:  # report, don't crash the status page
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}


async def _check_mcp(ctx: AppContext) -> dict[str, Any]:
    try:
        async with asyncio.timeout(STATUS_CHECK_TIMEOUT):
            async with streamable_http_client(ctx.settings.mcp_url) as (read, write, *_):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
        return {"ok": True, "url": ctx.settings.mcp_url, "tools": [t.name for t in tools.tools]}
    except BaseException as e:  # the MCP client reports failures as exception groups
        if isinstance(e, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
            raise
        return {"ok": False, "url": ctx.settings.mcp_url, "error": _first_error(e)[:300]}


def _first_error(e: BaseException) -> str:
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


# uvicorn's entry point: `uvicorn app.main:app`
app = create_app()
