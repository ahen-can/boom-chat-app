-- A tiny dataset with names the app has never seen, for testing that discovery and the rule
-- check work without code edits (brief B5; tests/test_own_dataset.py). Plain SQL, like a
-- pg_dump --inserts file.
--
-- Shape: performers, songs (dur is a length in seconds, with no unit in its name) and a
-- listening log (heard_on is when a song was heard), for one listener, `mira`. Also a view
-- (song_list) and a table split by month (tips, with partitions tips_2026_11 and tips_2026_12),
-- so the tests see both kinds the way Pagila has them (D61).
CREATE TABLE fans (fan_id int PRIMARY KEY, nick text NOT NULL UNIQUE);
CREATE TABLE performer (performer_id int PRIMARY KEY, stage_name text NOT NULL);
CREATE TABLE song (song_id int PRIMARY KEY, performer_id int NOT NULL REFERENCES performer,
                   label text NOT NULL, dur int NOT NULL);
CREATE TABLE heard (heard_id int PRIMARY KEY, fan_id int NOT NULL REFERENCES fans,
                    song_id int NOT NULL REFERENCES song, heard_on timestamptz NOT NULL);

INSERT INTO fans VALUES (1, 'mira');
INSERT INTO performer VALUES (1, 'Glass Owls'), (2, 'Rust Lane'), (3, 'Nine Kites'), (4, 'Paper Moons'),
                             (5, 'Low Tide Club'), (6, 'Velvet Static'), (7, 'Old Harbour');
-- 7 performers, 2 songs each; dur in seconds.
INSERT INTO song VALUES
  (1, 1, 'Morning Static', 240), (2, 1, 'Owl Light', 300),
  (3, 2, 'Rust and Rain', 270), (4, 2, 'Lane Change', 210),
  (5, 3, 'Kite String', 255), (6, 3, 'Ninth Wind', 285),
  (7, 4, 'Paper Sky', 225), (8, 4, 'Moon Fold', 315),
  (9, 5, 'Low Water', 260), (10, 5, 'Club Hours', 230),
  (11, 6, 'Velvet', 280), (12, 6, 'Static Bloom', 250),
  (13, 7, 'Harbour Bell', 290), (14, 7, 'Old Rope', 220);
-- Every song heard by mira in the last 10 days, so a 30-day playlist can use any of them.
INSERT INTO heard SELECT s.song_id, 1, s.song_id, now() - (s.song_id || ' hours')::interval * 12 FROM song s;

CREATE VIEW song_list AS SELECT s.song_id, s.label, s.dur, p.stage_name FROM song s JOIN performer p USING (performer_id);
CREATE TABLE tips (tip_id int, fan_id int NOT NULL, amount numeric(6,2) NOT NULL, given_on date NOT NULL)
  PARTITION BY RANGE (given_on);
CREATE TABLE tips_2026_11 PARTITION OF tips FOR VALUES FROM ('2026-11-01') TO ('2026-12-01');
CREATE TABLE tips_2026_12 PARTITION OF tips FOR VALUES FROM ('2026-12-01') TO ('2027-01-01');
INSERT INTO tips VALUES (1, 1, 2.50, '2026-11-20'), (2, 1, 5.00, '2026-12-05');
