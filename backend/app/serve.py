"""Start the backend: `python -m app.serve` (the Dockerfile's command, D59).

Why not the plain `uvicorn` command: on a stop signal, uvicorn (0.58, server.py) only
flags `should_exit`; its main loop sees that within 0.1 s and calls Server.shutdown(), which
then waits for every open connection to close before sending the app its lifespan
shutdown. Live trace streams never close by themselves, so the runs kept calling the model
until Docker killed the process 10 s later (5 paid calls in the Phase 7 real restart).

AppServer.shutdown() tells the app first (app.state.begin_stop: cancel the runs, mark them
failed, let the streams deliver that and close), then does uvicorn's own shutdown. The
3 s timeout_graceful_shutdown is the backstop if a connection still lingers.

Config and Server are public names in uvicorn, but shutdown() is not documented, so this
depends on uvicorn's internals; the version is pinned (~=0.58.0) and tests/test_shutdown.py
fails if an upgrade changes the method.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
from typing import Any

import uvicorn

log = logging.getLogger(__name__)

GRACEFUL_SECONDS = 3  # D59: the streams close themselves within 0.25 s; this only bounds stragglers


class AppServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, app: Any):
        super().__init__(config)
        self.app = app  # the FastAPI app (config.app may be wrapped by middleware)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        begin_stop = getattr(self.app.state, "begin_stop", None)
        if begin_stop is not None:
            try:
                await begin_stop()
            except Exception:  # never block the stop; recovery at the next start is the backstop
                log.exception("stopping the runs failed")
        await super().shutdown(sockets)


def config_for(app: Any, port: int = 8000) -> uvicorn.Config:
    return uvicorn.Config(app, host="0.0.0.0", port=port, timeout_graceful_shutdown=GRACEFUL_SECONDS)


def main() -> None:
    from app.main import app
    asyncio.run(AppServer(config_for(app, port=int(os.environ.get("PORT", "8000"))), app).serve())


if __name__ == "__main__":
    main()
