"""The rule check's database side: verify_playlist builds its own queries and trusts the rule, not the model.

What the model supplies: the column names (field_mapping), the duration unit and the
track ids it picked. What it can't change: the listener (resolved from the saved
question's rule, by handle), the window and the limits (also from the rule), the clock
(the database's now()) and the play times (each track's latest play by that listener,
read by our own query). Decisions D38 and D39.

Most tests use FakeTools with canned query results and look at the SQL that was sent.
The last ones run the real queries against the bundled dataset as the read-only role.
"""

import os
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from app.rules.verify import verify_playlist
from fakes import FakeTools

RULE = {"type": "playlist", "listener": "asha_commutes", "window_days": 30,
        "min_minutes": 28, "max_minutes": 30, "unique_by": "artist"}

MAPPING = {
    "tracks_table": "tracks", "track_id": "id", "artist": "artist_id",
    "duration": "length", "duration_unit": "ms",
    "plays_table": "plays", "plays_track": "track_id", "played_at": "played_at",
    "listener_column": "listener_id", "listener_value": "1",
    "listeners_table": "listeners", "listener_id_column": "id", "listener_handle_column": "handle",
}

DB_NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)  # far from the real clock on purpose
TRACK_COLUMNS = ["track", "artist", "duration", "last_played"]


def track_rows(n=6, length=300_000, played=DB_NOW - timedelta(days=2)):
    """n tracks (ids 101..), each by a different artist. 6 x 5:00 = 30:00."""
    return [[101 + i, 1 + i, length, played.isoformat()] for i in range(n)]


def fake(listeners=((1,),), tracks=None, db_now=DB_NOW):
    """FakeTools whose run_query answers the listener query and the track query."""
    tracks = track_rows() if tracks is None else tracks

    def run_query(args):
        sql = args["sql"]
        if "now()" in sql:  # the listener query
            rows = [[lid, db_now.isoformat()] for (lid,) in listeners]
            return {"columns": ["listener_id", "db_now"], "rows": rows, "row_count": len(rows), "truncated": False}
        return {"columns": TRACK_COLUMNS, "rows": tracks, "row_count": len(tracks), "truncated": False}

    return FakeTools({"run_query": run_query})


def picks(*ids):
    return [{"id": str(i), "label": f"track {i}", "reason": "fits"} for i in ids]


async def verify(tools, *, rule=RULE, mapping=MAPPING, selections=None):
    selections = picks(101, 102, 103, 104, 105, 106) if selections is None else selections
    return await verify_playlist(rule=rule, field_mapping=mapping, selections=selections,
                                 dataset="music", tools=tools)


def sent(tools):
    return [args["sql"] for name, args in tools.calls if name == "run_query"]


# --- a valid playlist ----------------------------------------------------------------

async def test_a_valid_playlist_passes():
    tools = fake()
    result = await verify(tools)
    assert result["passed"], result["violations"]
    assert result["violations"] == []
    assert result["data"]["listener_id"] == 1
    assert result["data"]["total_ms"] == 30 * 60_000
    assert [name for name, _ in tools.calls] == ["run_query", "run_query"]
    assert all(args["dataset"] == "music" for _, args in tools.calls)


# --- (1) the listener, window and limits come from the rule ---------------------------

async def test_the_window_and_limits_come_from_the_rule_not_the_model():
    sneaky = dict(MAPPING, window_days=365, min_minutes=1, max_minutes=999)
    tools = fake(tracks=track_rows(n=2))  # 10:00 in total
    result = await verify(tools, mapping=sneaky, selections=picks(101, 102))
    assert not result["passed"]
    assert any("outside 28-30 min" in v for v in result["violations"])


async def test_a_stricter_rule_is_applied():
    rule = dict(RULE, window_days=1)  # plays were 2 days ago
    result = await verify(fake(), rule=rule)
    assert not result["passed"]
    assert any("before the 1-day window" in v for v in result["violations"])


# --- (2) the listener is resolved from the rule's handle, never from listener_value ----

async def test_the_listener_is_looked_up_by_the_rules_handle():
    tools = fake()
    await verify(tools)
    lookup = sent(tools)[0]
    assert 'FROM "listeners"' in lookup
    assert '"handle" = \'asha_commutes\'' in lookup


async def test_plays_are_read_for_the_resolved_listener_not_the_models_value():
    tools = fake(listeners=[(7,)])
    result = await verify(tools, mapping=dict(MAPPING, listener_value="1"))
    plays_query = sent(tools)[1]
    assert '"listener_id" = 7' in plays_query
    assert '"listener_id" = 1' not in plays_query
    assert not result["passed"]
    assert any("listener 1" in v and "rule's listener asha_commutes is 7" in v for v in result["violations"])


async def test_a_matching_listener_value_adds_no_violation():
    result = await verify(fake(listeners=[(1,)]), mapping=dict(MAPPING, listener_value=1))
    assert result["passed"], result["violations"]


async def test_no_listener_with_that_handle_fails_without_checking_tracks():
    tools = fake(listeners=[])
    result = await verify(tools)
    assert not result["passed"]
    assert any("no row in listeners where handle = 'asha_commutes'" in v for v in result["violations"])
    assert len(sent(tools)) == 1


async def test_several_listeners_with_that_handle_fail():
    result = await verify(fake(listeners=[(1,), (2,)]))
    assert not result["passed"]
    assert any("2 rows in listeners" in v for v in result["violations"])


# --- (3) the database's clock, and each track's latest play by that listener ----------

async def test_the_window_is_measured_from_the_database_clock():
    # Plays on 8 Jan 2026 are 2 days old by the database's clock (10 Jan 2026), but
    # almost a year old by the real clock. Passing proves the real clock isn't used.
    result = await verify(fake())
    assert result["passed"], result["violations"]
    assert result["data"]["db_now"] == DB_NOW.isoformat()


async def test_the_query_takes_each_tracks_latest_play_by_that_listener():
    tools = fake()
    await verify(tools)
    q = sent(tools)[1]
    assert 'max("played_at")' in q
    assert 'GROUP BY "track_id"' in q
    assert "LEFT JOIN" in q  # tracks never played still come back, with no play time
    assert "now()" not in q  # the window is checked in Python, so each violation is named


async def test_a_track_the_listener_never_played_is_named():
    tracks = track_rows()
    tracks[2][3] = None  # what the LEFT JOIN returns for a track with no play
    result = await verify(fake(tracks=tracks))
    assert not result["passed"]
    assert any("track 103" in v and "never played by this listener" in v for v in result["violations"])


# --- the model's picks ----------------------------------------------------------------

async def test_an_unknown_track_id_is_named():
    result = await verify(fake(), selections=picks(101, 102, 103, 104, 105, 999))
    assert not result["passed"]
    assert any("999" in v and "not found" in v for v in result["violations"])


async def test_a_track_picked_twice_is_caught_even_though_sql_returns_it_once():
    result = await verify(fake(), selections=picks(101, 102, 103, 104, 105, 101))
    assert not result["passed"]
    assert any("track appears more than once" in v for v in result["violations"])


async def test_no_selections_fails_without_querying():
    tools = fake()
    result = await verify(tools, selections=[])
    assert not result["passed"]
    assert sent(tools) == []


async def test_a_duration_column_that_holds_no_numbers_is_reported():
    tracks = [r[:2] + ["4:50"] + r[3:] for r in track_rows()]
    result = await verify(fake(tracks=tracks))
    assert not result["passed"]
    assert any('"length"' in v and "not a number" in v for v in result["violations"])


# --- the mapping ------------------------------------------------------------------------

async def test_renamed_fields_are_used_in_the_queries():
    renamed = {
        "tracks_table": "songs", "track_id": "song_id", "artist": "band", "duration": "dur_sec",
        "duration_unit": "s", "plays_table": "listens", "plays_track": "song", "played_at": "heard_at",
        "listener_column": "user_ref", "listeners_table": "users", "listener_id_column": "uid",
        "listener_handle_column": "username",
    }
    tracks = [[101 + i, f"Band {i}", 300, (DB_NOW - timedelta(days=1)).isoformat()] for i in range(6)]
    tools = fake(tracks=tracks)
    result = await verify(tools, mapping=renamed)
    assert result["passed"], result["violations"]
    lookup, q = sent(tools)
    assert 'FROM "users"' in lookup and '"username" = ' in lookup and 'SELECT "uid"' in lookup
    for name in ('"songs"', '"song_id"', '"band"', '"dur_sec"', '"listens"', '"song"', '"heard_at"', '"user_ref"'):
        assert name in q


@pytest.mark.parametrize("missing", ["tracks_table", "duration", "played_at", "listener_handle_column"])
async def test_a_missing_mapping_field_is_named_and_nothing_is_queried(missing):
    tools = fake()
    result = await verify(tools, mapping={k: v for k, v in MAPPING.items() if k != missing})
    assert not result["passed"]
    assert any(missing in v for v in result["violations"])
    assert sent(tools) == []


async def test_an_unknown_duration_unit_is_reported():
    result = await verify(fake(), mapping=dict(MAPPING, duration_unit="hours"))
    assert not result["passed"]
    assert any("duration_unit" in v for v in result["violations"])


async def test_names_and_values_from_the_model_are_quoted():
    odd = dict(MAPPING, tracks_table='my "tracks"')
    tools = fake()
    await verify(tools, mapping=odd, selections=picks(101, 102, 103, 104, 105) + [{"id": "1); DROP TABLE x; --"}])
    q = sent(tools)[1]
    assert '"my ""tracks"""' in q  # an identifier: double quotes, inner quote doubled
    assert "'1); DROP TABLE x; --'" in q  # a value: a single-quoted string, never bare SQL


async def test_a_failed_query_is_reported_not_raised():
    def broken(args):
        raise RuntimeError('column "length" does not exist')
    result = await verify(FakeTools({"run_query": broken}))
    assert not result["passed"]
    assert any('column "length" does not exist' in v for v in result["violations"])


# --- the real dataset, read as the read-only role -----------------------------------------

READER = os.environ.get("READER_DSN_TEMPLATE")
needs_db = pytest.mark.skipif(not READER, reason="needs the Compose database (READER_DSN_TEMPLATE)")


class ReaderTools:
    """Runs run_query's SQL on ds_music as `reader`, and returns what the MCP tool returns
    (datetimes as ISO strings). Stands in for the MCP client until agent/tools.py exists."""

    def __init__(self):
        self.calls = []

    async def call(self, name, arguments):
        assert name == "run_query"
        self.calls.append((name, arguments))
        async with await psycopg.AsyncConnection.connect(READER.format(db="ds_music")) as conn:
            cur = await conn.execute(arguments["sql"])
            rows = [[v.isoformat() if isinstance(v, datetime) else v for v in r] for r in await cur.fetchall()]
            return {"columns": [d.name for d in cur.description], "rows": rows,
                    "row_count": len(rows), "truncated": False}


REAL_MAPPING = {k: v for k, v in MAPPING.items() if k != "listener_value"}


async def a_valid_playlist_from_the_data() -> list[int]:
    """Greedy pick: one track per artist from asha_commutes's last 30 days, until 28-30 min."""
    async with await psycopg.AsyncConnection.connect(READER.format(db="ds_music")) as conn:
        cur = await conn.execute("""
            SELECT DISTINCT ON (t.artist_id) t.id, t.length
              FROM plays p JOIN tracks t ON t.id = p.track_id JOIN listeners l ON l.id = p.listener_id
             WHERE l.handle = 'asha_commutes' AND p.played_at >= now() - interval '29 days'
             ORDER BY t.artist_id, t.length""")
        candidates = await cur.fetchall()
    chosen, total = [], 0
    for track_id, length in candidates:
        if total + length <= 30 * 60_000:
            chosen.append(track_id)
            total += length
        if total >= 28 * 60_000:
            return chosen
    raise AssertionError(f"no 28-30 min pick found (reached {total} ms)")


@needs_db
async def test_a_valid_playlist_from_the_real_data_passes():
    ids = await a_valid_playlist_from_the_data()
    result = await verify(ReaderTools(), mapping=REAL_MAPPING, selections=picks(*ids))
    assert result["passed"], result["violations"]
    assert result["data"]["listener_id"] == 1


@needs_db
async def test_a_track_from_outside_the_window_fails_on_the_real_data():
    ids = await a_valid_playlist_from_the_data()
    async with await psycopg.AsyncConnection.connect(READER.format(db="ds_music")) as conn:
        cur = await conn.execute("""
            SELECT t.id FROM tracks t
             WHERE NOT EXISTS (SELECT 1 FROM plays p WHERE p.track_id = t.id AND p.listener_id = 1
                                 AND p.played_at >= now() - interval '31 days')
             ORDER BY t.id LIMIT 1""")
        (stale,) = await cur.fetchone()
    result = await verify(ReaderTools(), mapping=REAL_MAPPING, selections=picks(*ids[:-1], stale))
    assert not result["passed"]
    assert any(f"track {stale}" in v for v in result["violations"])
