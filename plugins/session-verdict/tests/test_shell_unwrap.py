"""Tests for `shell.unwrapped`: the commands inside `bash -c`, `eval` and `xargs`, read as text and never run."""

import os
import subprocess

import pytest

from session_verdict import shell
from session_verdict.shell import parse


def unwrapped(command, cwd):
    """`shell.unwrapped`, looked up when called."""
    return shell.unwrapped(command, cwd)


def argvs(command, cwd="/w"):
    """(via, argv) of each command found."""
    return [(u.via, u.command.argv) for u in unwrapped(command, cwd)]


def inner(command, cwd="/w"):
    """The argv of each command that sits inside a wrapper."""
    return [u.command.argv for u in unwrapped(command, cwd) if u.via]


@pytest.mark.parametrize("command,found", [
    ("bash -c 'git push --force origin x'", [("git", "push", "--force", "origin", "x")]),
    ("sh -c 'git commit -q'", [("git", "commit", "-q")]),
    ("zsh -c 'git tag v1'", [("git", "tag", "v1")]),
    ("bash -lc 'git status'", [("git", "status")]),
    ("bash -ec 'git status'", [("git", "status")]),
    ("bash -o pipefail -c 'git reset --hard'", [("git", "reset", "--hard")]),
    ("bash --norc -c 'git stash'", [("git", "stash")]),
    ("sudo bash -c 'git push'", [("git", "push")]),
    ("bash -c 'a && git push; git tag x'", [("a",), ("git", "push"), ("git", "tag", "x")]),
])
def test_a_shell_c_string_is_opened(command, found):
    """The text after `-c` is read, whichever flags and launchers come before it."""
    assert inner(command) == found


@pytest.mark.parametrize("command,found", [
    ("eval 'git push -f'", [("git", "push", "-f")]),
    ("eval git push -f", [("git", "push", "-f")]),
    ("eval \"git tag $V\"", [("git", "tag", "$V")]),
    ("eval 'a; b'", [("a",), ("b",)]),
])
def test_eval_is_opened(command, found):
    """`eval` joins its arguments with spaces, as the shell does, and the result is read."""
    assert inner(command) == found


@pytest.mark.parametrize("command,found", [
    ("ls | xargs git push", [("git", "push")]),
    ("ls | xargs -n1 git push", [("git", "push")]),
    ("ls | xargs -I{} git push {}", [("git", "push", "{}")]),
    ("ls | xargs -I {} -P 4 git tag {}", [("git", "tag", "{}")]),
    ("ls | xargs -0 -r git rm", [("git", "rm")]),
    ("ls | xargs --max-args=2 git branch -D", [("git", "branch", "-D")]),
    ("ls | xargs --max-args 2 git branch -D", [("git", "branch", "-D")]),
    ("ls | xargs -n 1 -- git stash", [("git", "stash")]),
    ("ls | xargs -d '\\n' rm", [("rm",)]),
    ("ls | xargs env X=1 git push", [("git", "push")]),
])
def test_xargs_command_is_opened(command, found):
    """The command after xargs and its options is seen, and its last arguments are marked as coming from stdin."""
    assert inner(command) == found
    assert all(u.stdin_args for u in unwrapped(command, "/w") if u.via)


def test_the_wrapper_is_listed_beside_what_it_holds():
    """The wrapper command stays in the list, with no via; the inner one carries it."""
    assert argvs("bash -c 'git push'") == [((), ("bash", "-c", "git push")), (("bash -c",), ("git", "push"))]


def test_nested_wrappers_name_each_layer_outermost_first():
    """A shell in a shell in eval is opened layer by layer."""
    found = unwrapped("eval \"bash -c \\\"sh -c 'git push -f'\\\"\"", "/w")
    assert found[-1].command.argv == ("git", "push", "-f")
    assert found[-1].via == ("eval", "bash -c", "sh -c")


def test_hostile_quoting_stays_one_string():
    """A quote, a semicolon or a $( ) inside the string is parsed, never run, and cannot end the string early."""
    found = inner("bash -c 'echo \"a; git push\" && git tag v1'")
    assert found == [("echo", "a; git push"), ("git", "tag", "v1")]
    found = inner("bash -c \"git commit -m 'x; git push -f'\"")
    assert found == [("git", "commit", "-m", "x; git push -f")]


def test_text_that_only_names_a_wrapper_is_not_opened():
    """A wrapper named inside an argument or a quoted string is no wrapper."""
    assert inner("echo \"bash -c 'git push'\"") == []
    assert inner("git commit -m \"eval git push -f\"") == []
    assert inner("grep 'xargs git push' notes.txt") == []


def test_a_comment_inside_the_string_is_not_a_command():
    """What follows # in the inner text is a comment."""
    assert inner("bash -c '# git push -f'") == []


def test_a_shell_script_file_is_not_opened():
    """`bash script.sh` runs a file; its text is not on the page, so nothing is read and nothing is invented."""
    assert inner("bash script.sh") == []
    assert inner("bash -c") == []


def test_the_inner_text_inherits_the_folder():
    """A `cd` before the wrapper sets the folder of what is inside it, and a `cd` inside it sets its own."""
    found = unwrapped("cd /r && bash -c 'cd sub && git push'", "/w")
    assert [(u.command.argv, u.command.cwd) for u in found if u.via] == [(("cd", "sub"), "/r"),
                                                                       (("git", "push"), "/r/sub")]


def test_inner_writes_are_resolved_like_outer_ones():
    """A redirect inside the string is a write of the folder the string runs in."""
    found = [u for u in unwrapped("bash -c 'echo x > out.txt'", "/w") if u.via]
    assert found[0].command.writes == ("/w/out.txt",)


@pytest.mark.parametrize("command,reason", [
    ("bash -c 'echo \"open'", "unbalanced quote"),
    ("eval \"echo 'open\"", "unbalanced quote"),
    ("ls | xargs -Z git push", "xargs option -Z is not known"),
    ("ls | xargs --bogus git push", "xargs option --bogus is not known"),
])
def test_text_that_cannot_be_read_is_marked_and_not_guessed(command, reason):
    """An open quote or an unknown xargs option leaves the wrapper alone with the reason; nothing inside is invented."""
    found = [u for u in unwrapped(command, "/w") if u.unreadable]
    assert len(found) == 1 and reason in found[0].unreadable
    assert not [u for u in unwrapped(command, "/w") if u.via]


def test_a_line_that_cannot_be_read_comes_back_marked():
    """An unbalanced quote at the top level is reported, not split into guessed words."""
    found = unwrapped("git commit -m 'open", "/w")
    assert len(found) == 1 and found[0].unreadable and found[0].command.unparsed


@pytest.mark.parametrize("command", ["bash -c \"$CMD\"", "eval \"$(ssh-agent)\"", "$GIT push", "`which git` push"])
def test_a_program_that_is_an_expansion_is_marked_dynamic(command):
    """When the program word is a variable or a substitution, the command is marked, not read as if known."""
    assert any(u.dynamic for u in unwrapped(command, "/w"))


def test_nothing_is_run(tmp_path, monkeypatch):
    """Opening a wrapper only parses it: no process starts, and a command that would create a file does not."""
    marker = tmp_path / "marker"

    def refuse(*a, **k):
        raise AssertionError("a command was started")

    for name in ("run", "Popen", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, refuse)
    for name in ("system", "execv", "execvp", "popen", "spawnv"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, refuse)
    text = f"bash -c 'touch {marker}' && eval \"touch {marker}\" && ls | xargs -I{{}} sh -c 'touch {marker}'"
    assert any(u.via for u in unwrapped(text, str(tmp_path)))
    assert not marker.exists()


def test_a_wrapper_pile_is_cut_off_not_followed_forever():
    """Wrappers nested past the parser's limit stop with a reason and never raise (`eval eval ... cmd` nests linearly)."""
    found = unwrapped("eval " * 40 + "git push", "/w")
    assert found and any(u.unreadable == "too many wrappers" for u in found)
    assert not any(u.command.argv[:2] == ("git", "push") for u in found)
    assert any(u.command.argv[:2] == ("git", "push") for u in unwrapped("eval " * 10 + "git push", "/w"))


def test_a_huge_line_is_left_unparsed():
    """A line over the size cap comes back as one marked command, and never raises."""
    found = unwrapped("echo " + "x" * 300_000, "/w")
    assert len(found) == 1 and found[0].unreadable


def test_many_commands_are_cut_off(monkeypatch):
    """More commands than the cap stop the walk with a reason."""
    monkeypatch.setitem(shell._LIMITS, "max_segments", 5)
    found = unwrapped("bash -c 'a; b; c; d; e; f; g'", "/w")
    assert any(u.unreadable for u in found)


@pytest.mark.parametrize("command,settled,final", [
    ("git push", True, True),
    ("git push && echo ok", True, False),
    ("a && git push", True, False),
    ("git push; echo ok", False, False),
    ("git push || true", False, False),
    ("git push | tee log", False, False),
    ("echo x | git push", True, True),
    ("git push &", False, False),
    ("(git push)", False, False),
    ("true || git push", False, False),
    ("false && git push", True, False),
    ("git push && echo done || git commit -m x", False, False),
])
def test_what_the_exit_status_shows(command, settled, final):
    """Exit 0 shows a command worked only when `&&` or the end of the line follows it and no `||` may have skipped it;
    its failure shows only if it is last and every link before it is `;` or a pipe."""
    found = [u for u in unwrapped(command, "/w") if u.command.argv[:2] == ("git", "push")]
    assert [(u.settled, u.final) for u in found] == [(settled, final)]


def test_the_status_of_a_command_inside_a_wrapper_needs_the_wrapper_to_show_it_too():
    """`bash -c 'git push'; echo` hides the push from the exit; `bash -c 'git push; true'` hides it from the shell."""
    assert [u.settled for u in unwrapped("bash -c 'git push'; echo", "/w") if u.via] == [False]
    assert [u.settled for u in unwrapped("bash -c 'git push; true'", "/w") if u.via and u.command.argv[0] == "git"] \
        == [False]
    assert [u.settled for u in unwrapped("bash -c 'git push'", "/w") if u.via] == [True]


def test_parse_is_not_changed():
    """`parse` still returns the wrapper as one command: nothing that reads it today sees a difference."""
    assert [c.argv for c in parse("bash -c 'git push'", "/w")] == [("bash", "-c", "git push")]
    assert [c.argv for c in parse("eval git push", "/w")] == [("eval", "git", "push")]
    assert [c.argv for c in parse("ls | xargs git push", "/w")] == [("ls",), ("xargs", "git", "push")]


@pytest.mark.parametrize("argv,expected", [
    (("git", "push", "-n"), ("push", ("-n",))),
    (("git", "-C", "push", "push"), ("push", ())),
    (("git", "-c", "a=b", "commit", "-q"), ("commit", ("-q",))),
    (("ls",), None),
    (("git",), None),
])
def test_git_words(argv, expected):
    """The subcommand and the words after it, global options skipped."""
    assert shell.git_words(argv) == expected


@pytest.mark.parametrize("command,settled,final", [
    ("git diff --quiet || git commit -am x", False, False),
    ("git push && echo done || git commit -m x", False, False),
    ("cd x; git commit -q", True, True),
])
def test_what_the_exit_status_shows_for_a_commit(command, settled, final):
    """The same rules for any command."""
    found = [u for u in unwrapped(command, "/w") if u.command.argv[:2] == ("git", "commit")]
    assert [(u.settled, u.final) for u in found] == [(settled, final)]


def test_a_long_chain_is_linear():
    """Fifty thousand links are read in one pass, not rescanned from each command."""
    import time
    start = time.perf_counter()
    unwrapped(" && ".join(["a"] * 30000), "/w")
    assert time.perf_counter() - start < 5
