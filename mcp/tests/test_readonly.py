"""Read-only enforcement against the real database.

Run inside Compose: `docker compose run --rm mcp pytest`.
Skipped when no database is reachable (e.g. a plain `pytest` on a laptop).
"""

import os

import anyio
import psycopg
import pytest
from mcp.server.mcpserver.exceptions import ToolError

import server

pytestmark = pytest.mark.skipif(
    "READER_DSN_TEMPLATE" not in os.environ, reason="needs the Compose database"
)


def run(coro_fn, *args, **kwargs):
    return anyio.run(lambda: coro_fn(*args, **kwargs))


def test_lists_the_bundled_dataset():
    listed = run(server.list_datasets)
    assert "music" in [d["name"] for d in listed]
    # D60: each entry carries the database comment as its title (attach-dataset.sh --title
    # sets it); null when there is none, as for music, which the app titles itself.
    assert all(set(d) == {"name", "database", "title"} for d in listed)
    assert next(d for d in listed if d["name"] == "music")["title"] is None


def test_reads_work():
    out = run(server.execute_query, "music", "select count(*) as n from plays")
    assert out["columns"] == ["n"] and out["rows"][0][0] >= 6005


@pytest.mark.parametrize(
    "sql",
    [
        "insert into artists (id, name, genre, country) values (999, 'x', 'y', 'z')",
        "update tracks set length = 0",
        "delete from plays",
        "create table stolen (x int)",
    ],
)
def test_database_refuses_writes_even_without_the_guard(sql):
    """Lock: read-only transaction (the guard is bypassed on purpose)."""
    with pytest.raises(ToolError, match="read-only transaction"):
        run(server.execute_query, "music", sql, guard=False)


def test_grants_alone_refuse_writes_when_read_only_is_switched_off():
    """Lock: grants. Switch the transaction back to read-write; reader still has no INSERT right."""
    sql = (
        "set transaction read write; "
        "insert into artists (id, name, genre, country) values (999, 'x', 'y', 'z')"
    )
    with pytest.raises(ToolError, match="permission denied for table artists"):
        run(server.execute_query, "music", sql, guard=False)


def test_guard_rejects_before_the_database_is_reached():
    with pytest.raises(ToolError, match="only a single read-only SELECT"):
        run(server.execute_query, "music", "drop table plays")


def test_statement_timeout_cancels_slow_queries():
    with pytest.raises(ToolError, match="statement timeout"):
        run(server.execute_query, "music", "select pg_sleep(10)", guard=False)


def test_rows_are_capped_at_200():
    out = run(server.execute_query, "music", "select id from plays")
    assert out["row_count"] == 200 and out["truncated"] is True


def test_unknown_dataset_and_table_are_clear_errors():
    with pytest.raises(ToolError, match="unknown dataset 'nope'; available: music"):
        run(server.list_tables, "nope")
    with pytest.raises(ToolError, match="unknown table"):
        run(server.describe_table, "music", 'plays"; drop table plays; --')


def test_describe_table_gives_samples_and_foreign_keys():
    out = run(server.describe_table, "music", "tracks")
    cols = {c["name"]: c for c in out["columns"]}
    assert 0 < len(cols["length"]["samples"]) <= 5
    assert {"column": "artist_id", "references": "artists.id"} in out["foreign_keys"]


def test_errors_never_leak_the_connection_string():
    template = os.environ["READER_DSN_TEMPLATE"]
    password = psycopg.conninfo.conninfo_to_dict(template.format(db="x"))["password"]
    try:
        run(server.execute_query, "music", "select * from no_such_table")
    except ToolError as e:
        assert password not in str(e) and "@" not in str(e)
