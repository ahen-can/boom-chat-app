"""Mask credentials before anything is stored or shown (brief: "redact credentials").

Used at the one doorway where data is written: every trace event, failure detail and
stored message passes through a Redactor first (see runs/events.py).

What gets masked:
  1. Exact secrets we know: the real SARVAM_API_KEY value and the database passwords
     in our own connection strings. Knowing the exact value is the surest catch.
  2. Things shaped like secrets, wherever they appear:
     - passwords inside connection strings   postgresql://user:***@host/db
     - name=value / name: value pairs         password=***, api-subscription-key: ***
     - bearer tokens                           Bearer ***
     - sk_... style API keys (Sarvam keys start this way)
  3. Values of dictionary entries whose name says "secret" (password, api_key, ...).
     Only string values: a count such as {"prompt_tokens": 812} is left alone.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

import psycopg

MASK = "[REDACTED]"
MIN_KNOWN_SECRET_LEN = 8  # shorter "secrets" (e.g. the local default 'app') would mask ordinary words

# scheme://user:PASSWORD@host
_DSN_PASSWORD = re.compile(r"(?P<pre>\b[a-zA-Z][a-zA-Z0-9+.\-]*://[^:/\s@]+:)(?P<pw>[^@\s/]+)(?P<at>@)")

# password=..., api_key: "...", api-subscription-key: ...
_SECRET_PAIR = re.compile(
    r"(?P<name>\b(?:password|passwd|pwd|secret|client[_-]?secret|token|access[_-]?token|"
    r"refresh[_-]?token|api[_-]?key|apikey|api-subscription-key|subscription[_-]?key)\b)"
    r"(?P<sep>\s*[:=]\s*)(?P<quote>[\"']?)(?P<value>[^\s\"'&,;}]+)",
    re.IGNORECASE,
)

_BEARER = re.compile(r"(?P<pre>\bbearer\s+)[A-Za-z0-9._~+/=\-]{8,}", re.IGNORECASE)

_SK_KEY = re.compile(r"\bsk[_-][A-Za-z0-9_\-]{8,}")

# Dictionary keys whose (string) values are always masked. Matched on the whole key.
_SECRET_FIELD = re.compile(
    r"^(?:password|passwd|pwd|secret|client_secret|token|access_token|refresh_token|"
    r"api_key|apikey|api-key|api-subscription-key|subscription_key|authorization|"
    r"cookie|set-cookie|dsn|[a-z_]*_dsn|[a-z_]*_password|[a-z_]*_secret|[a-z_]*_api_key)$",
    re.IGNORECASE,
)


def _password_in_dsn(dsn: str) -> str | None:
    try:
        return psycopg.conninfo.conninfo_to_dict(dsn).get("password")
    except psycopg.ProgrammingError:
        return None


class Redactor:
    """Callable that returns a redacted copy of strings, lists, tuples and dicts."""

    def __init__(self, known_secrets: Iterable[str | None] = ()):
        secrets = {s for s in known_secrets if s and len(s) >= MIN_KNOWN_SECRET_LEN}
        # Longest first, so a secret that contains another is masked whole.
        self._known = sorted(secrets, key=len, reverse=True)

    @classmethod
    def from_settings(cls, settings) -> "Redactor":
        dsns = [settings.app_dsn, settings.reader_dsn_template.format(db="x")]
        return cls([settings.sarvam_api_key, *(_password_in_dsn(d) for d in dsns)])

    def text(self, s: str) -> str:
        for secret in self._known:
            s = s.replace(secret, MASK)
        s = _DSN_PASSWORD.sub(lambda m: f"{m['pre']}{MASK}{m['at']}", s)
        s = _SECRET_PAIR.sub(lambda m: f"{m['name']}{m['sep']}{m['quote']}{MASK}", s)
        s = _BEARER.sub(lambda m: f"{m['pre']}{MASK}", s)
        s = _SK_KEY.sub(MASK, s)
        return s

    def __call__(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if isinstance(k, str) and isinstance(v, str) and v and _SECRET_FIELD.match(k):
                    out[k] = MASK
                else:
                    out[k] = self(v)
            return out
        if isinstance(value, list):
            return [self(v) for v in value]
        if isinstance(value, tuple):
            return tuple(self(v) for v in value)
        return value  # numbers, booleans, None and other types carry no text
