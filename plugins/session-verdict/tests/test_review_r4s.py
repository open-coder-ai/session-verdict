"""Review PR 11 round 4 security: bundled-flag redaction is linear (S-A); more credentials per command (S-B)."""
import json
import multiprocessing
from pathlib import Path

import pytest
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
    child = multiprocessing.get_context("fork").Process(target=_sub, args=(pattern, text))
    child.start()
    child.join(seconds)
    alive = child.is_alive()
    if alive:
        child.terminate()
        child.join()
    return not alive and child.exitcode == 0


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
    slow = [name for name in names if not _finishes(entry["pattern"], shapes[name], 10.0)]
    assert slow == []


@pytest.mark.parametrize("name", ["user_option", "curl_cookie_option", "httpie_auth", "sshpass_password", "mysql_password_attached"])
def test_a_flag_run_of_four_megabytes_is_linear(name):
    pattern = next(p["pattern"] for p in PATTERNS if p["name"] == name)
    slow = [f"{c}{letter}" for c in ("curl", "http", "wget", "mysql", "sshpass") for letter in "abpu"
            if not _finishes(pattern, f"{c} -" + letter * (4 * _MB), 10.0)]
    assert slow == []


def test_redact_is_fast_on_the_reported_shape():
    import time
    for text in ("curl -" + "b" * 40_000, "curl -" + "u" * 40_000, "http -" + "a" * 40_000, "wget -" + "u" * 40_000):
        start = time.perf_counter()
        redact(text)
        assert time.perf_counter() - start < 1.0
