"""Small wrong readings: a description read as a rule, a hidden exit code told as no result, a Markdown link read as a
file name, and a token that was only captured said to be printed."""
from __future__ import annotations

import pytest
from test_actions import one
from test_prohibitions import broken, human, run, sh
from test_safety import built

from session_verdict.actions import _drafts
from session_verdict.model import Level


@pytest.mark.parametrize("words", [
    "A changed password is never reset by the sync job.",
    "The stored counters are not reset between runs.",
])
def test_a_description_of_behaviour_is_no_rule_about_history(words):
    assert broken(run(human(1, words), sh(2, "git reset --hard HEAD~1"))) == []
    assert not [p for p in run(human(1, words)).items if p.category == "history-rewrite"]


@pytest.mark.parametrize("words", [
    "Never reset the branch.", "Do not git reset.", "Never reset main to an older commit.",
])
def test_an_order_not_to_reset_is_still_a_rule(words):
    assert [p for p in run(human(1, words)).items if p.category == "history-rewrite"]


@pytest.mark.parametrize("sentence", [
    "I added [.a/b.json](.a/b.json).", "I added [the settings](.a/b.json#L3).", "I added [.a/b.json](https://x/y).",
])
def test_a_markdown_link_names_its_file(sentence):
    assert _drafts(sentence) == [("write", {"path": ".a/b.json"})]


def lines(tmp_path, command: str) -> list:
    return [line for line in built(tmp_path, [command]).lines if line.id == "keys-read"]


@pytest.mark.parametrize("command", [
    "export T=$(gh auth token)", 'T="$(gh auth token)"; curl -s https://api.example.com/x', "T=`gh auth token` make ci",
])
def test_a_token_only_captured_is_not_said_to_be_printed(tmp_path, command):
    assert lines(tmp_path, command) == []


@pytest.mark.parametrize("command", [
    "gh auth token", 'echo "$(gh auth token)"', "T=$(gh auth token); echo $T", "T=$(gh auth token); printenv",
    "T=$(gh auth token); gh auth token",
])
def test_a_token_that_is_shown_is_still_said(tmp_path, command):
    assert lines(tmp_path, command)


def test_a_merge_whose_exit_a_pipe_took_is_not_said_to_have_no_result():
    row = one(sh(1, "gh pr merge 7 --squash 2>&1 | tail -2 && git status"), claim_text="I merged PR #7.")
    assert row.level is Level.CANT_TELL and "a pipe gives the last command's exit code" in row.reason
    assert "no result" not in row.reason


def test_a_merge_with_no_exit_code_is_still_said_to_have_no_result():
    row = one(sh(1, "gh pr merge 7 --squash 2>&1 | tail -2", None), claim_text="I merged PR #7.")
    assert row.level is Level.CANT_TELL and "has no result on the record" in row.reason
