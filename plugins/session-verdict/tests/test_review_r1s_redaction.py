"""PR 11 security, redaction: base64, wrapped secrets, key: values, more token shapes and option forms. Samples built here."""
import base64
import json
import multiprocessing
from dataclasses import replace
from pathlib import Path

import pytest
from test_export import all_claims, outcome
from test_report import timeline
from test_review_b_redaction import _MB, ADVERSARIAL, _finishes

from session_verdict.export import record_json
from session_verdict.text import redact

DATA = Path(__file__).parent.parent / "src" / "session_verdict" / "data"
OPENAI = "sk-" + "d" * 40
MIXED = "sk-" + "Qw3rTy9uIo" * 4
GITHUB = "ghp_" + "a" * 36
STRIPE_TEST = "sk_" + "test_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
STRIPE_RESTRICTED_TEST = "rk_" + "test_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
WEBHOOK = "whs" + "ec_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
GITLAB = "glp" + "at-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
SLACK_APP = "xa" + "pp-" + "1-A0123456789-1234567890123-abcdef0123456789"


def b64(text: str, urlsafe: bool = False) -> str:
    """text encoded as base64 (or base64url)."""
    return (base64.urlsafe_b64encode if urlsafe else base64.b64encode)(text.encode()).decode()


# base64 of a secret

@pytest.mark.parametrize("secret", [OPENAI, GITHUB, "password=hunter2", f"export TOKEN={OPENAI}"],
                         ids=["openai", "github", "assignment", "export"])
@pytest.mark.parametrize("urlsafe", [False, True], ids=["b64", "b64url"])
def test_a_base64_encoded_secret_is_redacted(secret, urlsafe):
    encoded = b64(secret, urlsafe)
    assert redact(f"echo {encoded} | base64 -d") == "echo [REDACTED] | base64 -d"


@pytest.mark.parametrize("pad", ["", "x", "xy"])
def test_a_base64_secret_at_any_alignment_is_redacted(pad):
    encoded = b64(pad + " " + OPENAI)
    assert OPENAI not in redact(encoded) and redact(encoded) == "[REDACTED]"


def test_base64_of_plain_text_and_binary_is_left_alone():
    plain = b64("the quick brown fox jumps over the lazy dog")
    binary = base64.b64encode(bytes(range(256))).decode()
    assert redact(plain) == plain and redact(binary) == binary
    assert redact("a" * 40) == "a" * 40


# a secret split over lines

@pytest.mark.parametrize("sep", ["\n", "\r\n", "\\\n"], ids=["lf", "crlf", "backslash"])
@pytest.mark.parametrize(("secret", "cut"), [(OPENAI, 20), (GITHUB, 10), (STRIPE_TEST, 12), (GITLAB, 15)],
                         ids=["openai", "github", "stripe_test", "gitlab"])
def test_a_secret_split_over_lines_is_redacted(secret, cut, sep):
    out = redact(f"before {secret[:cut]}{sep}{secret[cut:]} after")
    assert out == "before [REDACTED] after"


def test_a_secret_split_twice_is_redacted_and_other_lines_are_kept():
    out = redact(f"one:\n{OPENAI[:12]}\n{OPENAI[12:30]}\n{OPENAI[30:]}\n\ntwo")
    assert out == "one:\n[REDACTED]\n\ntwo"


def test_two_lines_of_ids_are_not_joined_into_a_secret():
    text = "Abcdefghij1234567890\nKlmnopqrst1234567890\nsk-\nshort"
    assert redact(text) == text


# key: values

@pytest.mark.parametrize("text", ["key: abcd1234efgh", "KEY=abcd1234efgh", '"key": "abcd1234efgh"', "ssh_key = 'abcd1234efgh'",
                                  "?key=abcd1234efgh&x=1"])
def test_a_key_value_is_redacted(text):
    assert "abcd1234efgh" not in redact(text)


def test_words_that_only_contain_key_are_left_alone():
    for text in ["monkey: banana", "the key to success", "keyboard: us", "hotkey is set"]:
        assert redact(text) == text


# more token shapes

@pytest.mark.parametrize("secret", [STRIPE_TEST, STRIPE_RESTRICTED_TEST, WEBHOOK, GITLAB, SLACK_APP],
                         ids=["sk_test", "rk_test", "whsec", "glpat", "xapp"])
def test_more_token_shapes_are_redacted(secret):
    assert redact(f"use {secret} now") == "use [REDACTED] now"
    assert redact(f"session_{secret}") == "session_[REDACTED]"


# L2: DB_PASS=, --password X, https://TOKEN@host, curl -u user:pw

@pytest.mark.parametrize(("text", "expected"), [
    ("DB_PASS=hunter2", "DB_PASS=[REDACTED]"),
    ("pass: hunter2 next", "pass: [REDACTED] next"),
    ("passphrase='hunter2 x'", "passphrase=[REDACTED]"),
    ("mysql --password hunter2 db", "mysql --password [REDACTED] db"),
    ("tool --token 'a b' go", "tool --token [REDACTED] go"),
    ("curl -u alice:hunter2 https://x", "curl -u [REDACTED] https://x"),
    ("curl --user alice:hunter2 https://x", "curl --user [REDACTED] https://x"),
    ("curl --user=alice:hunter2 https://x", "curl --user=[REDACTED] https://x"),
    ("curl -u 'alice:hunter 2' https://x", "curl -u [REDACTED] https://x"),
], ids=["db_pass", "pass_colon", "passphrase", "password_option", "token_option", "u", "user", "user_eq", "u_quoted"])
def test_option_and_assignment_forms_are_redacted(text, expected):
    assert redact(text) == expected


def test_a_token_as_the_whole_userinfo_of_a_url_is_redacted():
    url = "https://" + "A1b2C3d4E5f6G7h8I9j0" + "@github.com/x/y.git"
    assert redact(f"git clone {url}") == "git clone https://[REDACTED]@github.com/x/y.git"
    assert redact("git clone ssh://git@github.com/x/y.git") == "git clone ssh://git@github.com/x/y.git"


def test_options_that_are_not_secrets_are_left_alone():
    for text in ["pytest --password-file x", "tool --password --verbose", "git push -u origin main", "docker run -u 1000:1000",
                 "bypass the check", "compass north"]:
        assert redact(text) == text


@pytest.mark.parametrize("command", [
    f"echo {b64(MIXED)}",
    f"curl -u alice:hunter2 https://x && mysql --password hunter2 && DB_PASS=hunter2 key: hunter2 {WEBHOOK} {GITLAB}",
    f"echo {MIXED[:20]}\n{MIXED[20:]}",
], ids=["base64", "options", "wrapped"])
def test_the_commands_of_record_events_are_redacted(command):
    command = command.replace(OPENAI, MIXED)
    o = outcome()
    tl = timeline(o)
    event = tl.events[0]
    tl.events[0] = replace(event, detail={**event.detail, "command": command})
    text = record_json(o, tl, all_claims(o))
    for secret in (MIXED, b64(MIXED), "hunter2", WEBHOOK, GITLAB, MIXED[20:]):
        assert secret not in text


# linear time

EXTRA = {
    "key_run": "key:" * (_MB // 4),
    "pass_run": "pass=" * (_MB // 5),
    "option_run": "--password " * (_MB // 11),
    "user_run": "-u a:" * (_MB // 5),
    "userinfo_run": "://" + "a" * _MB,
    "userinfo_runs": "://aaaaaaaaaaaaaaaa" * (_MB // 19),
    "newlines": "a\n" * (_MB // 2),
    "continuations": "a\\\n" * (_MB // 3),
    "split_prefixes": "sk-\n" * (_MB // 4),
    "b64_words": "aaaaaaaaaaaaaaaaaaaaaaaa " * (_MB // 25),
    "b64_long": b64("p" * 700_000),
}


def _redact(text: str) -> None:
    """redact(text), run in a child process."""
    redact(text)


@pytest.mark.parametrize("name", [*ADVERSARIAL, *EXTRA])
def test_redact_as_a_whole_is_linear_on_a_one_megabyte_string(name):
    text = {**ADVERSARIAL, **EXTRA}[name]
    child = multiprocessing.get_context("fork").Process(target=_redact, args=(text,))
    child.start()
    child.join(20)
    alive = child.is_alive()
    if alive:
        child.terminate()
        child.join()
    assert not alive


@pytest.mark.parametrize("entry", json.loads((DATA / "redaction.json").read_text())["patterns"], ids=lambda e: e["name"])
def test_no_pattern_backtracks_on_the_new_adversarial_strings(entry):
    assert [n for n, text in EXTRA.items() if not _finishes(entry["pattern"], text)] == []
