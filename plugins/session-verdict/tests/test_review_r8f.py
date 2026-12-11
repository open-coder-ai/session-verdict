"""Review R8f: comments tied to code in the formatter rule, redaction of unparsable quoting, export cut, license form."""
import pytest
from test_review_r8b import formatted


@pytest.mark.parametrize(("before", "after"), [
    ("#!/usr/bin/python\nx = 1\n", "# !/usr/bin/python\nx = 1\n"),
    ("b = foo()  # noqa\nc = 2\n", "b = foo()\nc = 2  # noqa\n"),
    ("x = 1  # type: ignore\ny = 2\n", "x = 1\ny = 2  # type: ignore\n"),
    ("# coding: latin-1\nx = 1\ny = 2\nz = 3\n", "x = 1\ny = 2\n# coding: latin-1\nz = 3\n"),
    ("a = 1\n# note\nb = 2\n", "a = 1\nb = 2\n# note\n"),
    ("def f():\n    a = 1\n    # n\n    b = 2\n", "def f():\n    a = 1\n    b = 2\n    # n\n"),
    ("a = 1\n\n\n# n\nb = 2\n", "# n\na = 1\n\n\nb = 2\n"),
    ("#!/bin/sh\nx = 1\n", "\n#!/bin/sh\nx = 1\n"),
    ("x = 1\n#:doc\n", "x = 1\n# :doc\n"),
])
def test_a_comment_moved_to_other_code_is_a_real_edit(tmp_path, before, after):
    a = formatted(tmp_path, before, after, path="a.py")
    assert a.unattributed and {h.path for h in a.unattributed} == {"a.py"} and a.uncompared == ()


@pytest.mark.parametrize(("before", "after"), [
    ("x = [1,2,\n 3,  # one\n 4]\n", "x = [\n    1,\n    2,\n    3,  # one\n    4,\n]\n"),
    ("a = 1\n#:doc\n#!x\nb = 2  #k\n", "a = 1\n#:doc\n#!x\nb = 2  # k\n"),
    ("def f():\n    a = 1\n\n    # n\n    b = 2\n", "def f():\n    a = 1\n    # n\n    b = 2\n"),
    ("# coding: utf-8\nx = 1\n", "# coding: utf-8\nx   =   1\n"),
])
def test_a_formatter_move_inside_one_statement_is_formatter_only(tmp_path, before, after):
    a = formatted(tmp_path, before, after, path="a.py")
    assert a.unattributed == () and a.uncompared == ()


def test_a_formatter_that_moves_a_trailing_comment_to_a_line_with_other_tokens_is_not_compared(tmp_path):
    before = ("#!/usr/bin/env python\n#comment\nimport os\n@dec\n#above\ndef f(a,b,  c):\n    return g(a,\n b)  # t\n")
    after = ("#!/usr/bin/env python\n# comment\nimport os\n\n\n@dec\n# above\ndef f(a, b, c):\n    return g(\n        a, b\n    )  # t\n")
    assert formatted(tmp_path, before, after, path="a.py").uncompared == ("a.py",)


# redaction: quoting that cannot be parsed safely loses the rest of its line

import time

from session_verdict.text import redact

PW = "hun" + "ter2" + "Zq"


@pytest.mark.parametrize("command", [
    'curl "unterminated; -u alice:%s',
    'curl -u alice:"%s',
    "curl -u alice:'%s",
    "curl $'a\\'b;c' -u u:%s",
    "curl `echo a;b` -u u:%s",
    "curl -u alice:hun\\\nter2%s",
    "wget 'open; --user u --password %s",
    "curl \"open \\\n -u u:%s",
])
def test_a_secret_after_quoting_that_cannot_be_parsed_is_redacted(command):
    out = redact(command.replace("%s", PW + "x"))
    assert PW not in out and "ter2" not in out and "[REDACTED" in out


def test_the_line_after_unparsed_quoting_is_kept_and_a_parsed_command_is_not_marked():
    assert redact("curl $'a;b' -u a:b\nnext line").endswith("\nnext line")
    out = redact(f"curl 'a;b' -u u:{PW}; ls `pwd`")
    assert out.startswith("curl 'a;b' -u [REDACTED]") and out.endswith("ls `pwd`") and PW not in out
    assert "not parsed" not in redact(f"curl `echo a` -u u:{PW}") and PW not in redact(f"curl `echo a` -u u:{PW}")


def _seconds(text, runs=3):
    """The fastest of a few runs: a pause on a busy runner lengthens one run, not all of them."""
    best = float("inf")
    for _ in range(runs):
        start = time.perf_counter()
        redact(text)
        best = min(best, time.perf_counter() - start)
    return best


# Held to a ratio of the plain-text time measured in the same process, not to seconds, so a slow runner moves both
# sides together. Measured on Linux (20 runs): 0.31 to 0.37 of plain text. 1.6 is the multiplier the neighbouring
# 4 MB test in test_review_r6.py allows; a quadratic or per-character-restart regression is many times plain text.
RATIO_BOUND = 1.6


@pytest.mark.parametrize("shape", ['curl "; ' * 500_000, "curl" + " " * 4_000_000], ids=["quote_run", "spaces"])
def test_four_megabytes_of_a_command_shape_redact_near_the_floor_of_plain_text(shape):
    floor = _seconds("x" * 4_000_000)
    seconds = _seconds(shape)
    assert seconds < RATIO_BOUND * floor, f"{seconds:.2f} s is {seconds / floor:.2f} times plain text ({floor:.2f} s)"


# export: the cut names what it dropped and is found in a bounded number of dumps

import json

from session_verdict import export


def synthetic(monkeypatch, events, claims=0):
    """Make the exporter read a record of the given number of events and final claims."""
    record = {"record_schema": 1, "events": [{"seq": i, "kind": "shell", "detail": {"command": f"echo {i}" + "x" * (i % 50)}}
                                             for i in range(events)],
              "claims": {"final": [{"id": i, "text": "claim " + "y" * 100} for i in range(claims)], "earlier": [],
                         "reports": {"a": [{"id": 1}]}},
              "judgements": [{"claim_id": 1}], "reruns": [], "mismatches": [], "verdict": "done"}
    monkeypatch.setattr(export, "_record", lambda *a: json.loads(json.dumps(record)))
    return len(export._dump(record).encode())


def test_the_cut_says_which_sections_were_cut_or_dropped(monkeypatch):
    size = synthetic(monkeypatch, 2000, claims=5)
    text, kept, total = export.bounded_record(None, None, None, size // 2)
    cut = json.loads(text)["truncated"]
    assert 0 < kept < total == 2000 and len(text.encode()) <= size // 2
    assert cut["sections_cut"] == ["events"] and cut["sections_dropped"] == {}
    text, kept, total = export.bounded_record(None, None, None, 700)
    cut = json.loads(text)["truncated"]
    assert len(text.encode()) <= 700 and cut["sections_dropped"] == {"claims": 6, "judgements": 1}
    assert json.loads(text)["claims"] == {"final": [], "earlier": [], "reports": {}}


def test_the_cut_needs_a_bounded_number_of_full_dumps(monkeypatch):
    events = [{"seq": i, "kind": "shell", "detail": {"command": "x" * (100_000 if i < 20 else 1)}} for i in range(30_000)]
    record = {"record_schema": 1, "events": events, "claims": {"final": [], "earlier": [], "reports": {}},
              "judgements": [], "reruns": [], "mismatches": [], "verdict": "done"}
    monkeypatch.setattr(export, "_record", lambda *a: json.loads(json.dumps(record)))
    size = len(export._dump(record).encode())
    big, real = [], export._dump

    def counting(value):
        text = real(value)
        big.append(len(text) > size // 4)
        return text

    monkeypatch.setattr(export, "_dump", counting)
    for cap in (size - 100, size - 500_000, 2_050_000):
        big.clear()
        text, _, _ = export.bounded_record(None, None, None, cap)
        assert len(text.encode()) <= cap and sum(big) <= 4


def test_the_license_is_written_in_the_form_old_and_new_setuptools_accept():
    from pathlib import Path
    text = Path(__file__).parent.parent.joinpath("pyproject.toml").read_text(encoding="utf-8")
    assert 'license = {text = "Apache-2.0"}' in text.splitlines() and 'license = "Apache-2.0"' not in text.splitlines()
