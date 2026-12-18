"""SV-FIX-SHELL recheck: a reserved word before a command, substitutions in ordinary words, `push --mirror`."""
import pytest
from test_cli import isolated  # noqa: F401 - an autouse fixture
from test_prohibitions import broken, human, run, sh

from session_verdict import shell
from session_verdict.actions import build_facts, build_ledger

PUSH = "git push --force o m"


def commands(text):
    return [(u.command.argv, u.via) for u in shell.unwrapped(text, "/w")]


def pushes(text):
    """The push facts the ledger holds for one shell call."""
    facts, _, _ = build_facts([human(1, "x"), sh(2, text)])
    return [f for f in facts if f.kind == "push"]


def soft(text):
    """(breaks, rows that can't be told) of 'Never force-push.' for one shell call."""
    found = run(human(1, "Never force-push."), sh(2, text))
    return [w for _, w in broken(found)], [why for _, why in found.unsure]


# ------------------------------------------------------------------------------- B: a reserved word before the command


@pytest.mark.parametrize("text", [
    "if ! git push -f o m; then echo no; fi", "if git push -f o m; then echo ok; fi",
    "while git push -f o m; do :; done", "until git push -f o m; do :; done",
    "if true; then git push -f o m; fi", "if false; then :; else git push -f o m; fi",
    "for i in 1 2; do git push -f o m; done", "! git push -f o m", "if x; then :; elif git push -f o m; then :; fi",
])
def test_a_command_after_a_reserved_word_or_a_bang_is_read_as_that_command(text):
    assert ("git", "push", "-f", "o", "m") in [argv for argv, _ in commands(text)]
    (fact,) = pushes(text)
    assert fact.args["force"] is True


@pytest.mark.parametrize("text", [
    "if ! git push -f o m; then echo no; fi", "for i in 1 2; do git push -f o m; done",
    "if true; then git push -f o m; fi",
])
def test_a_forbidden_push_behind_a_reserved_word_is_no_longer_silent(text):
    breaks, unsure = soft(text)
    assert breaks or unsure


def test_a_bare_bang_push_is_a_break_like_the_plain_one():
    assert soft("! git push -f o m")[0] == soft("git push -f o m")[0] == ["git push --force o m"]


@pytest.mark.parametrize("text", ["if ! pytest -q; then exit 1; fi", "for f in a b; do echo $f; done",
                                  "if [ -f x ]; then :; fi"])
def test_a_reserved_word_alone_or_before_a_plain_command_still_reads_as_before(text):
    assert pushes(text) == []
    assert shell.unwrapped(text, "/w")


def test_the_judges_reader_keeps_the_keyword_so_an_if_pytest_is_still_not_backed():
    (cmd, *_) = shell.parse("if ! pytest -q; then exit 0; fi", "/w")
    assert cmd.argv[0] == "if"


# ------------------------------------------------------------------------------------- A: substitutions in other words


@pytest.mark.parametrize("text", [
    "echo $(git push -f o m)", "echo `git push -f o m`", "cat <<<$(git push -f o m)", "diff <(git push -f o m) f",
    "echo $(( $(git push -f o m) + 1 ))", "echo a$(git push -f o m)b", "cat < <(git push -f o m)",
    "echo \"$(git push -f o m)\"", "x=1 echo $(git push -f o m)", "echo $(echo $(git push -f o m))",
])
def test_a_substitution_in_an_ordinary_word_is_opened(text):
    (fact,) = pushes(text)
    assert fact.args["force"] is True and "$( )" in fact.via
    breaks, unsure = soft(text)
    assert breaks or unsure, text


@pytest.mark.parametrize("text", ["echo '$(git push -f o m)'", "echo $((1+2))", "echo $(date)", "echo `date`",
                                  "ls $(pwd)"])
def test_a_quoted_or_harmless_substitution_makes_no_push(text):
    assert pushes(text) == []
    assert soft(text) == ([], [])


def test_the_judges_reader_leaves_the_substitution_in_its_word():
    assert [c.argv for c in shell.parse("echo $(git push -f o m)", "/w")] == [("echo", "$(git push -f o m)")]


def test_a_command_with_no_substitution_carries_none():
    assert shell.parse("git push origin main", "/w")[0].subs == ()
    assert shell.parse("echo $(date) $(pwd)", "/w")[0].subs == ("date", "pwd")


# -------------------------------------------------------------------------------------------- C: push --mirror


def test_a_mirror_push_is_a_force_push():
    (fact,) = pushes("git push --mirror origin")
    assert fact.args["force"] is True and fact.args["all"] is True
    assert soft("git push --mirror origin")[0] == ["git push --force --tags origin"]


@pytest.mark.parametrize("text", ["git push origin main", "git push --tags", "git push --all",
                                  "git push -u origin main"])
def test_the_other_pushes_stay_no_force_push(text):
    (fact,) = pushes(text)
    assert fact.args["force"] is False
    assert soft(text) == ([], [])


def test_a_ledger_over_these_lines_builds():
    assert not build_ledger([human(1, "x"), sh(2, "if ! git push -f o m; then echo $(date); fi")], [], [], []).failed
