"""Tests for the static shell-command parser."""

import json
from pathlib import Path

import pytest

from session_verdict.shell import SimpleCommand, git_subcommand, parse, runner_topic

RUNNERS = json.loads(
    (Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "runners.json").read_text(encoding="utf-8")
)
PREFIXES = [(topic, prefix) for topic, prefixes in RUNNERS.items() for prefix in prefixes]
MAKE = json.loads(
    (Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "make_options.json").read_text(encoding="utf-8")
)


def test_temp_folder_writes_are_unresolved():
    cmds = parse('cd "$TMPDIR" && T=$(mktemp -d) && cd "$T" && printf "a" > t.csv', "/r")
    assert all(c.writes == () for c in cmds) and sum(c.unresolved_writes for c in cmds) == 1


def test_literal_write_resolves_against_cwd():
    assert parse("echo x > src/a.py", "/r")[0].writes == ("/r/src/a.py",)


def test_pipeline_position():
    c = parse("python3 -m pytest -v 2>&1 | head -14", "/r")
    assert (c[0].pipeline_index, c[0].pipeline_length) == (0, 2)
    assert (c[1].pipeline_index, c[1].pipeline_length) == (1, 2)
    assert c[0].writes == ()


def test_wrappers_unwrapped():
    assert parse("env A=1 timeout 60 nice -n 5 pytest -q", "/r")[0].argv == ("pytest", "-q")


def test_runner_topics():
    assert runner_topic(("/v/bin/python3.12", "-m", "pytest", "tests")) == "test"
    assert runner_topic(("ruff", "check", ".")) == "lint"


def test_git_subcommand():
    assert git_subcommand(("git", "-C", "x", "commit", "--amend")) == "commit"


def test_sed_in_place_and_tee_and_cp():
    assert parse("sed -i 's/a/b/' f.py g.py", "/r")[0].writes == ("/r/f.py", "/r/g.py")
    assert parse("sed -i.bak -e 's/a/b/' f.py", "/r")[0].writes == ("/r/f.py",)
    assert parse("sed 's/a/b/' f.py", "/r")[0].writes == ()
    assert parse("make | tee -a out.log /x/y.log", "/r")[0].writes == ()
    assert parse("make | tee -a out.log /x/y.log", "/r")[1].writes == ("/r/out.log", "/x/y.log")
    assert parse("cp a.py b.py dest/", "/r")[0].writes == ("/r/dest",)
    assert parse("mv a.py ../b.py", "/r/sub")[0].writes == ("/r/b.py",)
    assert parse("cp -r a b", "/r")[0].writes == ("/r/b",)
    assert parse("rm -rf build x.o", "/r")[0].writes == ("/r/build", "/r/x.o")


def test_cd_tracking_and_recovery():
    cmds = parse("cd sub && echo x > a; cd $D; echo y > b; cd /abs/dir; echo z > c", "/r")
    assert [c.cwd for c in cmds] == ["/r", "/r/sub", "/r/sub", None, None, "/abs/dir"]
    assert cmds[1].writes == ("/r/sub/a",)
    assert cmds[3].writes == () and cmds[3].unresolved_writes == 1
    assert cmds[5].writes == ("/abs/dir/c",)


def test_dollar_in_target_is_unresolved():
    c = parse('echo x > "$OUT/a" && echo y >> b', "/r")
    assert (c[0].writes, c[0].unresolved_writes) == ((), 1)
    assert c[1].writes == ("/r/b",)


def test_redirect_forms_and_dev_null():
    assert parse("cmd 2>err.log", "/r")[0].writes == ("/r/err.log",)
    assert parse("cmd > /dev/null 2>&1", "/r")[0].writes == ()
    assert parse("cmd &> all.log", "/r")[0].writes == ("/r/all.log",)
    assert parse("cmd < in.txt", "/r")[0].writes == ()
    assert parse("echo '>' x", "/r")[0].writes == ()


def test_heredoc_body_is_skipped():
    cmds = parse("cat <<EOF > f.txt\nrm -rf /\nEOF\npytest", "/r")
    assert [c.argv[0] for c in cmds] == ["cat", "pytest"]
    assert cmds[0].writes == ("/r/f.txt",)


def test_separators_and_quotes():
    cmds = parse("a && b || c; d\ne 'x && y'", "/r")
    assert [c.argv for c in cmds] == [("a",), ("b",), ("c",), ("d",), ("e", "x && y")]
    assert all(c.pipeline_length == 1 for c in cmds)


def test_unwrapping_variants():
    assert parse("FOO=1 BAR=2 pytest", "/r")[0].argv == ("pytest",)
    assert parse("sudo -n make test", "/r")[0].argv == ("make", "test")
    assert parse("timeout -s KILL 5 pytest", "/r")[0].argv == ("pytest",)
    assert parse("nice pytest", "/r")[0].argv == ("pytest",)
    assert parse("ls | xargs -n 1 rm", "/r")[1].argv == ("xargs", "-n", "1", "rm")


def test_untokenisable_text_gives_raw_words():
    c = parse("echo 'oops > f", "/r")
    assert len(c) == 1 and c[0].argv == ("echo", "'oops", ">", "f")
    assert c[0].writes == () and c[0].unresolved_writes == 0


@pytest.mark.parametrize(
    "text",
    ["", " ", "\\", "echo \\", "'", '"', "`", "$(", "$((", "echo $(cd /x", "<<", "<<EOF", "a <<EOF\nbody", ">", "a >",
     "| | &&", "&& ||", ";;", "echo `x", "cp", "mv a", "sed -i", "tee", "rm", "cd", "env", "timeout", "xargs", "sudo",
     "a > ", "2>", "(", ")", "x\x00y > \x00", "\u200b > \u200b", "echo ${", "cd \\"],
)
def test_never_raises(text):
    result = parse(text, "/r")
    assert isinstance(result, list) and all(isinstance(c, SimpleCommand) for c in result)
    assert runner_topic(tuple(text.split())) in (None, "test", "lint", "typecheck", "build")
    assert git_subcommand(tuple(text.split())) is None or isinstance(git_subcommand(tuple(text.split())), str)


@pytest.mark.parametrize(("topic", "prefix"), PREFIXES)
def test_every_runner_prefix(topic, prefix):
    argv = tuple(prefix.split()) + ("extra",)
    assert runner_topic(argv) == topic
    assert runner_topic(("/usr/local/bin/" + argv[0],) + argv[1:]) == topic
    if argv[0] == "python3":
        assert runner_topic(("python3.12",) + argv[1:]) == topic


@pytest.mark.parametrize("option", MAKE["kept"])
def test_each_kept_make_option_still_runs_the_target(option):
    assert runner_topic(("make", option, "test")) == "test"
    assert runner_topic(("/usr/bin/make", "test", option)) == "test"
    assert runner_topic(("make", option, "lint")) == "lint"


def test_make_options_that_change_the_run_are_not_skipped():
    # a dry run, a question, a touch or ignored errors runs no recipe or hides its exit code
    for option in ("-n", "--dry-run", "-q", "--question", "-t", "--touch", "-i", "--ignore-errors", "-C"):
        assert runner_topic(("make", option, "test")) is None
    assert runner_topic(("make", "-s")) is None and runner_topic(("make", "-s", "build-docs")) is None


def test_runner_negatives():
    assert runner_topic(()) is None
    assert runner_topic(("echo", "pytest")) is None
    assert runner_topic(("python", "script.py")) is None
    assert runner_topic(("ruff", "format")) is None
    assert runner_topic(("pytestx",)) is None


def test_git_subcommand_variants():
    assert git_subcommand(("git", "status")) == "status"
    assert git_subcommand(("/usr/bin/git", "-c", "a=b", "--no-pager", "log")) == "log"
    assert git_subcommand(("git", "--git-dir=x", "push")) == "push"
    assert git_subcommand(("git",)) is None
    assert git_subcommand(("echo", "commit")) is None
    assert git_subcommand(()) is None


def test_absolute_target_resolves_without_cwd():
    c = parse('cd "$X" && echo a > /abs/../out/a.txt && echo b > rel.txt && echo c > "/abs/$V"', "/r")
    assert c[1].writes == ("/out/a.txt",) and c[1].unresolved_writes == 0
    assert c[2].writes == () and c[2].unresolved_writes == 1
    assert c[3].writes == () and c[3].unresolved_writes == 1


def test_subshell_cd_does_not_leak():
    c = parse("(cd sub && echo x > a.txt); echo y > b.txt", "/r")
    assert [w for x in c for w in x.writes] == ["/r/sub/a.txt", "/r/b.txt"]


def test_nested_subshell_restores_each_level():
    c = parse("cd a; (cd b; (cd c; echo 1 > f); echo 2 > f); echo 3 > f", "/r")
    assert [w for x in c for w in x.writes] == ["/r/a/b/c/f", "/r/a/b/f", "/r/a/f"]


def test_brace_group_cd_leaks():
    c = parse("{ cd sub; echo x > a.txt; }; echo y > b.txt", "/r")
    assert [w for x in c for w in x.writes] == ["/r/sub/a.txt", "/r/sub/b.txt"]
    assert all(x.argv[:1] not in (("{",), ("}",)) for x in c)


def test_unbalanced_parens_do_not_raise():
    assert parse(") echo a > f", "/r")[0].writes == ("/r/f",)
    assert isinstance(parse("((((", "/r"), list)


def _pos(cmds):
    """Return (argv0, index, length) for each command."""
    return [(c.argv[0], c.pipeline_index, c.pipeline_length) for c in cmds]


def test_group_as_first_pipeline_stage():
    c = parse("(cd x; make) | tee out.log", "/r")
    assert _pos(c) == [("cd", 0, 2), ("make", 0, 2), ("tee", 1, 2)]
    assert c[1].cwd == "/r/x" and c[2].writes == ("/r/out.log",)


def test_brace_group_as_first_pipeline_stage():
    assert _pos(parse("{ make; } | tee f", "/r")) == [("make", 0, 2), ("tee", 1, 2)]


def test_group_on_the_right_of_a_pipe():
    c = parse("make | (head -5)", "/r")
    assert _pos(c) == [("make", 0, 2), ("head", 1, 2)]


def test_no_empty_argv_from_groups():
    for text in ["(cd x; make) | tee f", "() | tee f", "{ ; } | x", "( ) ; ( )", "(a) (b)", "}"]:
        assert all(c.argv for c in parse(text, "/r")), text


def test_group_redirect_writes_attach_to_a_real_command():
    c = parse("(cd sub; make) > out.log; echo y > b", "/r")
    assert [w for x in c for w in x.writes] == ["/r/out.log", "/r/b"]
    assert all(x.argv for x in c)


def test_group_scoping_still_holds_in_pipelines():
    c = parse("(cd sub; echo x > a) | cat; echo y > b", "/r")
    assert [w for x in c for w in x.writes] == ["/r/sub/a", "/r/b"]


def _links(text):
    """Return (argv0, connector) for each command."""
    return [(c.argv[0] if c.argv else "", c.connector) for c in parse(text, "/r")]


@pytest.mark.parametrize("text,links", [
    ("pytest", [("pytest", None)]),
    ("pytest && git commit -am x", [("pytest", "&&"), ("git", None)]),
    ("pytest || true", [("pytest", "||"), ("true", None)]),
    ("pytest; echo done", [("pytest", ";"), ("echo", None)]),
    ("pytest & echo done", [("pytest", "&"), ("echo", None)]),
    ("pytest\necho done", [("pytest", ";"), ("echo", None)]),
    ("pytest;", [("pytest", None)]),
    ("pytest &&\necho ok", [("pytest", "&&"), ("echo", None)]),
    # a pipeline stage that is not the last links to the next stage with "|"
    ("pytest | tail -3 && echo ok", [("pytest", "|"), ("tail", "&&"), ("echo", None)]),
    # the last command inside a group takes the operator after the group; inner commands keep their own
    ("(cd x && pytest) || echo failed", [("cd", "&&"), ("pytest", "||"), ("echo", None)]),
    ("{ cd x; pytest; } && echo ok", [("cd", ";"), ("pytest", "&&"), ("echo", None)]),
    ("cd x && (pytest; true)", [("cd", "&&"), ("pytest", ";"), ("true", None)]),
    ("(a && (b || c)) ; d", [("a", "&&"), ("b", "||"), ("c", ";"), ("d", None)]),
    ("(make; pytest) | tee log && echo ok", [("make", ";"), ("pytest", "|"), ("tee", "&&"), ("echo", None)]),
])
def test_connector_links_to_the_next_command(text, links):
    assert _links(text) == links


def test_connector_defaults_to_none():
    assert SimpleCommand(("a",), "/r", (), 0, 0, 1).connector is None


@pytest.mark.parametrize("text,links", [
    # a backgrounded command still links outward; the & is in its background field
    ("python3 -m pytest -q &", [("python3", None)]),
    ("python3 -m pytest -q && echo ok &", [("python3", "&&"), ("echo", None)]),
    ("(python3 -m pytest -q &) && echo ok", [("python3", "&&"), ("echo", None)]),
    ("{ python3 -m pytest -q & } && echo ok", [("python3", "&&"), ("echo", None)]),
    ("cd x && (python3 -m pytest -q &)", [("cd", "&&"), ("python3", None)]),
    ("pytest && (sleep 1 &)", [("pytest", "&&"), ("sleep", None)]),
    ("(pytest; echo) &", [("pytest", ";"), ("echo", None)]),
    ("(cd x && (pytest &)); echo done", [("cd", "&&"), ("pytest", ";"), ("echo", None)]),
    ("(pytest &) | tee log", [("pytest", "|"), ("tee", None)]),
    ("{ pytest & } | tee log", [("pytest", "|"), ("tee", None)]),
    # a command with no words and no kept writes is dropped; the link to it stays
    ("pytest || >/dev/null", [("pytest", "||")]),
])
def test_a_backgrounded_groups_last_command_links_outward(text, links):
    assert _links(text) == links


@pytest.mark.parametrize("text,background", [
    ("pytest && echo ok", [False, False]),
    ("pytest &", [True]),
    # bash backgrounds the whole and-or list an & ends
    ("pytest && echo ok &", [True, True]),
    ("a || b && c & d", [True, True, True, False]),
    ("pytest | tee log &", [True, True]),
    ("pytest & echo done", [True, False]),
    ("pytest; sleep 1 &", [False, True]),
    # an & inside a group or subshell backgrounds only what it ends
    ("(pytest &) && echo ok", [True, False]),
    ("{ pytest & } && echo ok", [True, False]),
    ("cd x && (pytest &)", [False, True]),
    ("pytest && (sleep 1 &)", [False, True]),
    ("{ a; b & }; c", [False, True, False]),
    ("(cd x && (pytest &)); echo done", [False, True, False]),
    ("(pytest &) | tee log", [True, False]),
    # a backgrounded group backgrounds everything inside it
    ("(pytest; echo) &", [True, True]),
    ("{ cd x && (pytest; true); } &", [True, True, True]),
])
def test_background_marks_each_command_an_ampersand_sends_away(text, background):
    assert [c.background for c in parse(text, "/r")] == background


def test_background_defaults_to_false():
    assert SimpleCommand(("a",), "/r", (), 0, 0, 1).background is False


LAUNCHERS = json.loads(
    (Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "launchers.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("launcher", sorted(n for n, spec in LAUNCHERS.items() if "subcommand" in spec))
def test_each_project_launcher_is_unwrapped(launcher):
    sub = LAUNCHERS[launcher]["subcommand"]
    assert parse(f"{launcher} {sub} pytest -q", "/r")[0].argv == ("pytest", "-q")
    assert runner_topic((launcher, sub, "pytest", "-q")) == "test"
    # the launcher's other subcommands are not a run of what follows
    assert parse(f"{launcher} add pytest", "/r")[0].argv == (launcher, "add", "pytest")


@pytest.mark.parametrize(("launcher", "option"), sorted((n, o) for n, spec in LAUNCHERS.items()
                                                        for o, arity in spec["options"].items() if arity))
def test_each_launcher_value_option_skips_its_value(launcher, option):
    sub = (LAUNCHERS[launcher]["subcommand"],) if "subcommand" in LAUNCHERS[launcher] else ()
    operands = ("60",) * LAUNCHERS[launcher].get("operands", 0)
    argv = " ".join((launcher, *sub, option, "v", *operands, "pytest", "-q"))
    assert parse(argv, "/r")[-1].argv == ("pytest", "-q")


@pytest.mark.parametrize(("launcher", "option"), sorted((n, o) for n, spec in LAUNCHERS.items()
                                                        for o, arity in spec["options"].items() if not arity))
def test_each_launcher_flag_takes_no_value(launcher, option):
    sub = (LAUNCHERS[launcher]["subcommand"],) if "subcommand" in LAUNCHERS[launcher] else ()
    operands = ("60",) * LAUNCHERS[launcher].get("operands", 0)
    assert parse(" ".join((launcher, *sub, option, *operands, "pytest", "-q")), "/r")[-1].argv == ("pytest", "-q")


def test_launcher_options_before_the_program():
    assert parse("uv run --frozen --offline pytest -q", "/r")[0].argv == ("pytest", "-q")
    assert parse("uv run -- pytest", "/r")[0].argv == ("pytest",)
    assert parse("timeout 60 uv run pytest", "/r")[0].argv == ("pytest",)
    assert runner_topic(("poetry", "run", "python", "-m", "pytest")) == "test"
    assert runner_topic(("uv", "pip", "install", "pytest")) is None


def test_home_relative_write_targets_are_kept_as_written():
    assert parse("echo '[core]' >> ~/.gitconfig", "/r")[0].home_writes == ("~/.gitconfig",)
    assert parse("tee -a ~/.config/git/ignore", "/r")[0].home_writes == ("~/.config/git/ignore",)
    assert parse("echo x > ~/$F", "/r")[0].home_writes == ()
    assert parse("cat ~/.gitconfig", "/r")[0].home_writes == ()
