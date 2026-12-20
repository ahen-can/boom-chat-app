# Data Model (`app` database)

Datasets live in their own databases (`ds_music`, `ds_pagila`) and are never written by the app. The tables below hold the application's state.

## datasets
| Field | Type | Notes |
|---|---|---|
| name | text PK | `music`, `pagila`; maps to database `ds_<name>` |
| title | text | display name |
| status | text | `ready` / `missing` (no longer listed by the MCP server; D60) |
| attached_at | timestamptz | |

## dataset_profiles
| Field | Type | Notes |
|---|---|---|
| dataset | text PK → datasets | |
| fingerprint | text | sha256 of (table, column, type) list; a change triggers rediscovery |
| profile | jsonb | tables → columns (name, type, nullable, samples[5]), row counts, `ambiguous` flags with reasons |
| built_at | timestamptz | |

## clarifications
| Field | Type | Notes |
|---|---|---|
| dataset | text → datasets | |
| field | text | `table.column` |
| meaning | text | the user's answer, e.g. "milliseconds" |
| answered_at | timestamptz | |
| | | PK (dataset, field); newest answer wins |

## saved_questions
| Field | Type | Notes |
|---|---|---|
| id | serial PK | used by `run-question <id>`. Two are seeded (`app/schema.sql`): 1, the commute playlist with its rule; 2, the most-played artists of the last 2 days, no rule (D53) |
| text | text | ≤ 2,000 chars |
| dataset | text → datasets | |
| rule | jsonb null | e.g. `{"type":"playlist","listener":"asha_commutes","window_days":30,"min_minutes":28,"max_minutes":30,"unique_by":"artist"}` |
| created_at | timestamptz | |

## runs
| Field | Type | Notes |
|---|---|---|
| id | uuid PK | |
| idempotency_key | text UNIQUE NOT NULL | client-supplied |
| request_hash | text NOT NULL | sha256 of the canonical request body; a mismatch on the same key → 422 |
| origin | text | `web` / `cli` / `api` |
| saved_question_id | int null → saved_questions | |
| question | text | snapshot at run time |
| dataset | text | |
| rule | jsonb null | snapshot |
| status | text | see the state machine |
| messages | jsonb | model conversation, needed to resume after a clarification; reasoning kept within the run only |
| answer | jsonb null | `submit_answer` payload |
| rule_check | jsonb null | `{passed, violations[], checked_at, data}` |
| failure | jsonb null | `{type, message, detail}`; the detail is shown only in the trace |
| model_calls | int | count |
| tokens | jsonb | prompt / completion / cached totals |
| created_at, started_at, finished_at | timestamptz | |
| conversation_id | uuid → conversations | set on every run (D62); the reference is checked at commit, so a new conversation's first run can be inserted before the conversation row |
| turn | int > 0 | 1, 2, 3... within the conversation |

Indexes: `(created_at desc)`, `(saved_question_id, created_at desc)`, `(status)`, UNIQUE `(conversation_id, turn)`.

## conversations (D62)
| Field | Type | Notes |
|---|---|---|
| id | uuid PK | |
| dataset | text | fixed for the whole conversation |
| title | text | the first question |
| created_at | timestamptz | |

A new turn is allowed only when the last turn is finished (`succeeded`, `succeeded_rule_failed` or `failed`). Runs from before conversations existed get a one-turn conversation on start, reusing the run's id.

## run_events (the trace)
| Field | Type | Notes |
|---|---|---|
| run_id | uuid → runs | |
| seq | int | 1, 2, 3 … per run; the SSE event id |
| type | text | `status`, `waiting_for_model`, `model_call_started`, `model_call_finished`, `model_note`, `tool_call_started`, `tool_call_finished`, `model_retry`, `clarification_requested`, `clarification_answered` (Phase 6), `rule_check`, `error` |
| payload | jsonb | e.g. `tool_call_started` `{step, tool, arguments}`, then `tool_call_finished` `{step, tool, ok, summary}` or `{step, tool, ok: false, error}`; redacted before insert |
| created_at | timestamptz | |
| | | PK (run_id, seq) |

## Run state machine
```
queued ──(task starts)──> running ⇄ waiting_for_model
running ──(ask_user_clarification)──> needs_clarification ──(answer posted)──> running
running ──(submit_answer + rule check)──> succeeded | succeeded_rule_failed
running/waiting ──(non-retryable error / step limit)──> failed
running/waiting ──(service restart)──> failed (type interrupted_by_restart)
queued ──(service restart)──> queued (re-enqueued; no model call was made)
```
Terminal states: `succeeded`, `succeeded_rule_failed`, `failed`. `needs_clarification` holds no model capacity.

## Validation rules
- `Idempotency-Key` is required on run creation; at most 200 chars.
- Question text is 1–2,000 characters after stripping control characters.
- `rule.type` must be a known rule (`playlist`); its parameters are validated on save.
- Answer payloads are validated against contracts/answer-schema.md; invalid ones are sent back to the model once with the validation error.
