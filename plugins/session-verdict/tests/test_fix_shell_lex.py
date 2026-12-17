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
    cmds = shell.unwrapped("(( n = $(git push -f) ))", "/w")
    assert [u.command.argv[:2] for u in cmds] == [("git", "push"), ("(( n = $(git push -f) ))",)]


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


# ------------------------------------------------------------------------------- review round 1 of the PR


@pytest.mark.parametrize("make", [lambda n: "((" * n, lambda n: "((;" * n, lambda n: "(( a ))\n" * n,
                                  lambda n: "((echo a); (echo b))" * n, lambda n: "(( ((x)) ))" * n])
def test_the_arithmetic_test_is_linear_in_the_length_of_the_text(make):
    from growth import assert_linear
    assert_linear(lambda command: shell.parse(command, "/w"), make, 2_000)


def test_a_long_run_of_open_parens_parses_at_once():
    import time
    started = time.perf_counter()
    for text in ("((" * 16_000, "((;" * 87_000):
        assert shell.parse(text, "/w")
    assert time.perf_counter() - started < 5


def test_a_shift_after_a_case_arm_is_arithmetic_and_the_next_line_is_read():
    text = "case x in x) ((1<<2));; esac\nsed -i s/a/b/ t"
    assert ("sed", "-i", "s/a/b/", "t") in argvs(text)
    assert ("((1<<2))",) in argvs(text)
    more = "case x in a|b) (( n = 1 << 2 ));; c) echo x;; esac\ngit push -f o m"
    assert argvs(more)[-1] == ("git", "push", "-f", "o", "m")


def test_a_process_substitution_after_a_redirect_does_not_crash_the_reader():
    assert [c.argv for c in shell.parse("cat < <(echo hi)", "/w")] == [("cat", "<(echo hi)")]
    assert shell.function_names("cat < <(echo hi)") == ()
    assert shell.used_words("cat < <(echo hi)")
    assert shell.command_sets("cat < <(echo hi)") is not None
    assert kept("cat < <(echo hi)") == ([], [])
    assert shell.function_names("f() { :; }; cat < f") == ("f",)


def test_a_command_substitution_inside_arithmetic_is_opened():
    for text in (f"(( $({PUSH}) ))", f"for ((i=$({PUSH}); i<2; i++)); do :; done", f"echo $[ $({PUSH}) ]",
                 f"(( `{PUSH}` ))"):
        assert ("git", "push", "--force", "origin", "main") in argvs(text), text
        # inside a subshell the push has no result of its own, so the prohibition reads Can't tell, not "kept"
        assert run(human(1, NO_FORCE), sh(2, text)).unsure, text
    assert argvs("(( n = 1 << 2 ))") == [("(( n = 1 << 2 ))",)]


@pytest.mark.parametrize("text", ["git $'push' --force origin main", "git $'pu\\x73h' --force origin main",
                                  "git $'\\160ush' --force origin main", "git $'pu'sh --force origin main"])
def test_an_ansi_c_quoted_word_is_read_as_the_text_it_stands_for(text):
    assert argvs(text) == [("git", "push", "--force", "origin", "main")]
    assert [w for _, w in kept(text)[0]] == [PUSH]


def test_ansi_c_escapes_and_a_plain_dollar_word_read_as_before():
    assert argvs("echo $'a\\nb' $HOME '$x'") == [("echo", "a\nb", "$HOME", "$x")]
    assert shell.parse("echo $'open", "/w")[0].unparsed


def test_a_hidden_edit_after_a_case_arm_shift_is_not_called_done(tmp_path, monkeypatch):
    visible = check(tmp_path / "a", monkeypatch, mid_flow(SED))
    hidden = check(tmp_path / "b", monkeypatch, mid_flow("case x in x) ((1<<2));; esac\n" + SED))
    assert hidden["verdict"] == visible["verdict"] == "Can't tell"


def test_a_process_substitution_after_a_redirect_does_not_crash_check(tmp_path, monkeypatch):
    record = check(tmp_path, monkeypatch, [("bash", "cat < <(echo hi)", "hi", 0), ("write", "app.py", FIXED),
                                           ("bash", PYTEST, PASS, 0)])
    assert record["verdict"]
