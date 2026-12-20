// Tests for the web page's logic (app/static/view.js): plain functions, no DOM.
// pytest runs these through tests/test_page_logic.py, with the Node in the backend image (D51).
// To run them alone, with Node 20+:  node --test backend/tests/js/*.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { RETRY_DELAYS_MS, SHORT_CHARS, shouldRetry, newTrace, applyEvent, answerView, shorten, historyRow,
         READ_RETRY_MS, readRetryDelay, isLostConnection, datasetChoices }
  from "../../app/static/view.js";

const ev = (id, type, data) => ({ id: String(id), type, data });
const play = (events) => events.reduce(applyEvent, newTrace());

// ------------------------------------------------------------ retries

test("a network error or a 5xx is retried; a 4xx is not", () => {
  assert.equal(shouldRetry({ networkError: true }), true);
  assert.equal(shouldRetry({ status: 502 }), true);
  assert.equal(shouldRetry({ status: 503 }), true);
  for (const status of [400, 404, 409, 422]) assert.equal(shouldRetry({ status }), false, String(status));
  assert.equal(shouldRetry({ status: 202 }), false);
  assert.equal(shouldRetry({ status: 200 }), false);
});

test("three retries, waiting longer each time", () => {
  assert.deepEqual(RETRY_DELAYS_MS, [500, 1000, 2000]);
});

// ------------------------------------------------------------ the trace

test("a tool call becomes one row: started, then finished in place", () => {
  const t = play([
    ev(1, "status", { status: "running" }),
    ev(2, "model_note", { step: 1, text: "Counting the tracks." }),
    ev(3, "tool_call_started", { step: 1, tool: "run_query", arguments: { dataset: "music", sql: "SELECT count(*) FROM tracks" } }),
    ev(4, "tool_call_finished", { step: 1, tool: "run_query", ok: true, summary: "1 row" }),
  ]);
  assert.equal(t.status, "running");
  assert.deepEqual(t.rows.map((r) => r.kind), ["note", "tool"]);
  const row = t.rows[1];
  assert.equal(row.state, "ok");
  assert.equal(row.result, "1 row");
  assert.equal(row.sql, "SELECT count(*) FROM tracks");
  assert.deepEqual(row.inputs, { dataset: "music" });  // the SQL is shown separately, as code
});

test("two calls to the same tool in one step each get their own result", () => {
  const t = play([
    ev(1, "tool_call_started", { step: 2, tool: "run_query", arguments: { sql: "SELECT 1" } }),
    ev(2, "tool_call_finished", { step: 2, tool: "run_query", ok: true, summary: "first" }),
    ev(3, "tool_call_started", { step: 2, tool: "run_query", arguments: { sql: "SELECT 2" } }),
    ev(4, "tool_call_finished", { step: 2, tool: "run_query", ok: false, error: "syntax error" }),
  ]);
  assert.deepEqual(t.rows.map((r) => [r.sql, r.state, r.result]),
                   [["SELECT 1", "ok", "first"], ["SELECT 2", "error", "syntax error"]]);
});

test("a call still running stays running", () => {
  const t = play([ev(1, "tool_call_started", { step: 1, tool: "describe_table", arguments: { table: "tracks" } })]);
  assert.equal(t.rows[0].state, "running");
  assert.equal(t.rows[0].sql, null);
});

test("waiting, retries and errors get readable rows", () => {
  const t = play([
    ev(1, "waiting_for_model", { limit: 2, in_flight: 2, waiting: 1 }),
    ev(2, "model_retry", { attempt: 1, wait_seconds: 1.5, error: "provider_unavailable", detail: "503" }),
    ev(3, "error", { step: 2, kind: "no_tool_call", detail: "replied in plain text", retrying: true }),
    ev(4, "error", { type: "step_limit", message: "The run stopped after 12 steps.", detail: null }),
  ]);
  assert.deepEqual(t.rows.map((r) => r.kind), ["wait", "retry", "error", "error"]);
  assert.match(t.rows[0].text, /2 of 2/);
  assert.match(t.rows[1].text, /1\.5 s/);
  assert.match(t.rows[2].text, /no_tool_call/);
  assert.match(t.rows[2].text, /asked the model to try again/);
  assert.match(t.rows[3].text, /12 steps/);
});

test("the gate's status changes update the status but add no rows", () => {
  const t = play([ev(1, "status", { status: "waiting_for_model" }), ev(2, "status", { status: "running" }),
                  ev(3, "model_call_started", { step: 1 }), ev(4, "model_call_finished", { step: 1, attempts: 1 })]);
  assert.equal(t.status, "running");
  assert.deepEqual(t.rows, []);
});

test("while a model call is in flight, the trace says the model is thinking", () => {
  const started = play([ev(1, "status", { status: "running" }), ev(2, "model_call_started", { step: 3 })]);
  assert.deepEqual(started.thinking, { step: 3 });
  const finished = applyEvent(started, ev(3, "model_call_finished", { step: 3, attempts: 1 }));
  assert.equal(finished.thinking, null);
  const failed = applyEvent(started, ev(3, "status", { status: "failed" }));
  assert.equal(failed.thinking, null);
});

test("an event seen twice is applied once", () => {
  const start = ev(1, "tool_call_started", { step: 1, tool: "run_query", arguments: { sql: "SELECT 1" } });
  const t = play([start, start]);
  assert.equal(t.rows.length, 1);
  assert.equal(t.lastId, 1);
});

test("the rule check and a clarification are kept on the trace", () => {
  const t = play([ev(1, "rule_check", { passed: false, violations: ["total 31:10 is outside 28-30 min"] }),
                  ev(2, "clarification_requested", { field: "tracks.length", question: "Seconds or ms?" })]);
  assert.deepEqual(t.ruleCheck, { passed: false, violations: ["total 31:10 is outside 28-30 min"] });
  assert.equal(t.clarification.question, "Seconds or ms?");
});

// ------------------------------------------------------------ the answer

test("a recommendation: headline first, then selections with reasons, then the rule badge", () => {
  const v = answerView({
    status: "succeeded",
    answer: { headline: "A 29-minute playlist.", kind: "recommendation", notes: "Built from 41 plays.",
              selections: [{ id: "101", label: "Arcade Club - Half Hours", reason: "played last week" }] },
    rule_check: { passed: true, violations: [] },
  });
  assert.deepEqual(v.order, ["headline", "selections", "notes", "rule"]);
  assert.equal(v.headline, "A 29-minute playlist.");
  assert.deepEqual(v.selections, [{ id: "101", label: "Arcade Club - Half Hours", reason: "played last week", length: null }]);
  assert.deepEqual(v.rule, { passed: true, violations: [], evidence: null });  // no measured data in this run
});

test("a comparison: a table whose headers carry their units", () => {
  const v = answerView({
    status: "succeeded",
    answer: { headline: "Bea listens most.", kind: "comparison",
              table: { columns: [{ label: "Listener" }, { label: "Total listening time", unit: "min" }],
                       rows: [["Bea", 412.5], ["Tomo", 300]] } },
    rule_check: null,
  });
  assert.deepEqual(v.order, ["headline", "table"]);
  assert.deepEqual(v.table.headers, ["Listener", "Total listening time (min)"]);
  assert.deepEqual(v.table.rows, [["Bea", "412.5"], ["Tomo", "300"]]);
});

test("a failed rule check keeps the answer and lists the violations", () => {
  const v = answerView({ status: "succeeded_rule_failed",
                         answer: { headline: "A playlist.", kind: "recommendation", selections: [] },
                         rule_check: { passed: false, violations: ["artist 7 appears twice"] } });
  assert.equal(v.headline, "A playlist.");
  assert.deepEqual(v.rule.violations, ["artist 7 appears twice"]);
});

test("a failed run leads with the catalogue message; the technical detail stays in the trace (T046)", () => {
  const v = answerView({ status: "failed", answer: null,
                         failure: { type: "tools_unavailable", message: "The data tools could not be reached. No model call was made, so nothing was billed.", detail: "ConnectError" } });
  assert.deepEqual(v.order, ["failure"]);
  assert.deepEqual(v.failure, { type: "tools_unavailable",
                                message: "The data tools could not be reached. No model call was made, so nothing was billed.",
                                hasDetail: true });
  assert.equal(JSON.stringify(v).includes("ConnectError"), false);
});

test("a run waiting for clarification shows the question", () => {
  const v = answerView({ status: "needs_clarification", answer: null },
                       { field: "tracks.length", question: "Seconds or milliseconds?", options: ["seconds", "milliseconds"] });
  assert.deepEqual(v.order, ["clarification"]);
  assert.equal(v.clarification.question, "Seconds or milliseconds?");
});

test("a run still going has nothing to show yet", () => {
  assert.deepEqual(answerView({ status: "running", answer: null }).order, []);
});

// ------------------------------------------------------------ the rule check's evidence

const CHECKED_RUN = {
  status: "succeeded",
  rule: { type: "playlist", listener: "asha_commutes", window_days: 30, min_minutes: 28, max_minutes: 30, unique_by: "artist" },
  answer: {
    headline: "A 7-song playlist.", kind: "recommendation",
    selections: [{ id: "183", label: "Song A", reason: "r" }, { id: 286, label: "Song B", reason: "r" }, { id: "999", label: "Ghost", reason: "r" }],
    field_mapping: { tracks_table: "tracks", track_id: "id", artist: "artist_id", duration: "length", duration_unit: "ms",
                     plays_table: "plays", plays_track: "track_id", played_at: "played_at", listener_column: "listener_id" },
  },
  rule_check: {
    passed: true, violations: [],
    data: { listener_id: 1, db_now: "2026-12-19T16:43:50.178022+00:00", total_ms: 1740835,
            items: [{ track: 183, artist: 8, duration: 223572 }, { track: 286, artist: 12, duration: 279103 }],
            queries: ["SELECT 1", "WITH latest AS (SELECT 2)"] },
  },
};

test("the rule check shows what it measured and which columns it used", () => {
  const v = answerView(CHECKED_RUN);
  assert.deepEqual(v.order, ["headline", "selections", "rule"]);
  const e = v.rule.evidence;
  assert.equal(e.total, "29 min 1 s (1,740,835 ms), measured in the database");
  assert.equal(e.listener, "asha_commutes = listener id 1");
  assert.equal(e.window, "played in the 30 days before 2026-12-19 16:43 UTC (the database's clock)");
  assert.deepEqual(e.columns, ["played: plays.played_at", "length: tracks.length (ms)", "artist: tracks.artist_id"]);
  assert.deepEqual(e.queries, ["SELECT 1", "WITH latest AS (SELECT 2)"]);
});

test("each picked song shows its length as measured by the check, not as the model claimed", () => {
  const v = answerView(CHECKED_RUN);
  assert.deepEqual(v.selections.map((s) => s.length), ["3 min 44 s", "4 min 39 s", null]);  // 999 wasn't found
});

test("lengths in seconds or minutes are converted too", () => {
  const run = structuredClone(CHECKED_RUN);
  run.answer.field_mapping.duration_unit = "s";
  run.rule_check.data.items = [{ track: 183, duration: 224 }];
  assert.equal(answerView(run).selections[0].length, "3 min 44 s");
  run.answer.field_mapping.duration_unit = "min";
  run.rule_check.data.items = [{ track: 183, duration: 3.5 }];
  assert.equal(answerView(run).selections[0].length, "3 min 30 s");
});

test("a rule check that couldn't fetch its data shows no evidence, only the violations", () => {
  const run = structuredClone(CHECKED_RUN);
  run.rule_check = { passed: false, violations: ["the rule check could not run: boom"], data: {} };
  const v = answerView(run);
  assert.equal(v.rule.evidence, null);
  assert.deepEqual(v.selections.map((s) => s.length), [null, null, null]);
});

// ------------------------------------------------------------ clarification (T043)

test("the question and the answer both show in the trace, and answering clears the question", () => {
  let t = newTrace();
  t = applyEvent(t, ev(1, "clarification_requested", { field: "tracks.length", question: "Seconds or ms?" }));
  assert.deepEqual(t.rows.at(-1), { kind: "ask", text: "The model asks about tracks.length: Seconds or ms?" });
  t = applyEvent(t, ev(2, "clarification_answered", { field: "tracks.length", meaning: "milliseconds" }));
  assert.deepEqual(t.rows.at(-1), { kind: "answered", text: "You answered: tracks.length means milliseconds. The run continues." });
  assert.equal(t.clarification, null);
});

test("a waiting run offers the model's options and fills in an answer already stored", () => {
  const asked = { field: "tracks.length", question: "Seconds or milliseconds?", options: ["seconds", "milliseconds"] };
  const stored = [{ field: "tracks.length", meaning: "milliseconds" }, { field: "plays.played_at", meaning: "play time" }];
  const v = answerView({ status: "needs_clarification", answer: null }, asked, stored);
  assert.deepEqual(v.clarification, { field: "tracks.length", question: "Seconds or milliseconds?",
                                      options: ["seconds", "milliseconds"], why: null, prefill: "milliseconds" });
  const fresh = answerView({ status: "needs_clarification", answer: null }, { field: "plays.logged_at", question: "Which?" }, stored);
  assert.equal(fresh.clarification.prefill, "");
  assert.deepEqual(fresh.clarification.options, []);
});

// ------------------------------------------------------------ history (T039)

const BASE_RUN = { id: "4b98305e-1111-2222-3333-444455556666", created_at: "2026-12-19T16:43:50.178+00:00",
                   origin: "cli", saved_question_id: 2 };

test("a history row says when, where from, the status, and the headline", () => {
  const row = historyRow({ ...BASE_RUN, status: "succeeded", answer: { headline: "Wild Tides, 15 plays." } }, "UTC");
  assert.deepEqual(row, { id: BASE_RUN.id, when: "2026-12-19 16:43", origin: "cli", question: "saved question 2",
                          status: "succeeded", result: "Wild Tides, 15 plays.", tone: "ok" });
});

test("a failed run shows its failure message, a rule failure its first violation", () => {
  const failed = historyRow({ ...BASE_RUN, status: "failed", failure: { message: "The model service did not answer." } }, "UTC");
  assert.equal(failed.result, "The model service did not answer.");
  assert.equal(failed.tone, "error");
  const ruled = historyRow({ ...BASE_RUN, status: "succeeded_rule_failed", answer: { headline: "A playlist." },
                             rule_check: { passed: false, violations: ["total 31:14 is outside 28-30 min"] } }, "UTC");
  assert.equal(ruled.result, "A playlist. (rule check failed: total 31:14 is outside 28-30 min)");
  assert.equal(ruled.tone, "error");
});

test("unfinished runs and ad hoc questions say so", () => {
  const running = historyRow({ ...BASE_RUN, status: "running", saved_question_id: null, origin: "web" }, "UTC");
  assert.equal(running.result, "still running");
  assert.equal(running.tone, "running");
  assert.equal(running.question, "one-off question");
  assert.equal(historyRow({ ...BASE_RUN, status: "needs_clarification" }, "UTC").result, "waiting for an answer to the model's question");
});

test("a long headline is shortened in the list", () => {
  const row = historyRow({ ...BASE_RUN, status: "succeeded", answer: { headline: "x".repeat(500) } }, "UTC");
  assert.equal(row.result.length, SHORT_CHARS + 1);
});

// ------------------------------------------------------------ long text, safety

test("long results are cut, with the full text kept", () => {
  assert.equal(SHORT_CHARS, 200);
  const long = "x".repeat(450);
  const s = shorten(long);
  assert.equal(s.cut, true);
  assert.equal(s.short.length, SHORT_CHARS + 1);  // plus the ellipsis
  assert.equal(s.full, long);
  assert.deepEqual(shorten("short"), { short: "short", full: "short", cut: false });
});

test("the page never puts text on screen as HTML", () => {
  for (const file of ["app.js", "view.js"]) {
    const src = readFileSync(new URL(`../../app/static/${file}`, import.meta.url), "utf8");
    assert.doesNotMatch(src, /innerHTML|outerHTML|insertAdjacentHTML|document\.write/, file);
  }
});

// Found in the Phase 7 restart check (D59): the page stuck on "connection lost, reconnecting…".
test("a server event named error is not a lost connection", () => {
  // EventSource sends a server `event: error` to onerror too; only the browser's own error has no data.
  assert.equal(isLostConnection({ type: "error", data: '{"type": "interrupted_by_restart"}' }), false);
  assert.equal(isLostConnection({ type: "error" }), true);
});

test("reading the finished run is retried every second for 4 s, then less often, so a restart can't strand the page", () => {
  assert.deepEqual(READ_RETRY_MS, [1000, 1000, 1000, 1000, 2000, 4000, 8000]);
  assert.deepEqual([0, 3, 4, 6, 40].map(readRetryDelay), [1000, 1000, 2000, 8000, 8000]);
});

test("the dataset menu offers only datasets that can be asked about (D60)", () => {
  const list = [{ name: "music", title: "Listening history (bundled)", status: "ready" },
                { name: "gone", title: "gone", status: "missing" },
                { name: "pagila", title: "DVD rental (Pagila sample)", status: "ready" }];
  assert.deepEqual(datasetChoices(list), [
    { value: "music", label: "Listening history (bundled) (music)" },
    { value: "pagila", label: "DVD rental (Pagila sample) (pagila)" }]);
});
