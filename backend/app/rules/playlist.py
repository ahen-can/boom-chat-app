"""The playlist rule: a pure check of a proposed playlist (no I/O, no clock).

Copied from datasets/music/check_feasible.py at commit 87ef17d (decision D37).
That file stays standard-library only, so the dataset folder never depends on the app.
tests/test_rule.py runs check_feasible's self-test cases against this copy too, so a
change in either copy's behaviour shows up as a failing test.

rules/verify.py fetches the rows from the database and calls check_playlist with them.
"""

import re
from datetime import datetime, timedelta

WINDOW_DAYS = 30
MIN_MINUTES, MAX_MINUTES = 28, 30

_UNIT_TO_MS = {"ms": 1, "s": 1000, "min": 60000}


def _as_datetime(value):
    if value is None or isinstance(value, datetime):
        return value
    text = str(value).strip().replace(" ", "T", 1)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if re.search(r"[+-]\d\d$", text):  # Postgres prints "+00", Python wants "+00:00"
        text += ":00"
    return datetime.fromisoformat(text)


def check_playlist(rows, mapping, *, now, window_days=WINDOW_DAYS,
                   min_minutes=MIN_MINUTES, max_minutes=MAX_MINUTES,
                   duration_unit="ms", listener=None):
    """Check a proposed playlist against the rule. Pure: no I/O, no clock.

    rows     One dict per playlist item, e.g. straight from a SQL query that
             joins each chosen track to the listener's latest play of it.
    mapping  Logical field -> key in each row:
               "artist"    (required) artist identity
               "duration"  (required) track length; alias "duration_ms"
               "played_at" (required) the listener's most recent play of the
                           track (datetime or ISO string; None = never played)
               "track"     (optional) track identity, to reject duplicates
               "listener"  (optional) checked against `listener` if both given
    now      Aware datetime the window is measured from.
    duration_unit  "ms", "s" or "min": the unit of the duration column.

    Returns {"ok": bool, "total_ms": int, "violations": [str, ...]}.
    """
    m = dict(mapping)
    if "duration" not in m and "duration_ms" in m:
        m["duration"] = m["duration_ms"]
    for key in ("artist", "duration", "played_at"):
        if key not in m:
            raise ValueError(f"mapping needs a {key!r} entry")
    if duration_unit not in _UNIT_TO_MS:
        raise ValueError(f"unknown duration_unit {duration_unit!r}")

    scale = _UNIT_TO_MS[duration_unit]
    since = now - timedelta(days=window_days)
    violations = []
    total_ms = 0
    seen_artists, seen_tracks = {}, set()

    if not rows:
        violations.append("playlist is empty")

    for i, row in enumerate(rows, start=1):
        label = f"item {i}"
        if "track" in m:
            track = row.get(m["track"])
            label = f"item {i} (track {track})"
            if track in seen_tracks:
                violations.append(f"{label}: track appears more than once")
            seen_tracks.add(track)

        artist = row.get(m["artist"])
        if artist in seen_artists:
            violations.append(f"{label}: artist {artist!r} already used by item "
                              f"{seen_artists[artist]}")
        else:
            seen_artists[artist] = i

        dur = row.get(m["duration"])
        if dur is None:
            violations.append(f"{label}: no duration")
        else:
            total_ms += round(float(dur) * scale)

        played = _as_datetime(row.get(m["played_at"]))
        if played is None:
            violations.append(f"{label}: never played by this listener")
        elif played < since:
            violations.append(f"{label}: last played {played.isoformat()}, "
                              f"before the {window_days}-day window")
        elif played > now:
            violations.append(f"{label}: play time {played.isoformat()} is in the future")

        if listener is not None and "listener" in m and row.get(m["listener"]) != listener:
            violations.append(f"{label}: play belongs to listener "
                              f"{row.get(m['listener'])!r}, not {listener!r}")

    lo, hi = min_minutes * 60000, max_minutes * 60000
    if rows and not lo <= total_ms <= hi:
        violations.append(f"total {fmt_ms(total_ms)} is outside "
                          f"{min_minutes}-{max_minutes} min")
    return {"ok": not violations, "total_ms": total_ms, "violations": violations}


def fmt_ms(ms):
    s = ms // 1000
    return f"{s // 60}:{s % 60:02d}"
