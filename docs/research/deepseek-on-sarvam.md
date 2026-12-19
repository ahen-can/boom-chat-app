# The model on Sarvam: what real runs showed

Model `deepseekv4.1-flash-1017` through Sarvam's chat completions API. Prices: ₹14 per million input tokens, ₹0.25 per million cached input tokens, ₹55 per million output tokens (reasoning is billed as output).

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
