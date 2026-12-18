"""The playlist rule (graded): check_playlist accepts valid playlists and rejects each kind of bad one.

The rule: every track was played by the listener in the last 30 days, the total is
28 to 30 minutes inclusive, and no artist appears twice. check_playlist is pure, so
each test passes its own `now` and needs no database, network or API key.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.rules.playlist import check_playlist

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
MAPPING = {"track": "track_id", "artist": "artist_id", "duration": "length",
           "played_at": "last_played"}

MIN = 60_000  # one minute in ms
SEC = 1_000


def playlist(lengths_ms, *, played=NOW - timedelta(days=1)):
    """One row per length, each by a different artist, all played `played`."""
    return [{"track_id": 100 + i, "artist_id": i, "length": ms, "last_played": played}
            for i, ms in enumerate(lengths_ms)]


def check(rows, mapping=MAPPING, **kwargs):
    return check_playlist(rows, mapping, now=NOW, **kwargs)


def with_total(total_ms):
    """Six tracks adding up to exactly `total_ms`."""
    base = total_ms // 6
    return playlist([base] * 5 + [total_ms - 5 * base])


# --- a valid playlist ---------------------------------------------------------------

def test_a_valid_playlist_passes_with_its_total():
    rows = playlist([4 * MIN + 50 * SEC] * 6)  # 29:00
    result = check(rows)
    assert result == {"ok": True, "total_ms": 29 * MIN, "violations": []}


# --- total length: 28 to 30 minutes, inclusive ----------------------------------------

@pytest.mark.parametrize("total_ms", [28 * MIN, 30 * MIN], ids=["28:00", "30:00"])
def test_the_bounds_themselves_are_in(total_ms):
    assert check(with_total(total_ms))["ok"]


@pytest.mark.parametrize("total_ms", [28 * MIN - SEC, 30 * MIN + SEC], ids=["27:59", "30:01"])
def test_one_second_outside_the_bounds_is_out(total_ms):
    result = check(with_total(total_ms))
    assert not result["ok"]
    assert result["total_ms"] == total_ms
    assert any("outside 28-30 min" in v for v in result["violations"])


def test_an_empty_playlist_is_rejected():
    result = check([])
    assert not result["ok"]
    assert result["violations"] == ["playlist is empty"]


# --- each artist at most once --------------------------------------------------------

def test_a_repeated_artist_is_rejected_and_named():
    rows = playlist([5 * MIN] * 6)
    rows[5]["artist_id"] = rows[0]["artist_id"]
    result = check(rows)
    assert not result["ok"]
    assert len(result["violations"]) == 1
    assert "artist 0 already used by item 1" in result["violations"][0]


def test_a_repeated_track_is_rejected():
    rows = playlist([5 * MIN] * 6)
    rows[5]["track_id"] = rows[0]["track_id"]
    result = check(rows)
    assert not result["ok"]
    assert any("track appears more than once" in v for v in result["violations"])


# --- played by this listener in the last 30 days -------------------------------------

def test_a_track_played_31_days_ago_only_is_rejected():
    rows = playlist([5 * MIN] * 6)
    rows[2]["last_played"] = NOW - timedelta(days=31)
    result = check(rows)
    assert not result["ok"]
    assert len(result["violations"]) == 1
    assert "before the 30-day window" in result["violations"][0]


def test_exactly_30_days_ago_is_in_and_one_second_more_is_out():
    rows = playlist([5 * MIN] * 6)
    rows[0]["last_played"] = NOW - timedelta(days=30)
    assert check(rows)["ok"]
    rows[0]["last_played"] = NOW - timedelta(days=30, seconds=1)
    assert not check(rows)["ok"]


def test_a_track_never_played_by_the_listener_is_rejected():
    rows = playlist([5 * MIN] * 6)
    rows[3]["last_played"] = None
    result = check(rows)
    assert not result["ok"]
    assert any("never played by this listener" in v for v in result["violations"])


def test_a_play_after_now_is_rejected():
    rows = playlist([5 * MIN] * 6)
    rows[1]["last_played"] = NOW + timedelta(minutes=5)
    result = check(rows)
    assert not result["ok"]
    assert any("in the future" in v for v in result["violations"])


def test_a_play_by_another_listener_is_rejected():
    mapping = dict(MAPPING, listener="listener_id")
    rows = [dict(r, listener_id=1) for r in playlist([5 * MIN] * 6)]
    assert check(rows, mapping, listener=1)["ok"]
    rows[4]["listener_id"] = 2
    result = check(rows, mapping, listener=1)
    assert not result["ok"]
    assert any("belongs to listener 2, not 1" in v for v in result["violations"])


def test_postgres_timestamp_strings_are_read():
    rows = playlist([5 * MIN] * 6, played="2026-12-17 10:00:00+00")
    assert check(rows)["ok"]
    rows[0]["last_played"] = "2026-11-01 10:00:00+00"
    assert not check(rows)["ok"]


# --- duration units ------------------------------------------------------------------

def test_seconds_read_as_ms_are_rejected_and_pass_with_the_right_unit():
    rows = playlist([300] * 6)  # 6 x 300 s = 30:00, stored in seconds
    wrong = check(rows)  # default unit is ms: totals 1.8 s
    assert not wrong["ok"]
    assert wrong["total_ms"] == 1_800
    right = check(rows, duration_unit="s")
    assert right["ok"]
    assert right["total_ms"] == 30 * MIN


def test_ms_read_as_seconds_are_rejected():
    rows = playlist([5 * MIN] * 6)
    assert not check(rows, duration_unit="s")["ok"]


def test_minutes_are_a_supported_unit():
    rows = playlist([5] * 6)
    assert check(rows, duration_unit="min")["ok"]


# --- renamed fields, through the mapping ---------------------------------------------

RENAMED = {"track": "song", "artist": "band", "duration": "dur_sec", "played_at": "heard_at"}


def renamed_playlist():
    return [{"song": f"s{i}", "band": f"Band {i}", "dur_sec": 290,
             "heard_at": NOW - timedelta(days=2)} for i in range(6)]  # 29:00


def test_renamed_fields_pass_through_the_mapping():
    result = check(renamed_playlist(), RENAMED, duration_unit="s")
    assert result == {"ok": True, "total_ms": 29 * MIN, "violations": []}


def test_renamed_fields_still_catch_a_repeated_artist():
    rows = renamed_playlist()
    rows[5]["band"] = "Band 0"
    result = check(rows, RENAMED, duration_unit="s")
    assert not result["ok"]
    assert any("'Band 0' already used" in v for v in result["violations"])


def test_duration_ms_is_accepted_as_a_mapping_alias():
    mapping = {"artist": "artist_id", "duration_ms": "length", "played_at": "last_played"}
    assert check(playlist([5 * MIN] * 6), mapping)["ok"]


@pytest.mark.parametrize("missing", ["artist", "duration", "played_at"])
def test_a_mapping_without_a_required_field_is_an_error(missing):
    mapping = {k: v for k, v in MAPPING.items() if k != missing}
    with pytest.raises(ValueError, match=missing):
        check(playlist([5 * MIN] * 6), mapping)


def test_an_unknown_duration_unit_is_an_error():
    with pytest.raises(ValueError, match="duration_unit"):
        check(playlist([5 * MIN] * 6), duration_unit="hours")


# --- the same cases as check_feasible.py's self_test() -------------------------------
# datasets/music/check_feasible.py holds the original copy of the rule and checks itself
# with these cases. Running them here too proves both copies on the same cases (D37).

def test_check_feasible_self_test_cases():
    now = NOW
    good = [{"a": i, "d": 300000, "p": now - timedelta(days=1)} for i in range(6)]  # 30:00
    mp = {"artist": "a", "duration": "d", "played_at": "p"}
    assert check_playlist(good, mp, now=now)["ok"]
    dup = good[:5] + [dict(good[5], a=0)]
    assert not check_playlist(dup, mp, now=now)["ok"]
    old = good[:5] + [dict(good[5], p=now - timedelta(days=31))]
    assert not check_playlist(old, mp, now=now)["ok"]
    long_ = good + [{"a": 9, "d": 1000, "p": now}]
    assert not check_playlist(long_, mp, now=now)["ok"]
    secs = [dict(r, d=300) for r in good]  # same playlist, duration in seconds
    assert not check_playlist(secs, mp, now=now)["ok"]
    assert check_playlist(secs, mp, now=now, duration_unit="s")["ok"]
    iso = [dict(r, p="2026-12-17 10:00:00+00") for r in good]
    assert check_playlist(iso, mp, now=datetime(2026, 12, 18, tzinfo=timezone.utc))["ok"]
