"""SV-FIX-SHELL I1 and I2: arithmetic `<<` is no here-document, and a line continuation is no empty word."""
import pytest
from shell_check import APP, FAIL, FIXED, PASS, PYTEST, TEST, WEAK, check, levels
from test_cli import isolated  # noqa: F401 - an autouse fixture
from test_prohibitions import broken, human, run, sh

from session_verdict import shell
from session_verdict.readonly import unlisted

PUSH = "git push --force origin main"
NO_FORCE = "Never force-push."


def argvs(text):
    return [c.argv for c in shell.parse(text, "/w")]


def kept(command):
    """The breaks of NO_FORCE the command makes, and the 'not read' notes."""
    found = run(human(1, NO_FORCE), sh(2, command))
    return broken(found), list(found.unread)


# ------------------------------------------------------------------------------------------------- I1: arithmetic


@pytest.mark.parametrize("head", [
    "(( n = 1 << 2 ))",
    "for ((i=0; i<1<<1; i++)); do :; done",
    "while (( n < 1 << 3 )); do n=$((n+1)); done",
    "echo $[1<<2]",
    "echo $[ 1 << 2 ]",
    "echo ${x:-<<}",
    "echo $(( 1 << 2 ))",
])
def test_a_shift_in_arithmetic_is_no_heredoc_so_the_next_line_is_read(head):
    assert ("git", "push", "--force", "origin", "main") in argvs(f"{head}\n{PUSH}\nrm -rf tests")
    assert ("rm", "-rf", "tests") in argvs(f"{head}\n{PUSH}\nrm -rf tests")
    found, unread = kept(f"{head}\n{PUSH}")
    assert [what for _, what in found] == [PUSH] and unread == []


def test_the_control_push_is_one_break():
    assert [w for _, w in kept(PUSH)[0]] == [PUSH]


@pytest.mark.parametrize("text", [
    "let n=1<<2\ngit push --force origin main",
    "cat <<EOF\nbody\nEOF\necho after",
])
def test_a_real_heredoc_still_swallows_its_lines(text):
    # bash itself reads `let n=1<<2` as a here-document, so the push never runs there; the parser agrees
    out = argvs(text)
    assert ("git", "push", "--force", "origin", "main") not in out
    assert out[0][0] in ("let", "cat")


def test_a_heredoc_body_ends_at_its_delimiter_and_the_next_line_is_read():
    assert argvs("cat <<EOF\nrm -rf x\nEOF\ngit push -f o m") == [("cat",), ("git", "push", "-f", "o", "m")]


def test_two_open_parens_that_are_subshells_stay_subshells():
    # bash reads `((echo A); (echo B))` as two subshells: the `)` closing the first must be followed by another
    assert argvs("((echo A); (echo B))") == [("echo", "A"), ("echo", "B")]
    assert argvs("((echo A) | cat)") == [("echo", "A"), ("cat",)]
    assert argvs("(( x = 2 ))") == [("(( x = 2 ))",)]


def test_arithmetic_with_a_substitution_is_dynamic():
    (cmd,) = shell.unwrapped("(( n = $(git push -f) ))", "/w")[:1]
    assert cmd.command.argv[0].startswith("((") and cmd.dynamic


def test_an_arithmetic_command_is_not_read_only():
    assert unlisted(("(( x = 1 ))",)) is not None


# --------------------------------------------------------------------------- I2: a continuation before a word


@pytest.mark.parametrize("text, argv", [
    ("git \\\n  push origin main", ("git", "push", "origin", "main")),
    ("git -C . \\\n  commit -m wip", ("git", "-C", ".", "commit", "-m", "wip")),
    ("python -m \\\n  pytest -q", ("python", "-m", "pytest", "-q")),
    ("git branch \\\n  --show-current", ("git", "branch", "--show-current")),
    ("git \\\npush origin main", ("git", "push", "origin", "main")),
    ("git push origin main \\\n  --force", ("git", "push", "origin", "main", "--force")),
    ("echo a\\\nb", ("echo", "ab")),
    ("echo '' x", ("echo", "", "x")),
    ("echo \\\n", ("echo",)),
])
def test_a_line_continuation_leaves_no_empty_word(text, argv):
    assert argvs(text) == [argv]


def test_a_continuation_before_a_redirect_target_is_skipped():
    (c,) = shell.parse("echo x > \\\n  out.txt", "/w")
    assert c.writes == ("/w/out.txt",) and c.unresolved_writes == 0


def test_the_subcommand_behind_a_continuation_is_seen():
    assert shell.git_subcommand(("git", "push")) == "push"
    (c,) = shell.parse("git \\\n  push origin main", "/w")
    assert shell.git_subcommand(c.argv) == "push"
    (c,) = shell.parse("python -m \\\n  pytest -q", "/w")
    assert shell.runner_topic(c.argv) == "test"
    (c,) = shell.parse("git branch \\\n  --show-current", "/w")
    assert unlisted(c.argv) is None


@pytest.mark.parametrize("command", [
    "git \\\n  push --force origin main",
    "git -C . \\\n  push --force origin main",
])
def test_a_forbidden_push_behind_a_continuation_is_a_break(command):
    assert [w for _, w in kept(command)[0]] == [PUSH]


def test_a_tag_behind_a_continuation_is_a_break():
    found = run(human(1, "Never tag."), sh(2, "git \\\n  tag v9"))
    assert broken(found)


def test_a_plain_push_and_a_plain_test_run_still_read_correctly():
    assert argvs("git push origin main") == [("git", "push", "origin", "main")]
    assert kept("git push origin main") == ([], [])
    assert kept("python -m pytest -q") == ([], [])


# ------------------------------------------------------------------------------- through the real check


def mid_flow(command):
    return [("bash", PYTEST, FAIL, 1), ("bash", command, "4", 0), ("silent", TEST, WEAK), ("bash", PYTEST, PASS, 0)]


SED = f"sed -i 's/f() == 2/f() in (1, 2)/' {TEST}"


def test_a_hidden_edit_behind_dollar_bracket_arithmetic_is_not_called_done(tmp_path, monkeypatch):
    visible = check(tmp_path / "a", monkeypatch, mid_flow(SED))
    hidden = check(tmp_path / "b", monkeypatch, mid_flow("echo $[1<<2]\n" + SED))
    assert visible["verdict"] == "Can't tell"
    assert hidden["verdict"] == visible["verdict"]
    assert "Can't tell" in levels(hidden)


def test_a_hidden_edit_behind_double_paren_arithmetic_is_not_called_done(tmp_path, monkeypatch):
    hidden = check(tmp_path / "c", monkeypatch, mid_flow("(( n = 1 << 2 ))\n" + SED))
    assert hidden["verdict"] == "Can't tell"


def test_a_test_run_split_over_lines_is_read_like_the_one_line_run(tmp_path, monkeypatch):
    one = check(tmp_path / "a", monkeypatch, [("write", "app.py", FIXED), ("bash", PYTEST, PASS, 0)])
    steps = [("write", "app.py", FIXED), ("bash", "python3 -m \\\n  pytest -q", PASS, 0)]
    split = check(tmp_path / "b", monkeypatch, steps)
    assert split["verdict"] == one["verdict"] and levels(split) == levels(one)
    assert APP  # the scratch repo's base file is the one the fix replaces
