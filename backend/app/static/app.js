// The web page: a chat thread over one dataset (D62). Each turn is a run; the running turn
// is followed live over SSE (GET /api/runs/{id}/events). Logic lives in view.js (tested
// with Node); this file only fetches and draws. Every piece of text goes on screen as text
// (textContent), never as HTML: headlines, SQL and sample values come from the model and
// the data, so they're treated as untrusted.
import { RETRY_DELAYS_MS, shouldRetry, newTrace, applyEvent, answerView, shorten,
         readRetryDelay, isLostConnection, datasetChoices, parseHash, composerState, savePrefill, ruleNote,
         conversationRow, turnLabel, traceOpen, sendsOnKey, sendError } from "./view.js";

const $ = (id) => document.getElementById(id);
const EVENT_TYPES = ["status", "model_note", "tool_call_started", "tool_call_finished", "waiting_for_model",
  "model_retry", "error", "rule_check", "clarification_requested", "clarification_answered", "model_call_started", "model_call_finished", "end"];
const FINISHED = new Set(["succeeded", "succeeded_rule_failed", "failed"]);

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

class SendFailed extends Error {
  constructor(status, body) {
    const e = sendError(status, body);
    super(e.message);
    this.reload = e.reload;
  }
}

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
      if (!res.ok) throw new SendFailed(res.status, data);
      return data;
    }
    await sleep(RETRY_DELAYS_MS[attempt]);
  }
}

// ------------------------------------------------------------ state

let conversation = null;          // {id, dataset, title, runs: [run + events]}, or null for a new chat
const traces = new Map();         // run id -> trace built from its events
const turnNodes = new Map();      // run id -> {node, status}: finished turns are drawn once
let source = null;                // the live stream of the running turn
let sending = false;

function showError(message) {
  $("send-error").textContent = message || "";
  $("send-error").hidden = !message;
}

// ------------------------------------------------------------ opening a conversation

function newChat() {
  stopFollowing();
  conversation = null;
  traces.clear();
  turnNodes.clear();
  if (location.hash) history.replaceState(null, "", location.pathname);
  showError("");
  render();
  $("question").focus();
}

async function openConversation(id, { focusRun = null } = {}) {
  let res = null;
  for (let attempt = 0; ; attempt++) {
    try { res = await fetch(`/api/conversations/${id}`); } catch { res = null; }
    if (res && res.status < 500) break;  // keep trying through a restart (D59)
    $("thread-meta").textContent = "The backend is restarting, loading the conversation…";
    await sleep(readRetryDelay(attempt));
  }
  if (!res.ok) {
    newChat();
    showError(`No conversation with id ${id}.`);
    return;
  }
  const data = await res.json();
  if (!conversation || conversation.id !== data.id) { traces.clear(); turnNodes.clear(); stopFollowing(); }
  conversation = data;
  for (const run of data.runs) {
    traces.set(run.id, (run.events || []).reduce(
      (t, e) => applyEvent(t, { id: String(e.seq), type: e.type, data: e.payload }), newTrace()));
  }
  if (location.hash !== `#c=${id}`) history.replaceState(null, "", `#c=${id}`);
  render();
  const last = data.runs[data.runs.length - 1];
  if (last && !FINISHED.has(last.status) && last.status !== "needs_clarification") follow(last.id);
  if (focusRun) {
    const node = turnNodes.get(focusRun);
    if (node) { node.node.classList.add("focus"); node.node.scrollIntoView({ block: "start" }); }
  }
}

/** Older `#run=` links (and the CLI's) open the run's conversation at that turn. */
async function openRun(runId) {
  const res = await fetch(`/api/runs/${runId}`).catch(() => null);
  if (!res || !res.ok) { newChat(); showError(`No run with id ${runId}.`); return; }
  const run = await res.json();
  await openConversation(run.conversation_id, { focusRun: run.id });
}

// ------------------------------------------------------------ sending

async function send(url, body) {
  if (sending) return;
  sending = true;
  showError("");
  render();
  try {
    const run = await postRun(url, body);
    $("question").value = "";
    await openConversation(run.conversation_id);
    // As in other chat apps, the new turn comes into view.
    const sent = turnNodes.get(run.id);
    if (sent) sent.node.scrollIntoView({ block: "start", behavior: "smooth" });
    loadHistory().catch(() => {});
  } catch (e) {
    showError(e.message);
    if (e.reload && conversation) await openConversation(conversation.id);
  } finally {
    sending = false;
    render();
  }
}

$("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("question").value.trim();
  if (!text || !composerState(conversation, { sending }).canSend) return;
  const body = conversation ? { question: text, conversation_id: conversation.id, origin: "web" }
                            : { question: text, dataset: $("dataset").value, origin: "web" };
  send("/api/runs", body);
});

$("question").addEventListener("keydown", (e) => {
  if (sendsOnKey(e)) { e.preventDefault(); $("composer").requestSubmit(); }
});

$("new-chat").addEventListener("click", newChat);

// Saving takes no Idempotency-Key (D53): the button stays disabled while a save is in
// flight, and a rare duplicate saved question is harmless.
async function saveQuestion(text, dataset) {
  const res = await fetch("/api/questions", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, dataset }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.message || `Could not save the question (HTTP ${res.status}).`);
  await loadSaved();
}

// On a new chat, Save keeps the question as typed, before or instead of running it.
$("save").addEventListener("click", async () => {
  const text = $("question").value.trim();
  if (!text) { $("question").focus(); return; }
  $("save").disabled = true;
  try { await saveQuestion(text, $("dataset").value); showError(""); }
  catch (e) { showError(e.message); }
  finally { $("save").disabled = false; }
});

// ------------------------------------------------------------ following the running turn

function stopFollowing() {
  if (source) { source.close(); source = null; }
}

function follow(runId) {
  stopFollowing();
  traces.set(runId, newTrace());  // the stream replays the run's events from the start
  drawLiveTurn(runId);
  source = new EventSource(`/api/runs/${runId}/events`);
  for (const type of EVENT_TYPES) {
    source.addEventListener(type, async (e) => {
      if (type === "end") {
        stopFollowing();
        if (conversation) await openConversation(conversation.id);
        loadSaved().catch(() => {});
        loadHistory().catch(() => {});
        return;
      }
      traces.set(runId, applyEvent(traces.get(runId), { id: e.lastEventId || undefined, type, data: JSON.parse(e.data) }));
      drawLiveTurn(runId);
    });
  }
  source.onerror = (e) => {
    if (!isLostConnection(e)) return;  // the run's own `error` event, handled above (D59)
    const node = turnNodes.get(runId);
    if (node && source) node.node.querySelector(".turn-status").textContent = "Connection lost, reconnecting…";
  };
}

/** Redraw only the running turn's status line and trace: the rest of the thread, and
 *  anything typed into it, stays as it is. */
function drawLiveTurn(runId) {
  const node = turnNodes.get(runId);
  if (!node) return;
  const t = traces.get(runId);
  node.node.querySelector(".turn-status").textContent = `Status: ${t.status ?? "queued"} · following live`;
  node.node.querySelector(".trace").replaceChildren(...traceRows(t));
  const steps = node.node.querySelector(".trace-count");
  if (steps) steps.textContent = traceSummary(t);
}

// ------------------------------------------------------------ drawing

function render() {
  const state = composerState(conversation, { sending });
  $("thread-title").textContent = conversation ? conversation.title : "New chat";
  $("thread-meta").textContent = conversation
    ? `${conversation.dataset} · ${conversation.runs.length} turn${conversation.runs.length === 1 ? "" : "s"}`
    : "Pick a dataset and ask a question. Follow-up questions continue the same chat.";
  $("dataset-label").hidden = !state.newChat;
  $("save").hidden = !state.newChat;
  $("question").placeholder = state.newChat ? "How many tracks does each artist have?" : "Ask a follow-up question…";
  $("send").disabled = !state.canSend;
  $("composer-note").textContent = state.reason || (state.newChat ? "" : "Enter sends · Shift+Enter for a new line");
  $("empty").hidden = Boolean(conversation);

  const runs = conversation ? conversation.runs : [];
  const keep = new Set(runs.map((r) => r.id));
  for (const id of [...turnNodes.keys()]) if (!keep.has(id)) turnNodes.delete(id);
  $("turns").replaceChildren(...runs.map((run) => {
    const cached = turnNodes.get(run.id);
    if (cached && cached.status === run.status && FINISHED.has(run.status)) return cached.node;
    const node = drawTurn(run);
    turnNodes.set(run.id, { node, status: run.status });
    return node;
  }));
}

function traceSummary(t) {
  const tools = t.rows.filter((r) => r.kind === "tool").length;
  return `${tools} tool call${tools === 1 ? "" : "s"}`;
}

function drawTurn(run) {
  const t = traces.get(run.id) || newTrace();
  const tokens = run.tokens || {};
  const finished = FINISHED.has(run.status);
  const status = finished
    ? `Status: ${run.status} · ${run.model_calls} model call${run.model_calls === 1 ? "" : "s"}` +
      (tokens.prompt !== undefined ? ` · ${tokens.prompt} prompt + ${tokens.completion} completion tokens (${tokens.cached ?? 0} cached)` : "")
    : `Status: ${run.status}`;
  const answer = el("div", { class: "answer", "aria-live": "polite" });
  if (finished || run.status === "needs_clarification") drawAnswer(answer, run, t);
  const note = ruleNote(conversation, run);
  const trace = el("details", { class: "trace-box", open: traceOpen(run) },
    el("summary", {}, "Trace · ", el("span", { class: "trace-count" }, traceSummary(t))),
    el("ol", { class: "trace" }, traceRows(t)));
  return el("article", { class: `turn state-${run.status}`, id: `turn-${run.id}` },
    el("p", { class: "meta" }, turnLabel(run)),
    el("p", { class: "you" }, run.question),
    answer,
    note ? el("p", { class: "meta rule-note" }, note) : null,
    el("p", { class: "meta turn-status" }, status),
    trace,
    finished ? drawSave(run) : null);
}

/** Save a turn's question. A follow-up starts from the standalone version the model wrote,
 *  for you to edit before saving. */
function drawSave(run) {
  const open = el("button", { type: "button", class: "secondary small" }, "Save question");
  const box = el("div", { class: "save-box" });
  open.addEventListener("click", () => {
    const text = el("textarea", { rows: "2", maxlength: "2000", "aria-label": "Question to save" });
    text.value = savePrefill(run);
    const error = el("p", { class: "bad", role: "alert" });
    error.hidden = true;
    const ok = el("button", { type: "submit" }, "Save");
    const cancel = el("button", { type: "button", class: "secondary" }, "Cancel");
    const form = el("form", {},
      el("p", { class: "meta" }, run.turn > 1 ? "Saved on its own, so it's written to make sense without this chat. Edit it if needed:"
                                              : "The question to save:"),
      text, el("div", { class: "buttons" }, ok, cancel), error);
    cancel.addEventListener("click", () => { box.replaceChildren(open); });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!text.value.trim()) { text.focus(); return; }
      ok.disabled = true;
      try {
        await saveQuestion(text.value.trim(), run.dataset);
        box.replaceChildren(el("p", { class: "meta ok" }, "Saved. It's in Saved questions, ready to run again."));
      } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
        ok.disabled = false;
      }
    });
    box.replaceChildren(form);
    text.focus();
  });
  box.append(open);
  return box;
}

async function drawAnswer(target, run, t) {
  let stored = [];
  if (run.status === "needs_clarification") {
    const datasets = await (await fetch("/api/datasets")).json().catch(() => []);
    stored = (datasets.find((d) => d.name === run.dataset) || {}).clarifications || [];
  }
  const v = answerView(run, t.clarification, stored);
  const parts = v.order.map((part) => {
    switch (part) {
      case "headline": return el("p", { class: "headline" }, v.headline);
      case "selections": return el("ol", { class: "selections" }, v.selections.map((s) =>
        el("li", {}, el("strong", {}, s.label || s.id), s.length ? el("span", { class: "length" }, ` · ${s.length}`) : null,
          s.reason ? el("span", { class: "reason" }, ` · ${s.reason}`) : null)));
      case "table": return el("div", { class: "table-wrap" }, el("table", {},
        el("thead", {}, el("tr", {}, v.table.headers.map((h) => el("th", {}, h)))),
        el("tbody", {}, v.table.rows.map((r) => el("tr", {}, r.map((c) => el("td", {}, c)))))));
      case "notes": return el("p", { class: "notes" }, v.notes);
      case "rule": return el("div", {},
        el("span", { class: `badge ${v.rule.passed ? "ok" : "bad"}` }, v.rule.passed ? "Rule check passed" : "Rule check failed"),
        v.rule.violations.length ? el("ul", {}, v.rule.violations.map((x) => el("li", { class: "bad" }, x))) : null,
        v.rule.evidence ? drawEvidence(v.rule.evidence) : null);
      case "failure": return el("div", {}, el("p", { class: "bad" }, v.failure.message),
        v.failure.hasDetail ? el("p", { class: "meta" }, "The technical detail is in the trace below.") : null);
      case "clarification": return drawClarification(v.clarification, run.id);
      default: return null;
    }
  });
  target.replaceChildren(...parts.filter(Boolean));
}

/** The model's question about a column, with its options as buttons and a free-text box.
 *  The answer is stored for the dataset and the same run continues (T043). */
function drawClarification(c, runId) {
  const input = el("input", { type: "text", maxlength: "500", "aria-label": `What ${c.field || "the field"} means` });
  input.value = c.prefill;
  const error = el("p", { class: "bad", role: "alert" });
  error.hidden = true;
  async function answer(meaning) {
    if (!meaning.trim()) { input.focus(); return; }
    for (const b of form.querySelectorAll("button")) b.disabled = true;
    try {
      const res = await fetch(`/api/runs/${runId}/clarifications`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ field: c.field, meaning: meaning.trim() }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.message || `Could not send the answer (HTTP ${res.status}).`);
      if (conversation) await openConversation(conversation.id);  // the run is queued again: follow it
    } catch (e) {
      error.textContent = e.message;
      error.hidden = false;
      for (const b of form.querySelectorAll("button")) b.disabled = false;
    }
  }
  const options = c.options.map((o) => {
    const b = el("button", { type: "button", class: "secondary" }, o);
    b.addEventListener("click", () => answer(o));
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
  form.addEventListener("submit", (e) => { e.preventDefault(); answer(input.value); });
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

function traceRows(t) {
  const thinking = t.thinking ? [el("li", { class: "wait" }, `The model is thinking (step ${t.thinking.step})…`)] : [];
  return [...t.rows.map((r) => {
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
  }), ...thinking];
}

// ------------------------------------------------------------ the side lists

async function loadHistory() {
  const { conversations } = await (await fetch("/api/conversations?limit=50")).json();
  $("history").replaceChildren(...conversations.map((c) => {
    const r = conversationRow(c);
    return el("li", { class: `state-${r.tone}` },
      el("a", { href: `#c=${r.id}` }, r.title),
      el("span", { class: "meta-line" }, `${r.when} · ${r.turns} · ${r.dataset} · last from ${r.origin} · `, el("strong", {}, r.status)),
      el("span", { class: "result" }, r.result));
  }));
}

async function loadDatasets() {
  const list = await (await fetch("/api/datasets")).json();
  $("dataset").replaceChildren(...datasetChoices(list).map((c) => el("option", { value: c.value }, c.label)));
}

async function loadSaved() {
  const { questions } = await (await fetch("/api/questions")).json();
  $("saved").replaceChildren(...questions.map((q) => {
    const last = q.latest_run;
    const button = el("button", { type: "button" }, "Run");
    // Running a saved question starts a new chat, as the command line does.
    button.addEventListener("click", () => send(`/api/questions/${q.id}/runs`, { origin: "web" }));
    const lastLine = last ? el("p", { class: "last" }, "Last run: ",
      el("a", { href: `#run=${last.id}` }, `${last.status}`), last.headline ? ` · ${last.headline}` : "") : null;
    return el("li", {}, el("p", { class: "text" }, q.text), q.rule ? el("p", { class: "last" }, "Has a rule the app checks itself.") : null,
              button, lastLine);
  }));
}

// ------------------------------------------------------------ start

function fromHash() {
  const target = parseHash(location.hash);
  if (!target) { if (conversation) newChat(); else render(); return; }
  if (target.kind === "conversation") openConversation(target.id);
  else openRun(target.id);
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
