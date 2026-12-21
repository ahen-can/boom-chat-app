"""Probe how DeepSeek V4.1 Flash tool calling behaves on Sarvam.

Settles what the docs leave open: is reasoning_content required on later calls,
parallel tool calls, streamed tool-call pieces, thinking off, caching, 1017 vs 1214.
Raw responses go to probe_results.json. The key is read from the environment.
"""
import json
import os
import sys
import time

import httpx

URL = "https://api.sarvam.ai/v2/chat/completions"
HEADERS = {"api-subscription-key": os.environ["SARVAM_API_KEY"]}
MODEL = "deepseekv4.1-flash-1017"

TOOLS = [
    {"type": "function", "function": {
        "name": "list_tables",
        "description": "List the tables in the connected database.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "describe_table",
        "description": "Columns, types and sample values of one table.",
        "parameters": {"type": "object",
                       "properties": {"table": {"type": "string"}},
                       "required": ["table"]}}},
]
SYSTEM = {"role": "system", "content": "You answer questions about a music listening database. Use the tools to look at the data before answering."}
QUESTION = {"role": "user", "content": "What tables are in my database?"}

results = {}


def call(name, body, stream=False):
    body = {"model": MODEL, "max_tokens": 1024, **body}
    t = time.time()
    if stream:
        chunks = []
        with httpx.stream("POST", URL, headers=HEADERS, json={**body, "stream": True}, timeout=120) as r:
            status = r.status_code
            for line in r.iter_lines():
                if line.startswith("data: ") and line != "data: [DONE]":
                    chunks.append(json.loads(line[6:]))
                elif line and not line.startswith("data: "):
                    chunks.append({"raw": line})
        out = {"status": status, "chunks": chunks}
    else:
        r = httpx.post(URL, headers=HEADERS, json=body, timeout=120)
        try:
            payload = r.json()
        except ValueError:
            payload = r.text
        out = {"status": r.status_code, "body": payload}
    out["seconds"] = round(time.time() - t, 2)
    results[name] = out
    print(f"{name}: HTTP {out['status']} in {out['seconds']}s")
    return out


def msg(out):
    return out["body"]["choices"][0]["message"]


# 1. One tool call, thinking on (default).
first = call("1_tool_call_thinking_on", {"messages": [SYSTEM, QUESTION], "tools": TOOLS})
if first["status"] != 200:
    json.dump(results, open("probe_results.json", "w"), indent=2)
    sys.exit("first call failed; see probe_results.json")
m = msg(first)
calls = m.get("tool_calls") or []
print("   tool_calls:", [c["function"]["name"] for c in calls],
      "| reasoning_content:", bool(m.get("reasoning_content")))

tool_results = [{"role": "tool", "tool_call_id": c["id"],
                 "content": "listeners, artists, tracks, plays"} for c in calls]
assistant_with = {"role": "assistant", "content": m.get("content"),
                  "tool_calls": calls, "reasoning_content": m.get("reasoning_content")}
assistant_without = {"role": "assistant", "content": m.get("content"), "tool_calls": calls}

# 2. Follow-up WITHOUT the earlier reasoning_content.
call("2_followup_without_reasoning",
     {"messages": [SYSTEM, QUESTION, assistant_without, *tool_results], "tools": TOOLS})

# 3. Follow-up WITH the earlier reasoning_content.
call("3_followup_with_reasoning",
     {"messages": [SYSTEM, QUESTION, assistant_with, *tool_results], "tools": TOOLS})

# 4. Parallel tool calls: does one reply ask for several tools?
par = call("4_parallel_tool_calls", {"messages": [SYSTEM, {"role": "user", "content":
    "Describe both the tracks table and the plays table."}], "tools": TOOLS})
if par["status"] == 200:
    print("   tool_calls:", [(c["function"]["name"], c["function"]["arguments"])
                           for c in (msg(par).get("tool_calls") or [])])

# 5. Streamed tool call: how do the argument pieces arrive?
st = call("5_streamed_tool_call", {"messages": [SYSTEM, {"role": "user", "content":
    "Describe the tracks table."}], "tools": TOOLS}, stream=True)
pieces = [c for c in st["chunks"] if c.get("choices") and c["choices"][0].get("delta", {}).get("tool_calls")]
print(f"   chunks: {len(st['chunks'])}, chunks carrying tool_call pieces: {len(pieces)}")

# 6. Thinking off: does tool calling still work, and is it cheaper/faster?
off = call("6_tool_call_thinking_off", {"messages": [SYSTEM, QUESTION], "tools": TOOLS,
                                        "reasoning_effort": "none"})
if off["status"] == 200:
    print("   tool_calls:", [c["function"]["name"] for c in (msg(off).get("tool_calls") or [])])

# 7. Repeat call 1 exactly: are cached prompt tokens reported?
call("7_repeat_for_cache", {"messages": [SYSTEM, QUESTION], "tools": TOOLS})

# 8. Newer checkpoint, same request.
call("8_model_1214", {"model": "deepseekv4.1-flash-1214", "messages": [SYSTEM, QUESTION], "tools": TOOLS})

for k, v in results.items():
    usage = v.get("body", {}).get("usage") if isinstance(v.get("body"), dict) else None
    if usage:
        print(f"usage {k}: {json.dumps(usage)}")
json.dump(results, open("probe_results.json", "w"), indent=2)
print("raw responses saved to probe_results.json")
