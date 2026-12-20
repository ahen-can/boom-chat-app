"""The command-line client (contracts/cli.md): a thin HTTP client of the same backend as the
web page, so a CLI run uses the same queue, the same model-call limit and the same stored
trace, and shows up in the page's history.

  run-question <id> [--no-follow]   run a saved question and follow its trace live
  list-runs [--limit N] [--question ID]
  show-run <run-id>
  list-questions

Run inside the backend container: `docker compose exec backend run-question 1`. It talks to
API_URL (default http://localhost:8000), so it works while the page is closed.

run-question makes ONE Idempotency-Key and resends it on a lost connection or a 5xx, up to
5 tries: if the backend already made the run, it answers with that run, never a second one.
Following the trace, it resumes after a dropped stream with Last-Event-ID, so no line is
lost or printed twice. Exit codes: 0 succeeded, 2 rule check failed, 3 needs clarification,
1 failed or could not run.

The answer and rule-check wording matches the page's (app/static/view.js); both are tested.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, TextIO

import httpx

# 5 tries in all. Provisional (D53): the contract asks for 5; the waits double from 0.5 s,
# so the CLI gives up within about 8 s.
RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0)
EXIT = {"succeeded": 0, "succeeded_rule_failed": 2, "needs_clarification": 3, "failed": 1}
ERROR_KINDS = {
    "raw_tool_text": "the model wrote its tool call as text",
    "cut_off": "the reply was cut off",
    "no_tool_call": "the model replied without calling a tool",
    "invalid_answer": "the answer didn't match the format",
    "too_many_tool_calls": "too many tool calls in one reply",
}
UNIT_SECONDS = {"ms": 0.001, "s": 1, "sec": 1, "seconds": 1, "min": 60, "minutes": 60}

Sleep = Callable[[float], Awaitable[None]]


class Unreachable(Exception):
    """The backend didn't answer after every retry."""


# ------------------------------------------------------------------ formatting


def _short(text: Any, limit: int = 200) -> str:
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


def format_event(type_: str, d: dict[str, Any]) -> list[str]:
    """The lines one trace event prints as (none for bookkeeping events)."""
    if type_ == "status":
        return [f"  status: {d.get('status')}"]
    if type_ == "model_note":
        return [f"  model: {d['text']}"] if d.get("text") else []
    if type_ == "tool_call_started":
        args = dict(d.get("arguments") or {})
        sql = args.pop("sql", None)
        lines = [f"  step {d.get('step')}  {d.get('tool')}  {json.dumps(args)}" if args else
                 f"  step {d.get('step')}  {d.get('tool')}"]
        if sql:
            lines += [f"          {line}" for line in str(sql).splitlines()]
        return lines
    if type_ == "tool_call_finished":
        return [f"          ✓ {_short(d.get('summary', ''))}" if d.get("ok") else f"          ✗ {_short(d.get('error', ''))}"]
    if type_ == "waiting_for_model":
        return [f"  waiting for a model slot ({d.get('in_flight')} of {d.get('limit')} in use)"]
    if type_ == "model_retry":
        return [f"  model call failed ({d.get('error')}); retry {d.get('attempt')} in {d.get('wait_seconds')} s"]
    if type_ == "error":
        if d.get("kind"):
            what = ERROR_KINDS.get(d["kind"], d["kind"])
            then = "sent it back and asked the model to try again" if d.get("retrying") else "not retried"
            return [f"  step {d.get('step')}: {what} ({d['kind']}); {then}"]
        return [f"  failed: {d.get('message')}" + (f" ({d['detail']})" if d.get("detail") else "")]
    if type_ == "clarification_requested":
        return [f"  the model asks about {d.get('field')}: {d.get('question')}"]
    if type_ == "clarification_answered":
        return [f"  answered: {d.get('field')} means {d.get('meaning')}; continuing"]
    return []  # model_call_started, model_call_finished, rule_check (printed with the answer)


def _min_sec(seconds: float) -> str:
    s = round(seconds)
    return f"{s // 60} min {s % 60} s"


def format_answer(run: dict[str, Any], clarification: dict[str, Any] | None = None,
                  page_url: str = "http://localhost:8000") -> list[str]:
    """The result block: headline first, then selections or table, notes, rule check."""
    status = run.get("status")
    if status == "failed":
        f = run.get("failure") or {}
        # The catalogue message is the result; the technical detail was printed in the trace (T046).
        return [f"FAILED: {f.get('message', 'the run failed')}"]
    if status == "needs_clarification":
        q = clarification or {}
        lines = [f"Open the app and answer: {q.get('question', 'the model asked a question about the data')}"]
        if q.get("field"):
            lines.append(f"  about: {q['field']}")
        if q.get("options"):
            lines.append(f"  options: {', '.join(q['options'])}")
        return lines + [f"  answer it here: {page_url}/#run={run['id']}",
                        "  The answer is stored for the dataset, and the run continues from where it stopped."]
    a = run.get("answer") or {}
    if not a:
        return [f"status: {status}"]
    lines = ["", a.get("headline", "")]
    data = (run.get("rule_check") or {}).get("data") or {}
    mapping = a.get("field_mapping") or {}
    unit = UNIT_SECONDS.get(str(mapping.get("duration_unit", "ms")).lower(), 0.001)
    measured = {str(it.get("track")): it.get("duration") for it in data.get("items") or []}
    for i, s in enumerate(a.get("selections") or [], 1):
        raw = measured.get(str(s.get("id")))
        length = f" · {_min_sec(float(raw) * unit)}" if raw is not None else ""
        reason = f" · {s['reason']}" if s.get("reason") else ""
        lines.append(f"  {i}. {s.get('label') or s.get('id')}{length}{reason}")
    table = a.get("table") or {}
    if table.get("columns"):
        headers = [f"{c['label']} ({c['unit']})" if c.get("unit") else c["label"] for c in table["columns"]]
        rows = [["" if c is None else str(c) for c in r] for r in table.get("rows") or []]
        widths = [max(len(h), *(len(r[i]) for r in rows if i < len(r))) if rows else len(h) for i, h in enumerate(headers)]
        lines.append("  " + "  ".join(h.ljust(w) for h, w in zip(headers, widths)))
        lines += ["  " + "  ".join(c.ljust(w) for c, w in zip(r, widths)) for r in rows]
    if a.get("notes"):
        lines.append(f"  notes: {a['notes']}")
    check = run.get("rule_check")
    if check:
        lines.append("rule check: passed" if check.get("passed") else "rule check: FAILED")
        lines += [f"  - {v}" for v in check.get("violations") or []]
        if data.get("total_ms") is not None:
            rule = run.get("rule") or {}
            lines.append(f"  checked: {_min_sec(data['total_ms'] / 1000)} ({data['total_ms']:,} ms), measured in the database")
            if rule.get("listener") is not None:
                lines.append(f"  checked: {rule['listener']} = listener id {data.get('listener_id')}")
            col = lambda t, c: f"{t}.{c}" if t and c else "?"
            lines.append(f"  checked: columns the model chose: played {col(mapping.get('plays_table'), mapping.get('played_at'))}, "
                         f"length {col(mapping.get('tracks_table'), mapping.get('duration'))} ({mapping.get('duration_unit', 'ms')}), "
                         f"artist {col(mapping.get('tracks_table'), mapping.get('artist'))}")
    return lines


def format_footer(run: dict[str, Any]) -> str:
    t = run.get("tokens") or {}
    tokens = f" · {t['prompt']} prompt + {t['completion']} completion tokens" if "prompt" in t else ""
    calls = run.get("model_calls", 0)
    return f"run {run['id']}  {run['status']} · {calls} model call{'' if calls == 1 else 's'}{tokens}"


# ------------------------------------------------------------------ HTTP


async def _with_retries(send: Callable[[], Awaitable[httpx.Response]], sleep: Sleep) -> httpx.Response:
    """Resend on a lost connection or a 5xx. The caller makes the request identical each
    time (same Idempotency-Key), so a resend can't create a second run."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            response = await send()
            if response.status_code < 500:
                return response
        except httpx.TransportError:
            pass
        if attempt < len(RETRY_DELAYS):
            await sleep(RETRY_DELAYS[attempt])
    raise Unreachable()


def _parse_sse(lines: list[str]) -> dict[str, Any] | None:
    msg: dict[str, str] = {}
    for line in lines:
        if not line or line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        msg[field] = value[1:] if value.startswith(" ") else value
    if not msg:
        return None
    return {"id": msg.get("id"), "event": msg.get("event", "message"),
            "data": json.loads(msg["data"]) if "data" in msg else {}}


async def follow_trace(run_id: str, *, client: httpx.AsyncClient, out: TextIO, sleep: Sleep) -> dict[str, Any] | None:
    """Print the run's trace as it happens. Returns the clarification asked, if any."""
    last_id: str | None = None
    clarification = None
    failures = 0
    while True:
        headers = {"Last-Event-ID": last_id} if last_id else {}
        try:
            async with client.stream("GET", f"/api/runs/{run_id}/events", headers=headers,
                                     timeout=httpx.Timeout(10.0, read=None)) as r:
                if r.status_code != 200:
                    raise httpx.TransportError(f"events stream answered {r.status_code}")
                block: list[str] = []
                async for line in r.aiter_lines():
                    if line:
                        block.append(line)
                        continue
                    msg = _parse_sse(block)
                    block = []
                    if msg is None:
                        continue
                    failures = 0
                    if msg["event"] == "end":
                        return clarification
                    if msg["id"]:
                        last_id = msg["id"]
                    if msg["event"] == "clarification_requested":
                        clarification = msg["data"]
                    for text in format_event(msg["event"], msg["data"]):
                        print(text, file=out, flush=True)
            raise httpx.ReadError("the stream ended without an end message")
        except httpx.TransportError:
            if failures >= len(RETRY_DELAYS):
                raise Unreachable() from None
            await sleep(RETRY_DELAYS[failures])
            failures += 1


async def run_question(question_id: int, *, client: httpx.AsyncClient, out: TextIO = sys.stdout,
                       follow: bool = True,
                       sleep: Sleep = asyncio.sleep) -> int:
    key = str(uuid.uuid4())  # one key for this command, reused on every resend
    try:
        r = await _with_retries(lambda: client.post(f"/api/questions/{question_id}/runs", json={"origin": "cli"},
                                                    headers={"Idempotency-Key": key}), sleep)
    except Unreachable:
        print(f"Could not reach the backend at {client.base_url} after {len(RETRY_DELAYS) + 1} tries. "
              "Is it running? (docker compose ps)", file=out)
        return 1
    if r.status_code >= 400:
        body = _json(r)
        print(f"Could not start question {question_id}: {body.get('message') or body.get('detail') or r.status_code}", file=out)
        return 1
    run = r.json()
    print(f"run {run['id']}  question {question_id}: {run['question']}", file=out, flush=True)
    if not follow:
        print(f"Started ({run['status']}). See it later with: show-run {run['id']}", file=out)
        return 0
    try:
        clarification = await follow_trace(run["id"], client=client, out=out, sleep=sleep)
        run = (await _with_retries(lambda: client.get(f"/api/runs/{run['id']}"), sleep)).json()
    except Unreachable:
        print(f"Lost the backend while following. The run carries on there: show-run {run['id']}", file=out)
        return 1
    for line in format_answer(run, clarification, page_url=_page_url(client)):
        print(line, file=out)
    print(format_footer(run), file=out)
    return EXIT.get(run["status"], 1)


def _page_url(client: httpx.AsyncClient) -> str:
    # The page is served by the same backend; inside Compose it's also on the host's port 8000.
    return os.environ.get("PAGE_URL", str(client.base_url).rstrip("/"))


def _json(r: httpx.Response) -> dict[str, Any]:
    try:
        body = r.json()
        return body if isinstance(body, dict) else {}
    except ValueError:
        return {}


def _when(iso: str | None) -> str:
    # Labelled UTC: the container has no time zone of its own (the page shows local time).
    return datetime.fromisoformat(iso).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if iso else ""


async def list_runs(*, client: httpx.AsyncClient, out: TextIO = sys.stdout, limit: int = 50,
                    question: int | None = None) -> int:
    params: dict[str, Any] = {"limit": limit}
    if question is not None:
        params["question_id"] = question
    runs = (await client.get("/api/runs", params=params)).json()["runs"]
    if not runs:
        print("No runs yet.", file=out)
    for r in runs:
        result = (r.get("answer") or {}).get("headline") or (r.get("failure") or {}).get("message") or ""
        q = f"q{r['saved_question_id']}" if r.get("saved_question_id") else "  "
        print(f"{_when(r['created_at'])}  {r['id'][:8]}  {q:>3}  {r['origin']:<3}  {r['status']:<21}  {_short(result, 90)}", file=out)
    return 0


async def show_run(run_id: str, *, client: httpx.AsyncClient, out: TextIO = sys.stdout) -> int:
    r = await client.get(f"/api/runs/{run_id}")
    if r.status_code != 200:
        print(f"No run with id {run_id}.", file=out)
        return 1
    run = r.json()
    print(f"run {run['id']}  {_when(run['created_at'])} · from {run['origin']} · {run['dataset']}", file=out)
    if run.get("conversation_id"):  # D62
        print(f"turn {run['turn']} of conversation {run['conversation_id'][:8]}", file=out)
    print(f"question: {run['question']}", file=out)
    clarification = None
    for e in run.get("events") or []:
        if e["type"] == "clarification_requested":
            clarification = e["payload"]
        for line in format_event(e["type"], e["payload"]):
            print(line, file=out)
    for line in format_answer(run, clarification, page_url=_page_url(client)):
        print(line, file=out)
    print(format_footer(run), file=out)
    return 0


async def list_questions(*, client: httpx.AsyncClient, out: TextIO = sys.stdout) -> int:
    for q in (await client.get("/api/questions")).json()["questions"]:
        last = q.get("latest_run")
        tail = f"  (last run: {last['status']}, {_when(last['created_at'])})" if last else "  (never run)"
        rule = " [rule]" if q.get("rule") else ""
        print(f"{q['id']:>3}{rule}  {_short(q['text'], 100)}{tail}", file=out)
    return 0


# ------------------------------------------------------------------ entry points


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=os.environ.get("API_URL", "http://localhost:8000"), timeout=30)


def _main(make: Callable[[argparse.Namespace, httpx.AsyncClient], Awaitable[int]], parser: argparse.ArgumentParser) -> None:
    args = parser.parse_args()

    async def go() -> int:
        async with _client() as client:
            return await make(args, client)
    try:
        sys.exit(asyncio.run(go()))
    except KeyboardInterrupt:
        print("\nStopped following. The run carries on in the backend (list-runs, show-run).", file=sys.stderr)
        sys.exit(130)


def run_question_main() -> None:
    p = argparse.ArgumentParser(prog="run-question", description="Run a saved question and follow its trace.")
    p.add_argument("question_id", type=int)
    p.add_argument("--no-follow", action="store_true", help="start the run and return at once")
    _main(lambda a, c: run_question(a.question_id, client=c, follow=not a.no_follow), p)


def list_runs_main() -> None:
    p = argparse.ArgumentParser(prog="list-runs", description="List runs, newest first.")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--question", type=int, default=None, help="only runs of this saved question")
    _main(lambda a, c: list_runs(client=c, limit=a.limit, question=a.question), p)


def show_run_main() -> None:
    p = argparse.ArgumentParser(prog="show-run", description="Show one run with its answer and trace.")
    p.add_argument("run_id")
    _main(lambda a, c: show_run(a.run_id, client=c), p)


def list_questions_main() -> None:
    p = argparse.ArgumentParser(prog="list-questions", description="List the saved questions.")
    _main(lambda a, c: list_questions(client=c), p)
