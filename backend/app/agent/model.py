"""Talking to the language model.

Three pieces live here:

* The shared "shape" every model has: `complete(messages, tools) -> ModelReply`, which
  makes ONE attempt. The agent loop only ever uses this shape, so it cannot tell the real
  model from the fake one used in tests (tests/fakes.py). That swap is what keeps the
  test suite free of API credits.
* `ModelError`: a failed attempt, already classified into a failure-catalogue type
  (app/messages.py) and marked retryable or not.
* `SarvamModel`: the real thing. It turns one attempt into one HTTPS request to Sarvam's
  Chat Completions API and turns the response back into a ModelReply or a ModelError.

Retrying and the in-flight limit are NOT here. They live in agent/retry.py, which wraps
any model (real or fake), so the same retry and limit code runs in the credit-free tests.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

# ---------------------------------------------------------------- the shared shape


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # a JSON string, exactly as the model wrote it; the loop parses and validates it


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0  # part of prompt_tokens served from Sarvam's cache (much cheaper)
    reasoning_tokens: int = 0


@dataclass(frozen=True)
class ModelReply:
    content: str | None  # text the model wrote (narration, or an answer)
    tool_calls: list[ToolCall] = field(default_factory=list)
    reasoning_content: str | None = None  # the model's private thinking; stored, never shown as tool activity
    finish_reason: str | None = None  # "stop", "tool_calls", "length" (ran out of max_tokens), ...
    usage: Usage = field(default_factory=Usage)
    malformed: str | None = None  # set when the reply can't be trusted, e.g. raw tool-call text
    response_id: str | None = None

    def as_message(self) -> dict[str, Any]:
        """The assistant turn to append to the conversation for the next call.

        reasoning_content is left out here. The agent loop adds it back when
        RESEND_REASONING is on, the default (decision D40).
        """
        msg: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = [
                {"id": t.id, "type": "function", "function": {"name": t.name, "arguments": t.arguments}}
                for t in self.tool_calls
            ]
        return msg


class ModelError(Exception):
    """One failed attempt. `type` is a failure-catalogue key; `detail` is technical and
    goes only into the trace (after redaction)."""

    def __init__(self, type_: str, detail: str, *, retryable: bool, retry_after: float | None = None):
        super().__init__(f"{type_}: {detail}")
        self.type = type_
        self.detail = detail
        self.retryable = retryable
        self.retry_after = retry_after


class Model(Protocol):
    """Anything with this method can be the agent's model: SarvamModel or FakeModel."""

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelReply: ...


# ---------------------------------------------------------------- the real model

CHAT_PATH = "/v2/chat/completions"

# Sarvam's own blog: DeepSeek V4.1 Flash sometimes wrote tool calls as raw "DSML" text in
# the answer instead of as real tool calls (7.7% before grammar-constrained decoding,
# 0.08% after). Such a reply must never be treated as an answer.
_RAW_TOOL_TEXT = re.compile(r"｜DSML｜|<｜tool|tool▁call|<\|tool_call|<tool_call>|function_calls>")

# Statuses that will not fix themselves: fail straight away, never retry.
_NOT_RETRYABLE = {
    400: "provider_rejected_request",
    401: "auth_failed",
    402: "out_of_credits",
    403: "auth_failed",
    404: "provider_rejected_request",
    422: "provider_rejected_request",
}
# Statuses where Sarvam refused the request: it may go away if we wait, and a refusal isn't billed.
_RETRYABLE = {429: "provider_rate_limited", 500: "provider_unavailable", 502: "provider_unavailable",
              503: "provider_unavailable"}
# A gateway timeout means the request reached Sarvam and may have been processed and billed:
# sending it again could be a second paid call, so it is never retried (D64).
_SENT_NOT_RETRIED = {504: "provider_timeout"}
# The slowest real calls wrote 86 tokens/s, so a full 8,192-token reply takes about 95 s (D64).
READ_TIMEOUT = 120.0


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("retry-after")
    try:
        return max(0.0, float(raw)) if raw is not None else None
    except ValueError:
        return None  # HTTP-date form; rare, and the backoff covers it


def _error_detail(resp: httpx.Response) -> str:
    """Status, Sarvam's error message and request id. Never the request headers."""
    parts = [f"HTTP {resp.status_code}"]
    try:
        body = resp.json()
    except ValueError:
        body = None
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        for k in ("code", "message", "request_id"):
            if err.get(k):
                parts.append(f"{k}={str(err[k])[:200]}")
    elif isinstance(body, dict) and body.get("detail"):
        parts.append(f"detail={str(body['detail'])[:200]}")
    elif resp.text:
        parts.append(resp.text[:200])
    rid = resp.headers.get("x-request-id")
    if rid:
        parts.append(f"x-request-id={rid}")
    return " ".join(parts)


def parse_reply(body: dict[str, Any]) -> ModelReply:
    """Turn a Chat Completions JSON body into a ModelReply. Raises ValueError if it isn't one."""
    choice = body["choices"][0]
    msg = choice["message"]
    calls = [
        ToolCall(id=t["id"], name=t["function"]["name"], arguments=t["function"].get("arguments") or "{}")
        for t in (msg.get("tool_calls") or [])
    ]
    u = body.get("usage") or {}
    usage = Usage(
        prompt_tokens=u.get("prompt_tokens") or 0,
        completion_tokens=u.get("completion_tokens") or 0,
        cached_tokens=(u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
        reasoning_tokens=(u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
    )
    content = msg.get("content")
    malformed = None
    if content and _RAW_TOOL_TEXT.search(content):
        malformed = "the reply contains raw tool-call text instead of a structured tool call"
    for t in calls:
        try:
            json.loads(t.arguments)
        except ValueError:
            malformed = f"the arguments for tool call {t.name} are not valid JSON"
    return ModelReply(
        content=content,
        tool_calls=calls,
        reasoning_content=msg.get("reasoning_content"),
        finish_reason=choice.get("finish_reason"),
        usage=usage,
        malformed=malformed,
        response_id=body.get("id"),
    )


class SarvamModel:
    """DeepSeek V4.1 Flash through Sarvam Token Factory. One call = one HTTPS request."""

    def __init__(
        self,
        api_key: str,
        model_id: str,
        *,
        base_url: str = "https://api.sarvam.ai",
        max_tokens: int = 8192,  # includes the model's reasoning tokens; the app passes MAX_TOKENS_PER_REPLY (D49)
        reasoning_effort: str | None = None,  # None = Sarvam's default
        transport: httpx.AsyncBaseTransport | None = None,  # tests pass a fake HTTP server here
    ):
        self._api_key = api_key
        self.model_id = model_id
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(READ_TIMEOUT, connect=5.0),  # 5 s to connect, 120 s for the answer
            transport=transport,
        )

    def __repr__(self) -> str:  # never print the key
        return f"SarvamModel(model_id={self.model_id!r})"

    async def aclose(self) -> None:
        await self._client.aclose()

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelReply:
        if not self._api_key:
            raise ModelError("missing_api_key", "SARVAM_API_KEY is not set", retryable=False)
        body: dict[str, Any] = {"model": self.model_id, "messages": messages, "max_tokens": self.max_tokens}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        # Retry only when the request certainly never reached Sarvam (D64). Once it may have been
        # sent, a failure could still be a processed, billed call, so it is never sent again.
        try:
            resp = await self._client.post(CHAT_PATH, json=body, headers={"api-subscription-key": self._api_key})
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
            raise ModelError("provider_unavailable", f"{type(e).__name__}: could not reach Sarvam", retryable=True) from None
        except httpx.TimeoutException as e:
            raise ModelError("provider_timeout", f"{type(e).__name__}: no reply within {READ_TIMEOUT:.0f} s",
                             retryable=False) from None
        except httpx.TransportError as e:
            raise ModelError("provider_reply_lost", f"{type(e).__name__}: the connection broke after the request was sent",
                             retryable=False) from None

        if resp.status_code == 200:
            try:
                return parse_reply(resp.json())
            except (ValueError, KeyError, IndexError, TypeError):
                raise ModelError(  # Sarvam answered, so the call was billed: don't send it again
                    "provider_reply_lost", "HTTP 200 but the body is not a chat completion", retryable=False
                ) from None
        if resp.status_code in _NOT_RETRYABLE:
            raise ModelError(_NOT_RETRYABLE[resp.status_code], _error_detail(resp), retryable=False)
        if resp.status_code in _SENT_NOT_RETRIED:
            raise ModelError(_SENT_NOT_RETRIED[resp.status_code], _error_detail(resp), retryable=False)
        if resp.status_code in _RETRYABLE:
            raise ModelError(
                _RETRYABLE[resp.status_code], _error_detail(resp), retryable=True,
                retry_after=_retry_after_seconds(resp),
            )
        raise ModelError("provider_rejected_request", _error_detail(resp), retryable=False)
