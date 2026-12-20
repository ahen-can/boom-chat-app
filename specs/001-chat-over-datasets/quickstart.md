# Quickstart: validation guide

**Prerequisites:** Docker with Compose v2 and a Sarvam API key. Only the backend is published, on 127.0.0.1:8000; set `APP_PORT` if 8000 is taken (D63).

1. **Start:**
   ```bash
   cp .env.example .env    # set SARVAM_API_KEY
   docker compose up -d --build
   ```
   Open http://localhost:8000. Expected: a new chat, with the `music` dataset in the menu. Ambiguous fields (`tracks.length`, `plays.played_at`/`logged_at`) are flagged in the model's prompt, not on the page, so they show only when the model asks. Saved question #1 is the commute-playlist question; #2 asks for the most-played artists of the last 2 days.
2. **Ask in the client:** run saved question #1.
   - Expected: on a dataset with no stored answers, the model may ask about `tracks.length` (flagged as a quantity with no unit); answer "milliseconds" on the page and the same run continues. Whether it asks is the model's choice: in the T035 runs, before the flags were in the prompt, it read the unit from the sample values instead.
   - The live trace shows tool calls.
   - The answer leads with the playlist, each pick has a reason, and the rule check passes (28–30 min, last 30 days, unique artists).
3. **CLI with the client closed:** first run saved question #2 ("my most-played artists in the last 2 days") in the client, then:
   ```bash
   docker compose exec db /admin/add-batch.sh
   docker compose exec backend run-question 2
   docker compose exec backend run-question 1
   ```
   Expected:
   - question 2: a trace printed line by line, then a table led by Wild Tides with 15 plays, exit code 0. Before the batch, no artist had more than a handful (a four-way tie at 3 on 2026-12-19). This is the difference the data guarantees (D53).
   - question 1: no clarification (it's remembered, Phase 6), the answer and "rule check: passed", exit code 0; "Wild Tides" (artist 251) is now eligible, and may appear
   - both entries for each question in `list-runs` and in the client's History
4. **Second dataset:**
   ```bash
   docker compose exec db /admin/attach-dataset.sh pagila
   # or your own PostgreSQL dump, placed under datasets/:
   docker compose exec db /admin/attach-dataset.sh mydata /datasets/mydata/dump.sql
   ```
   Then start a new chat on Pagila and ask "Which 3 film categories earned the most rental revenue?". Expected: the model first asks what unit `payment.amount` is in (flagged, D61); after "US dollars", a labeled table with currency units.
5. **Restarts:**
   - `docker compose restart backend`: history is intact.
   - Restart during a run: that run shows "The service stopped or restarted while this run was in progress…", and says whether a model call may have been billed.
6. **Follow-ups:** after an answer, ask "And how about the last 7 days?" in the box at the bottom. Expected: the next turn of the same chat, answered in context; the box is disabled while a turn runs.
7. **Tests (no key, no credits):**
   ```bash
   docker compose run --rm backend pytest
   ```
   Expected: all pass, including `test_rule`, `test_idempotency` and `test_concurrency`.
   This includes the web page's logic tests (`tests/js/`), which pytest runs with the Node installed in the image (D51).

See [contracts/](./contracts/) for the API, CLI and tool shapes, and [data-model.md](./data-model.md) for run states.
