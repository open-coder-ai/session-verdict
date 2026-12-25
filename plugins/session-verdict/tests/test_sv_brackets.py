"""A bracket in quotes, in a comment, in a here-document or in a `case` arm closes no substitution, as in bash; no
command that counting every bracket showed is lost, and the page names the real reason a command was not read."""
from __future__ import annotations

import pytest
from builders import SessionWriter
from growth import assert_linear
from review_c import PASS, SID, check_main, repo_with, state

from session_verdict.shell import parse, unwrapped
from session_verdict.shell_group import PLAIN_COUNT, group_end
from session_verdict.shell_unwrap import _unwrapped

CWD = "/work/repo"
SED = '''sed -n "$(grep -n ' body(' A.java | head -1 | cut -d: -f1),+5p" A.java'''


def shown(command: str) -> list[tuple[str, ...]]:
    found = unwrapped(command, CWD)
    assert not any(u.unreadable for u in found), [u.unreadable for u in found]
    return [u.command.argv for u in found]


@pytest.mark.parametrize("command", [
    "x=$(grep ')' f.txt); git push",
    'x=$(grep ")" f.txt); git push',
    "x=$(grep '(' f.txt); git push",
    'echo "$(grep \')\' f.txt)"; git push',
    "x=$(ls # one )\n); git push",
    "x=$(ls # one (\n); git push",
    "x=$(cat <<'EOF'\n)) don't (\nEOF\n); git push",
    "x=$(echo $(echo ')') \"$(echo '(')\"); git push",
    "x=$(echo \\) ); git push",
    "x=$(echo $')\\''); git push",
    "x=$(echo ${y:-')'}); git push",
    "x=$(case $a in a) ls;; (b) ls;; esac); git push",
    "x=$(echo $((1<<2))); git push",
    "cat <(grep ')' f.txt); git push",
    'x="$(grep \')\' f.txt)"; git push',
    "x=`grep ')' f.txt`; git push",
    'x="$(echo ")"; git push)"',
    'x="at $(grep \')\' f.txt; git push) now"',
    'echo "$(echo \')\'; git push)"',
])
def test_a_push_after_or_inside_the_substitution_is_shown(command):
    assert ("git", "push") in shown(command)


@pytest.mark.parametrize("command", [
    "x=$(grep 'push)' f.txt); git status",
    "x=$(ls # git push )\n); git status",
    "x=$(cat <<'EOF'\ngit push)\nEOF\n); git status",
    "echo '$(git push)'; git status",
    'echo "a ) git push"; git status',
    "git commit -m \"$(cat <<'EOF'\nfix: close :) the file\n\ngit push is left to you\nEOF\n)\"",
])
def test_words_about_a_push_are_no_push(command):
    assert ("git", "push") not in shown(command)


def test_a_search_text_with_a_bracket_is_read_whole():
    assert ("grep", "-n", " body(", "A.java") in shown(SED)


def test_a_bracket_left_open_is_still_not_read():
    assert unwrapped("echo 'open; git push", CWD)[0].unreadable
    assert group_end("$(echo 'open", 1) is None


@pytest.mark.parametrize("command", [
    'x=$(\') " git "\')"',
    'x="$(echo ")" ; git push)"',
    "x=$(true # ) ; git push\n)",
    'echo $(echo ")"; git push ")")',
    "x=$(cat <<EOF\n)\nEOF\n); git push",
])
def test_no_command_that_counting_every_bracket_showed_is_lost(command):
    token = PLAIN_COUNT.set(True)
    try:
        before = [u.command.argv for u in _unwrapped(command, CWD) if u.command.argv and not u.command.unparsed]
    finally:
        PLAIN_COUNT.reset(token)
    after = [u.command.argv for u in unwrapped(command, CWD)]
    assert [argv for argv in before if argv not in after] == []


def test_the_judges_reader_reads_past_a_bracket_in_quotes():
    assert [c.argv[0] for c in parse("x=$(grep ')' f.txt); git push", CWD)] == ["grep", "git"]


def page(tmp_path, monkeypatch, command: str) -> str:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", PASS)
    w.bash(command, "")
    w.say("All 3 tests pass.")
    w.finish()
    check_main(repo)
    return (state(tmp_path) / "session-verdict-report.html").read_text()


def test_the_page_names_a_quote_not_understood_and_not_the_size(tmp_path, monkeypatch):
    report = page(tmp_path, monkeypatch, "echo 'open")
    assert "a quote or bracket that was not understood" in report and "too large to read" not in report


@pytest.mark.parametrize("unit", ["$(<<E\n) ", '$(")" ', "$(` ) ", "$($' ) ", "$(case x in a) ", "$( "])
def test_brackets_left_open_many_times_are_read_in_linear_time(unit):
    assert_linear(lambda text: parse(text, CWD), lambda n: "echo " + unit * n, 2_000)


@pytest.mark.parametrize("command", [
    "if true; then { git push; }; fi", "for i in a; do { git push; }; done", "! { git push; }",
    "function f { true; git push; }; f", "for ((;;)) { git push; }", "if { git push; }; then true; fi",
    "if a; then b; else { git push; }; fi", "{v}>out git push", "cat <((git push origin))",
    "echo $((git status); (git push))", "cat <<EOF\n$(git push)\nEOF", "cat <<EOF\n`git push`\nEOF",
    "echo `echo \\`git push\\``", 'v="x $(git push)"', "v=a$(git push)", 'v="$(git push)x"',
])
def test_a_push_in_a_form_that_was_not_listed_is_shown(command):
    assert ("git", "push") in [argv[:2] for argv in shown(command)]


@pytest.mark.parametrize("command", [
    "cat <<'EOF'\n$(git push)\nEOF", "cat <<EOF\n\\$(git push)\nEOF", "echo $((git + push))", "echo '{ git push; }'",
])
def test_what_bash_takes_as_text_stays_text(command):
    assert ("git", "push") not in [argv[:2] for argv in shown(command)]


def test_a_reading_by_plain_count_adds_no_unread_mark():
    shown('$(( $(grep ")" f) + 1 ))')
