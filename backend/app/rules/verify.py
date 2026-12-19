"""The rule check's database side: fetch the facts ourselves, then run check_playlist on them.

The model proposes a playlist with submit_answer. We don't take its word for durations,
play dates or who the listener is. Instead:

  From the run's rule (saved with the question, decision D38):
      listener handle, window_days, min_minutes, max_minutes
  From the model's field_mapping:
      only names (which table and column holds what) and the duration unit.
      That's what lets a reviewer's dataset use other names without code changes.
  From the model's selections:
      the track ids it picked.

Two queries go through the read-only run_query tool:

  1. Who is the listener?  SELECT <id column>, now() FROM <listeners> WHERE <handle> = '<rule's handle>'
     Exactly one row, or the check fails. The model's listener_value is never used to
     read data; if it differs from this id, that's a violation. now() is the database's
     clock, used as `now` for the 30-day window.
  2. The picked tracks, each with its latest play by that listener:
        WITH latest AS (SELECT track, max(played_at) FROM plays WHERE listener = <id> GROUP BY track)
        SELECT id, artist, duration, latest play FROM tracks LEFT JOIN latest ... WHERE id IN (picks)
     LEFT JOIN keeps tracks the listener never played (no play time), so they are named,
     not silently dropped. The window isn't filtered in SQL: check_playlist names each
     violation instead.

Names and values that come from the model are quoted with psycopg.sql (Identifier and
Literal), because run_query takes SQL text with no separate parameters. The query still
passes the MCP server's guard and runs as the read-only `reader` role.

Returns {"passed": bool, "violations": [str], "data": {...}}. Problems with the model's
mapping or a failed query are violations, never exceptions, so the run can show them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from psycopg import sql

from app.rules.playlist import _UNIT_TO_MS, check_playlist

REQUIRED = ("tracks_table", "track_id", "artist", "duration", "duration_unit",
            "plays_table", "plays_track", "played_at", "listener_column",
            "listeners_table", "listener_id_column", "listener_handle_column")


class Tools(Protocol):
    async def call(self, name: str, arguments: dict[str, Any]) -> Any: ...


def _fail(violations: list[str], **data: Any) -> dict[str, Any]:
    return {"passed": False, "violations": violations, "data": data}


def _render(query: sql.Composable) -> str:
    return query.as_string(None)


async def verify_playlist(*, rule: dict[str, Any], field_mapping: dict[str, Any] | None,
                          selections: list[dict[str, Any]] | None, dataset: str,
                          tools: Tools) -> dict[str, Any]:
    m = field_mapping or {}
    missing = [k for k in REQUIRED if not m.get(k)]
    if missing:
        return _fail([f"field_mapping is missing {', '.join(missing)}"])
    unit = m["duration_unit"]
    if unit not in _UNIT_TO_MS:
        return _fail([f"field_mapping has an unknown duration_unit {unit!r} (use ms, s or min)"])
    ids = [str(s.get("id")) for s in (selections or []) if s.get("id") is not None]
    if not ids:
        return _fail(["the answer selects no tracks"])

    I, L = sql.Identifier, sql.Literal
    handle = rule["listener"]
    queries: list[str] = []

    async def run(query: sql.Composable) -> dict[str, Any]:
        text = _render(query)
        queries.append(text)
        return await tools.call("run_query", {"dataset": dataset, "sql": text})

    # 1. The listener, by the rule's handle, and the database's clock.
    lookup = sql.SQL("SELECT {id} AS listener_id, now() AS db_now FROM {table} WHERE {handle} = {value}").format(
        id=I(m["listener_id_column"]), table=I(m["listeners_table"]),
        handle=I(m["listener_handle_column"]), value=L(handle))
    try:
        found = (await run(lookup))["rows"]
    except Exception as e:  # a tool error: bad column name, timeout, ...
        return _fail([f"the listener lookup failed: {e}"], queries=queries)
    where = f"{m['listeners_table']} where {m['listener_handle_column']} = {handle!r}"
    if len(found) != 1:
        msg = f"no row in {where}" if not found else f"{len(found)} rows in {where}, expected one"
        return _fail([f"can't identify the listener: {msg}"], queries=queries)
    listener_id, db_now_text = found[0]
    db_now = datetime.fromisoformat(db_now_text) if isinstance(db_now_text, str) else db_now_text

    violations: list[str] = []
    claimed = m.get("listener_value")
    if claimed is not None and str(claimed) != str(listener_id):
        violations.append(f"the answer was built for listener {claimed}, "
                          f"but the rule's listener {handle} is {listener_id}")

    # 2. The picked tracks, each with its latest play by that listener.
    tracks = sql.SQL(
        "WITH latest AS (SELECT {p_track} AS track, max({played}) AS last_played FROM {plays} "
        "WHERE {p_listener} = {lid} GROUP BY {p_track}) "
        "SELECT t.{t_id} AS track, t.{artist} AS artist, t.{dur} AS duration, l.last_played "
        "FROM {tracks} t LEFT JOIN latest l ON l.track = t.{t_id} "
        "WHERE t.{t_id} IN ({ids})"
    ).format(p_track=I(m["plays_track"]), played=I(m["played_at"]), plays=I(m["plays_table"]),
             p_listener=I(m["listener_column"]), lid=L(listener_id), t_id=I(m["track_id"]),
             artist=I(m["artist"]), dur=I(m["duration"]), tracks=I(m["tracks_table"]),
             ids=sql.SQL(", ").join(L(i) for i in dict.fromkeys(ids)))
    try:
        result = await run(tracks)
    except Exception as e:
        return _fail(violations + [f"the track query failed: {e}"], queries=queries, listener_id=listener_id)

    by_id = {str(r[0]): dict(zip(("track", "artist", "duration", "last_played"), r)) for r in result["rows"]}
    rows, unknown = [], []
    for i in ids:  # in the model's order, repeats kept, so a track picked twice is caught
        if i in by_id:
            rows.append(by_id[i])
        else:
            unknown.append(i)
    violations += [f"track {i} not found in {m['tracks_table']}.{m['track_id']}" for i in unknown]

    bad_duration = [r["track"] for r in rows
                    if r["duration"] is not None and (isinstance(r["duration"], bool)
                                                      or not isinstance(r["duration"], (int, float)))]
    if bad_duration:
        violations.append(f'column "{m["duration"]}" is not a number for track(s) '
                          f"{', '.join(map(str, bad_duration))}, so it can't be a duration")
        rows = [r for r in rows if r["track"] not in bad_duration]

    checked = check_playlist(rows, {"track": "track", "artist": "artist", "duration": "duration",
                                    "played_at": "last_played"},
                             now=db_now, window_days=rule["window_days"], min_minutes=rule["min_minutes"],
                             max_minutes=rule["max_minutes"], duration_unit=unit) if rows else None
    if checked:
        violations += checked["violations"]
    return {
        "passed": not violations,
        "violations": violations,
        "data": {"listener_id": listener_id, "db_now": db_now.isoformat(),
                 "total_ms": checked["total_ms"] if checked else 0,
                 "items": rows, "queries": queries},
    }
