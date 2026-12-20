"""Ambiguity flags (research R8, T042): which columns the model should ask about before
relying on them. Pure functions over describe_table results; no database needed."""

import pytest

from app.datasets.profile import ambiguous_fields, fingerprint, unit_from_meaning


def table(name, *cols):
    return {"table": name, "row_count": 1, "foreign_keys": [],
            "columns": [{"name": c, "type": t, "nullable": True, "samples": []} for c, t in cols]}


MUSIC = [
    table("artists", ("id", "integer"), ("name", "text"), ("genre", "text")),
    table("listeners", ("id", "integer"), ("handle", "text"), ("joined_at", "timestamp with time zone")),
    table("plays", ("id", "integer"), ("listener_id", "integer"), ("track_id", "integer"),
          ("played_at", "timestamp with time zone"), ("logged_at", "timestamp with time zone"), ("device", "text")),
    table("tracks", ("id", "integer"), ("artist_id", "integer"), ("title", "text"),
          ("release_year", "integer"), ("length", "integer")),
]


def test_the_music_data_flags_length_and_the_two_play_timestamps():
    flags = ambiguous_fields(MUSIC)
    assert [f["field"] for f in flags] == ["plays.logged_at", "plays.played_at", "tracks.length"]
    assert [f["kind"] for f in flags] == ["time", "time", "unit"]
    reasons = {f["field"]: f["reason"] for f in flags}
    assert reasons["tracks.length"] == "an integer quantity with no unit in its name (units are not stored)"
    assert "played_at" in reasons["plays.logged_at"] and "logged_at" in reasons["plays.played_at"]


@pytest.mark.parametrize("name, type_, flagged", [
    ("length", "integer", True),
    ("track_length", "bigint", True),
    ("duration", "numeric", True),
    ("price", "double precision", True),
    ("weight", "real", True),
    ("length_ms", "integer", False),       # the unit is in the name
    ("duration_seconds", "integer", False),
    ("price_inr", "numeric", False),
    ("length", "text", False),             # not a number
    ("lengthy_notes", "integer", False),   # whole words only
    ("release_year", "integer", False),
    ("dur", "integer", True),              # common abbreviations (D61)
    ("song_len", "smallint", True),
    ("dur_s", "integer", False),
    ("durable", "integer", False),         # still whole words only
])
def test_quantity_columns_without_a_unit(name, type_, flagged):
    assert bool(ambiguous_fields([table("t", ("id", "integer"), (name, type_))])) is flagged


def test_views_are_not_flagged_because_they_repeat_table_columns():
    """D61: Pagila's film_list repeats film.length; asking twice about one column is noise."""
    view = {**table("film_list", ("length", "smallint"), ("a", "date"), ("b", "date")), "kind": "view"}
    assert ambiguous_fields([view]) == []
    assert [f["field"] for f in ambiguous_fields([{**view, "kind": "table"}])] == [
        "film_list.a", "film_list.b", "film_list.length"]


def test_one_timestamp_is_not_ambiguous_but_two_are():
    assert ambiguous_fields([table("t", ("at", "timestamp with time zone"))]) == []
    two = ambiguous_fields([table("t", ("created", "timestamp without time zone"), ("day", "date"))])
    assert [f["field"] for f in two] == ["t.created", "t.day"]


def test_the_fingerprint_changes_only_when_tables_columns_or_types_do():
    same = [dict(t, row_count=999) for t in MUSIC]  # row counts and samples don't matter
    assert fingerprint(MUSIC) == fingerprint(same) == fingerprint(list(reversed(MUSIC)))
    renamed = MUSIC[:3] + [table("tracks", ("id", "integer"), ("length_ms", "integer"))]
    assert fingerprint(renamed) != fingerprint(MUSIC)


@pytest.mark.parametrize("meaning, unit", [
    ("milliseconds", "ms"), ("Milliseconds.", "ms"), ("ms", "ms"), ("in milliseconds", "ms"),
    ("seconds", "s"), ("sec", "s"), ("minutes", "min"), ("min", "min"),
    ("when the song was played", None), ("", None),
])
def test_a_stored_answer_gives_the_rule_check_its_unit(meaning, unit):
    assert unit_from_meaning(meaning) == unit
