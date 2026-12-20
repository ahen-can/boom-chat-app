"""A planned stop (Docker sends SIGTERM) while a run is calling the model (D59).

Found in the Phase 7 real restart: open live streams kept uvicorn waiting for Docker's full
10 s, and the run made 5 more paid calls whose results were thrown away. Now the server's
shutdown hook stops the runs within 0.1 s of the signal, marks them failed, and the live
streams deliver that and close. This test serves the app as production does
(app.serve.AppServer) in a subprocess, with a slow fake model, holds a live stream open,
sends SIGTERM and checks:

  - the server exits within 4 s
  - no model call starts after the signal
  - the run is failed with the restart message, and the open stream received it and `end`
  - the trace has every call that was made

No credits. Needs the Compose database: `docker compose run --rm backend pytest tests/test_shutdown.py`
"""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.conninfo import make_conninfo

pytestmark = pytest.mark.skipif("APP_DSN" not in os.environ, reason="needs the Compose database")

HERE = Path(__file__).resolve().parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_a_stop_signal_ends_runs_at_once_and_no_call_starts_after_it(fresh_schema, tmp_path):
    port, log = free_port(), tmp_path / "calls.log"
    log.touch()
    proc = subprocess.Popen([sys.executable, str(HERE / "serve_fake.py"), fresh_schema, str(port), str(log)],
                            cwd=HERE.parent, env={**os.environ, "PYTHONPATH": str(HERE.parent)},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    received: list[str] = []
    try:
        async with httpx.AsyncClient(base_url=base, timeout=5) as client:
            for _ in range(100):
                try:
                    if (await client.get("/api/status")).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.1)
            r = await client.post("/api/runs", json={"question": "How many tracks?", "dataset": "music", "origin": "web"},
                                  headers={"Idempotency-Key": str(uuid.uuid4())})
            run_id = r.json()["id"]

            async def listen():
                try:
                    async with client.stream("GET", f"/api/runs/{run_id}/events", timeout=httpx.Timeout(5, read=None)) as s:
                        async for line in s.aiter_lines():
                            received.append(line)
                except httpx.TransportError:
                    received.append("<connection dropped>")

            stream = asyncio.create_task(listen())
            while len(log.read_text().split()) < 2:  # a run mid-way, its second call in flight
                await asyncio.sleep(0.05)

            signalled = time.time()
            proc.send_signal(signal.SIGTERM)
            exited = await asyncio.to_thread(proc.wait, 10)
            took = time.time() - signalled
            print(f"exit took {took:.2f} s")
            await asyncio.wait_for(stream, 5)
    finally:
        if proc.poll() is None:
            proc.kill()
    output = proc.stdout.read().decode()

    starts = [float(x) for x in log.read_text().split()]
    # uvicorn re-raises the signal after a clean shutdown (Server.capture_signals), so the
    # process ends "by SIGTERM" (-15, Docker shows 143); "Finished server process" means clean.
    assert exited in (0, -signal.SIGTERM) and "Finished server process" in output, output
    # Measured 0.22 to 0.32 s; under 2 s means the hook closed things, not the 3 s backstop.
    assert took < 2, f"took {took:.1f} s to exit\n{output}"
    assert [s for s in starts if s > signalled] == [], f"calls started after the signal\n{output}"

    dsn = make_conninfo(os.environ["APP_DSN"], options=f"-c search_path={fresh_schema}")
    async with await psycopg.AsyncConnection.connect(dsn) as conn:
        status, failure = await (await conn.execute("SELECT status, failure FROM runs WHERE id = %s", (run_id,))).fetchone()
        started = (await (await conn.execute(
            "SELECT count(*) FROM run_events WHERE run_id = %s AND type = 'model_call_started'", (run_id,))).fetchone())[0]
    assert status == "failed" and failure["type"] == "interrupted_by_restart"
    assert "No call was made for this run after that" in failure["message"]
    assert started == len(starts)  # the trace records every call that was made
    events = [json.loads(line[5:]) for line in received if line.startswith("data:")]
    assert any(e.get("type") == "interrupted_by_restart" for e in events), received[-6:]
    assert "event: end" in received, received[-6:]


async def test_a_stream_for_an_unfinished_run_closes_when_the_server_is_stopping(fresh_schema):
    """Without `end`, so the client reconnects to the next server and resumes (D59)."""
    from fakes import FakeModel, answer_reply
    from harness import running_app

    model = FakeModel([answer_reply()], hold=True)
    async with running_app(model, schema=fresh_schema) as (client, app):
        r = await client.post("/api/runs", json={"question": "q", "dataset": "music", "origin": "web"},
                              headers={"Idempotency-Key": str(uuid.uuid4())})
        await model.wait_until(lambda: model.held == 1)  # the run is mid-way, not finished
        app.state.stopping = True
        body = (await asyncio.wait_for(client.get(f"/api/runs/{r.json()['id']}/events"), 3)).text
        model.release_all()
    assert "event: status" in body and "event: end" not in body
