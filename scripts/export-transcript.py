#!/usr/bin/env python3
"""Turn a Claude Code session file (.jsonl) into readable Markdown, with private material removed.

    python3 scripts/export-transcript.py SESSION.jsonl OUT_DIR --redact PRIVATE.json [--title T]

What goes in, per turn:
  - your message, in full
  - Claude's written replies, in full
  - each tool call as one folded line (<details>): what it was for, its input, and the start of
    its result (long results are cut, and say so)
  - automatic context summaries, folded and labelled

What is left out, and said so in the header:
  - <system-reminder> blocks: text the tool adds to messages (settings, rules, reminders), not
    part of the conversation
  - thinking blocks (stored almost empty), images, and the tool's own bookkeeping records

Private material comes from a JSON file kept outside this repo, so this script names none of it:
  {"replace": {"exact text": "[replacement]"},
   "drop_paragraph_patterns": ["regex", ...],   a paragraph (or line, in code) that matches is
                                                replaced by "[removed: ...]"
   "must_not_appear": ["word", ...],          plain words searched for in the output, case
                                                ignored, independently of the rules above
   "skip_turns_from": ["2026-12-20T11:54"],     optional: drop whole turns starting at these
   "skip_turns_until": ["2026-12-20T17:07"]}    prompt times, up to (not including) these
Patterns are case-sensitive; start one with (?i) to ignore case.
Credential-shaped strings (API keys, bearer tokens) are masked as well, whatever the file says.

The output is split into parts of about PART_SIZE characters, so each file opens on GitHub.
After writing, every part is searched again for each private term and pattern; any hit makes
the script fail and delete what it wrote.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

PART_SIZE = 400_000          # GitHub stops rendering Markdown files well past about 500 KB
RESULT_CHARS = 2_500         # start of a tool result that is kept
INPUT_CHARS = 4_000          # tool inputs (commands, file contents) are kept up to this
REMOVED = "[removed: unrelated personal material]"

SECRET_PATTERNS = [
    re.compile(r"\bsk_(?!test)[A-Za-z]+_[A-Za-z0-9]{16,}"),            # sk_live_... style keys
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{20,}"),
    re.compile(r"(?i)(api[-_]subscription[-_]key[\"':\s=]+)[A-Za-z0-9._\-]{16,}"),
]
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class Cleaner:
    def __init__(self, cfg: dict):
        self.replace = cfg.get("replace", {})
        self.drop = [re.compile(p) for p in cfg.get("drop_paragraph_patterns", [])]
        self.words = [w.lower() for w in cfg.get("must_not_appear", [])]

    def text(self, s: str, *, code: bool = False) -> str:
        s = ANSI.sub("", REMINDER.sub("", s))
        for old, new in self.replace.items():
            s = s.replace(old, new)
        for p in SECRET_PATTERNS:
            s = p.sub(lambda m: (m.group(1) if m.groups() else "") + "[credential removed]", s)
        if self.drop:
            # Prose: drop the whole paragraph. Code and tool output: drop the line.
            units = s.split("\n") if code else re.split(r"(\n\s*\n)", s)
            out, last_removed = [], False
            for u in units:
                if any(p.search(u) for p in self.drop):
                    if not last_removed:
                        out.append(REMOVED)
                    last_removed = True
                else:
                    out.append(u)
                    if u.strip():
                        last_removed = False
            s = ("\n" if code else "").join(out)
        return s.strip()

    def leaks(self, s: str) -> list[str]:
        hits = [k for k in self.replace if k in s]
        low = s.lower()
        hits += [w for w in self.words if w in low]
        hits += [p.pattern for p in self.drop if p.search(s.replace(REMOVED, ""))]
        hits += [p.pattern for p in SECRET_PATTERNS if p.search(s)]
        return hits


def fence(s: str) -> str:
    ticks = "```"
    while ticks in s:
        ticks += "`"
    return f"{ticks}\n{s}\n{ticks}"


def cut(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + f"\n... ({len(s) - n:,} more characters not shown)"


def when(ts: str) -> str:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).strftime("%d %b %H:%M UTC")


def tool_line(block: dict, clean: Cleaner) -> tuple[str, str]:
    """A one-line label and the cleaned input of a tool call."""
    name, inp = block.get("name", "tool"), block.get("input") or {}
    label = inp.get("description") or inp.get("file_path") or inp.get("path") or inp.get("pattern") \
        or inp.get("query") or inp.get("url") or inp.get("skill") or inp.get("topic") or inp.get("intent") or ""
    if name == "Bash":
        body = inp.get("command", "")
    elif name in ("Write",):
        body = inp.get("content", "")
    elif name == "Edit":
        body = f"--- old\n{inp.get('old_string', '')}\n+++ new\n{inp.get('new_string', '')}"
    else:
        body = json.dumps(inp, ensure_ascii=False, indent=1)
    short = name.split("__")[-1]
    return f"{short}: {clean.text(str(label))}" if label else short, clean.text(cut(body, INPUT_CHARS), code=True)


def result_text(block: dict) -> str:
    c = block.get("content")
    if isinstance(c, list):
        parts = []
        for b in c:
            if b.get("type") == "text":
                parts.append(b["text"])
            elif b.get("type") == "image":
                parts.append("[image not included]")
        c = "\n".join(parts)
    return str(c or "")


def load(path: Path) -> list[dict]:
    recs = []
    for line in path.open(encoding="utf-8"):
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("type") in ("user", "assistant") and not d.get("isSidechain"):
            recs.append(d)
    return recs


def render(recs: list[dict], clean: Cleaner, cfg: dict) -> tuple[list[str], dict]:
    """A list of Markdown chunks, each starting at a user prompt, and counts for the header."""
    pending: dict[str, tuple[str, str]] = {}      # tool_use id -> (label, input)
    chunks: list[str] = []
    cur: list[str] = []
    stats = {"prompts": 0, "replies": 0, "tools": 0, "summaries": 0, "skipped_turns": 0}
    starts, ends = cfg.get("skip_turns_from", []), cfg.get("skip_turns_until", [])
    skipping = False

    def flush():
        if cur:
            chunks.append("\n\n".join(cur))
            cur.clear()

    for d in recs:
        content = d["message"].get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        ts = d.get("timestamp", "")
        if d["type"] == "user" and d.get("isCompactSummary"):
            if skipping:
                continue
            text = clean.text("\n".join(b.get("text", "") for b in blocks if b.get("type") == "text"))
            cur.append(f"<details><summary>Automatic summary: the conversation was compacted here ({when(ts)})"
                       f"</summary>\n\n{fence(text)}\n\n</details>")
            stats["summaries"] += 1
            continue
        if d["type"] == "user" and not d.get("isMeta"):
            texts = [b["text"] for b in blocks if b.get("type") == "text"]
            prompt = clean.text("\n\n".join(texts)) if texts else ""
            if prompt:
                if any(ts.startswith(e) for e in ends):
                    skipping = False
                if any(ts.startswith(s) for s in starts):
                    skipping = True
                    flush()
                    chunks.append(f"> *Turns from {when(ts)} are left out of this export: they are not about "
                                  f"this project.*")
                if skipping:
                    stats["skipped_turns"] += 1
                    continue
                flush()
                images = sum(1 for b in blocks if b.get("type") == "image")
                extra = f"\n\n*[{images} image(s) not included]*" if images else ""
                cur.append(f"---\n\n### You, {when(ts)}\n\n{prompt}{extra}")
                stats["prompts"] += 1
        if skipping:
            continue
        for b in blocks:
            t = b.get("type")
            if d["type"] == "assistant" and t == "text":
                text = clean.text(b["text"])
                if text:
                    cur.append(f"**Claude:**\n\n{text}")
                    stats["replies"] += 1
            elif t == "tool_use":
                pending[b["id"]] = tool_line(b, clean)
                stats["tools"] += 1
            elif t == "tool_result":
                label, inp = pending.pop(b.get("tool_use_id"), ("tool", ""))
                res = clean.text(cut(result_text(b), RESULT_CHARS), code=True)
                err = " (error)" if b.get("is_error") else ""
                cur.append(f"<details><summary>{html_escape(label)}{err}</summary>\n\n{fence(inp)}\n\n"
                           f"Result:\n\n{fence(res or '(no output)')}\n\n</details>")
    flush()
    return chunks, stats


def html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")[:200]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("session", type=Path)
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--redact", type=Path, required=True, help="JSON file of private terms (keep it out of the repo)")
    ap.add_argument("--title", default=None)
    ap.add_argument("--max-parts", type=int, default=0, help="write only the first N parts (for a sample)")
    a = ap.parse_args()

    cfg = json.loads(a.redact.read_text())
    clean = Cleaner(cfg)
    recs = load(a.session)
    chunks, stats = render(recs, clean, cfg)

    parts, buf = [], ""
    for c in chunks:
        if buf and len(buf) + len(c) > PART_SIZE:
            parts.append(buf)
            buf = ""
        buf += c + "\n\n"
    if buf:
        parts.append(buf)
    if a.max_parts:
        parts = parts[: a.max_parts]

    title = a.title or a.session.stem
    first, last = recs[0]["timestamp"], recs[-1]["timestamp"]
    header = (f"# {title}\n\n"
              f"A Claude Code session, {when(first)} to {when(last)}: {stats['prompts']} messages from the user, "
              f"{stats['replies']} written replies, {stats['tools']} tool calls"
              + (f", {stats['summaries']} automatic summaries" if stats["summaries"] else "")
              + (f", {stats['skipped_turns']} turns left out as unrelated" if stats["skipped_turns"] else "")
              + ".\n\nTool calls are folded: open one to see its input and the start of its result. Left out: text "
              "the tool adds to messages (`<system-reminder>`), thinking blocks (stored almost empty), images, "
              f"and personal material unrelated to this project, marked \"{REMOVED}\". Credentials are masked. "
              f"Made by `scripts/export-transcript.py`.\n\n")

    a.out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for i, p in enumerate(parts, 1):
        nav = f"*Part {i} of {len(parts)}.*\n\n" if len(parts) > 1 else ""
        f = a.out_dir / (f"{a.session.stem[:8]}-part{i:02d}.md" if len(parts) > 1 else f"{a.session.stem[:8]}.md")
        f.write_text((header if i == 1 else f"# {title}, part {i}\n\n") + nav + p, encoding="utf-8")
        written.append(f)

    leaks = {str(f): clean.leaks(f.read_text(encoding="utf-8")) for f in written}
    leaks = {k: v for k, v in leaks.items() if v}
    if leaks:
        for f in written:
            f.unlink()
        print("STOPPED: private material survived, nothing kept:", json.dumps(leaks, indent=1), file=sys.stderr)
        return 1
    for f in written:
        print(f"{f}  {f.stat().st_size:,} bytes")
    print(json.dumps(stats))
    return 0


if __name__ == "__main__":
    sys.exit(main())
