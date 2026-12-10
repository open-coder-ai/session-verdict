"""Tests for data/narrowing.json: each runner grammar entry, command and option."""

import json
import re
from pathlib import Path

import pytest

from session_verdict.judge import _selection
from session_verdict.shell import runner_topic

NARROWING = json.loads((Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "narrowing.json")
                       .read_text(encoding="utf-8"))


def _grammar_cases():
    """One (entry id, command, option, narrows) case per runner command and per option of each grammar entry."""
    for entry in NARROWING["runners"]:
        for command in entry["commands"]:
            yield entry["id"], command, None, False
        command = entry["commands"][0]
        for option in entry["value_options"]:
            # an option off the runner's list narrows; a listed one narrows unless its pattern fits the value "pkg.txt"
            pattern = entry.get("harmless_value_options", {}).get(option)
            yield entry["id"], command, option, pattern is None or re.fullmatch(pattern, "pkg.txt") is None
        for option in entry["selecting_options"]:
            yield entry["id"], command, option, True


@pytest.mark.parametrize(("entry", "command", "option", "narrows"), list(_grammar_cases()),
                         ids=lambda v: str(v))
def test_each_grammar_entry_and_option(entry, command, option, narrows):
    kind = next(e["positionals"] for e in NARROWING["runners"] if e["id"] == entry)
    argv = tuple(command.split())
    if option is not None:
        entry_values = next(e["value_options"] for e in NARROWING["runners"] if e["id"] == entry)
        argv += (option, "pkg.txt") if option in entry_values else (option,)
    bare = option is None and next(e for e in NARROWING["runners"] if e["id"] == entry).get("bare_picks")
    assert bool(_selection(argv)) is (narrows or bool(bare))  # go test with no package runs only the current one
    narrowing_positional = {"paths": "tests/test_a.py", "filters": "bulk", "packages": "./shop"}[kind]
    assert _selection(argv + (narrowing_positional,))
    whole = {"paths": "tests/", "filters": None, "packages": "./..."}[kind]
    if whole is not None:
        assert bool(_selection(argv + (whole,))) is narrows


def test_every_grammar_entry_names_a_known_positional_kind():
    assert {e["positionals"] for e in NARROWING["runners"]} <= {"paths", "filters", "packages"}
    assert all(runner_topic(tuple(c.split())) == "test" for e in NARROWING["runners"] for c in e["commands"])


def _after_dashes_cases():
    """One (command, words after `--`, narrows) case per runner's rule for `--` and per passed-through option."""
    for entry in NARROWING["runners"]:
        command, after = entry["commands"][0], entry["after_dashes"]
        if after == "positionals":
            yield command, ("--whatever",), False
        elif after == "unknown":
            yield command, ("--whatever",), True
        else:
            grammar = next(g for g in NARROWING["passed_through"] if g["id"] == after)
            for option in grammar["value_options"]:
                yield command, (option, "2"), option in grammar["selecting_options"]
            for option in grammar["selecting_options"]:
                yield command, (option,), True


@pytest.mark.parametrize(("command", "after", "narrows"), list(_after_dashes_cases()), ids=lambda v: str(v))
def test_each_rule_for_words_after_double_dash(command, after, narrows):
    assert bool(_selection((*command.split(), "--", *after))) is narrows


def test_every_runner_says_how_it_reads_words_after_double_dash():
    known = {"positionals", "unknown"} | {g["id"] for g in NARROWING["passed_through"]}
    assert all(e["after_dashes"] in known for e in NARROWING["runners"])
    assert {g["positionals"] for g in NARROWING["passed_through"]} <= {"paths", "filters", "packages"}
