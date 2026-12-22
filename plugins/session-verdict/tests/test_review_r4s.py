"""Review PR 11 round 4 security: bundled-flag redaction is linear (S-A); more credentials per command (S-B)."""
import json
from pathlib import Path

import pytest
from childrun import finishes, finishes_each
from growth import assert_linear
from test_review_b_redaction import _MB

from session_verdict.text import redact

DATA = Path(__file__).parent.parent / "src" / "session_verdict" / "data"
PW = "hun" + "ter2" + "Zq"
COMMAND_NAMES = {"user_option", "mysql_password_attached", "sshpass_password", "login_password", "curl_cookie_option", "httpie_auth",
                 "redis_password"}
PATTERNS = json.loads((DATA / "redaction.json").read_text())["patterns"]
COMMANDS = ["curl", "http", "mysql", "sshpass", "docker login", "redis-cli", "x"]
LETTERS = "abpuA"


def _sub(pattern, text):
    """pattern.sub over text, run in a child process."""
    import re
    re.compile(pattern).sub("", text)


def _finishes(pattern: str, text: str, seconds: float) -> bool:
    """Whether the pattern's sub over text returns within seconds; a child that overruns is terminated."""
    done, code = finishes(_sub, (pattern, text), seconds)
    return done and code == 0


def _runs(size: int) -> dict[str, str]:
    """Adversarial shapes for the bundled-flag patterns: a run of one flag letter after each command, and other runs."""
    shapes = {f"{c}_{letter}": f"{c} -" + letter * size for c in COMMANDS for letter in LETTERS}
    for c in ("curl", "mysql", "docker login"):
        shapes[f"{c}_dashes"] = f"{c} " + "-" * size
        shapes[f"{c}_spaces"] = f"{c} -u" + " " * size
        shapes[f"{c}_flag_run"] = f"{c} " + "-u " * (size // 3)
        shapes[f"{c}_bundle_run"] = f"{c} " + "-uuuu " * (size // 6)
        shapes[f"{c}_continuations"] = f"{c} -u" + "\\\n" * (size // 2)
        shapes[f"{c}_quotes"] = f"{c} -u" + "'" * size
        shapes[f"{c}_dquotes"] = f"{c} -u\"" + "a" * size
        shapes[f"{c}_colons"] = f"{c} -u" + ":" * size
        shapes[f"{c}_equals"] = f"{c} -b" + "=" * size
        shapes[f"{c}_repeat_cmd"] = (f"{c} -" + "u" * 20 + " ") * (size // 30)
    return shapes


@pytest.mark.parametrize("entry", PATTERNS, ids=lambda e: e["name"])
def test_no_pattern_is_slow_on_a_megabyte_of_a_bundled_flag_shape(entry):
    shapes = _runs(_MB)
    # the command patterns get every shape; the others a sample of them, as no flag letter reaches them
    names = list(shapes) if "tail" in entry or entry["name"] in COMMAND_NAMES else list(shapes)[:14]
    done = finishes_each(_sub, ((entry["pattern"], shapes[name]) for name in names), 10.0)
    slow = [name for name, ok in zip(names, done, strict=True) if not ok]
    assert slow == []


@pytest.mark.parametrize("name", ["user_option", "curl_cookie_option", "httpie_auth", "sshpass_password", "mysql_password_attached"])
def test_a_flag_run_of_four_megabytes_is_linear(name):
    pattern = next(p["pattern"] for p in PATTERNS if p["name"] == name)
    runs = [(c, letter) for c in ("curl", "http", "wget", "mysql", "sshpass") for letter in "abpu"]
    done = finishes_each(_sub, ((pattern, f"{c} -" + letter * (4 * _MB)) for c, letter in runs), 10.0)
    slow = [f"{c}{letter}" for (c, letter), ok in zip(runs, done, strict=True) if not ok]
    assert slow == []


def test_redact_is_fast_on_the_reported_shape():
    for head, letter in (("curl", "b"), ("curl", "u"), ("http", "a"), ("wget", "u")):
        assert_linear(redact, lambda n, head=head, letter=letter: f"{head} -" + letter * n, 5_000,
                      label=f"{head} -{letter}")
