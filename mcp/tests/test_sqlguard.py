"""Unit tests for the SQL guard. No database needed."""

import pytest

from sqlguard import GuardError, check_select

ALLOWED = [
    "select 1",
    "SELECT name FROM artists WHERE id = 1",
    "select a.name, count(*) from plays p join tracks t on t.id = p.track_id "
    "join artists a on a.id = t.artist_id group by a.name order by 2 desc limit 10",
    "with recent as (select * from plays where played_at > now() - interval '30 days') "
    "select count(*) from recent",
    "select 1 union select 2",
    "select id from artists except select artist_id from tracks",
    "/* a comment */ select 1 -- trailing comment",
    "select 1;",  # one statement with a trailing semicolon is still one statement
    "select lower(name), length(name) from artists",
    'select "length" from tracks',  # a column called length is fine
]

REJECTED = [
    ("insert into artists values (999, 'x', 'y', 'z')", "INSERT"),
    ("update tracks set length = 0", "UPDATE"),
    ("delete from plays", "DELETE"),
    ("drop table plays", "DROP"),
    ("create table t (x int)", "CREATE"),
    ("alter role reader superuser", None),
    ("truncate plays", None),
    ("select 1; drop table plays", "2 statements"),
    ("select 1; select 2", "2 statements"),
    ("with d as (delete from plays returning *) select * from d", "DELETE"),
    ("select * into stolen from listeners", "INTO"),
    ("select * from tracks for update", "LOCK"),
    ("copy plays to '/tmp/x'", None),
    ("set statement_timeout = 0", None),
    ("explain analyze delete from plays", None),
    ("select set_config('statement_timeout', '0', false)", "set_config"),
    ("select pg_sleep(10)", "pg_sleep"),
    ("select pg_read_file('/etc/passwd')", "pg_read_file"),
    ("select nextval('plays_id_seq')", "nextval"),
    ("", "empty"),
    ("   ", "empty"),
    ("selec 1 frm", None),
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_allows_single_reads(sql):
    assert check_select(sql) == sql


@pytest.mark.parametrize("sql,why", REJECTED)
def test_rejects_everything_else(sql, why):
    with pytest.raises(GuardError) as e:
        check_select(sql)
    if why:
        assert why in str(e.value)
