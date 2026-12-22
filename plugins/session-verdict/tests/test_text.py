"""Tests for text safety helpers."""

import json
from pathlib import Path

import pytest

from session_verdict.text import quote, redact, scrub, short_id

DATA = Path(__file__).parent.parent / "src" / "session_verdict" / "data"


def test_scrub_removes_zero_width_and_bidi():
    assert scrub("ok\u200b\u202edone\u2066") == ("okdone", 3)


@pytest.mark.parametrize("pair", json.loads((DATA / "invisible.json").read_text())["ranges"])
def test_scrub_covers_each_range_ends(pair):
    for ch in pair:
        assert scrub(f"a{ch}b") == ("ab", 1)


def test_scrub_keeps_neighbours_of_ranges():
    assert scrub("\u200a\u2010\u202f\u2065\u206a\ue008 \U000e0080")[1] == 0


def test_redact_known_secret_shapes():
    for secret in ["ghp_" + "a" * 36, "github_pat_" + "b" * 40, "AKIA" + "C" * 16, "sk-" + "d" * 40]:
        assert redact(f"token {secret} end") == "token [REDACTED] end"
    assert redact("password=hunter2") == "password=[REDACTED]"
    assert "PRIVATE KEY" not in redact("-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----")


@pytest.mark.parametrize("entry", json.loads((DATA / "redaction.json").read_text())["patterns"], ids=lambda e: e["name"])
def test_each_redaction_pattern_fires(entry):
    sample = entry["sample"] if "sample" in entry else "".join(entry["sample_parts"])
    out = redact(f"x {sample} y")
    assert "[REDACTED]" in out
    assert sample.split()[-1] not in out


def test_redact_leaves_prose_alone():
    for s in ["the token budget is low", "a secret garden", "password reset flow", "risk-assessment"]:
        assert redact(s) == s


def test_redact_assignment_keeps_key_and_quoted_value():
    assert redact('API_KEY: "a b c" next') == "API_KEY: [REDACTED] next"
    assert redact("secret = 'x y'") == "secret = [REDACTED]"


def test_quote_cuts_at_80_and_strips_control():
    assert quote("x" * 100) == '"' + "x" * 77 + '..."'
    assert quote("a\x07b\tc") == '"ab c"'


def test_quote_short_text_untouched():
    assert quote("x" * 78) == '"' + "x" * 78 + '"'


def test_short_ids():
    assert short_id("agent", "a3f9c2d1e0b4a5f6e") == "a3f9"
    assert short_id("session", "7b1e2c3d-0000-0000-0000-000000000000") == "7b1e..."
    assert short_id("child", "session_01KXabcdef") == "01KX..."
    assert short_id("commit", "1c2d3e4f5a6b7c8d") == "1c2d3e4"


def test_short_id_unknown_kind():
    with pytest.raises(ValueError):
        short_id("other", "abc")

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("GITHUB_TOKEN=abc123", "GITHUB_TOKEN=[REDACTED]"),
        ("DB_PASSWORD=hunter2", "DB_PASSWORD=[REDACTED]"),
        ("AWS_SECRET_ACCESS_KEY=xyz", "AWS_SECRET_ACCESS_KEY=[REDACTED]"),
        ('{"password": "hunter2"}', '{"password": [REDACTED]}'),
        ('{"api_key":"k"}', '{"api_key":[REDACTED]}'),
        ("Authorization: Bearer abc", "Authorization: Bearer [REDACTED]"),
    ],
)
def test_redact_env_json_and_header_forms(raw, expected):
    assert redact(raw) == expected


@pytest.mark.parametrize(
    "prose",
    ["bearer authentication is used", "Bearer tokens are short-lived", "see the Bearer scheme"],
)
def test_redact_bearer_prose_unchanged(prose):
    assert redact(prose) == prose


def test_plain_escapes_markup_once_and_keeps_inline_rules():
    from session_verdict.text import plain

    assert plain("a\\b <c> [d] `e`\nf *g* _h_") == "a\\\\b \\<c> \\[d\\] 'e'\\x0af \\*g\\* _h_"


def test_untrusted_drops_invisible_characters_then_redacts():
    from session_verdict.text import untrusted

    assert untrusted("gh\u200bp_" + "a" * 36 + " <x>") == "[REDACTED] <x>"
    assert untrusted(None) == "None"


def test_c1_and_del_are_escaped_like_c0():
    from session_verdict.text import inline, json_text, plain

    raw = "a\x1b[31mb\u009b31mc\x7fd\u0085e\u00a0f"
    assert inline(raw) == "a\\x1b[31mb\\x9b31mc\\x7fd\\x85e\u00a0f"
    assert plain(raw) == "a\\x1b\\[31mb\\x9b31mc\\x7fd\\x85e\u00a0f"
    assert quote(raw) == '"a[31mb31mcde\u00a0f"'
    text = json_text(json.dumps({"k": raw}, ensure_ascii=False))
    assert not any("\x7f" <= ch <= "\x9f" or ch < " " for ch in text)
    assert "\\u009b" in text and "\\u007f" in text and json.loads(text) == {"k": raw}


def test_scrub_removes_the_arabic_letter_mark_soft_hyphen_and_mongolian_vowel_separator():
    assert scrub("a\u061cb\u00adc\u180ed") == ("abcd", 3)


def test_a_quote_cut_at_words_never_ends_mid_word():
    assert quote("add a one-line docstring please", 20, words=True) == '"add a one-line..."'
    assert quote("add a one-line docstring please", 18) == '"add a one-line ..."'  # without it, as before
    assert quote("add a one-line docstring", 17, words=True) == '"add a one-line..."'
    assert quote("x" * 30, 10, words=True) == '"xxxxxxx..."'  # nothing to cut at
