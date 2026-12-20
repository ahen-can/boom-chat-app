"""A demo of the app with a SCRIPTED model: no API key, no credits.

Everything is real except the model: the backend, the MCP tool server, the rule check and
the data. The model's replies are a fixed script built from the real data, so the answers
are true, but nothing was decided by a model. The page says so: its header shows the
model as "scripted demo (no real model)".

It runs in a throwaway schema of the app database, so it never touches real history, and
drops it on exit. With the stack up (`docker compose up -d`):

    docker compose run --rm -p 8010:8010 backend python demo/scripted.py

then open the links it prints, on http://localhost:8010. Ctrl-C stops it. Runs it makes:

  1. the playlist question, answered correctly: the rule check passes
  2. the playlist question, answered with one artist twice: the rule check fails
  3. "Which device gets the most plays?": a comparison table, then a follow-up in the same
     chat ("And for Asha?"), whose answer carries a standalone version of the question
  4. the playlist question again, paused: the model asks whether tracks.length is seconds
     or milliseconds. Answer it on the page and the run continues to its playlist.
  5. with --live, a run held mid-way, to show a run in progress

It keeps one more scripted answer, for saved question 2 (Asha's most-played artists of the
last 2 days), so the command-line client can be tried too. Start the demo with a name
(`docker compose run --rm --name boom-demo -p 8010:8010 backend python demo/scripted.py`),
then from a second terminal:

    docker exec -e API_URL=http://localhost:8010 boom-demo run-question 2

Used to check the page in a browser (decision D48) and to record the demo without credits.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import psycopg
import uvicorn
from psycopg.conninfo import make_conninfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))  # FakeModel lives with the tests

from app.config import load_settings  # noqa: E402
from app.main import create_app  # noqa: E402
from fakes import FakeModel, tool_reply  # noqa: E402

MODEL_LABEL = "scripted demo (no real model)"
MAPPING = {"tracks_table": "tracks", "track_id": "id", "artist": "artist_id", "duration": "length",
           "duration_unit": "ms", "plays_table": "plays", "plays_track": "track_id", "played_at": "played_at",
           "listener_column": "listener_id", "listener_value": "1", "listeners_table": "listeners",
           "listener_id_column": "id", "listener_handle_column": "handle"}
CANDIDATES = """
    SELECT DISTINCT ON (t.artist_id) t.id, t.length, t.title, a.name, a.id AS artist
      FROM plays p JOIN tracks t ON t.id = p.track_id JOIN artists a ON a.id = t.artist_id
      JOIN listeners l ON l.id = p.listener_id
     WHERE l.handle = 'asha_commutes' AND p.played_at >= now() - interval '29 days'
     ORDER BY t.artist_id, t.length"""


async def build_scripts() -> dict[str, list]:
    """The model's replies for each demo run, built from the real data."""
    async with await psycopg.AsyncConnection.connect(os.environ["READER_DSN_TEMPLATE"].format(db="ds_music")) as conn:
        candidates = await (await conn.execute(CANDIDATES)).fetchall()
        devices = await (await conn.execute(
            "SELECT device, count(*) FROM plays GROUP BY device ORDER BY count(*) DESC, device")).fetchall()
        asha_devices = await (await conn.execute(
            "SELECT device, count(*) FROM plays WHERE listener_id = 1 GROUP BY device "
            "ORDER BY count(*) DESC, device")).fetchall()
        top_recent = await (await conn.execute("""
            SELECT a.name, count(*) FROM plays p JOIN tracks t ON t.id = p.track_id JOIN artists a ON a.id = t.artist_id
             WHERE p.listener_id = 1 AND p.played_at >= now() - interval '2 days'
             GROUP BY a.name ORDER BY count(*) DESC, a.name LIMIT 5""")).fetchall()
        same_artist = await (await conn.execute(
            "SELECT t.id, t.title, a.name FROM tracks t JOIN artists a ON a.id = t.artist_id "
            "WHERE t.artist_id = %s ORDER BY t.id", (candidates[0][4],))).fetchall()

    chosen, total = [], 0
    for track_id, length, title, artist, _ in candidates:
        if total + length <= 30 * 60_000:
            chosen.append((track_id, title, artist))
            total += length
        if total >= 28 * 60_000:
            break
    ids = ", ".join(str(c[0]) for c in chosen)
    picks = [{"id": str(t), "label": f"{a} - {title}", "reason": "played in the last 30 days"} for t, title, a in chosen]
    query = (f"SELECT t.id, a.name, t.title, round(t.length / 60000.0, 1) AS minutes FROM tracks t "
             f"JOIN artists a ON a.id = t.artist_id WHERE t.id IN ({ids})")

    playlist = [
        tool_reply("describe_table", {"dataset": "music", "table": "plays"}, note="Looking at what Asha played."),
        tool_reply("run_query", {"dataset": "music", "sql": "SELECT count(*) FROM tracks WHERE lenght > 0"},
                   note="Checking track lengths."),
        tool_reply("run_query", {"dataset": "music", "sql": query}, note="Fixed the column name; picking tracks."),
        tool_reply("submit_answer", {
            "headline": f"A {len(chosen)}-song playlist, 28 to 30 minutes, one song per artist.",
            "kind": "recommendation", "selections": picks, "field_mapping": MAPPING,
            "notes": "Built only from songs Asha played in the last 30 days. Lengths are in milliseconds."}),
    ]
    # The same answer, but its second song swapped for another by the first song's artist.
    extra = next(row for row in same_artist if row[0] != chosen[0][0])
    broken_picks = [picks[0], {"id": str(extra[0]), "label": f"{extra[2]} - {extra[1]}", "reason": "also by this artist"},
                    *picks[2:]]
    broken = [tool_reply("submit_answer", {
        "headline": f"A {len(chosen)}-song playlist for the commute.", "kind": "recommendation",
        "selections": broken_picks, "field_mapping": MAPPING})]
    comparison = [
        tool_reply("run_query", {"dataset": "music",
                                 "sql": "SELECT device, count(*) FROM plays GROUP BY device ORDER BY count(*) DESC"}),
        tool_reply("submit_answer", {
            "headline": f"Most plays happen on the {devices[0][0]}.", "kind": "comparison",
            "table": {"columns": [{"label": "Device"}, {"label": "Plays", "unit": "count"}],
                      "rows": [[d or "unknown", n] for d, n in devices]}}),
    ]
    asha_sql = ("SELECT p.device, count(*) FROM plays p JOIN listeners l ON l.id = p.listener_id "
                "WHERE l.handle = 'asha_commutes' GROUP BY p.device ORDER BY count(*) DESC")
    follow_up = [
        tool_reply("run_query", {"dataset": "music", "sql": asha_sql}, note="Same count, for Asha only."),
        tool_reply("submit_answer", {
            "headline": f"Asha listens most on the {asha_devices[0][0]}.", "kind": "comparison",
            "table": {"columns": [{"label": "Device"}, {"label": "Plays", "unit": "count"}],
                      "rows": [[d or "unknown", n] for d, n in asha_devices]},
            "standalone_question": "Which device does Asha (asha_commutes) play music on most?"}),
    ]
    clarify = [
        tool_reply("ask_user_clarification", {
            "field": "tracks.length", "question": "Is tracks.length in seconds or milliseconds?",
            "options": ["seconds", "milliseconds"], "why": "Needed to total the playlist to 28-30 minutes."},
            note="Lengths like 223572 could be either; asking."),
        playlist[-1],  # after the answer: the same correct playlist
    ]
    live = [tool_reply("run_query", {"dataset": "music", "sql": "SELECT count(*) FROM plays"}, note="Counting plays."),
            tool_reply("submit_answer", {"headline": "Counted.", "kind": "other"})]
    recent_sql = ("SELECT a.name, count(*) AS plays FROM plays p JOIN tracks t ON t.id = p.track_id "
                  "JOIN artists a ON a.id = t.artist_id JOIN listeners l ON l.id = p.listener_id "
                  "WHERE l.handle = 'asha_commutes' AND p.played_at >= now() - interval '2 days' "
                  "GROUP BY a.name ORDER BY plays DESC LIMIT 5")
    recent = [
        tool_reply("run_query", {"dataset": "music", "sql": recent_sql}, note="Counting Asha's plays per artist."),
        tool_reply("submit_answer", {
            "headline": (f"{top_recent[0][0]} leads the last 2 days with {top_recent[0][1]} plays." if top_recent
                         else "Asha played nothing in the last 2 days."),
            "kind": "comparison",
            "table": {"columns": [{"label": "Artist"}, {"label": "Plays", "unit": "count"}],
                      "rows": [[name, n] for name, n in top_recent]}}),
    ]
    return {"playlist": playlist, "broken": broken, "comparison": comparison, "follow_up": follow_up,
            "clarify": clarify,
            "live": live, "recent": recent}


async def make_runs(client: httpx.AsyncClient, model: FakeModel, *, live: bool) -> list[tuple[str, str]]:
    async def run(url: str, body: dict[str, Any], wait: bool = True) -> str:
        r = await client.post(url, json=body, headers={"Idempotency-Key": str(uuid.uuid4())})
        r.raise_for_status()
        run_id = r.json()["id"]
        while wait and (await client.get(f"/api/runs/{run_id}")).json()["status"] in ("queued", "running", "waiting_for_model"):
            await asyncio.sleep(0.1)
        return run_id

    made = [("rule check passes", await run("/api/questions/1/runs", {"origin": "web"})),
            ("rule check fails", await run("/api/questions/1/runs", {"origin": "web"}))]
    compared = await run("/api/runs", {"question": "Which device gets the most plays?", "dataset": "music",
                                       "origin": "web"})
    conversation = (await client.get(f"/api/runs/{compared}")).json()["conversation_id"]
    made += [("comparison", compared),
             ("follow-up", await run("/api/runs", {"question": "And for Asha?", "conversation_id": conversation,
                                                   "origin": "web"})),
             ("asks the user", await run("/api/questions/1/runs", {"origin": "web"}))]
    if live:
        model.hold = True
        made.append(("in progress", await run("/api/runs", {"question": "How many plays are there?",
                                                             "dataset": "music", "origin": "web"}, wait=False)))
    return made


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--live", action="store_true", help="also leave one run held mid-way")
    parser.add_argument("--seconds", type=float, default=None, help="stop after this many seconds (default: Ctrl-C)")
    args = parser.parse_args()

    scripts = await build_scripts()
    # The clarifying run's second reply waits in the queue until someone answers on the page.
    queue = scripts["playlist"] + scripts["broken"] + scripts["comparison"] + scripts["follow_up"] + scripts["clarify"]
    # --live holds the next run, so question 2's answer for the CLI only fits without it.
    model = FakeModel(queue + (scripts["live"] if args.live else scripts["recent"]))
    schema = f"demo_{uuid.uuid4().hex[:8]}"
    dsn = os.environ["APP_DSN"]
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        await conn.execute(f'CREATE SCHEMA "{schema}"')
    try:
        settings = replace(load_settings(), model_id=MODEL_LABEL,
                           app_dsn=make_conninfo(dsn, options=f"-c search_path={schema}"))
        app = create_app(settings, model=model)
        async with app.router.lifespan_context(app):
            server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=args.port, lifespan="off",
                                                   log_level="warning"))
            task = asyncio.create_task(server.serve())
            while not server.started:
                await asyncio.sleep(0.05)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{args.port}", timeout=30) as client:
                for name, run_id in await make_runs(client, model, live=args.live):
                    print(f"{name:18} http://localhost:{args.port}/#run={run_id}", flush=True)
            print("Scripted model: these answers are true to the data, but no model chose them. Ctrl-C to stop.",
                  flush=True)
            try:
                if args.seconds is None:
                    await asyncio.Event().wait()
                else:
                    await asyncio.sleep(args.seconds)
            finally:
                model.release_all()
                server.should_exit = True
                server.force_exit = True  # don't wait for open live streams
                await task
    finally:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        print("Demo data removed.", flush=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
