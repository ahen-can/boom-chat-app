# Listening-history dataset

A synthetic, reproducible music listening history for the take-home's demo question:

> "Make me a playlist for my 30-minute commute using songs I played in the last 30 days. Use each artist at most once."

| File | What it is |
|---|---|
| `generate.py` | Writes `music.sql` and `add_batch.sql`. Standard-library Python 3, fixed seeds, no network. |
| `music.sql` | Schema and base data. Loads with `psql -f` into an empty Postgres 16 database. ~0.7 MB. |
| `add_batch.sql` | The demo batch: 1 new artist, 6 tracks, 40 plays in the last 2 days. |
| `check_feasible.py` | Reads the two SQL files (no database) and proves a valid playlist exists before and after the batch. Contains the reusable rule check `check_playlist(rows, mapping, ...)`. |

Licence: **MIT** (ours). All artist, track, album and listener names are invented word combinations. No real people are named.

## Tables

| Table | Rows (base) | After batch | Columns |
|---|---|---|---|
| `listeners` | 5 | 5 | `id`, `handle`, `display_name`, `country`, `joined_at` |
| `artists` | 250 | 251 | `id`, `name`, `genre`, `country` |
| `tracks` | 1,550 | 1,556 | `id`, `artist_id` → artists, `title`, `album`, `release_year`, `length` |
| `plays` | 6,005 | 6,045 | `id`, `listener_id` → listeners, `track_id` → tracks, `played_at`, `logged_at`, `device` |

That gives 7,810 base records in total (6,005 of them plays), which clears the ≥1,000 requirement.

- **Persona:** listener `1`, handle `asha_commutes`, display name "Asha". 4,219 of the 6,005 plays are hers. The other four listeners have lighter listening and different tastes.
- **Span:** plays cover the last ~120 days. The persona listens in sessions (weekday commutes at ~08:00 and ~18:00, plus evenings and weekends), with tracks played back to back.
- **Track lengths:** 91.7% are 2–7 min, the average is 4.2 min, and 68 tracks are over 8 min (the longest is 16 min). A few are under 2 min.
- **Catalogue shape:** 12 artists have 20–32 tracks, 40 have 7–14, and the rest have 2–6. The persona's favourite artists are mostly the big catalogues.

## Deliberate ambiguities (and their true meanings)

These meanings are documented only here, not in the schema, so the app has to ask.

1. **`tracks.length` is in milliseconds.** The name has no unit and the column has no comment. Typical values are around 250,000. A model that assumes seconds will think every track lasts days. A model that guesses minutes will be wrong too. The app should ask: "Is `length` in seconds or milliseconds?"
2. **`plays.played_at` vs `plays.logged_at`.**
   - `played_at` is when the listener started the track. Use it for "played in the last 30 days".
   - `logged_at` is when the server received the event. It is usually 1–90 s after `played_at`. About 6% of plays were synced offline, so their `logged_at` is 2 hours to 3 days later.
   - Near the 30-day boundary this matters: in the base data, 3 of the persona's plays are inside the window by one column and outside it by the other.

## How relative dates work

- Every timestamp is written as an offset from load time, e.g. `now() - interval '12 days 07:41:09'`.
- Each file is wrapped in `BEGIN; … COMMIT;`. In Postgres, `now()` is the transaction's start time, so every row in a file shares one anchor, and the gaps between events are exact and deterministic.
- Ids increase with `played_at` (oldest first), so ordering by `id` and ordering by `played_at` agree.
- **Consequences:**
  - A reviewer who loads the data weeks from now still gets ~1,040 persona plays in "the last 30 days".
  - The window then slides with real time after loading. Running the app a month after first startup would see fewer recent plays.
  - `add_batch.sql` is anchored to its own load time ("the last 2 days" at batch time). The demo loads it minutes after the base, so this is fine.
- **Why not fixed dates plus a shift-on-load step?** Fixed dates would need the app or seeder to know about this dataset. With `now()` offsets the file is self-contained, and `psql -f` alone does the right thing.

## Why the rule is interesting but satisfiable

These are the persona's figures for the last 30 days, at load time:

- **Enough choice:** 1,043 plays, 462 distinct tracks and 139 distinct artists. `check_feasible.py` found 2,999 distinct valid 28–30 min playlists in 3,000 random tries.
- **"Each artist at most once" bites:** the top artists in the window are The Marble Compass (143 plays, 22 tracks), Kites Orchestra (88 plays, 24 tracks) and The Lunar Radio (50 plays, 20 tracks). A naive "top played tracks" answer repeats artists.
- **Traps:**
  - Long tracks: 27 tracks over 8 min were played in the window. They are legal, but they make it easy to overshoot 30 min.
  - Old plays: 3,176 of the persona's plays are older than 30 days.
  - Out-of-window artists: 40 artists the persona played only before the window.
  - Unit confusion: misreading `length` as seconds.
  - Timestamp confusion: using `logged_at` instead of `played_at` near the edge.

## The demo batch and the one expected difference

`add_batch.sql` adds the artist **Wild Tides** (id 251) with 6 tracks, all 3–5 minutes long. It also adds 40 persona plays across 3 sessions in the last 2 days: 15 are Wild Tides tracks, and 25 are tracks by artists already in the window.

**Expected difference:**
- The set of artists the persona played in the last 30 days grows from **139 to 140**, and the only addition is **Wild Tides**. No artist is removed, and no other artist is added.
- Wild Tides also becomes the persona's most-played artist of the last 2 days, with 15 plays, for 2 days after the batch is applied (its play times are relative to then). The runner-up depends on when `music.sql` was loaded, since its play times are relative to that moment: 6 plays on a fresh load, 3 on 2026-12-19 in a database loaded two days earlier.
- So a re-run of the saved question can now include Wild Tides, and plausibly will. Before the batch, it could not.

How the batch is generated: in the same run of `generate.py`, from its own seed (`BATCH_SEED`), so changing the batch never changes `music.sql`. Its non-new plays are drawn only from artists already in the persona's window, which is why the artist count changes by exactly one.

## The rule check (`check_playlist`)

```python
from check_feasible import check_playlist
result = check_playlist(
    rows,                                   # one dict per playlist item
    {"track": "track_id", "artist": "artist_id",
     "duration": "length", "played_at": "last_played"},
    now=db_now,                             # aware datetime; the function never reads the clock
    duration_unit="ms",                     # "ms" | "s" | "min"
)
# -> {"ok": True, "total_ms": 1715669, "violations": []}
```

- **What `rows` should hold:** an independent query that joins each chosen track to the listener's latest play of it, e.g. `max(played_at)` for that listener.
- **Mapping:**
  - `artist`, `duration` (alias `duration_ms`) and `played_at` are required.
  - `track` is optional. If given, a track repeated in the playlist is rejected.
  - `listener` is optional, and is checked against the `listener=` argument.
- **Input formats:** timestamps can be datetimes or ISO strings as Postgres prints them (`2026-12-17 10:00:00+00`).
- **Rules:** the total must be 28–30 min inclusive. No artist may repeat. Every item must have been played within `window_days` (default 30) before `now`, and not after `now`.
- **Tests:** the self-test in `check_feasible.py` shows it rejects a repeated artist, an old play, an over-length total, and a seconds/ms mix-up.

## Regenerate

```bash
cd takehome-dataset
python3 generate.py          # writes music.sql and add_batch.sql here
python3 check_feasible.py    # exits 0 if both before/after are satisfiable
```

Load into a fresh database:

```bash
createdb music
psql -v ON_ERROR_STOP=1 -d music -f music.sql
psql -v ON_ERROR_STOP=1 -d music -f add_batch.sql    # demo step, later
```

`music.sql` uses plain `CREATE TABLE`, not `IF NOT EXISTS`. It is meant for an empty database, so the app's seeder should run it only when the database is empty.

## Verification log (2026-12-18, Python 3.13.18, PostgreSQL 16.15)

**Reproducibility.** Ran `generate.py` several times in separate processes, including with `PYTHONHASHSEED=1` and `PYTHONHASHSEED=999`. Every run gave identical hashes:

```
4b5aa5da703215fda049fa8a26b3eb806d9c1643f5a16157559058254e66b2a3  music.sql
1d7b1c1bebc324def6be905e636e7cd902cfb890ab9c5c4cca7823c86af0bb4d  add_batch.sql
```

The generator relies on `random.Random` with a fixed seed (`choices`, `lognormvariate`, `shuffle`). This was verified on Python 3.13. A future Python that changed those algorithms could change the bytes, though not the dataset's shape.

**Load.** `music.sql` and then `add_batch.sql` both loaded into an empty PG 16.15 database with `ON_ERROR_STOP=1`, with no errors. Sanity queries after `music.sql`:

```
 listeners 5 | artists 250 | tracks 1550 | plays 6005
 spans_120d t | none_in_future t | logged_after_played t | logged_not_future t
 over_8min 68 | min 70135 | max 959317 | avg_min 4.17 | pct_2_to_7min 91.7
 plays_30d 1043 | tracks_30d 462 | artists_30d 139
 persona_plays_older_than_30d 3176
 artists_only_before_window 40
 plays_where_window_test_disagrees (played_at vs logged_at) 3
 top in window: The Marble Compass 143 plays/22 tracks; Kites Orchestra 88/24; The Lunar Radio 50/20
```

Before and after `add_batch.sql`:

```
 artists_30d: 139 -> 140
 top artists, last 2 days: before Kites Orchestra 6, The Marble Compass 6, The Violet Lanterns 5
                           after  Wild Tides 15, Kites Orchestra 6, The Marble Compass 6
 totals after: artists 251 | tracks 1556 | plays 6045
```

The counts from Postgres match `check_feasible.py`'s counts from the files exactly (1,043 / 462 / 139, then 1,083 / 476 / 140).

**Rule check against Postgres output.** Ran `check_playlist` on rows queried from Postgres (timestamps as Postgres text, anchored at the database's `now()`). 500 of 500 greedy playlists passed. A deliberately bad playlist was rejected with: `artist '19' already used by item 1` and `total 14:15 is outside 28-30 min`.

**`python3 check_feasible.py`** (exit 0):

```
check_playlist self-test: ok (rejects repeat artist, old play, over 30 min, wrong unit)
== before batch
persona plays in last 30 days: 1043; distinct tracks: 462; distinct artists: 139; tracks > 8 min: 27
distinct valid playlists found in 3000 random tries: 2999
example playlist:
   1.   3:22  The Paper Monsoon - Neon Clouds
   2.   6:59  The Ashen Beacons - Echo of Maps
   3.   4:27  Cobalt Tides - Drifting Windows
   4.   2:56  Mirrors Collective - After Gravity
   5.   4:06  Ivory Yards - Electric Maps
   6.   6:42  Pale Orchard - Sunday Highways
  total 28:35 (1715669 ms), 6 tracks, rule ok: True
== after batch (forcing new artist 'Wild Tides' in)
persona plays in last 30 days: 1083; distinct tracks: 476; distinct artists: 140; tracks > 8 min: 27
distinct valid playlists found in 3000 random tries: 3000
example playlist:
   1.   4:30  Wild Tides - All Afternoon
   2.   3:22  The Paper Monsoon - Neon Clouds
   3.   4:18  Northern Avenue - Wild Letters
   4.   3:55  Solar Bicycles - Street of Bridges
   5.   2:56  Mirrors Collective - After Gravity
   6.   4:17  The Cobalt Bicycles - Train of Fires
   7.   3:20  Pale Orchard - Morning Echoes
   8.   2:48  Ashen Hounds - Chasing Oceans
  total 29:28 (1768700 ms), 8 tracks, rule ok: True
== difference: artists eligible in the window 139 -> 140; added: [251]; removed: []
```

The checker treats both files as loaded at the same moment, which is how the demo uses them.

## Second dataset for the "attach" flow: Pagila

Not vendored yet. These notes come from checking the upstream repository on 2026-12-18.

- **Canonical source:** https://github.com/devrimgunduz/pagila, a PostgreSQL port of MySQL's Sakila DVD-rental sample.
- **Pin: tag `pagila-v3.1.0`, commit `fef9675714cfba1756df4719b5e36075a7ddf90e`** (2022-12-13).
  - Why not the latest (`pagila-4.1.2`, commit `6ea53f8`, 2026-11-01)? From v4.0.0 on, the upstream README says it needs **PostgreSQL 18+** (it uses `uuidv7()` and virtual generated columns). From v4.1.0 on, it also needs the **pgvector** extension.
  - Our stack is Postgres 16, and v3.1.0 loads cleanly on it (verified below).
- **Licence:**
  - The v3.1.0 README says "made available under PostgreSQL license", but that tag's `LICENSE.txt` contains MIT text.
  - Upstream fixed the mismatch in 4.1.2, whose changelog says it replaced the MIT text with the PostgreSQL License text, "which the README already named".
  - Both licences are permissive and allow redistribution with the copyright notice kept. If we vendor it, ship its `LICENSE.txt` alongside it and credit "Copyright (c) Devrim Gündüz".
  - Sakila itself is from the MySQL documentation team.
- **Size at v3.1.0:**
  - `pagila-schema.sql` is 52 KB (sha256 `8ce358e4c8014087b85296694a0893887bd7a4190e3ce407f2721b86b98e5707`).
  - `pagila-data.sql` is 3.0 MB and uses COPY (sha256 `fb81bec377687c83e11d2a24916ae28656d85550bf0ada798305bf7e2af9823b`).
  - The optional JSONB files add ~12 MB; skip them.
  - Loaded, it is 17 MB on disk: 1,000 films, 16,044 rentals, 16,049 payments, 599 customers, and 22 base tables (counting payment partitions).
- **Download and load** (verified on PG 16.15 in this container):

```bash
mkdir -p pagila && cd pagila
curl -fsSLO https://raw.githubusercontent.com/devrimgunduz/pagila/fef9675714cfba1756df4719b5e36075a7ddf90e/pagila-schema.sql
curl -fsSLO https://raw.githubusercontent.com/devrimgunduz/pagila/fef9675714cfba1756df4719b5e36075a7ddf90e/pagila-data.sql
curl -fsSLO https://raw.githubusercontent.com/devrimgunduz/pagila/fef9675714cfba1756df4719b5e36075a7ddf90e/LICENSE.txt
echo "8ce358e4c8014087b85296694a0893887bd7a4190e3ce407f2721b86b98e5707  pagila-schema.sql" | sha256sum -c
echo "fb81bec377687c83e11d2a24916ae28656d85550bf0ada798305bf7e2af9823b  pagila-data.sql" | sha256sum -c
createdb pagila
psql -v ON_ERROR_STOP=1 -d pagila -f pagila-schema.sql
psql -v ON_ERROR_STOP=1 -d pagila -f pagila-data.sql
```

  - Both `curl` URLs were tested on 2026-12-18 and matched the hashes above. The load itself was tested from a `git fetch --depth 1 … refs/tags/pagila-v3.1.0` checkout of the same files.
  - The schema file sets object owners to role `postgres`. If the app's database user isn't `postgres`, load as a superuser, or strip the `ALTER … OWNER TO postgres` lines.
- **Why it suits the attach demo:**
  - The names differ from ours: `film.length` is in **minutes** (ours is ms), and it has `rental_date`/`return_date` and `customer_id`.
  - So the same "what unit is `length`?" question comes up with a different answer.
  - Its dates are fixed in 2022, so "last 30 days" questions will be empty there. That is fine for showing discovery, but not for the playlist demo.
