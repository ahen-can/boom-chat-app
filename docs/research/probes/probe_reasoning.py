"""Second probe: force reasoning on the tool-call turn, then omit it on the follow-up.

The first probe's tool-call turn had no reasoning, so it couldn't test this.
"""
import json
import os

import httpx

URL = "https://api.sarvam.ai/v2/chat/completions"
HEADERS = {"api-subscription-key": os.environ["SARVAM_API_KEY"]}
TOOLS = [{"type": "function", "function": {
    "name": "run_query", "description": "Run one read-only SQL SELECT and return the rows.",
    "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}}}]
MSGS = [{"role": "system", "content": "You answer questions about a music database with tables "
         "plays(listener_id, track_id, played_at), tracks(id, artist_id, title, length), artists(id, name). "
         "Think carefully about the SQL before calling run_query."},
        {"role": "user", "content": "Build a playlist of tracks I (listener 1) played in the last 30 days, "
         "total close to 30 minutes, each artist at most once. Start by querying the candidates."}]
results = {}

def post(name, body):
    r = httpx.post(URL, headers=HEADERS, json={"model": "deepseekv4.1-flash-1017", "max_tokens": 4096, **body}, timeout=180)
    results[name] = {"status": r.status_code, "body": r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text}
    print(name, r.status_code, json.dumps(results[name]["body"].get("usage") if isinstance(results[name]["body"], dict) else results[name]["body"])[:300])
    return results[name]

first = None
for attempt in range(3):
    first = post(f"1_attempt{attempt}", {"messages": MSGS, "tools": TOOLS, "reasoning_effort": "max"})
    m = first["body"]["choices"][0]["message"]
    if m.get("reasoning_content") and m.get("tool_calls"):
        break
print("reasoning chars:", len(m.get("reasoning_content") or ""), "| tool_calls:", len(m.get("tool_calls") or []))

tool_msgs = [{"role": "tool", "tool_call_id": c["id"], "content": json.dumps(
    [{"track_id": 7, "artist_id": 3, "title": "Blue Hour", "length": 241000}])} for c in m.get("tool_calls") or []]
base = {"role": "assistant", "content": m.get("content"), "tool_calls": m.get("tool_calls")}
post("2_without_reasoning", {"messages": MSGS + [base] + tool_msgs, "tools": TOOLS, "reasoning_effort": "max"})
post("3_with_reasoning", {"messages": MSGS + [{**base, "reasoning_content": m.get("reasoning_content")}] + tool_msgs,
                          "tools": TOOLS, "reasoning_effort": "max"})
json.dump(results, open("probe_reasoning_results.json", "w"), indent=2)
