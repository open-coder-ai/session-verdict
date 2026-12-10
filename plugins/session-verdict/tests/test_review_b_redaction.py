"""Review group B, item 6: redaction of the secret shapes the first set missed."""
import json
import multiprocessing
import re
from dataclasses import replace
from pathlib import Path

import pytest
from test_export import all_claims, outcome
from test_report import timeline

from session_verdict.export import record_json
from session_verdict.text import redact

DATA = Path(__file__).parent.parent / "src" / "session_verdict" / "data"

# item 6: redaction


SLACK = "xox" + "b-123456789012-abcdefABCDEF"
GOOGLE = "AIza" + "SyA-9_cdefGHIJKLMNOPQRSTUVWXYZ01234"
STRIPE = "sk_" + "live_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
JWT = ".".join(["eyJ" + "hbGciOiJIUzI1NiJ9", "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0", "dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk"])
NPM = "npm_" + "aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bD1fG3hJ5"
AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCY" + "EXAMPLEKEY"
PEM_BODY = "MIIEowIBAAKCAQEA\nabcdef"
PEM_BEGIN = "-----BEGIN " + "PRIVATE KEY-----"

# name, text holding a secret, the same text redacted
REDACTIONS = [
    ("slack_a", "xox" + "a-123456789012-abcdefABCDEF", "[REDACTED]"),
    ("slack_b", SLACK, "[REDACTED]"),
    ("slack_p", "xox" + "p-123456789012-abcdefABCDEF", "[REDACTED]"),
    ("slack_r", "xox" + "r-123456789012-abcdefABCDEF", "[REDACTED]"),
    ("slack_s", "xox" + "s-123456789012-abcdefABCDEF", "[REDACTED]"),
    ("google_api_key", GOOGLE, "[REDACTED]"),
    ("stripe_secret", STRIPE, "[REDACTED]"),
    ("stripe_restricted", "rk_" + "live_" + "A1b2C3d4E5f6G7h8I9j0K1l2", "[REDACTED]"),
    ("jwt", JWT, "[REDACTED]"),
    ("npm_token", NPM, "[REDACTED]"),
    ("url_userinfo_postgres", "postgres://app:s3cr3tpw@db.internal:5432/x", "postgres://app:[REDACTED]@db.internal:5432/x"),
    ("url_userinfo_https", "https://bot:hunter2@example.com/a", "https://bot:[REDACTED]@example.com/a"),
    ("url_userinfo_odd_scheme", "git+ssh://u:p%40ss@h/r.git", "git+ssh://u:[REDACTED]@h/r.git"),
    ("url_userinfo_empty_user", "redis://:pw@cache:6379", "redis://:[REDACTED]@cache:6379"),
    ("url_userinfo_at_in_password", "ftp://u:p@ss@host/f", "ftp://u:[REDACTED]@host/f"),
    ("passwd", "passwd=hunter2", "passwd=[REDACTED]"),
    ("pw", "pw=hunter2", "pw=[REDACTED]"),
    ("pwd", "pwd=hunter2", "pwd=[REDACTED]"),
    ("secret", "secret=hunter2", "secret=[REDACTED]"),
    ("token", "token=hunter2", "token=[REDACTED]"),
    ("api_key", "api_key=hunter2", "api_key=[REDACTED]"),
    ("authorization_basic", "Authorization: Basic dXNlcjpwdw==", "Authorization: Basic [REDACTED]"),
    ("authorization_bearer", "Authorization: Bearer abc.def", "Authorization: Bearer [REDACTED]"),
    ("authorization_basic_header_flag", "curl -H 'Authorization: Basic dXNlcjpwdw==' u",
     "curl -H 'Authorization: Basic [REDACTED]' u"),
    ("aws_secret_by_shape", AWS_SECRET, "[REDACTED]"),
]


@pytest.mark.parametrize(("name", "text", "expected"), REDACTIONS, ids=[r[0] for r in REDACTIONS])
def test_each_new_redaction_shape(name, text, expected):
    assert redact(f"before {text} after") == f"before {expected} after"


def test_a_pem_block_with_no_end_line_is_redacted_to_the_end_of_the_text():
    text = f"key:\n-----BEGIN {'OPENSSH'} PRIVATE KEY-----\n{PEM_BODY}\nand more text"
    assert redact(text) == "key:\n[REDACTED]"
    assert redact(PEM_BEGIN) == "[REDACTED]"


def test_a_pem_block_with_an_end_line_keeps_the_text_after_it():
    text = f"-----BEGIN {'RSA'} PRIVATE KEY-----\n{PEM_BODY}\n-----END {'RSA'} PRIVATE KEY-----\nafter"
    assert redact(text) == "[REDACTED]\nafter"


@pytest.mark.parametrize("secret", [SLACK, GOOGLE, STRIPE, JWT, NPM, "ghp_" + "a" * 36, "github_pat_" + "b" * 40],
                         ids=["slack", "google", "stripe", "jwt", "npm", "github", "github_fine_grained"])
def test_a_token_glued_to_other_text_is_still_redacted(secret):
    assert redact(f"session_{secret}") == "session_[REDACTED]"


def test_forty_hex_ids_and_prose_are_not_redacted():
    for text in ["a" * 40, "0123456789abcdef" * 4, "1c2d3e4" + "f" * 33, "see https://example.com/a/b for more",
                 "user@example.com", "https://example.com:8080/x", "the pw field", "ssh://host/path:22"]:
        assert redact(text) == text


@pytest.mark.parametrize("command", [
    f"curl -H 'Authorization: Basic dXNlcjpwdw==' https://x/{SLACK}",
    f"psql postgres://app:s3cr3tpw@db/x && echo {STRIPE}",
    f"npm config set //registry/:_authToken {NPM} && AWS={AWS_SECRET} {JWT}",
    f"pwd=hunter2 secret=hunter2 passwd=hunter2 pw=hunter2 {GOOGLE} {PEM_BEGIN}\n{PEM_BODY}",
], ids=["basic_and_slack", "url_and_stripe", "npm_aws_jwt", "assignments_google_pem"])
def test_the_commands_of_record_events_are_redacted(command):
    o = outcome()
    tl = timeline(o)
    event = tl.events[0]
    tl.events[0] = replace(event, detail={**event.detail, "command": command})
    text = record_json(o, tl, all_claims(o))
    shown = json.loads(text)["events"][0]["detail"]["command"]
    assert "[REDACTED]" in shown
    for secret in (SLACK, STRIPE, NPM, AWS_SECRET, JWT, GOOGLE, "hunter2", "s3cr3tpw", "dXNlcjpwdw==", PEM_BODY):
        assert secret not in text


def _sub(pattern: str, text: str) -> None:
    """Run one pattern over text; used in a child process so a runaway one can be stopped."""
    re.compile(pattern).sub("[REDACTED]", text)


def _finishes(pattern: str, text: str, seconds: float = 1.0) -> bool:
    """Whether pattern.sub(text) returns within seconds; a child that overruns is terminated."""
    child = multiprocessing.get_context("fork").Process(target=_sub, args=(pattern, text))
    child.start()
    child.join(seconds)
    alive = child.is_alive()
    if alive:
        child.terminate()
        child.join()
    return not alive


_MB = 1_000_000
ADVERSARIAL = {
    "letters": "a" * _MB,
    "token_run": "token" * (_MB // 5),
    "password_run": "password=" * (_MB // 9),
    "key_run": "api_key" * (_MB // 7),
    "begin_run": PEM_BEGIN * (_MB // 27),
    "begin_spaces": "-----BEGIN " + " " * _MB,
    "scheme_run": "://u:" * (_MB // 5),
    "scheme_letters": "a" * (_MB // 2) + "://" + "a" * (_MB // 2),
    "user_run": "://u:" + "a:" * (_MB // 2),
    "bearer_run": "Bearer " * (_MB // 7),
    "authorization_run": "Authorization: " * (_MB // 15),
    "jwt_run": "eyJ" + "a." * (_MB // 2),
    "prefix_run": "xoxb-" * (_MB // 5) + "sk-" * (_MB // 30) + "AIza" * (_MB // 40),
    "base64_run": "aA1/" * (_MB // 4),
    "spaces": " " * _MB,
    "pw_run": "pw" * 500_000,
    "pwd_run": "pwd" * 400_000,
    "passwd_run": "passwd" * 250_000,
    "pw_dash_run": "pw-" * 333_333,
    "pw_underscore_run": "pw_" * 333_333,
    "pw_x_run": "pwx" * 333_333,
}


@pytest.mark.parametrize("entry", json.loads((DATA / "redaction.json").read_text())["patterns"],
                         ids=lambda e: e["name"])
def test_no_redaction_pattern_backtracks_on_a_one_megabyte_string(entry):
    slow = [name for name, text in ADVERSARIAL.items() if not _finishes(entry["pattern"], text)]
    assert slow == []


def test_redaction_data_names_are_unique_and_each_has_a_sample():
    patterns = json.loads((DATA / "redaction.json").read_text())["patterns"]
    names = [p["name"] for p in patterns]
    assert len(names) == len(set(names)) and all(p.get("sample") or p.get("sample_parts") for p in patterns)
    assert {"slack_token", "google_api_key", "stripe_key", "jwt", "npm_token", "url_userinfo", "aws_secret_key"} <= set(
        names)
