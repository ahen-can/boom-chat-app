# boom: chat over datasets

Ask a question about a dataset in plain English. A model (DeepSeek V4.1 Flash, through Sarvam) answers it by querying the data through read-only tools, and you watch every tool call live. For questions with a rule, such as "a 28 to 30 minute playlist of songs I played in the last 30 days, one per artist", the app checks the answer against the database itself and shows what passed or failed.

The bundled dataset is a listening history: 250 artists, 1,550 tracks, 5 listeners and 6,005 plays, generated for this project (`datasets/music/DATASET.md`).

## Start it

You need Docker with Compose v2, a Sarvam API key, and port 8000 free.

```bash
cp .env.example .env          # then put your key in SARVAM_API_KEY
docker compose up -d --build
```

Open http://localhost:8000. The first start builds the images and loads the dataset; once built, the services start in about 20 s. http://localhost:8000/api/status reports whether the database, the tool server and the key are ready.

In the page, press **Run** on the saved playlist question, or type your own. A run costs about ₹0.5 in model credits (see `docs/research/deepseek-on-sarvam.md`).

## Run the tests

```bash
docker compose run --rm backend pytest
```

This runs every backend test, including the web page's logic tests, with no API key and no credits: the model is replaced by a scripted fake. It covers the playlist rule (`test_rule.py`), duplicate requests (`test_idempotency.py`) and the limit of 2 model calls at a time (`test_concurrency.py`). The tool server has its own tests: `docker compose run --rm mcp pytest`.

## Try it without credits

A demo with a scripted model runs the real app, tool server, rule check and data; only the model's replies are a fixed script built from the data. The page's header says "scripted demo (no real model)".

```bash
docker compose run --rm -p 8010:8010 backend python demo/scripted.py --live
```

It prints links on http://localhost:8010 to four runs: a playlist that passes the rule check, one that fails it (one artist twice), a comparison table, and a run still in progress. Ctrl-C stops it and removes its data.

## How it works

```
web page ──HTTP──> backend ──> model (Sarvam)          at most 2 calls in flight, across all runs
                      │
                      └──MCP──> tool server ──> PostgreSQL (read-only user)
```

- **One backend does all the work.** The page is only an HTTP client; a command-line client is coming (below).
- **Runs happen in the background.** `POST /api/runs` answers straight away; the run is queued, waits for a free model slot if 2 are busy, and its trace streams to the page over Server-Sent Events.
- **Retries are safe.** Each click sends an Idempotency-Key, and the database's unique constraint turns a resent request into the same run, never a second paid one.
- **The data is read-only, enforced in code**: a SQL parser allows one SELECT only, queries run in read-only transactions as a user with SELECT permission only, with a 5 s timeout and 200 rows at most.
- **The model never grades its own answer.** The rule check runs its own queries, using the listener and limits from the saved question, not from the model. The page shows what it measured: the total, the listener it looked up, the window by the database's clock, the columns the model named, and the exact queries.

## Settings

All in `.env` (see `.env.example`); the defaults are below.

| Setting | Default | What it limits |
|---|---|---|
| `MAX_MODEL_CALLS` | 2 | model calls in flight at once, across all runs |
| `MAX_STEPS` | 12 | model calls in one run |
| `MAX_TOOL_CALLS_PER_REPLY` | 8 | tool calls run from one model reply |
| `MAX_TOKENS_PER_REPLY` | 8192 | tokens the model may write per reply, its reasoning included |
| `RESEND_REASONING` | on | whether the model's earlier reasoning is sent back within a run |

## What's built, and what's next

Built: asking and live tracing in the page, the agent loop over read-only tools, the rule check, safe retries and the model-call limit, all with tests. Two real-model runs of the playlist question both passed the rule check.

Next: saving questions from the page, the `run-question` command-line client and the run history; asking you when a column's meaning is unclear (for example whether `tracks.length` is seconds or milliseconds); recovery after a restart; attaching another PostgreSQL dataset. `specs/001-chat-over-datasets/tasks.md` tracks each step.

## Where the docs are

- `docs/decision-log.md`: every design decision, with the alternatives, the reason and the source
- `docs/requirements-traceability.md`: each line of the brief, mapped to the requirement, the code, the test and its status
- `docs/research/deepseek-on-sarvam.md`: what real calls to the model showed
- `specs/001-chat-over-datasets/`: the spec, plan, research, data model, API contracts, quickstart and task list
