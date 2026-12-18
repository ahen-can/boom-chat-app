#!/usr/bin/env python3
"""Generate the synthetic listening-history dataset.

Writes two files next to this script:

  music.sql      schema + base data (~6,000 plays over the last ~120 days)
  add_batch.sql  the demo batch (one new artist, ~40 plays in the last 2 days)

Standard library only, no network, fixed seeds: running it twice produces
byte-identical files. Play times are written as offsets from now(), and each
file runs in one transaction so every row in it shares the same now().

Usage:  python3 generate.py            (writes into this script's folder)
        python3 generate.py OUT_DIR
"""

import os
import random
import sys

BASE_SEED = 20261218
BATCH_SEED = BASE_SEED + 1

DAY = 86400  # seconds
HISTORY_DAYS = 120
PERSONA_ID = 1

N_ARTISTS = 250

# ---------------------------------------------------------------------------
# Invented names (simple word combinations; no real people)
# ---------------------------------------------------------------------------

ADJ = [
    "Amber", "Ashen", "Azure", "Brass", "Cobalt", "Copper", "Crimson", "Dusky",
    "Electric", "Ember", "Faded", "Feral", "Gilded", "Glass", "Hollow", "Indigo",
    "Ivory", "Jade", "Lunar", "Marble", "Mellow", "Midnight", "Misty", "Neon",
    "Northern", "Obsidian", "Paper", "Pale", "Quiet", "Rusty", "Saffron",
    "Silver", "Slow", "Solar", "Static", "Tidal", "Velvet", "Violet", "Wild",
    "Woven",
]
NOUN = [
    "Anchors", "Antlers", "Arcade", "Atlas", "Avenue", "Beacons", "Bicycles",
    "Canyon", "Cassette", "Cinders", "Comets", "Compass", "Coral", "Engines",
    "Ferns", "Foxes", "Gardens", "Harbor", "Hounds", "Kites", "Lanterns",
    "Lighthouse", "Meadows", "Mirrors", "Monsoon", "Moths", "Orchard",
    "Pilots", "Radio", "Rivers", "Satellites", "Sparrows", "Signals", "Tides",
    "Tigers", "Valley", "Wolves", "Yards",
]
SUFFIX = ["Collective", "Ensemble", "Trio", "Society", "Club", "Project",
          "Orchestra", "Sound System"]

T_FIRST = [
    "After", "All", "Blue", "Broken", "Burning", "Carry", "Chasing", "Cold",
    "Counting", "Dancing", "Distant", "Drifting", "Electric", "Empty",
    "Endless", "Falling", "Fading", "Golden", "Half", "Heavy", "Hidden",
    "Holding", "Last", "Late", "Little", "Lost", "Midnight", "Morning",
    "Neon", "Paper", "Quiet", "Running", "Silent", "Slow", "Summer",
    "Sunday", "Velvet", "Waiting", "Wild", "Winter",
]
T_SECOND = [
    "Afternoon", "Alarms", "Avenues", "Balconies", "Bridges", "Cities",
    "Clouds", "Dreams", "Echoes", "Fires", "Floors", "Gravity", "Harbours",
    "Headlights", "Highways", "Hours", "Letters", "Lights", "Lines", "Maps",
    "Mornings", "Motorways", "Oceans", "Platforms", "Postcards", "Rain",
    "Rooftops", "Satellites", "Seasons", "Shadows", "Signals", "Skylines",
    "Static", "Stations", "Streets", "Tides", "Trains", "Waves", "Windows",
    "Wires",
]
T_EXTRA = ["(Reprise)", "(Live)", "(Acoustic)", "(Extended Mix)", "Pt. II",
           "(Interlude)"]

GENRES = ["indie", "electronic", "hip-hop", "jazz", "folk", "rock", "pop",
          "ambient", "soul", "classical", "metal", "world"]
COUNTRIES = ["IN", "GB", "US", "DE", "BR", "JP", "KR", "NG", "FR", "SE",
             "AU", "CA", "MX", "ZA"]


def artist_names(rng, n, taken=()):
    out, seen = [], set(taken)
    while len(out) < n:
        r = rng.random()
        if r < 0.45:
            name = f"The {rng.choice(ADJ)} {rng.choice(NOUN)}"
        elif r < 0.80:
            name = f"{rng.choice(ADJ)} {rng.choice(NOUN)}"
        else:
            name = f"{rng.choice(NOUN)} {rng.choice(SUFFIX)}"
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def singular(word):
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("oes"):
        return word[:-2]
    if word.endswith("s"):
        return word[:-1]
    return word


def track_title(rng, used):
    while True:
        r = rng.random()
        if r < 0.55:
            t = f"{rng.choice(T_FIRST)} {rng.choice(T_SECOND)}"
        elif r < 0.80:
            t = f"{singular(rng.choice(T_SECOND))} of {rng.choice(T_SECOND)}"
        elif r < 0.92:
            t = f"{rng.choice(T_FIRST)} {rng.choice(T_SECOND)} {rng.choice(T_EXTRA)}"
        else:
            t = f"{rng.choice(T_FIRST)}"
        if t not in used:
            used.add(t)
            return t


def track_length_ms(rng, long_share=0.04):
    """Mostly 2-7 minutes, a few long (>8 min), a few short."""
    r = rng.random()
    if r < long_share:
        secs = rng.randint(8 * 60 + 5, 16 * 60)
    elif r < long_share + 0.03:
        secs = rng.randint(70, 119)
    else:
        secs = int(rng.lognormvariate(5.42, 0.25))  # median ~3m45s
        secs = max(120, min(secs, 7 * 60))
    return secs * 1000 + rng.randint(0, 999)


# ---------------------------------------------------------------------------
# SQL helpers
# ---------------------------------------------------------------------------

def q(s):
    return "'" + str(s).replace("'", "''") + "'"


def ago(seconds):
    """A timestamptz expression `seconds` before load time."""
    seconds = int(seconds)
    d, rem = divmod(seconds, DAY)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    return f"now() - interval '{d} days {h:02d}:{m:02d}:{s:02d}'"


def insert_block(table, cols, rows, chunk=500):
    out = []
    for i in range(0, len(rows), chunk):
        part = rows[i:i + chunk]
        out.append(f"INSERT INTO {table} ({', '.join(cols)}) VALUES")
        for j, row in enumerate(part):
            end = ";" if j == len(part) - 1 else ","
            out.append("(" + ", ".join(row) + ")" + end)
    return out


SCHEMA = """\
CREATE TABLE listeners (
    id integer PRIMARY KEY,
    handle text NOT NULL UNIQUE,
    display_name text NOT NULL,
    country text,
    joined_at timestamptz NOT NULL
);

CREATE TABLE artists (
    id integer PRIMARY KEY,
    name text NOT NULL,
    genre text,
    country text
);

CREATE TABLE tracks (
    id integer PRIMARY KEY,
    artist_id integer NOT NULL REFERENCES artists(id),
    title text NOT NULL,
    album text,
    release_year integer,
    length integer NOT NULL
);

CREATE TABLE plays (
    id integer PRIMARY KEY,
    listener_id integer NOT NULL REFERENCES listeners(id),
    track_id integer NOT NULL REFERENCES tracks(id),
    played_at timestamptz NOT NULL,
    logged_at timestamptz NOT NULL,
    device text
);

CREATE INDEX plays_listener_played_idx ON plays (listener_id, played_at);
CREATE INDEX plays_track_idx ON plays (track_id);
CREATE INDEX tracks_artist_idx ON tracks (artist_id);
"""

DEVICES = ["phone", "phone", "phone", "laptop", "car", "smart speaker"]


def log_lag(rng):
    """Seconds between played_at and logged_at (usually small, sometimes an
    offline sync of a few hours up to ~3 days)."""
    if rng.random() < 0.06:
        return rng.randint(2 * 3600, 3 * DAY)
    return rng.randint(1, 90)


# ---------------------------------------------------------------------------
# Base data
# ---------------------------------------------------------------------------

def build_base():
    rng = random.Random(BASE_SEED)

    listeners = [
        (1, "asha_commutes", "Asha", "IN", 400 * DAY),
        (2, "night_owl_47", "Rumi", "IN", 380 * DAY),
        (3, "kettle_and_vinyl", "Tomo", "JP", 300 * DAY),
        (4, "bassline_bea", "Bea", "GB", 250 * DAY),
        (5, "quiet_hours", "Lio", "BR", 200 * DAY),
    ]

    # Artists. Track counts: a few big catalogues, a middle tier, a long tail.
    names = artist_names(rng, N_ARTISTS)
    track_counts = ([rng.randint(20, 32) for _ in range(12)]
                    + [rng.randint(7, 14) for _ in range(40)]
                    + [rng.randint(2, 6) for _ in range(N_ARTISTS - 52)])
    artists = []
    for i, name in enumerate(names, start=1):
        artists.append((i, name, rng.choice(GENRES), rng.choice(COUNTRIES)))

    tracks = []  # (id, artist_id, title, album, year, length_ms)
    tid = 0
    by_artist = {}
    for a_id, count in zip(range(1, N_ARTISTS + 1), track_counts):
        used = set()
        n_albums = max(1, count // 9 + (1 if rng.random() < 0.5 else 0))
        albums = [f"{rng.choice(T_FIRST)} {rng.choice(T_SECOND)}" for _ in range(n_albums)]
        years = sorted(rng.randint(2004, 2026) for _ in range(n_albums))
        by_artist[a_id] = []
        for k in range(count):
            tid += 1
            alb = k % n_albums
            tracks.append((tid, a_id, track_title(rng, used), albums[alb],
                           years[alb], track_length_ms(rng)))
            by_artist[a_id].append(tid)
    length = {t[0]: t[5] for t in tracks}

    # Make sure a handful of the big artists own at least one long track,
    # so long tracks really do show up in the persona's recent plays.
    for a_id in range(1, 9):
        t = by_artist[a_id][rng.randrange(len(by_artist[a_id]))]
        if length[t] < 8 * 60 * 1000:
            new_len = rng.randint(8 * 60 + 20, 13 * 60) * 1000 + rng.randint(0, 999)
            idx = t - 1
            tracks[idx] = tracks[idx][:5] + (new_len,)
            length[t] = new_len

    # Per-artist track preference (some favourite songs get most plays).
    track_w = {a: [1.0 / (k + 1) ** 0.9 for k in range(len(ts))]
               for a, ts in by_artist.items()}

    # Persona taste. Artist 1..12 have the big catalogues; the persona's
    # favourites are mostly among them so "each artist at most once" bites.
    order = list(range(1, N_ARTISTS + 1))
    rest = order[12:]
    rng.shuffle(rest)
    fav = list(range(1, 13))
    rng.shuffle(fav)
    persona_rank = fav + rest[:170]          # 182 artists the persona plays
    weight = {a: 1.0 / (r + 1) ** 0.85 for r, a in enumerate(persona_rank)}
    # Taste drift: some artists only before the last 30 days (traps), some
    # only recently.
    old_only = set(persona_rank[40:70])       # played 31..120 days ago only
    new_only = set(persona_rank[150:170])     # played in the last 25 days only

    def persona_pick(days_ago):
        pool = [a for a in persona_rank
                if not (a in old_only and days_ago < 31)
                and not (a in new_only and days_ago >= 25)]
        a = rng.choices(pool, weights=[weight[x] for x in pool])[0]
        return rng.choices(by_artist[a], weights=track_w[a])[0]

    def other_pick(prefs):
        a = rng.choices(prefs[0], weights=prefs[1])[0]
        return rng.choices(by_artist[a], weights=track_w[a])[0]

    plays = []  # (seconds_ago, listener_id, track_id, lag, device)

    def session(listener, start_ago, n_tracks, picker, device):
        t = start_ago
        for _ in range(n_tracks):
            tr = picker()
            plays.append((t, listener, tr, log_lag(rng), device))
            t -= length[tr] // 1000 + rng.randint(0, 4)
            if t <= 60:
                break

    # Persona: weekday commutes (morning + evening) and some evening sessions.
    for day in range(HISTORY_DAYS, -1, -1):
        base = day * DAY
        weekday = (day % 7) not in (0, 6)
        slots = []
        if weekday:
            slots.append((8 * 3600 + rng.randint(-1200, 1200), rng.randint(9, 14), "phone"))
            slots.append((18 * 3600 + rng.randint(-1800, 1800), rng.randint(8, 13), "phone"))
            if rng.random() < 0.5:
                slots.append((13 * 3600 + rng.randint(-1800, 1800), rng.randint(5, 10),
                              "laptop"))
        if rng.random() < 0.8:
            slots.append((21 * 3600 + rng.randint(-3600, 3600), rng.randint(8, 18),
                          rng.choice(DEVICES)))
        if not weekday:
            slots.append((11 * 3600 + rng.randint(-3600, 3600), rng.randint(8, 18),
                          rng.choice(DEVICES)))
            if rng.random() < 0.7:
                slots.append((16 * 3600 + rng.randint(-3600, 3600), rng.randint(8, 16),
                              rng.choice(DEVICES)))
        for tod, n, dev in slots:
            start_ago = base + DAY - tod  # seconds ago when the session starts
            if start_ago < 3600:
                continue
            session(PERSONA_ID, start_ago, n,
                    lambda d=day: persona_pick(d), dev)

    persona_plays = len(plays)

    # Other listeners: lighter, different tastes.
    for lid in range(2, 6):
        prefs_artists = rng.sample(order, 60)
        prefs = (prefs_artists, [1.0 / (r + 1) ** 0.7 for r in range(60)])
        n_sessions = rng.randint(40, 50)
        for _ in range(n_sessions):
            start_ago = rng.randint(2 * 3600, HISTORY_DAYS * DAY)
            session(lid, start_ago, rng.randint(6, 14),
                    lambda p=prefs: other_pick(p), rng.choice(DEVICES))

    # Global chronological order, oldest first; ids follow that order.
    plays.sort(key=lambda p: (-p[0], p[1], p[2]))
    return {
        "listeners": listeners, "artists": artists, "tracks": tracks,
        "plays": plays, "persona_plays": persona_plays,
    }


# ---------------------------------------------------------------------------
# Demo batch
# ---------------------------------------------------------------------------

NEW_ARTIST_ID = N_ARTISTS + 1


def build_batch(base):
    rng = random.Random(BATCH_SEED)
    taken = [a[1] for a in base["artists"]]
    name = artist_names(rng, 1, taken)[0]
    artist = (NEW_ARTIST_ID, name, "indie", "IN")

    first_tid = len(base["tracks"]) + 1
    used = set()
    album = f"{rng.choice(T_FIRST)} {rng.choice(T_SECOND)}"
    tracks = []
    for k in range(6):
        secs = rng.randint(150, 290)  # all normal-length songs
        tracks.append((first_tid + k, NEW_ARTIST_ID, track_title(rng, used),
                       album, 2026, secs * 1000 + rng.randint(0, 999)))
    length = {t[0]: t[5] for t in base["tracks"]}
    length.update({t[0]: t[5] for t in tracks})

    # Persona artists already played in the last 30 days (the batch must not
    # add any other artist to the window, so the only change is the new one).
    artist_of = {t[0]: t[1] for t in base["tracks"]}
    recent = sorted({artist_of[p[2]] for p in base["plays"]
                     if p[1] == PERSONA_ID and p[0] <= 30 * DAY - 3 * DAY})
    by_artist = {}
    for t in base["tracks"]:
        by_artist.setdefault(t[1], []).append(t[0])

    plays = []
    new_ids = [t[0] for t in tracks]
    # Three listening sessions spread over the last ~2 days.
    for start_ago, n in ((44 * 3600, 14), (26 * 3600, 13), (5 * 3600, 13)):
        t = start_ago
        for _ in range(n):
            if rng.random() < 0.4:
                tr = rng.choice(new_ids)
            else:
                tr = rng.choice(by_artist[rng.choice(recent)])
            plays.append((t, PERSONA_ID, tr, rng.randint(1, 60), "phone"))
            t -= length[tr] // 1000 + rng.randint(0, 4)
    plays.sort(key=lambda p: -p[0])
    return {"artist": artist, "tracks": tracks, "plays": plays}


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------

HEADER = """\
-- Synthetic listening-history dataset. Generated by generate.py; do not edit.
-- Licence: MIT. All names are invented.
"""


def track_rows(tracks):
    return [(str(t[0]), str(t[1]), q(t[2]), q(t[3]), str(t[4]), str(t[5]))
            for t in tracks]


def play_rows(plays, first_id):
    rows = []
    for i, (secs, lid, tid, lag, dev) in enumerate(plays):
        lag = min(lag, max(secs - 30, 0))  # never logged in the future
        rows.append((str(first_id + i), str(lid), str(tid), ago(secs),
                     ago(secs - lag), q(dev)))
    return rows


PLAY_COLS = ["id", "listener_id", "track_id", "played_at", "logged_at", "device"]
TRACK_COLS = ["id", "artist_id", "title", "album", "release_year", "length"]


def write_base(base, path):
    lines = [HEADER.rstrip("\n"),
             "-- Times are offsets from now(); the whole file is one transaction,",
             "-- so every row shares the same now().",
             "", "BEGIN;", "", SCHEMA]
    lines += insert_block("listeners", ["id", "handle", "display_name", "country", "joined_at"],
                          [(str(l[0]), q(l[1]), q(l[2]), q(l[3]), ago(l[4]))
                           for l in base["listeners"]])
    lines.append("")
    lines += insert_block("artists", ["id", "name", "genre", "country"],
                          [(str(a[0]), q(a[1]), q(a[2]), q(a[3])) for a in base["artists"]])
    lines.append("")
    lines += insert_block("tracks", TRACK_COLS, track_rows(base["tracks"]))
    lines.append("")
    lines += insert_block("plays", PLAY_COLS, play_rows(base["plays"], 1))
    lines += ["", "COMMIT;", "", "ANALYZE;", ""]
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))


def write_batch(base, batch, path):
    first_play = len(base["plays"]) + 1
    lines = [HEADER.rstrip("\n"),
             "-- Demo batch: one new artist with tracks, and new plays in the last 2 days.",
             "-- Load after music.sql. Times are offsets from now() at batch load.",
             "", "BEGIN;", ""]
    a = batch["artist"]
    lines += insert_block("artists", ["id", "name", "genre", "country"],
                          [(str(a[0]), q(a[1]), q(a[2]), q(a[3]))])
    lines.append("")
    lines += insert_block("tracks", TRACK_COLS, track_rows(batch["tracks"]))
    lines.append("")
    lines += insert_block("plays", PLAY_COLS, play_rows(batch["plays"], first_play))
    lines += ["", "COMMIT;", ""]
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))


def main(argv):
    out = argv[1] if len(argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    base = build_base()
    batch = build_batch(base)
    write_base(base, os.path.join(out, "music.sql"))
    write_batch(base, batch, os.path.join(out, "add_batch.sql"))
    print(f"listeners={len(base['listeners'])} artists={len(base['artists'])} "
          f"tracks={len(base['tracks'])} plays={len(base['plays'])} "
          f"(persona {base['persona_plays']})")
    print(f"batch: artist '{batch['artist'][1]}' (id {batch['artist'][0]}), "
          f"tracks={len(batch['tracks'])}, plays={len(batch['plays'])}")


if __name__ == "__main__":
    main(sys.argv)
