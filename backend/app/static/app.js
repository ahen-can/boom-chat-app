// The web page: asks, then follows the run live over SSE (GET /api/runs/{id}/events).
// Logic lives in view.js (tested with Node); this file only fetches and draws. Every
// piece of text goes on screen as text (textContent), never as HTML: headlines, SQL and
// sample values come from the model and the data, so they're treated as untrusted.
import { RETRY_DELAYS_MS, shouldRetry, newTrace, applyEvent, answerView, shorten, historyRow,
         readRetryDelay, isLostConnection, datasetChoices } from "./view.js";

const $ = (id) => document.getElementById(id);
const EVENT_TYPES = ["status", "model_note", "tool_call_started", "tool_call_finished", "waiting_for_model",
  "model_retry", "error", "rule_check", "clarification_requested", "clarification_answered", "model_call_started", "model_call_finished", "end"];

/** Build an element. Children that are strings become text nodes. */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) node.append(c);
  return node;
}

/** A fresh Idempotency-Key. randomUUID exists only on secure pages (https or localhost);
 *  opened over the local network by IP it doesn't, so fall back to getRandomValues. */
function newKey() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** POST with one key per click; on a network error or 5xx, resend with the SAME key, so
 *  the backend can't start the run twice (it answers 200 with the run it already has). */
async function postRun(url, body) {
  const key = newKey();
  for (let attempt = 0; ; attempt++) {
    let res = null;
    try {
      res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": key },
                               body: JSON.stringify(body) });
    } catch {
      res = null;
    }
    const retry = shouldRetry(res ? { status: res.status } : { networkError: true });
    if (!retry || attempt >= RETRY_DELAYS_MS.length) {
      if (!res) throw new Error("The backend could not be reached. Check that it's running (docker compose ps).");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.message || (data.detail ? JSON.stringify(data.detail) : `HTTP ${res.status}`));
      return data;
    }
    await sleep(RETRY_DELAYS_MS[attempt]);
  }
}

// ------------------------------------------------------------ asking

let busy = false;
function setBusy(on) {
  busy = on;
  for (const b of document.querySelectorAll("button")) b.disabled = on;
}

async function ask(url, body) {
  if (busy) return;
  setBusy(true);
  $("ask-error").hidden = true;
  try {
    const run = await postRun(url, body);
    follow(run.id);
    // On a narrow screen the answer is below the form: bring it into view.
    if (window.matchMedia("(max-width: 52rem)").matches) $("result").scrollIntoView({ behavior: "smooth" });
  } catch (e) {
    $("ask-error").textContent = e.message;
    $("ask-error").hidden = false;
  } finally {
    setBusy(false);
  }
}

// Saving takes no Idempotency-Key (D53): the button stays disabled while a save is in
// flight, and a rare duplicate saved question is harmless.
$("save").addEventListener("click", async () => {
  if (busy || !$("ask-form").reportValidity()) return;
  setBusy(true);
  $("ask-error").hidden = true;
  try {
    const res = await fetch("/api/questions", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: $("question").value.trim(), dataset: $("dataset").value }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.message || `Could not save the question (HTTP ${res.status}).`);
    await loadSaved();
  } catch (e) {
    $("ask-error").textContent = e.message;
    $("ask-error").hidden = false;
  } finally {
    setBusy(false);
  }
});

async function loadHistory() {
  const { runs } = await (await fetch("/api/runs?limit=50")).json();
  $("history").replaceChildren(...runs.map((run) => {
    const r = historyRow(run);
    return el("li", { class: `state-${r.tone}` },
      el("a", { href: `#run=${r.id}` }, r.when), ` · ${r.origin} · ${r.question} · `,
      el("strong", {}, r.status), el("span", { class: "result" }, r.result));
  }));
}

$("ask-form").addEventListener("submit", (e) => {
  e.preventDefault();
  ask("/api/runs", { question: $("question").value.trim(), dataset: $("dataset").value, origin: "web" });
});

async function loadDatasets() {
  const list = await (await fetch("/api/datasets")).json();
  $("dataset").replaceChildren(...datasetChoices(list).map((c) => el("option", { value: c.value }, c.label)));
}

async function loadSaved() {
  const { questions } = await (await fetch("/api/questions")).json();
  $("saved").replaceChildren(...questions.map((q) => {
    const last = q.latest_run;
    const button = el("button", { type: "button" }, "Run");
    button.disabled = busy;
    button.addEventListener("click", () => ask(`/api/questions/${q.id}/runs`, { origin: "web" }));
    const lastLine = last ? el("p", { class: "last" }, "Last run: ",
      el("a", { href: `#run=${last.id}` }, `${last.status}`), last.headline ? ` · ${last.headline}` : "") : null;
    return el("li", {}, el("p", { class: "text" }, q.text), q.rule ? el("p", { class: "last" }, "Has a rule the app checks itself.") : null,
              button, lastLine);
  }));
}

// ------------------------------------------------------------ following a run

let source = null;
let trace = newTrace();

function follow(runId) {
  if (source) source.close();
  if (location.hash !== `#run=${runId}`) history.replaceState(null, "", `#run=${runId}`);
  trace = newTrace();
  $("result").hidden = false;
  $("answer").replaceChildren();
  drawTrace();
  showRun(runId);  // the question and status line
  source = new EventSource(`/api/runs/${runId}/events`);
  for (const type of EVENT_TYPES) {
    source.addEventListener(type, (e) => {
      if (type === "end") {
        source.close();
        source = null;
        showRun(runId, true);
        loadSaved();
        loadHistory();
        return;
      }
      trace = applyEvent(trace, { id: e.lastEventId || undefined, type, data: JSON.parse(e.data) });
      drawTrace();
      $("run-meta").textContent = `Status: ${trace.status ?? "queued"} · following live`;
    });
  }
  source.onerror = (e) => {
    if (!isLostConnection(e)) return;  // the run's own `error` event, handled above (D59)
    if (source) $("run-meta").textContent = `Status: ${trace.status ?? "queued"} · connection lost, reconnecting…`;
  };
}

async function showRun(runId, finished = false) {
  let res = null;
  for (let attempt = 0; ; attempt++) {
    try { res = await fetch(`/api/runs/${runId}`); } catch { res = null; }
    // A finished run must be drawn, so keep trying through a restart (D59).
    if (!finished || (res && res.status < 500)) break;
    $("run-meta").textContent = "Run finished · the backend is restarting, loading the result…";
    await sleep(readRetryDelay(attempt));
  }
  if (!res) {
    $("run-meta").textContent = "The backend could not be reached. Check that it's running (docker compose ps).";
    return;
  }
  if (!res.ok) {
    $("run-meta").textContent = `No run with id ${runId}.`;
    return;
  }
  const run = await res.json();
  $("run-question").textContent = `${run.question} (${run.dataset}, from ${run.origin})`;
  if (!finished) return;
  const t = run.tokens || {};
  $("run-meta").textContent = `Status: ${run.status} · ${run.model_calls} model call${run.model_calls === 1 ? "" : "s"}` +
    (t.prompt !== undefined ? ` · ${t.prompt} prompt + ${t.completion} completion tokens (${t.cached ?? 0} cached)` : "");
  let stored = [];
  if (run.status === "needs_clarification") {
    const datasets = await (await fetch("/api/datasets")).json().catch(() => []);
    stored = (datasets.find((d) => d.name === run.dataset) || {}).clarifications || [];
  }
  drawAnswer(answerView(run, trace.clarification, stored), runId);
}

function drawAnswer(v, runId) {
  const parts = v.order.map((part) => {
    switch (part) {
      case "headline": return el("p", { class: "headline" }, v.headline);
      case "selections": return el("ol", { class: "selections" }, v.selections.map((s) =>
        el("li", {}, el("strong", {}, s.label || s.id), s.length ? el("span", { class: "length" }, ` · ${s.length}`) : null,
          s.reason ? el("span", { class: "reason" }, ` · ${s.reason}`) : null)));
      case "table": return el("table", {},
        el("thead", {}, el("tr", {}, v.table.headers.map((h) => el("th", {}, h)))),
        el("tbody", {}, v.table.rows.map((r) => el("tr", {}, r.map((c) => el("td", {}, c))))));
      case "notes": return el("p", {}, v.notes);
      case "rule": return el("div", {},
        el("span", { class: `badge ${v.rule.passed ? "ok" : "bad"}` }, v.rule.passed ? "Rule check passed" : "Rule check failed"),
        v.rule.violations.length ? el("ul", {}, v.rule.violations.map((x) => el("li", { class: "bad" }, x))) : null,
        v.rule.evidence ? drawEvidence(v.rule.evidence) : null);
      case "failure": return el("div", {}, el("p", { class: "bad" }, v.failure.message),
        v.failure.hasDetail ? el("p", { class: "meta" }, "The technical detail is in the trace below.") : null);
      case "clarification": return drawClarification(v.clarification, runId);
      default: return null;
    }
  });
  $("answer").replaceChildren(...parts.filter(Boolean));
}

/** The model's question about a column, with its options as buttons and a free-text box.
 *  The answer is stored for the dataset and the same run continues (T043). */
function drawClarification(c, runId) {
  const input = el("input", { type: "text", maxlength: "500", "aria-label": `What ${c.field || "the field"} means` });
  input.value = c.prefill;
  const error = el("p", { class: "bad", role: "alert" });
  error.hidden = true;
  async function send(meaning) {
    if (!meaning.trim()) { input.focus(); return; }
    for (const b of form.querySelectorAll("button")) b.disabled = true;
    try {
      const res = await fetch(`/api/runs/${runId}/clarifications`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ field: c.field, meaning: meaning.trim() }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.message || `Could not send the answer (HTTP ${res.status}).`);
      follow(runId);  // replays the trace so far, then continues live
    } catch (e) {
      error.textContent = e.message;
      error.hidden = false;
      for (const b of form.querySelectorAll("button")) b.disabled = false;
    }
  }
  const options = c.options.map((o) => {
    const b = el("button", { type: "button", class: "secondary" }, o);
    b.addEventListener("click", () => send(o));
    return b;
  });
  const form = el("form", { class: "clarify" },
    el("p", { class: "meta" }, "The model needs an answer before it continues:"),
    el("p", { class: "headline" }, c.question),
    c.field ? el("p", { class: "meta" }, `About the column ${c.field}.` + (c.why ? ` ${c.why}` : "")) : null,
    options.length ? el("div", { class: "buttons" }, options) : null,
    el("label", {}, "Or in your own words", input),
    el("div", { class: "buttons" }, el("button", { type: "submit" }, "Answer and continue")),
    el("p", { class: "meta" }, "Your answer is remembered for this dataset, so later runs won't ask again."),
    error);
  form.addEventListener("submit", (e) => { e.preventDefault(); send(input.value); });
  return form;
}

/** What the check measured, so a reader can verify it rather than trust it. */
function drawEvidence(e) {
  return el("div", { class: "evidence" },
    el("p", { class: "meta" }, "What the app checked, with its own queries:"),
    el("ul", {}, [e.total, e.listener, e.window].filter(Boolean).map((x) => el("li", {}, x)),
       el("li", {}, `Columns the model chose: ${e.columns.join(", ")}`)),
    e.queries.length ? el("details", {}, el("summary", {}, `The ${e.queries.length} queries it ran`),
      e.queries.map((q) => el("pre", {}, el("code", {}, q)))) : null);
}

function drawTrace() {
  const thinking = trace.thinking ? [el("li", { class: "wait" }, `The model is thinking (step ${trace.thinking.step})…`)] : [];
  $("trace").replaceChildren(...trace.rows.map((r) => {
    if (r.kind !== "tool") return el("li", { class: r.kind }, r.text);
    const icon = { running: "…", ok: "✓", error: "✗" }[r.state];
    const inputs = Object.keys(r.inputs).length ? JSON.stringify(r.inputs) : null;
    const result = r.result !== null ? shorten(r.result) : null;
    return el("li", { class: `tool state-${r.state}` },
      el("div", { class: "head" }, `Step ${r.step} · ${r.tool} `, el("span", { class: r.state === "error" ? "bad" : r.state === "ok" ? "ok" : "wait" }, icon)),
      inputs ? el("div", { class: "inputs" }, inputs) : null,
      r.sql ? el("pre", {}, el("code", {}, r.sql)) : null,
      result ? el("div", { class: r.state === "error" ? "bad" : "" }, result.short) : null,
      result && result.cut ? el("details", {}, el("summary", {}, "Full result"), el("pre", {}, result.full)) : null);
  }), ...thinking);
}

// ------------------------------------------------------------ start

function fromHash() {
  const m = location.hash.match(/^#run=([0-9a-f-]{36})$/);
  if (m) follow(m[1]);
}
window.addEventListener("hashchange", fromHash);

fetch("/api/status").then((r) => r.json()).then((s) => {
  $("health").textContent = s.status;
  $("health").className = s.status === "ok" ? "ok" : "bad";
  $("model").textContent = s.model.id;  // shows "scripted demo (no real model)" in the demo
  $("via").textContent = s.model.provider === "sarvam" ? " via Sarvam" : "";
}).catch(() => { $("health").textContent = "unreachable"; $("health").className = "bad"; });

loadDatasets().catch(() => {});
loadSaved().catch(() => {});
loadHistory().catch(() => {});
// Runs started from the command line show up when you come back to the tab.
window.addEventListener("focus", () => { loadSaved().catch(() => {}); loadHistory().catch(() => {}); });
fromHash();
