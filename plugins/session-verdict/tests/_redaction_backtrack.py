"""Shared by test_review_b_redaction_backtrack_{0,1,2}.py: the one-megabyte backtracking check, written once."""
import json
import re
from pathlib import Path

from childrun import finishes

DATA = Path(__file__).parent.parent / "src" / "session_verdict" / "data"
PEM_BEGIN = "-----BEGIN " + "PRIVATE KEY-----"
PATTERNS = json.loads((DATA / "redaction.json").read_text())["patterns"]
SLICES = 3


def _sub(pattern: str, text: str) -> None:
    """Run one pattern over text; used in a child process so a runaway one can be stopped."""
    re.compile(pattern).sub("[REDACTED]", text)


def _finishes(pattern: str, text: str, seconds: float = 1.0) -> bool:
    """Whether pattern.sub(text) returns within seconds; a child that overruns is terminated."""
    return finishes(_sub, (pattern, text), seconds)[0]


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


def check_no_backtracking(entry):
    slow = [name for name, text in ADVERSARIAL.items() if not _finishes(entry["pattern"], text)]
    assert slow == []
