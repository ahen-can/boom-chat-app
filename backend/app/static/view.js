// The page's logic as plain functions, with no DOM, so Node can test it
// (backend/tests/js/view.test.mjs). app.js draws what these return.

// Retrying a POST is safe because it resends the same Idempotency-Key: the backend
// answers 200 with the run it already made. 3 tries, giving up within about 4 s
// (provisional, D48: no source beyond "a short network blip").
export const RETRY_DELAYS_MS = [500, 1000, 2000];

// Results longer than this are cut in the trace, with the full text one click away
// (provisional, D48: layout only).
export const SHORT_CHARS = 200;

// Reading a run is a GET, so repeating it is always safe. After `end` the page reads the
// finished run once; if the backend is restarting at that moment (2 to 5 s, D59) the read
// fails, so it tries again once a second for 4 s, which covers the restarts measured (1.9 to
// 2.4 s for `docker compose restart`, up to about 5 s before requests are served); then it
// slows down, and 8 s apart a page left open costs one request per 8 s.
export const READ_RETRY_MS = [1000, 1000, 1000, 1000, 2000, 4000, 8000];
export const readRetryDelay = (attempt) => READ_RETRY_MS[Math.min(attempt, READ_RETRY_MS.length - 1)];

// EventSource delivers a server message named `error` (a run's failure) to onerror as well.
// Only the browser's own connection error carries no data.
export const isLostConnection = (e) => e.data === undefined;

// The dataset menu: only datasets the MCP server still lists (`missing` ones stay in the
// history but can't be asked about, D60).
export const datasetChoices = (list) =>
  list.filter((d) => d.status === "ready").map((d) => ({ value: d.name, label: `${d.title} (${d.name})` }));

/** Retry only what may succeed with the same request: no answer at all, or a 5xx. */
export function shouldRetry({ networkError = false, status = 0 } = {}) {
  return networkError || status >= 500;
}

export function newTrace() {
  return { lastId: 0, status: null, rows: [], ruleCheck: null, clarification: null, thinking: null };
}

const ERROR_KINDS = {
  raw_tool_text: "the model wrote its tool call as text",
  cut_off: "the reply was cut off",
  no_tool_call: "the model replied without calling a tool",
  invalid_answer: "the answer didn't match the format",
  too_many_tool_calls: "too many tool calls in one reply",
};

/** Apply one stream message ({id, type, data}) and return the new trace. Pure: the
 *  trace passed in is not changed. Messages already applied (by id) are ignored. */
export function applyEvent(trace, { id, type, data }) {
  const seq = Number(id);
  if (id !== undefined && seq <= trace.lastId) return trace;
  const t = { ...trace, rows: [...trace.rows], lastId: id !== undefined ? seq : trace.lastId };
  const d = data || {};
  switch (type) {
    case "status":
      t.status = d.status;
      if (d.status !== "running") t.thinking = null;
      break;
    case "model_call_started":
      t.thinking = { step: d.step };
      break;
    case "model_call_finished":
      t.thinking = null;
      break;
    case "model_note":
      if (d.text) t.rows.push({ kind: "note", step: d.step, text: d.text });
      break;
    case "tool_call_started": {
      const { sql = null, ...inputs } = d.arguments || {};
      t.rows.push({ kind: "tool", step: d.step, tool: d.tool, sql, inputs, state: "running", result: null });
      break;
    }
    case "tool_call_finished": {
      // Calls in one reply run one after another, so this finishes the latest running
      // row for the same step and tool.
      for (let i = t.rows.length - 1; i >= 0; i--) {
        const r = t.rows[i];
        if (r.kind === "tool" && r.state === "running" && r.step === d.step && r.tool === d.tool) {
          t.rows[i] = { ...r, state: d.ok ? "ok" : "error", result: d.ok ? d.summary ?? "" : d.error ?? "" };
          break;
        }
      }
      break;
    }
    case "waiting_for_model":
      t.rows.push({ kind: "wait", text: `Waiting for a model slot (${d.in_flight} of ${d.limit} in use).` });
      break;
    case "model_retry":
      t.rows.push({ kind: "retry", text: `Model call failed (${d.error}); retry ${d.attempt} in ${d.wait_seconds} s.` });
      break;
    case "error":
      if (d.kind) {  // a broken reply inside the loop
        const what = ERROR_KINDS[d.kind] || d.kind;
        t.rows.push({ kind: "error", text: `Step ${d.step}: ${what} (${d.kind}). ` +
          (d.retrying ? "Sent it back and asked the model to try again." : "Not retried.") +
          (d.detail ? ` ${d.detail}` : "") });
      } else {        // the run failed
        t.rows.push({ kind: "error", text: d.message + (d.detail ? ` (${d.detail})` : "") });
      }
      break;
    case "rule_check":
      t.ruleCheck = { passed: d.passed, violations: d.violations || [] };
      break;
    case "clarification_requested":
      t.clarification = d;
      t.rows.push({ kind: "ask", text: `The model asks about ${d.field}: ${d.question}` });
      break;
    case "clarification_answered":
      t.clarification = null;
      t.rows.push({ kind: "answered", text: `You answered: ${d.field} means ${d.meaning}. The run continues.` });
      break;
    default:  // other types add nothing to the trace
      break;
  }
  return t;
}

/** What the answer panel shows, in order: the headline first (brief: "Lead with the
 *  answer"), then the selections or the table, then notes, then the rule check. */
export function answerView(run, clarification = null, stored = []) {
  const v = { order: [] };
  if (run.status === "failed") {
    const f = run.failure || {};
    // The catalogue message is the result; status codes and request ids stay in the trace (T046).
    v.failure = { type: f.type, message: f.message || "The run failed.", hasDetail: Boolean(f.detail) };
    v.order.push("failure");
    return v;
  }
  if (run.status === "needs_clarification") {
    const q = clarification || { question: "The model asked a question about the data." };
    // An answer already stored for this field (another run asked first) is filled in: one click (D54).
    const known = (stored || []).find((c) => c.field === q.field);
    v.clarification = { field: q.field ?? null, question: q.question, options: Array.isArray(q.options) ? q.options : [],
                        why: q.why ?? null, prefill: known ? known.meaning : "" };
    v.order.push("clarification");
    return v;
  }
  const a = run.answer;
  if (!a) return v;
  v.headline = a.headline;
  v.order.push("headline");
  const data = (run.rule_check && run.rule_check.data) || {};
  const mapping = a.field_mapping || {};
  if (a.selections && a.selections.length) {
    // Each song's length as the rule check measured it in the database, never the
    // model's own `values` (the model picks its own keys and could be wrong).
    const measured = new Map((data.items || []).map((it) => [String(it.track), it.duration]));
    v.selections = a.selections.map(({ id, label, reason }) => {
      const raw = measured.get(String(id));
      return { id: String(id), label, reason, length: raw === undefined || raw === null ? null : minSec(toSeconds(raw, mapping.duration_unit)) };
    });
    v.order.push("selections");
  }
  if (a.table && a.table.columns && a.table.columns.length) {
    v.table = {
      headers: a.table.columns.map((c) => (c.unit ? `${c.label} (${c.unit})` : c.label)),
      rows: (a.table.rows || []).map((row) => row.map((cell) => (cell === null ? "" : String(cell)))),
    };
    v.order.push("table");
  }
  if (a.notes) {
    v.notes = a.notes;
    v.order.push("notes");
  }
  if (run.rule_check) {
    v.rule = { passed: run.rule_check.passed, violations: run.rule_check.violations || [], evidence: evidence(run, data, mapping) };
    v.order.push("rule");
  }
  return v;
}

const UNIT_SECONDS = { ms: 0.001, s: 1, sec: 1, seconds: 1, min: 60, minutes: 60 };

function toSeconds(value, unit = "ms") {
  return Number(value) * (UNIT_SECONDS[String(unit).toLowerCase()] ?? 0.001);
}

function minSec(seconds) {
  const s = Math.round(seconds);
  return `${Math.floor(s / 60)} min ${s % 60} s`;
}

/** What the rule check measured and which columns it used, so a reader can verify the
 *  check instead of trusting it: the column names came from the model (field_mapping),
 *  and a wrong choice (say logged_at for played_at) would show up here. */
function evidence(run, data, mapping) {
  if (data.total_ms === undefined || data.total_ms === null) return null;
  const rule = run.rule || {};
  const when = data.db_now ? new Date(data.db_now).toISOString().slice(0, 16).replace("T", " ") + " UTC" : null;
  const col = (table, column) => (table && column ? `${table}.${column}` : "?");
  return {
    total: `${minSec(data.total_ms / 1000)} (${Number(data.total_ms).toLocaleString("en-US")} ms), measured in the database`,
    listener: rule.listener !== undefined ? `${rule.listener} = listener id ${data.listener_id}` : null,
    window: rule.window_days && when ? `played in the ${rule.window_days} days before ${when} (the database's clock)` : null,
    columns: [`played: ${col(mapping.plays_table, mapping.played_at)}`,
              `length: ${col(mapping.tracks_table, mapping.duration)} (${mapping.duration_unit || "ms"})`,
              `artist: ${col(mapping.tracks_table, mapping.artist)}`],
    queries: data.queries || [],
  };
}

export function shorten(text, max = SHORT_CHARS) {
  const full = String(text ?? "");
  return full.length > max ? { short: full.slice(0, max) + "…", full, cut: true } : { short: full, full, cut: false };
}

const TONE = { succeeded: "ok", succeeded_rule_failed: "error", failed: "error" };

/** One line of the run history (T039): when, from where (web or cli), which question, the
 *  status, and the headline or a useful failure message. `timeZone` is for tests; the page
 *  shows the reader's local time. */
function localTime(iso, timeZone) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
    timeZone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(new Date(iso)).map((p) => [p.type, p.value]));
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
}

export function historyRow(run, timeZone = undefined) {
  const headline = run.answer && run.answer.headline;
  let result;
  if (run.status === "failed") result = (run.failure && run.failure.message) || "failed";
  else if (run.status === "needs_clarification") result = "waiting for an answer to the model's question";
  else if (!headline) result = "still running";
  else if (run.status === "succeeded_rule_failed") {
    const first = ((run.rule_check && run.rule_check.violations) || [])[0];
    result = first ? `${headline} (rule check failed: ${first})` : `${headline} (rule check failed)`;
  } else result = headline;
  return {
    id: run.id,
    when: localTime(run.created_at, timeZone),
    origin: run.origin,
    question: run.saved_question_id ? `saved question ${run.saved_question_id}` : "one-off question",
    status: run.status,
    result: shorten(result).short,
    tone: TONE[run.status] || "running",
  };
}

// ------------------------------------------------------------ the chat thread (D62)

const FINISHED = new Set(["succeeded", "succeeded_rule_failed", "failed"]);
const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const HASH = new RegExp(`^#(c|run)=(${UUID})$`);

/** `#c=<id>` opens a conversation; `#run=<id>` (older links, the CLI's links) opens the
 *  run's conversation at that turn. Anything else is a new chat. */
export function parseHash(hash) {
  const m = HASH.exec(hash || "");
  return m ? { kind: m[1] === "c" ? "conversation" : "run", id: m[2] } : null;
}

/** Whether the question box can send, and why not. The server refuses a new turn while
 *  the last one is unfinished (409); the page says so before anyone tries. */
export function composerState(conversation, { sending = false } = {}) {
  const runs = (conversation && conversation.runs) || [];
  const last = runs[runs.length - 1];
  const newChat = !conversation;
  if (sending) return { canSend: false, reason: "Sending…", newChat };
  if (!last || FINISHED.has(last.status)) return { canSend: true, reason: null, newChat };
  if (last.status === "needs_clarification") {
    return { canSend: false, reason: "Answer the model's question above to continue.", newChat };
  }
  return { canSend: false, reason: "Wait for this answer before asking the next question.", newChat };
}

/** Enter sends, as in other chat apps; Shift+Enter is a new line. While an input method
 *  is composing (Japanese, Chinese...), Enter confirms the characters, so it never sends. */
export const sendsOnKey = (e) => e.key === "Enter" && !e.shiftKey && !e.isComposing;

/** What to show when sending fails. A 409 means another tab (or a script) started a turn
 *  in this conversation first, so the page reloads the thread to show it. */
export function sendError(status, body = {}) {
  return { message: body.message || `Could not send the question (HTTP ${status}).`, reload: status === 409 };
}

/** The text the Save form starts with: for a follow-up, the standalone version the model
 *  wrote ("And last week?" means nothing saved on its own), for you to edit. */
export function savePrefill(run) {
  const standalone = run.answer && run.answer.standalone_question;
  if (run.turn > 1 && typeof standalone === "string" && standalone.trim()) return standalone.trim();
  return run.question;
}

/** Only a saved question's run is rule-checked (D62). Where the first turn had a rule,
 *  its follow-ups say they weren't checked, so nobody reads them as checked answers. */
export function ruleNote(conversation, run) {
  const first = conversation.runs[0];
  if (run.turn > 1 && first && first.rule) {
    return "Follow-up: not rule-checked. Only a saved question's run is checked against its rule.";
  }
  return null;
}

export const turnLabel = (run, timeZone = undefined) =>
  `Turn ${run.turn} · ${run.origin} · ${localTime(run.created_at, timeZone)}`;

export const traceOpen = (run) => !FINISHED.has(run.status);

/** One History line per conversation: when it last moved, its first question, how many
 *  turns, and how the last turn ended (its headline or failure, as for single runs). */
export function conversationRow(c, timeZone = undefined) {
  const last = historyRow(c.last_run, timeZone);
  return {
    id: c.id, when: localTime(c.last_activity, timeZone), title: shorten(c.title).short,
    turns: `${c.turns} turn${c.turns === 1 ? "" : "s"}`, dataset: c.dataset,
    origin: last.origin, status: last.status, result: last.result, tone: last.tone,
  };
}
