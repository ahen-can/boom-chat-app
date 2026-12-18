#!/usr/bin/env python3
"""Prove the demo question is satisfiable, before and after the batch.

Reads the generated music.sql and add_batch.sql (it does not connect to a
database), rebuilds the persona's plays, and shows that at least one valid
playlist exists:

  * every track was played by the persona in the last 30 days
  * total duration is 28-30 minutes (inclusive)
  * no artist appears twice

The rule itself is `check_playlist(rows, mapping, ...)`, a pure function that
takes a column mapping instead of hardcoded names, so the app can reuse it on
any schema. Standard library only.

Usage:  python3 check_feasible.py [DATA_DIR]
"""

import os
import random
import re
import sys
from datetime import datetime, timedelta, timezone

PERSONA_ID = 1
WINDOW_DAYS = 30
MIN_MINUTES, MAX_MINUTES = 28, 30


# ---------------------------------------------------------------------------
# The rule (pure; reusable)
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Reading the generated SQL (only the exact format generate.py writes)
# ---------------------------------------------------------------------------

_INSERT = re.compile(r"^INSERT INTO (\w+) \(([^)]*)\) VALUES$")
_AGO = re.compile(r"^now\(\) - interval '(\d+) days (\d\d):(\d\d):(\d\d)'$")


def _split_values(text):
    """Split "(a, 'b, c', d)," into ['a', "'b, c'", 'd']."""
    body = text.rstrip(";,")
    assert body[0] == "(" and body[-1] == ")", text
    body = body[1:-1]
    out, cur, in_q, i = [], [], False, 0
    while i < len(body):
        ch = body[i]
        if in_q:
            if ch == "'" and i + 1 < len(body) and body[i + 1] == "'":
                cur.append("''")
                i += 2
                continue
            if ch == "'":
                in_q = False
            cur.append(ch)
        elif ch == "'":
            in_q = True
            cur.append(ch)
        elif ch == ",":
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    out.append("".join(cur).strip())
    return out


def _value(tok):
    if tok.startswith("'"):
        return tok[1:-1].replace("''", "'")
    m = _AGO.match(tok)
    if m:
        d, h, mi, s = map(int, m.groups())
        return ("ago", d * 86400 + h * 3600 + mi * 60 + s)
    return int(tok)


def read_sql(path):
    tables, table, cols = {}, None, None
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            m = _INSERT.match(line)
            if m:
                table, cols = m.group(1), [c.strip() for c in m.group(2).split(",")]
                continue
            if table and line.startswith("("):
                vals = [_value(t) for t in _split_values(line)]
                tables.setdefault(table, []).append(dict(zip(cols, vals)))
                if line.endswith(";"):
                    table = None
    return tables


# ---------------------------------------------------------------------------
# Feasibility search
# ---------------------------------------------------------------------------

def candidates(data, now):
    """Rows the app's verifier would see: one per track the persona played in
    the window, with its latest play time. Uses the real column names."""
    tracks = {t["id"]: t for t in data["tracks"]}
    artists = {a["id"]: a["name"] for a in data["artists"]}
    latest = {}
    for p in data["plays"]:
        if p["listener_id"] != PERSONA_ID:
            continue
        secs = p["played_at"][1]
        if secs <= WINDOW_DAYS * 86400:
            latest[p["track_id"]] = min(secs, latest.get(p["track_id"], secs))
    rows = []
    for tid in sorted(latest):
        t = tracks[tid]
        rows.append({"track_id": tid, "title": t["title"], "artist_id": t["artist_id"],
                     "artist": artists[t["artist_id"]], "length": t["length"],
                     "last_played": now - timedelta(seconds=latest[tid])})
    return rows


MAPPING = {"track": "track_id", "artist": "artist_id", "duration_ms": "length",
           "played_at": "last_played"}


def search(rows, now, rng, attempts, must_artist=None):
    by_artist = {}
    for r in rows:
        by_artist.setdefault(r["artist_id"], []).append(r)
    artist_ids = sorted(by_artist)
    lo, hi = MIN_MINUTES * 60000, MAX_MINUTES * 60000
    found, first = set(), None
    for _ in range(attempts):
        order = artist_ids[:]
        rng.shuffle(order)
        if must_artist is not None:
            order.remove(must_artist)
            order.insert(0, must_artist)
        pick, total = [], 0
        for a in order:
            r = rng.choice(by_artist[a])
            if total + r["length"] <= hi:
                pick.append(r)
                total += r["length"]
            if total >= lo:
                break
        if lo <= total <= hi:
            res = check_playlist(pick, MAPPING, now=now)
            assert res["ok"], res
            key = frozenset(r["track_id"] for r in pick)
            if key not in found:
                found.add(key)
                if first is None:
                    first = pick
    return first, len(found)


def show(title, data, now, must_artist=None):
    rows = candidates(data, now)
    n_artists = len({r["artist_id"] for r in rows})
    plays_in_window = sum(1 for p in data["plays"] if p["listener_id"] == PERSONA_ID
                          and p["played_at"][1] <= WINDOW_DAYS * 86400)
    long_ones = sum(1 for r in rows if r["length"] > 8 * 60000)
    print(f"== {title}")
    print(f"persona plays in last {WINDOW_DAYS} days: {plays_in_window}; distinct tracks: "
          f"{len(rows)}; distinct artists: {n_artists}; tracks > 8 min: {long_ones}")
    first, distinct = search(rows, now, random.Random(7), 3000, must_artist)
    if first is None:
        print("NO valid playlist found")
        return False
    print(f"distinct valid playlists found in 3000 random tries: {distinct}")
    print("example playlist:")
    for i, r in enumerate(first, 1):
        print(f"  {i:2d}. {fmt_ms(r['length']):>6}  {r['artist']} - {r['title']}")
    res = check_playlist(first, MAPPING, now=now)
    print(f"  total {fmt_ms(res['total_ms'])} ({res['total_ms']} ms), "
          f"{len(first)} tracks, rule ok: {res['ok']}")
    return res["ok"]


def self_test(now):
    """The rule must reject each kind of bad playlist."""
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
    print("check_playlist self-test: ok (rejects repeat artist, old play, "
          "over 30 min, wrong unit)")


def main(argv):
    folder = argv[1] if len(argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    base = read_sql(os.path.join(folder, "music.sql"))
    batch = read_sql(os.path.join(folder, "add_batch.sql"))
    # Treat both files as loaded at the same moment (the demo loads the batch
    # minutes after the base); `now` is only the anchor for offsets.
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)

    self_test(now)
    ok_before = show("before batch", base, now)
    merged = {k: base.get(k, []) + batch.get(k, []) for k in set(base) | set(batch)}
    new_artist = batch["artists"][0]
    before_ids = {r["artist_id"] for r in candidates(base, now)}
    after_ids = {r["artist_id"] for r in candidates(merged, now)}
    ok_after = show(f"after batch (forcing new artist '{new_artist['name']}' in)",
                    merged, now, must_artist=new_artist["id"])
    print(f"== difference: artists eligible in the window {len(before_ids)} -> "
          f"{len(after_ids)}; added: {sorted(after_ids - before_ids)}; "
          f"removed: {sorted(before_ids - after_ids)}")
    return 0 if ok_before and ok_after else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
