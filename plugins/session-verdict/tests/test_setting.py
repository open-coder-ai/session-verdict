"""Tests for the re-run setting: its format, reading it from the base only, and the suggestion."""

import pytest
from gitfix import commit_all, make_repo, write

from session_verdict.gitrepo import BaseInfo
from session_verdict.model import Actor, Capture, Event, Kind, Source, Status
from session_verdict.setting import Setting, SettingError, Step, load_setting, parse_setting, suggest

WHEN = "2026-12-01T09:00:00Z"


def shell(seq, command, cwd="/r", kind=Kind.SHELL):
    """A completed main-agent event running command."""
    return Event(
        seq, WHEN, kind, "s", "main", None, Actor.MAIN, Source("s.jsonl", seq), Status.COMPLETED,
        Capture.FULL, f"t{seq}", "Bash", {"command": command, "cwd": cwd},
    )


def test_parse_full_setting_keeps_file_order():
    raw = (
        b'{"schema": 1, "setup": [["pip", "install", "-e", "."], {"argv": ["make"], "timeout": 30}],'
        b' "commands": {"test": ["pytest", "-q"], "lint": {"argv": ["ruff", "check", "."], "timeout": 86400},'
        b' "build": {"argv": ["make", "build"]}}}'
    )
    assert parse_setting(raw) == Setting(
        (Step("setup 1", ("pip", "install", "-e", "."), 600), Step("setup 2", ("make",), 30)),
        (
            Step("test", ("pytest", "-q"), 600),
            Step("lint", ("ruff", "check", "."), 86400),
            Step("build", ("make", "build"), 600),
        ),
    )


def test_minimal_setting_and_lowest_timeout():
    s = parse_setting(b'{"schema": 1, "commands": {"t": {"argv": ["a;b", "$(x)"], "timeout": 1}}}')
    assert s == Setting((), (Step("t", ("a;b", "$(x)"), 1),))


def test_setting_rejects_shell_strings():
    with pytest.raises(SettingError, match="test"):
        parse_setting(b'{"schema": 1, "commands": {"test": "pytest -q"}}')


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff\xfe",
        b"not json",
        b"[]",
        b'{"commands": {}}',
        b'{"schema": 2, "commands": {}}',
        b'{"schema": true, "commands": {}}',
        b'{"schema": 1}',
        b'{"schema": 1, "commands": {}, "extra": 1}',
        b'{"schema": 1, "commands": []}',
        b'{"schema": 1, "commands": {"t": []}}',
        b'{"schema": 1, "commands": {"t": ["a", 1]}}',
        b'{"schema": 1, "commands": {"t": ["a\\u0000"]}}',
        b'{"schema": 1, "commands": {"t": {"argv": []}}}',
        b'{"schema": 1, "commands": {"t": {"timeout": 5}}}',
        b'{"schema": 1, "commands": {"t": {"argv": ["a"], "timeout": 0}}}',
        b'{"schema": 1, "commands": {"t": {"argv": ["a"], "timeout": 86401}}}',
        b'{"schema": 1, "commands": {"t": {"argv": ["a"], "timeout": "5"}}}',
        b'{"schema": 1, "commands": {"t": {"argv": ["a"], "timeout": true}}}',
        b'{"schema": 1, "commands": {"t": {"argv": ["a"], "timeout": 5.0}}}',
        b'{"schema": 1, "commands": {"t": {"argv": ["a"], "env": {}}}}',
        b'{"schema": 1, "commands": {"t": ["a"], "t": ["b"]}}',
        b'{"schema": 1, "commands": {"": ["a"]}}',
        b'{"schema": 1, "setup": {"a": ["b"]}, "commands": {}}',
        b'{"schema": 1, "setup": ["make"], "commands": {}}',
    ],
)
def test_other_shapes_are_rejected_with_a_reason(raw):
    with pytest.raises(SettingError) as err:
        parse_setting(raw)
    assert str(err.value)


def test_setting_from_base_not_from_change(tmp_path):
    repo = tmp_path / "r"
    base_commit = make_repo(repo, {".session-verdict.json": '{"schema": 1, "commands": {"test": ["true"]}}'}, when=WHEN)
    write(repo, {".session-verdict.json": '{"schema": 1, "commands": {"test": ["false"]}}'})
    s, gap = load_setting(repo, BaseInfo("main", base_commit, (), independent=True))
    assert gap is None
    assert s.commands[0].argv == ("true",)


def test_no_base_no_setting_and_invalid_setting_are_gaps(tmp_path):
    repo = tmp_path / "r"
    bare = make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    s, gap = load_setting(repo, BaseInfo(None, None, ("origin/HEAD is not set",)), has_commits=False)
    assert s is None and gap.code == "no_base" and gap.affects == () and gap.next_step is None
    s, gap = load_setting(repo, BaseInfo(None, None, ("origin/HEAD is not set",)))
    assert s is None and gap.code == "no_setting"
    s, gap = load_setting(repo, BaseInfo("main", bare, (), independent=True))
    assert s is None and gap.code == "no_setting"
    assert gap.text.startswith("no test command was detected in the repo (looked for pytest, npm test, go, cargo, ")
    assert "the optional per-repo file `" in gap.text and gap.text.endswith(".json` pins commands")
    write(repo, {".session-verdict.json": '{"schema": 1, "commands": {"test": "pytest"}}'})
    bad = commit_all(repo, "bad setting", WHEN)
    s, gap = load_setting(repo, BaseInfo("main", bad, (), independent=True))
    assert s is None and gap.code == "invalid_setting" and "test" in gap.text


def test_gap_text_is_scrubbed(tmp_path):
    repo = tmp_path / "r"
    head = make_repo(repo, {".session-verdict.json": '{"schema": 1, "te\\u200bst": "x"}'}, when=WHEN)
    _, gap = load_setting(repo, BaseInfo("main", head, (), independent=True))
    assert gap.code == "invalid_setting" and "\u200b" not in gap.text and "test" in gap.text


def test_suggestion_text():
    events = [shell(1, "git status"), shell(2, "python -m pytest -q")]
    assert suggest(events) == '{"schema": 1, "commands": {"test": ["python", "-m", "pytest", "-q"]}}'


def test_suggestion_one_per_topic_first_seen_in_seq_order():
    events = [
        shell(5, "pytest tests/test_b.py"),
        shell(2, "ruff check . && pytest -x", cwd=None),
        shell(3, "npm test", kind=Kind.TEXT),
        shell(4, "> out.txt; mypy src"),
    ]
    # the runner's own command for each topic: the agent's options (-x, a file, a folder) are not carried over
    assert suggest(events) == (
        '{"schema": 1, "commands": {"lint": ["ruff", "check"], "test": ["pytest"], '
        '"typecheck": ["mypy", "."]}}'
    )


def test_no_suggestion_without_a_runner():
    assert suggest([shell(1, "ls -la"), shell(2, "echo pytest")]) is None
    assert suggest([]) is None


def test_a_command_named_setup_is_refused():
    with pytest.raises(SettingError, match="`setup` is a reserved name"):
        parse_setting(b'{"schema": 1, "setup": [["make"]], "commands": {"setup": ["pytest"]}}')
    with pytest.raises(SettingError, match="`setup` is a reserved name"):
        parse_setting(b'{"schema": 1, "commands": {"setup": ["pytest"]}}')
