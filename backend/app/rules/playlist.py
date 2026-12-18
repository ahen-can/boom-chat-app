"""The playlist rule: a pure check of a proposed playlist (no I/O, no clock).

Copied from datasets/music/check_feasible.py at commit 87ef17d (decision D37).
That file stays standard-library only, so the dataset folder never depends on the app.
tests/test_rule.py runs check_feasible's self-test cases against this copy too.

Placeholder until step 4b ports the real function: the tests in test_rule.py must fail
here first, inside the function, not on a missing import.
"""

WINDOW_DAYS = 30
MIN_MINUTES, MAX_MINUTES = 28, 30


def check_playlist(rows, mapping, *, now, window_days=WINDOW_DAYS,
                   min_minutes=MIN_MINUTES, max_minutes=MAX_MINUTES,
                   duration_unit="ms", listener=None):
    raise NotImplementedError("ported in step 4b")
