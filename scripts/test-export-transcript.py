#!/usr/bin/env python3
"""Checks for export-transcript.py on a made-up session: python3 scripts/test-export-transcript.py"""
import importlib.util, json, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("ex", HERE / "export-transcript.py")
ex = importlib.util.module_from_spec(spec); spec.loader.exec_module(ex)

CFG = {"replace": {"jo@example.org": "[email removed]"}, "drop_paragraph_patterns": ["Secret Project"],
       "must_not_appear": ["jo@example"]}
c = ex.Cleaner(CFG)
s = c.text("Mail jo@example.org.\n\nAbout Secret Project, privately.\n\nKeep this.<system-reminder>rules</system-reminder>")
assert "jo@example.org" not in s and "[email removed]" in s, s
assert "Secret Project" not in s and ex.REMOVED in s and "Keep this." in s, s
assert "rules" not in s, s
code = c.text("line one\nSecret Project line\nline three", code=True)
assert code.splitlines() == ["line one", ex.REMOVED, "line three"], code
key = "sk_live_" + "A1b2C3d4E5f6G7h8J9"
assert key not in c.text(f"key={key}") and "sk_test_abcdefghijklmnopqrstu" in c.text("sk_test_abcdefghijklmnopqrstu")
assert c.leaks("jo@example.org") and c.leaks("a Secret Project note") and not c.leaks(ex.REMOVED)
# A spelling the replacement misses (escaped, as in a regex) is still caught by must_not_appear.
assert c.leaks(r"jo@example\.org")
# Patterns are case-sensitive, so a short pattern doesn't eat ordinary words.
assert "secret projects are fun" in c.text("secret projects are fun")

def rec(t, content, ts, **kw):
    return {"type": t, "timestamp": ts, "uuid": ts, "message": {"content": content}, **kw}
session = [
    rec("user", "Hi, I'm jo@example.org. Build it.", "2026-01-01T10:00:00Z"),
    rec("assistant", [{"type": "text", "text": "On it.\n\nSecret Project parallel: x."},
                      {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls", "description": "List files"}}],
        "2026-01-01T10:00:05Z"),
    rec("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "a.py\nSecret Project.md"}], "2026-01-01T10:00:06Z"),
    rec("user", "Off-topic question", "2026-01-01T11:00:00Z"),
    rec("assistant", [{"type": "text", "text": "Off-topic answer"}], "2026-01-01T11:00:05Z"),
    rec("user", "Back to work", "2026-01-01T12:00:00Z"),
]
with tempfile.TemporaryDirectory() as d:
    d = Path(d); (d / "s.jsonl").write_text("\n".join(json.dumps(r) for r in session))
    (d / "r.json").write_text(json.dumps({**CFG, "skip_turns_from": ["2026-01-01T11:00"], "skip_turns_until": ["2026-01-01T12:00"]}))
    run = lambda: subprocess.run([sys.executable, HERE / "export-transcript.py", d / "s.jsonl", d / "out", "--redact", d / "r.json"],
                                 capture_output=True, text=True)
    r = run(); assert r.returncode == 0, r.stderr
    out = next((d / "out").glob("*.md")).read_text()
    for gone in ("jo@example.org", "Secret Project", "Off-topic"):
        assert gone not in out, (gone, out)
    for kept in ("### You", "Build it.", "On it.", "<details><summary>Bash: List files</summary>", "a.py", "Back to work", "left out"):
        assert kept in out, (kept, out)
    # The safety net: a private term that reaches the output by a path the cleaner doesn't touch
    # (here the title) must stop the export and leave nothing behind.
    import shutil; shutil.rmtree(d / "out")
    r = subprocess.run([sys.executable, HERE / "export-transcript.py", d / "s.jsonl", d / "out", "--redact", d / "r.json",
                        "--title", "Notes for jo@example.org"], capture_output=True, text=True)
    assert r.returncode == 1 and "STOPPED" in r.stderr, r
    assert not list((d / "out").glob("*.md")), "a leaking export was left behind"
print("PASS: email replaced, paragraphs and lines dropped, reminders and keys removed, turns skipped, leak check works")
