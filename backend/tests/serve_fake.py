"""Serve the app the way production does (app.serve.AppServer), with only the model and the
MCP session swapped for fakes, for tests/test_shutdown.py. Run as a subprocess:

    python tests/serve_fake.py <schema> <port> <calls-log>

Each model call takes CALL_SECONDS (0.15 s), shorter than the time the server takes to
exit, so a run that kept going after the signal would start more calls. It never finishes: every reply asks for another query, so a
run is always mid-way. Each call's start time is appended to <calls-log>, so the test can
tell whether any call started after it sent the stop signal.
"""

import asyncio
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from psycopg.conninfo import make_conninfo  # noqa: E402

from app.config import load_settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.serve import AppServer, config_for  # noqa: E402
from fakes import FakeMcp, tool_reply  # noqa: E402


CALL_SECONDS = 0.15


class SlowModel:
    def __init__(self, log: str):
        self.log = log

    async def complete(self, messages, tools):
        with open(self.log, "a") as f:
            f.write(f"{time.time()}\n")
        await asyncio.sleep(CALL_SECONDS)
        return tool_reply("run_query", {"dataset": "music", "sql": "SELECT 1"})


def main() -> None:
    schema, port, log = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    settings = replace(load_settings(), max_steps=60,
                       app_dsn=make_conninfo(os.environ["APP_DSN"], options=f"-c search_path={schema}"))
    app = create_app(settings, model=SlowModel(log), tools_factory=FakeMcp().factory())
    config = config_for(app, port=port)
    asyncio.run(AppServer(config, app).serve())


if __name__ == "__main__":
    main()
