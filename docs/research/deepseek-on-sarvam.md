# The model on Sarvam: what real calls showed

Model `deepseekv4.1-flash-1017` through Sarvam's chat completions API. Prices: ₹14 per million input tokens, ₹0.25 per million cached input tokens, ₹55 per million output tokens (reasoning is billed as output).

## Probe before building, 2026-12-18

The model makers' docs and Sarvam's docs disagree or say nothing on points that decide how the agent loop works, so these were tested with real calls before the loop was built: 13 calls over plain HTTPS to `POST https://api.sarvam.ai/v2/chat/completions` (auth header `api-subscription-key`), mostly `deepseekv4.1-flash-1017` with one call to `-1214`; 4,695 input and 1,546 output tokens, about ₹0.15. The scripts are in [`probes/`](probes/): `probe.py` (8 calls) and `probe_reasoning.py` (the reasoning pass-back test). Each reads the key from `SARVAM_API_KEY` and saves the raw replies to a JSON file next to it; run with `SARVAM_API_KEY=... python3 probe.py` (about ₹0.15). The raw replies are not committed; the table below records what they showed. The probe scripts and raw responses aren't in this repo yet (T053).

| # | Question | Result | What it means for the build |
|---|---|---|---|
| 1 | Must earlier `reasoning_content` be sent back on the next call? DeepSeek's guide says yes when tools are used, or the API returns 400 | Not enforced on Sarvam. A first attempt tested nothing (that turn had 0 reasoning tokens). With reasoning forced (`reasoning_effort: "max"`, 237 reasoning tokens), the follow-up returned 200 both without and with it; with it, prompt tokens went from 586 to 800 | Not required today, but the model maker says to send it. Decision D40: send it back within a run, by default |
| 2 | Does it think by default? | Default `reasoning_effort` is `high`, but simple steps often use 0 reasoning tokens | Don't count on reasoning being present |
| 3 | Several tool calls in one reply? | Yes, routinely: "describe tracks and plays" gave two `describe_table` calls in one reply; the SQL task gave two `run_query` calls | The loop runs every call in a reply and sends one `tool` message per call id before the next model call. Basis for D42's cap |
| 4 | Text alongside tool calls? | Yes: short narration ("I'll look up the tables first…") in `content` next to `tool_calls` | Shown in the live trace as `model_note` |
| 5 | Streaming tool calls? | Content streams in small pieces; the tool call came in one chunk; the stream ends with a usage-only chunk with empty `choices` | The app doesn't stream (D23); noted for anyone who does |
| 6 | Tool calling with thinking off? | Works; same tool chosen | Not used; the default stays |
| 7 | Prefix caching? | Reported in `usage.prompt_tokens_details.cached_tokens`, in steps of 128 tokens. Follow-up calls got cache hits; an identical repeat seconds later got 0 | Real but best-effort: keep the system prompt and tools identical at the start (D44). T035 then measured 63% and 89% cached |
| 8 | `-1017` vs `-1214`? | Both work, with similar latency and tokens | `-1017`; the model id is a setting |
| 9 | Latency | 0.5 to 1.2 s per call on small prompts; a few seconds with maximum reasoning | Fine for a live trace |
| 10 | Raw tool-call text in replies (Sarvam's blog: 7.7% falling to 0.08%)? | None in 13 calls, too few to measure | The loop still detects it (`raw_tool_text`) |
| 11 | Surprise: SQL dialect | Told only the table names, the model wrote SQLite-style SQL (`typeof(played_at)`) | The system prompt and the `run_query` description say PostgreSQL 16, with an example (D44); query errors go back to the model |

Other details: tool-call ids look like `call-<uuid>`, and response ids are date-prefixed.

## T035 smoke check, 2026-12-19

Saved question 1 (the playlist question, with its rule), run twice through the API on the full Compose stack: once with `RESEND_REASONING=on` (the default, D40) and once with it off. Everything else was the same: `MAX_STEPS=12`, `MAX_TOOL_CALLS_PER_REPLY=8`, `max_tokens=4096` per reply. One run each, so these are observations, not measurements.

| | Run 1: reasoning resent | Run 2: not resent |
|---|---|---|
| Run id | `e63f3978-9910-4cec-90af-816f2343a1b4` | `4b98305e-fb9e-4398-ae42-9586ead57356` |
| Result | succeeded, rule check passed | succeeded, rule check passed |
| Answer | 7 tracks, 29.01 min (1,740,835 ms) | 12 tracks, 28.52 min (1,711,107 ms) |
| Time (started to finished) | 20.4 s | 33.9 s |
| Model calls (= steps) | 5 | 10 |
| Tool calls per step | 2, 1, 1, 2, then the answer | 2, 2, 1, 1, (cut off), 1, 1, 1, 1, then the answer |
| Most tool calls in one reply | 2 | 2 |
| Failed tool calls | 0 | 1 (a CTE referring to itself without `WITH RECURSIVE`; the model fixed it) |
| Broken replies | 0 | 1 `cut_off`: step 5 spent all 4,096 tokens reasoning, with no tool call |
| Input tokens (cached) | 51,009 (32,384 cached, 63%) | 58,844 (52,096 cached, 89%) |
| Output tokens | 4,576 | 8,096 |
| Cost | ₹0.52 | ₹0.55 |

What the runs show:

- **The whole path works on the real model.** Both answers came from the data, named the listener by handle, stated the unit (milliseconds) in the notes, gave `field_mapping`, and passed the rule check that the app ran itself against the database.
- **The model didn't ask a clarifying question.** It read `tracks.length` as milliseconds from the sample values (e.g. 277221) and said so in its notes. That's correct for this dataset; T042's ambiguity flags will tell it to ask instead.
- **Resending reasoning (D40).** With it, the run took half the steps and no reply was cut off. Without it, one reply used its whole budget on reasoning, likely re-deriving work it could no longer see. One run each can't prove the cause, but it points the same way as DeepSeek's thinking-mode guide, and the cost was about the same because more of run 2's longer conversation was cached.
- **Caching works.** 63% and 89% of input tokens were cached, so the stable system prompt (D44) pays off from the second step on.
- **Step cap (D41, 12).** Run 2 used 10 of 12. A run with one more mistake would have hit the cap. Worth keeping an eye on.
- **Tool calls per reply (D42, 8).** At most 2 were used. The cap never came close.
- **`max_tokens` 4,096 per reply** is set in `backend/app/agent/model.py` with no recorded reason. Run 2 hit it once, entirely in reasoning. Recorded as D49 for a decision.

## Phase 5 checkpoint, 2026-12-19

The brief's demo, rehearsed with the real model: saved question 2 run from the page (by clicking Run), the demo batch applied, then questions 2 and 1 run from the command line with no page open.

| Run | From | Question | Calls | Time | Cached input | Cost | Result |
|---|---|---|---|---|---|---|---|
| 6e4bda1d | page | 2, before the batch | 3 | 8 s | 79% | ₹0.09 | 42 plays; four artists tied at 3 |
| e48d24c1 | CLI | 2, after the batch | 4 | 11 s | 67% | ₹0.14 | 82 plays; Wild Tides 15, then five at 3 |
| 30da85d9 | CLI | 1, after the batch | 7 | 21 s | 81% | ₹0.40 | 8 songs, 29 min 24 s, rule check passed |

The difference is the one the batch guarantees: Wild Tides leads question 2 with 15 plays, and Asha's plays in the window grew by exactly the batch's 40. The playlist did not include Wild Tides: the model picked each artist's most-played track of the month, and Wild Tides' tracks had 2 or 3 plays each. That is why the demo leans on question 2 (D53).

Seen in the traces: the model sometimes sends two tool calls in one reply (shown as two calls under the same step), and it resolved the listener by handle and the 2-day window with `now()` on its own.

## Phase 6 check, 2026-12-19: does the model ask?

Run 6c1455d6, the playlist question from the page, with no stored answers. The prompt's "Possibly ambiguous" section listed `plays.logged_at`, `plays.played_at` and `tracks.length` with "Ask with ask_user_clarification before relying on these, unless answered below." The model did not ask. It settled both itself from the data: lengths are milliseconds ("277221 = 4:37"), and `played_at` and `logged_at` "yield the identical set of 469 candidate tracks, so the choice does not affect the result". 9 calls, 80% of input cached, ₹0.44, 7 songs, 29.9 min, rule check passed.

So the flags reach the model, and it treats them as "check before relying" rather than "always ask". Whether to make asking compulsory is an open decision (see tasks.md, Phase 6).

After option (a) (D55), the same question from the page, run b370b235: the model asked on its first call, "What unit is tracks.length stored in?", options milliseconds, seconds, minutes, and why: "sample values like 277221 suggest milliseconds but I shouldn't guess". Answered "milliseconds" on the page; the same run continued: 11 calls in all, ₹0.90, 8 songs, 29.0 min, rule check passed. 11 of the 12 allowed steps: the closest a real run has come to the cap (D41).

## Phase 7 check, 2026-12-20: a real restart during a run

Run 26a021bb, the playlist question from the CLI in a separate container (so the restart didn't kill the client), with the run open in a browser. `docker compose restart backend` was sent at 20:30:14 UTC while call 2 was in flight.

- The old process didn't stop at once. uvicorn logged "Waiting for connections to close": the two open live streams (CLI and browser) never close by themselves, so it waited until Docker's 10 s stop timeout killed it. Meanwhile the run kept going and made calls 3 to 7; call 7 was in flight at the kill. The restart took 11.6 s; the backend answered again after 13.9 s.
- On start, recovery logged "1 interrupted runs failed, 0 queued runs restarted". No model call was made after the restart.
- The CLI reconnected with `Last-Event-ID`, printed the catalogue message ("The service restarted while this run was in progress. … no second paid call was made. Run the question again.") and exited 1. The browser reconnected by itself and showed the same message, with the detail only in the trace.
- The run records 6 model calls; the 7th, cut off, has no recorded usage but may have been billed, as the message says. Cost ₹0.27.

Finding: open streams make a planned restart slow and let the old process keep paying for calls whose results are thrown away. The message's "so no second paid call was made" was untrue here: 5 calls came after the stop signal. Fixed by D59, below.

## Phase 7 fix (D59), 2026-12-20: stop the runs when the stop begins

uvicorn 0.58 (`uvicorn/server.py`): the signal handler only sets `should_exit`; the main loop sees it within 0.1 s and calls `Server.shutdown()`, which closes the listening socket, then waits for open connections (forever unless `timeout_graceful_shutdown` is set), and only then sends the app its lifespan shutdown. So the app learned about the stop only after every stream had closed.

`app.serve.AppServer` overrides `shutdown()` to call the app first: cancel every run task (a call in flight is cut off, not awaited), mark the runs failed with their `error` event in one transaction, then set a flag that makes the live streams close. Then uvicorn's own shutdown runs, with a 3 s `timeout_graceful_shutdown` as a backstop.

Real restarts after the fix, each sent while a call was in flight:

| Run | Restart took | Last call started | Restart sent | Run failed at | Cost |
|---|---|---|---|---|---|
| 5983463c | 2.3 s | 03:29:46.407 | 03:29:47.159 | 03:29:47.651 | ₹0.06 |
| 0a132860 | 1.9 s | 03:44:22.467 | 03:44:22.851 | 03:44:23.180 | ₹0.01 |
| 4b165a57 | 2.4 s | 03:45:21.170 | 03:45:22.265 | 03:45:22.888 | ₹0.04 |

No call started after a restart was sent. The CLI exited 1 with the corrected message each time.

The first of these runs showed the page stuck on "connection lost, reconnecting…". A browser check against the fake server (`tests/serve_fake.py`, stopped and started again) found why. A bare EventSource reconnects every 3 s as it should, so the browser wasn't at fault. The page had two faults. A run's failure arrives as a server event named `error`, which EventSource also passes to `onerror`, so the page wrote "connection lost". Then `end` arrived and the page read the finished run once, while the server was going down; that read failed and nothing retried it. Fixed: `onerror` ignores events that carry data, and the final read is retried (once a second for 4 s, then less often). The run 4b165a57 page went from "loading the result" to the failure message on its own.

## Phase 8 check, 2026-12-20: Pagila, a dataset the app wasn't built for

Run 04c68b44: "Which 3 film categories earned the most rental revenue?" on the attached Pagila sample, after D61 cut its flags from 19 to 8. The first call was `ask_user_clarification` on `payment.amount` (options: US dollars, another currency, not sure). After "US dollars" was clicked, one query joined payment, rental, inventory, film_category and category, and the answer was a comparison table with units (USD, count). The totals match a direct query. 3 model calls, ₹0.14.


## Follow-up check, 2026-12-20: a 5-turn chat on the page, with a restart (T062, D62)

Conversation `83d49c03`, on music, typed into the page in a browser (Enter in the question box).

| Turn | Run | Question | Model calls | Prompt tokens (cached) | Output tokens | Cost | Result |
|---|---|---|---|---|---|---|---|
| 1 | 7abb9366 | "I am Asha (listener handle asha_commutes). Who were my most-played artists in the last 2 days?" | 5 | 22,349 (15,360) | 2,680 | ₹0.25 | Asked whether to use `played_at` or `logged_at`, because they rank artists differently (D55); "played_at" clicked. Wild Tides 6, then three at 3: matches a direct query |
| 2 | e80fb914 | "And how about the last 7 days?" | 2 | 6,951 (3,456) | 1,030 | ₹0.11 | Read as the same question over 7 days, without asking about the time column again (the answer is stored per dataset). The Marble Compass 23, Kites Orchestra 16, Wild Tides 15: matches. Standalone: "Who were Asha's (listener handle asha_commutes) most-played artists in the last 7 days?" |
| 3 | 129d58ef | "From those artists, make me a short list of songs I could play in about 10 minutes." | 3 | 18,561 (12,544) | 2,311 | ₹0.21 | "Those artists" read as turn 2's five; one song each, 621,856 ms = 10 min 22 s: songs, artists, lengths and total all match the database. One wrong claim in the notes: "three of the five" were played in the last 7 days, when all five were. Not rule-checked (a follow-up), so nothing flagged it |
| 4 | 2f436020 | "Which of those songs is the longest, and by how much?" | 1 (+1 cut off) | 3,582 (3,072) | 130 | ₹0.02 | `docker compose restart backend` during its second model call: failed `interrupted_by_restart` 0.28 s after that call started; no call after the stop signal; the cut-off call may have been billed and has no recorded usage |
| 5 | (same chat) | the same question again | 2 | 7,629 (6,912) | 799 | ₹0.06 | Silent Gravity, 58 s longer than the next: correct. Its message carried turn 4 as "No answer: The service stopped or restarted…" |

Total about ₹0.64, plus the cut-off call in turn 4.

What it shows:

- **Follow-ups are understood in context**, from the carried text alone: "the last 7 days" (turn 2), "those artists" (turn 3), "those songs" (turn 5). Each standalone question was correct and complete.
- **The carried turns are small and cached.** A first turn's first call was 2,766 prompt tokens; a follow-up's first call was 3,061 with one earlier turn and 3,278 with two, so the carried text added about 300 to 500 tokens (the measured worst case is about 2,700). Turn 4's only completed call had 3,072 of 3,582 tokens cached: the system prompt and the earlier turns, sent in the same order each time, are reused across turns.
- **Unchecked answers can carry small errors.** Turn 3's numbers were right, but one sentence in its notes was wrong. That is the cost of choice 3a (follow-ups aren't rule-checked); the page says so where the first turn had a rule.
- The trace records cached tokens only per run, not per call, so the cache can't be split call by call (noted in to-check-later).
