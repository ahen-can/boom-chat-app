"""SarvamModel against a fake HTTP server (httpx.MockTransport): no network, no credits.

Each test plays the part of Sarvam: it receives the exact request our code sends and
returns a response we choose (a success, a 402, a 429, a timeout...).
"""

import json

import httpx
import pytest

from app.agent.model import ModelError, SarvamModel

FAKE_KEY = "sk_test_fakefakefake12345"

# A real success body, copied from our probe of Sarvam (docs/research/probes/probe.py, call 1).
OK_BODY = {
    "id": "20261218_768ab363",
    "choices": [{
        "index": 0,
        "message": {
            "content": "I'll take a look at the database structure for you.",
            "tool_calls": [{"id": "call-2f29", "type": "function",
                            "function": {"name": "list_tables", "arguments": "{}"}}],
            "role": "assistant",
        },
        "finish_reason": "tool_calls",
    }],
    "model": "deepseekv4.1-flash-1017",
    "usage": {"prompt_tokens": 356, "completion_tokens": 35, "total_tokens": 391,
              "prompt_tokens_details": {"cached_tokens": 128},
              "completion_tokens_details": {"reasoning_tokens": 0}},
}


def model_with(handler, key=FAKE_KEY):
    return SarvamModel(key, "deepseekv4.1-flash-1017", transport=httpx.MockTransport(handler))


MESSAGES = [{"role": "user", "content": "What tables are in my database?"}]
TOOLS = [{"type": "function", "function": {"name": "list_tables", "parameters": {"type": "object", "properties": {}}}}]


async def test_sends_the_right_request_and_parses_the_reply():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("api-subscription-key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=OK_BODY)

    reply = await model_with(handler).complete(MESSAGES, TOOLS)

    assert seen["url"] == "https://api.sarvam.ai/v2/chat/completions"
    assert seen["key"] == FAKE_KEY
    assert seen["body"]["model"] == "deepseekv4.1-flash-1017"
    assert seen["body"]["tools"] == TOOLS and seen["body"]["tool_choice"] == "auto"
    assert reply.content.startswith("I'll take a look")
    assert [(t.name, t.arguments) for t in reply.tool_calls] == [("list_tables", "{}")]
    assert reply.usage.prompt_tokens == 356 and reply.usage.cached_tokens == 128
    assert reply.malformed is None
    assert reply.as_message()["tool_calls"][0]["function"]["name"] == "list_tables"


@pytest.mark.parametrize(
    "status,expected_type,retryable",
    [
        (400, "provider_rejected_request", False),
        (401, "auth_failed", False),
        (402, "out_of_credits", False),
        (403, "auth_failed", False),
        (404, "provider_rejected_request", False),
        (429, "provider_rate_limited", True),
        (500, "provider_unavailable", True),
        (502, "provider_unavailable", True),
        (503, "provider_unavailable", True),
        (504, "provider_timeout", False),  # the gateway gave up waiting; Sarvam may have billed it (D64)
    ],
)
async def test_http_errors_are_classified(status, expected_type, retryable):
    def handler(request):
        return httpx.Response(status, json={"error": {"message": "nope", "code": "x", "request_id": "req-1"}},
                              headers={"retry-after": "3"} if status == 429 else {})

    with pytest.raises(ModelError) as e:
        await model_with(handler).complete(MESSAGES, TOOLS)
    assert (e.value.type, e.value.retryable) == (expected_type, retryable)
    assert f"HTTP {status}" in e.value.detail and "request_id=req-1" in e.value.detail
    if status == 429:
        assert e.value.retry_after == 3.0


# D64: retry only when Sarvam refused the request or never got it. A request that may have been
# processed (and billed) is never sent again, so a retry can't become a second paid call.
def _raise(exc_type, msg):
    def handler(request):
        raise exc_type(msg, request=request)
    return handler


@pytest.mark.parametrize("exc_type", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout])
async def test_failures_before_the_request_is_sent_are_retryable(exc_type):
    with pytest.raises(ModelError) as e:
        await model_with(_raise(exc_type, "never sent")).complete(MESSAGES, TOOLS)
    assert e.value.type == "provider_unavailable" and e.value.retryable


@pytest.mark.parametrize("exc_type,expected_type", [
    (httpx.ReadTimeout, "provider_timeout"),
    (httpx.WriteTimeout, "provider_timeout"),
    (httpx.ReadError, "provider_reply_lost"),
    (httpx.RemoteProtocolError, "provider_reply_lost"),
])
async def test_failures_after_the_request_is_sent_are_not_retried(exc_type, expected_type):
    with pytest.raises(ModelError) as e:
        await model_with(_raise(exc_type, "sent, then lost")).complete(MESSAGES, TOOLS)
    assert e.value.type == expected_type and not e.value.retryable


async def test_the_read_timeout_fits_a_full_reply():
    # The slowest real calls wrote 86 tokens/s; a full 8,192-token reply then takes about 95 s (D64).
    m = model_with(lambda r: httpx.Response(200, json=OK_BODY))
    assert m._client.timeout.read >= 120 and m._client.timeout.connect == 5.0


@pytest.mark.parametrize("handler", [
    _raise(httpx.ReadTimeout, "slow"),
    lambda r: httpx.Response(504, json={"error": {"message": "gateway timeout"}}),
    _raise(httpx.RemoteProtocolError, "connection closed mid-reply"),
    lambda r: httpx.Response(200, text="<html>half a page</html>"),
])
async def test_a_possibly_billed_call_is_sent_exactly_once(handler):
    """Through the real retry wrapper: one request reaches the fake Sarvam, never a second."""
    from app.agent.retry import RetryPolicy, call_model
    sent = []

    def counting(request):
        sent.append(request)
        return handler(request)

    async def no_sleep(_):
        pass

    with pytest.raises(ModelError):
        await call_model(model_with(counting), MESSAGES, TOOLS, policy=RetryPolicy(max_attempts=4), sleep=no_sleep)
    assert len(sent) == 1


async def test_a_refused_call_is_still_retried():
    from app.agent.retry import RetryPolicy, call_model
    sent = []

    def flaky(request):
        sent.append(request)
        return httpx.Response(503) if len(sent) == 1 else httpx.Response(200, json=OK_BODY)

    async def no_sleep(_):
        pass

    reply, attempts = await call_model(model_with(flaky), MESSAGES, TOOLS, policy=RetryPolicy(), sleep=no_sleep)
    assert attempts == 2 and len(sent) == 2 and reply.content


async def test_missing_key_fails_without_any_request():
    def handler(request):
        raise AssertionError("no request should be sent")

    with pytest.raises(ModelError) as e:
        await model_with(handler, key="").complete(MESSAGES, TOOLS)
    assert e.value.type == "missing_api_key" and not e.value.retryable


async def test_the_key_never_appears_in_errors_or_repr():
    def handler(request):
        return httpx.Response(403, text="forbidden")

    m = model_with(handler)
    with pytest.raises(ModelError) as e:
        await m.complete(MESSAGES, TOOLS)
    assert FAKE_KEY not in str(e.value) and FAKE_KEY not in e.value.detail and FAKE_KEY not in repr(m)


@pytest.mark.parametrize("leak", [
    "<｜DSML｜function_calls><｜DSML｜invoke name=\"run_query\">",
    "Sure! <tool_call>{\"name\": \"run_query\"}</tool_call>",
])
async def test_raw_tool_call_text_is_flagged_not_trusted(leak):
    body = json.loads(json.dumps(OK_BODY))
    body["choices"][0]["message"] = {"role": "assistant", "content": leak, "tool_calls": None}

    reply = await model_with(lambda r: httpx.Response(200, json=body)).complete(MESSAGES, TOOLS)
    assert reply.malformed and "raw tool-call text" in reply.malformed


async def test_invalid_json_arguments_are_flagged():
    body = json.loads(json.dumps(OK_BODY))
    body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = '{"sql": "select'
    reply = await model_with(lambda r: httpx.Response(200, json=body)).complete(MESSAGES, TOOLS)
    assert reply.malformed and "not valid JSON" in reply.malformed


async def test_a_200_that_is_not_a_completion_is_not_retried():
    # Sarvam answered (and billed) the call; only the reply was unreadable (D64).
    with pytest.raises(ModelError) as e:
        await model_with(lambda r: httpx.Response(200, text="<html>gateway</html>")).complete(MESSAGES, TOOLS)
    assert e.value.type == "provider_reply_lost" and not e.value.retryable
