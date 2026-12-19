// The page's logic as plain functions, with no DOM, so Node can test it
// (backend/tests/js/view.test.mjs). app.js draws what these return.

// Retrying a POST is safe because it resends the same Idempotency-Key: the backend
// answers 200 with the run it already made. 3 tries, giving up within about 4 s
// (provisional, D48: no source beyond "a short network blip").
export const RETRY_DELAYS_MS = [500, 1000, 2000];

// Results longer than this are cut in the trace, with the full text one click away
// (provisional, D48: layout only).
export const SHORT_CHARS = 200;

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
      break;
    default:  // other types add nothing to the trace
      break;
  }
  return t;
}

/** What the answer panel shows, in order: the headline first (brief: "Lead with the
 *  answer"), then the selections or the table, then notes, then the rule check. */
export function answerView(run, clarification = null) {
  const v = { order: [] };
  if (run.status === "failed") {
    const f = run.failure || {};
    v.failure = { type: f.type, message: f.message || "The run failed.", detail: f.detail || null };
    v.order.push("failure");
    return v;
  }
  if (run.status === "needs_clarification") {
    v.clarification = clarification || { question: "The model asked a question about the data." };
    v.order.push("clarification");
    return v;
  }
  const a = run.answer;
  if (!a) return v;
  v.headline = a.headline;
  v.order.push("headline");
  if (a.selections && a.selections.length) {
    v.selections = a.selections.map(({ id, label, reason }) => ({ id: String(id), label, reason }));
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
    v.rule = { passed: run.rule_check.passed, violations: run.rule_check.violations || [] };
    v.order.push("rule");
  }
  return v;
}

export function shorten(text, max = SHORT_CHARS) {
  const full = String(text ?? "");
  return full.length > max ? { short: full.slice(0, max) + "…", full, cut: true } : { short: full, full, cut: false };
}
