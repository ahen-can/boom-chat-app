"""Which columns are ambiguous (research R8, T042), from the describe_table results the
executor already loads at the start of each run.

Two rules, each naming the column, because a model can sense that something is unclear but
often can't say which column (research R8):

  1. A number column whose name is a quantity with no unit: `length`, `duration`, `time`,
     `size`, `amount`, `price`, `weight`, as whole words of the name. `length` is flagged;
     `length_ms` isn't, since its name gives the unit. Units are not stored in a database.
  2. A table with two or more date or timestamp columns: each is flagged, since a question
     about "when" could mean any of them (`plays.played_at` or `plays.logged_at`).

The prompt lists the flags as "ask before relying on these, unless answered below", next to
the user's stored answers. The fingerprint (tables, columns, types) says when the profile
needs rebuilding: row counts and samples change with every batch, the structure doesn't.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

NUMERIC = ("smallint", "integer", "bigint", "numeric", "decimal", "real", "double precision")
# "dur" and "len": abbreviations found in a real schema (the own-dataset fixture, D61).
QUANTITY = {"length", "duration", "time", "size", "amount", "price", "weight", "dur", "len"}
UNITS = {"ms", "msec", "millis", "milliseconds", "s", "sec", "secs", "seconds", "min", "mins", "minutes",
         "h", "hr", "hours", "days", "bytes", "kb", "mb", "gb", "kg", "g", "lb", "cm", "m", "km",
         "inr", "usd", "eur", "cents", "paise", "pct", "percent"}
_TIME_TYPES = ("timestamp", "date")

# The rule check's units (rules/verify.py), from a stored answer such as "milliseconds".
_MEANING_UNITS = [("ms", ("ms", "msec", "millis", "millisecond", "milliseconds")),
                  ("s", ("s", "sec", "secs", "second", "seconds")),
                  ("min", ("min", "mins", "minute", "minutes"))]


def _words(name: str) -> set[str]:
    return set(re.split(r"[^a-z0-9]+", name.lower())) - {""}


def ambiguous_fields(tables: list[dict[str, Any]]) -> list[dict[str, str]]:
    """[{field: "table.column", reason, kind: "unit" | "time"}] sorted by field."""
    flags = []
    for t in tables:
        if t.get("kind") == "view":
            continue  # a view repeats columns of its tables, which are flagged there (D61)
        cols = t.get("columns") or []
        times = [c["name"] for c in cols if str(c.get("type", "")).lower().startswith(_TIME_TYPES)]
        for c in cols:
            name, type_ = c["name"], str(c.get("type", "")).lower()
            words = _words(name)
            if type_.startswith(NUMERIC) and words & QUANTITY and not words & UNITS:
                article = "an" if type_[0] in "aeiou" else "a"
                flags.append({"field": f"{t['table']}.{name}",
                              "reason": f"{article} {type_} quantity with no unit in its name (units are not stored)",
                              "kind": "unit"})
            elif name in times and len(times) >= 2:
                others = ", ".join(x for x in times if x != name)
                flags.append({"field": f"{t['table']}.{name}",
                              "reason": f"one of {len(times)} time columns in {t['table']} (also {others}): which time it records",
                              "kind": "time"})
    return sorted(flags, key=lambda f: f["field"])


def fingerprint(tables: list[dict[str, Any]]) -> str:
    shape = sorted((t["table"], sorted((c["name"], str(c.get("type"))) for c in t.get("columns") or []))
                   for t in tables)
    return hashlib.sha256(json.dumps(shape).encode()).hexdigest()[:16]


def unit_from_meaning(meaning: str) -> str | None:
    """"milliseconds" -> "ms", for the rule check; None when the answer isn't a duration unit."""
    words = _words(meaning)
    for unit, names in _MEANING_UNITS:
        if words & set(names):
            return unit
    return None
