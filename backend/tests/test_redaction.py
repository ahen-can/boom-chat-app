"""Credentials never survive redaction (SC-007), and ordinary text is left alone."""

import json

from app.config import Settings
from app.redact import MASK, Redactor

# Fake values, planted for the test. None of these is a real credential.
FAKE_SARVAM_KEY = "sk_test_9f8e7d6c5b4a39281706"
FAKE_APP_PW = "app-db-pass-123456"
FAKE_READER_PW = "reader-pass-abcdef"

SETTINGS = Settings(
    app_dsn=f"postgresql://app_user:{FAKE_APP_PW}@db:5432/app",
    reader_dsn_template=f"postgresql://reader:{FAKE_READER_PW}@db:5432/{{db}}",
    mcp_url="http://mcp:8001/mcp",
    sarvam_api_key=FAKE_SARVAM_KEY,
)
redact = Redactor.from_settings(SETTINGS)

SECRETS = [FAKE_SARVAM_KEY, FAKE_APP_PW, FAKE_READER_PW, "hunter2-other", "abc.def.ghi-123456"]


def leaked(value) -> list[str]:
    text = json.dumps(value)
    return [s for s in SECRETS if s in text]


def test_a_trace_event_full_of_secrets_is_clean():
    event = {
        "type": "tool_call_finished",
        "payload": {
            "name": "run_query",
            "error": f"connection to postgresql://reader:{FAKE_READER_PW}@db:5432/ds_music failed",
            "request": {
                "headers": {"api-subscription-key": FAKE_SARVAM_KEY, "Authorization": "Bearer abc.def.ghi-123456"},
                "note": f"retrying with key {FAKE_SARVAM_KEY}",
            },
            "config": ["password=hunter2-other", f"APP_DSN={SETTINGS.app_dsn}"],
            "nested": [[{"api_key": "hunter2-other"}]],
        },
    }
    clean = redact(event)
    assert leaked(clean) == []
    assert MASK in json.dumps(clean)


def test_the_real_key_is_masked_even_without_a_telltale_shape():
    r = Redactor(["plainlookingvalue123"])
    assert r("the model said plainlookingvalue123 twice: plainlookingvalue123") == (
        f"the model said {MASK} twice: {MASK}"
    )


def test_dsn_keeps_user_host_and_database_but_not_the_password():
    assert redact("postgresql://reader:reader@db:5432/ds_music") == f"postgresql://reader:{MASK}@db:5432/ds_music"


def test_name_value_pairs_and_bearer_tokens():
    assert redact("password=s3cret!x") == f"password={MASK}"
    assert redact('api_key: "abc12345"') == f'api_key: "{MASK}"'
    assert redact("api-subscription-key: xyz98765") == f"api-subscription-key: {MASK}"
    assert redact("Authorization: Bearer eyJhbGciOi.payload.sig") == f"Authorization: Bearer {MASK}"


def test_sk_style_keys_anywhere():
    assert redact("use sk_live_ABCDEFGH12345 please") == f"use {MASK} please"


def test_secret_named_fields_are_masked_but_counts_are_not():
    out = redact({"password": "x", "reader_password": "y", "tokens": {"prompt_tokens": 812}, "token": "t"})
    assert out == {"password": MASK, "reader_password": MASK, "tokens": {"prompt_tokens": 812}, "token": MASK}


def test_ordinary_text_is_untouched():
    for s in [
        "length is in milliseconds; 245000 ms = 4 min 5 s",
        "The Marble Compass has 505 plays",
        "max_tokens=512 and 812 prompt tokens",
        "select a.name from artists a where a.id = 1",
        "https://api.sarvam.ai/v2/chat/completions",
        "skip the sk_ prefix",  # too short to be a key
        "",
    ]:
        assert redact(s) == s


def test_short_local_default_passwords_do_not_mangle_words():
    r = Redactor.from_settings(
        Settings(
            app_dsn="postgresql://app_user:app@db:5432/app",
            reader_dsn_template="postgresql://reader:reader@db:5432/{db}",
            mcp_url="http://mcp:8001/mcp",
        )
    )
    assert r("the application reader") == "the application reader"
    assert r("postgresql://app_user:app@db:5432/app") == f"postgresql://app_user:{MASK}@db:5432/app"


def test_non_text_values_pass_through():
    assert redact({"n": 3, "ok": True, "x": None, "f": 1.5}) == {"n": 3, "ok": True, "x": None, "f": 1.5}


def test_settings_never_print_the_key():
    assert FAKE_SARVAM_KEY not in repr(SETTINGS)
