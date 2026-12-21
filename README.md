# boom: chat over datasets

Ask a question about a dataset in plain English. A model (DeepSeek V4.1 Flash, through Sarvam) answers it by querying the data through read-only tools, and you watch every tool call live. For questions with a rule, such as "a 28 to 30 minute playlist of songs I played in the last 30 days, one per artist", the app checks the answer against the database itself and shows what passed or failed.

The bundled dataset is a listening history: 250 artists, 1,550 tracks, 5 listeners and 6,005 plays, generated for this project (`datasets/music/DATASET.md`).

## Start it

You need Docker with Compose v2 and a Sarvam API key. The page is served on port 8000; if that port is taken, start with `APP_PORT=8080 docker compose up -d --build` and open http://localhost:8080 instead.

```bash
git clone https://github.com/ahen-can/boom-chat-app.git
cd boom-chat-app
cp .env.example .env          # then put your key in SARVAM_API_KEY
docker compose up -d --build
```

Open http://localhost:8000. The first start downloads the base images (Postgres alone is about 700 MB), builds the app's images (about 70 s) and loads the dataset (about 20 s); later starts take about 20 s. http://localhost:8000/api/status reports whether the database, the tool server and the key are ready.

In the page, press **Run** on the saved playlist question, or pick a dataset and type your own. The answer appears in a chat: ask a follow-up in the box at the bottom and the model sees the earlier questions and answers. **New chat** starts over, on any dataset. A run costs about ₹0.5 in model credits (see `docs/research/deepseek-on-sarvam.md`).

## Run the tests

```bash
docker compose run --rm backend pytest
```

This runs every backend test, including the web page's logic tests, with no API key and no credits: the model is replaced by a scripted fake. It covers the playlist rule (`test_rule.py`), duplicate requests (`test_idempotency.py`), the limit of 2 model calls at a time (`test_concurrency.py`), and what happens on a restart: `test_recovery.py` restarts the app during a model call, and `test_shutdown.py` sends a real server process the stop signal Docker sends and checks that no model call starts after it. The tool server has its own tests: `docker compose run --rm mcp pytest`. The demo batch script is tested inside the database container, on a throwaway copy of the data: `docker compose exec db /admin/test-add-batch.sh`. So is the attach command: `docker compose exec db /admin/test-attach-dataset.sh`. `bash scripts/test-own-dataset.sh` attaches a small dataset with unfamiliar names, checks that it is listed and that the rule check works from the model's field mapping alone, then removes it.

## Try it without credits

A demo with a scripted model runs the real app, tool server, rule check and data; only the model's replies are a fixed script built from the data. The page's header says "scripted demo (no real model)".

```bash
docker compose run --rm -p 127.0.0.1:8010:8010 backend python demo/scripted.py --live
```

It prints links on http://localhost:8010 to six runs: a playlist that passes the rule check, one that fails it (one artist twice), a comparison table, a follow-up in the same chat, a run waiting for your answer about a column, and a run still in progress. Ctrl-C stops it and removes its data.

To try the command-line client against it, start it without `--live` and with a name, then run the client from a second terminal:

```bash
docker compose run --rm --name boom-demo -p 127.0.0.1:8010:8010 backend python demo/scripted.py
docker exec -e API_URL=http://localhost:8010 boom-demo run-question 2
```

## Save, re-run, and the command line

Save a question from the page with "Save question": on a new chat it saves what you typed; under a follow-up's answer it starts from a version of the question that makes sense on its own, for you to edit. The saved list has a Run button for each, which starts a new chat. The History list shows every chat (from the page or the command line) with its first question, number of turns, and how the last turn ended. The command-line client talks to the same backend, so it works with the page closed:

```bash
docker compose exec backend list-questions
docker compose exec backend run-question 2      # prints the trace live, then the answer
docker compose exec backend list-runs
docker compose exec backend show-run <run-id>
```

`run-question` exits 0 when the run succeeded, 2 when the rule check failed, 3 when the model needs an answer from you, and 1 when the run failed. It resends a lost request with the same Idempotency-Key, so a dropped connection never makes a second run, and it resumes a dropped trace where it stopped.

The demo batch adds new listening history: `docker compose exec db /admin/add-batch.sh` adds the artist Wild Tides with 6 tracks and 40 of Asha's plays in the last 2 days (`datasets/music/DATASET.md`). It refuses to run twice. Saved question 2 ("my most-played artists in the last 2 days") must then answer differently: Wild Tides leads with 15 plays.

## Attach another dataset

Any PostgreSQL dataset in plain SQL (`pg_dump`'s default output) can be attached. Put the files in `datasets/`, then:

```bash
docker compose exec db /admin/attach-dataset.sh pagila        # the bundled DVD-rental sample
docker compose exec db /admin/attach-dataset.sh myshop /datasets/myshop/dump.sql --title "My shop"
```

The name becomes the database `ds_<name>`. The command refuses a name that exists, loads everything in one transaction (a failed load leaves nothing behind), and gives the model's tools read access only, whatever the dump grants. Reload the page and the dataset is in the list. The model finds its tables and columns itself, so no code or schema file is needed. The files run as the database superuser, like any restore, so attach only dumps you trust.

## If something goes wrong

- **"Bind for 0.0.0.0:8000 failed: port is already allocated"**, or the same for 127.0.0.1: another program uses port 8000. Start with `APP_PORT=8080 docker compose up -d --build`, or put `APP_PORT=8080` in `.env`, and open http://localhost:8080.
- **A run fails with "no Sarvam API key is configured" or "Sarvam rejected the API key"**: check `SARVAM_API_KEY` in `.env`, then `docker compose up -d` to restart with it. http://localhost:8000/api/status shows `api_key_configured` without showing the key.
- **The page doesn't load right after starting**: on the first start the database loads the dataset before the backend starts; wait for `docker compose ps` to show all three services running.
- **Start again from nothing**: `docker compose down -v` deletes the database volume, and with it all history, saved questions and attached datasets. The next `docker compose up` loads the bundled dataset again.

## How it works

```
web page ──HTTP──┐
                 ├──> backend ──> model (Sarvam)        at most 2 calls in flight, across all runs
CLI ──────HTTP───┘
                      │
                      └──MCP──> tool server ──> PostgreSQL (read-only user)
```

- **One backend does all the work.** The page and the command-line client are only HTTP clients of it.
- **Runs happen in the background.** `POST /api/runs` answers straight away; the run is queued, waits for a free model slot if 2 are busy, and its trace streams to the page over Server-Sent Events.
- **Retries are safe.** Each click sends an Idempotency-Key, and the database's unique constraint turns a resent request into the same run, never a second paid one. Model requests are retried only when Sarvam refused them (429, 5xx) or never got them; a timeout or lost reply is not resent, since Sarvam may have billed it (D64).
- **The data is read-only, enforced by the database and in code**: the tools connect as a user with SELECT permission only, in read-only transactions, with a 5 s timeout and 200 rows at most, and a SQL parser allows one SELECT only.
- **The model never grades its own answer.** The rule check runs its own queries, using the listener and limits from the saved question, not from the model. The page shows what it measured: the total, the listener it looked up, the window by the database's clock, the columns the model named, and the exact queries.

## Settings

All in `.env` (see `.env.example`); the defaults are below.

| Setting | Default | What it limits |
|---|---|---|
| `APP_PORT` | 8000 | the port the page and API are served on, on your machine |
| `APP_HOST` | 127.0.0.1 | who can open the page: only this machine by default; `0.0.0.0` lets other devices on your network open it, and spend your credits |
| `MAX_MODEL_CALLS` | 2 | model calls in flight at once, across all runs |
| `MAX_STEPS` | 16 | model calls in one run |
| `MAX_TOOL_CALLS_PER_REPLY` | 8 | tool calls run from one model reply |
| `MAX_TOKENS_PER_REPLY` | 8192 | tokens the model may write per reply, its reasoning included |
| `RESEND_REASONING` | on | whether the model's earlier reasoning is sent back within a run |

## What's built, and what's next

Built: asking and live tracing in the page, the agent loop over read-only tools, the rule check, safe retries and the model-call limit, saving questions, the run history, the `run-question` command-line client and the demo batch, all with tests. Real-model runs of the playlist question have all passed the rule check (five so far), and the save, batch and command-line demo has been rehearsed with the real model.

Asking you when a column's meaning is unclear is built too: the app flags columns such as `tracks.length` (a number with no unit) and `plays.played_at`/`logged_at` (two timestamps), the model can pause the run to ask, you answer on the page, the same run continues, and the answer is remembered for the dataset.

Restarts are handled: when the backend is told to stop, it ends the runs in progress at once, so no model call starts after the stop signal, and the page and the command line show what happened and whether a call may have been billed. Runs found unfinished at start-up (after a crash) end the same way, and queued runs start again. `docker compose restart backend` takes about 2 s.

Attaching another dataset is built: the command above, the page and runs pick the new dataset up, and a test proves the rule check works on unfamiliar names. A real-model run on Pagila asked one question (the currency of `payment.amount`) and answered correctly.

Follow-up questions are built: each chat is a conversation of runs, a follow-up sees the last 10 turns' questions and answers (not their queries), only a saved question's run is checked against its rule, and the page refuses a new question while the last one is still running or waiting for your answer. A real 5-turn chat on the page understood "the last 7 days", "those artists" and "those songs" from earlier turns, and carried on after a restart. `specs/001-chat-over-datasets/tasks.md` records each step; all are done except the demo recording and the session transcripts, which go in `docs/sessions/`.

## Known limitations

- **Follow-up answers are not rule-checked.** Only a saved question has a rule, and a follow-up often changes the constraints ("make it 10 minutes"), so the saved rule can't simply be reused. The page says "not rule-checked" under follow-ups in a chat whose first turn had a rule. In a real chat, a follow-up's numbers were all right but one sentence in its notes was wrong. Ways to add checks later: a light check of any listed picks against the database (ids exist, labels match, no duplicates), a rule the model proposes and the page shows, or saving the follow-up as a question with its own rule (D62).
- **A slow or broken model reply fails the run.** A model call with no reply within 120 s, or whose connection breaks after sending, is not retried, because Sarvam may already have billed it; the run fails with a message saying so, and you run it again. In 80 real calls the slowest took 19 s.
- **One backend instance.** The limit of 2 model calls is a semaphore in the backend process, and restart recovery assumes no other instance is running.
- **Attached dumps are trusted.** `attach-dataset.sh` loads a dump as the database superuser, like any restore; only the model's tools are limited to reading.

## Where the docs are

- `docs/design-decisions.md`: one page on what the page and the command share, where the model-call limit is enforced, how a retried request is recognised, what a restart does, one trade-off and one thing left out
- `docs/architecture.html`: an interactive map of how it works (download it and open it in a browser): click any part for its files and tests, or follow one run step by step
- `docs/decision-log.md`: every design decision, with the alternatives, the reason and the source
- `docs/requirements-traceability.md`: each line of the brief, mapped to the requirement, the code, the test and its status
- `docs/research/deepseek-on-sarvam.md`: what real calls to the model showed
- `specs/001-chat-over-datasets/`: the spec, plan, research, data model, API contracts, quickstart and task list
