"""A session's reader gaps: an unknown Claude Code version and unknown record types are each one line for the whole
session (main file plus subagents), with the count of files, not one line per file."""

import pathlib

from builders import SessionWriter

from session_verdict.lineage import build_timeline

SID = "0a1b2c3d-0000-4000-8000-00000000006a"
CWD = "/work/repo"
BUILT = '"version":"2.1.337"'


def session(tmp_path):
    """A new session under tmp_path."""
    return SessionWriter(tmp_path / "config", CWD, SID)


def set_version(path, version):
    """Rewrite the Claude Code version every record of a written file names."""
    path = pathlib.Path(path)
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(BUILT, f'"version":"{version}"'), encoding="utf-8", newline="\n")


def texts(timeline, code):
    """The text of every gap with this code, in order."""
    return [g.text for g in timeline.gaps if g.code == code]


def two_subagents(w):
    """Two subagents that each finish; returns them."""
    a = w.spawn_subagent("tests", "run the tests", agent_id="a1b2c3d4e5f60718")
    a.bash("pytest -q", "3 passed")
    a.say("All 3 tests pass.")
    a.finish()
    b = w.spawn_subagent("lint", "run the linter", agent_id="a1b2c3d4e5f60719")
    b.say("Lint is clean.")
    b.finish()
    return a, b


def test_one_unknown_version_is_one_line_counting_every_file(tmp_path):
    w = session(tmp_path)
    w.human("run the tests and the linter in subagents")
    a, b = two_subagents(w)
    w.say("Done.")
    main = w.finish()
    for path in (main, a.path, b.path):
        set_version(path, "2.1.345")
    t = build_timeline(main, {})
    assert texts(t, "unknown_version") == [
        "This check was not tested on Claude Code version 2.1.345 (3 files)."]


def test_unknown_versions_that_differ_share_one_line(tmp_path):
    w = session(tmp_path)
    w.human("run the tests in two subagents")
    a, b = two_subagents(w)
    w.say("Done.")
    main = w.finish()
    set_version(main, "9.9.9")
    set_version(a.path, "8.8.8")
    set_version(b.path, "8.8.8")
    t = build_timeline(main, {})
    assert texts(t, "unknown_version") == [
        'This check was not tested on Claude Code versions 8.8.8 (2 files), 9.9.9 (1 file).']


def test_unknown_record_types_are_summed_across_files(tmp_path):
    w = session(tmp_path)
    w.human("run the tests in two subagents")
    a, _ = two_subagents(w)
    w.raw({"type": "alpha"})
    w.raw({"type": "alpha"})
    a.raw({"type": "alpha"})
    a.raw({"type": "beta"})
    w.say("Done.")
    main = w.finish()
    t = build_timeline(main, {})
    assert texts(t, "unknown_record_types") == [
        "Some entries in the session log were new to this check (2 files): `alpha (3), beta (1)`."]


def test_one_file_with_unknown_record_types_says_one_file(tmp_path):
    w = session(tmp_path)
    w.human("run the tests")
    w.raw({"type": "alpha"})
    w.raw({"type": "alpha"})
    w.say("Done.")
    t = build_timeline(w.finish(), {})
    assert texts(t, "unknown_record_types") == ["Some entries in the session log were new to this check (1 file): `alpha (2)`."]


def test_a_known_version_and_no_unknown_types_give_no_such_gap(tmp_path):
    w = session(tmp_path)
    w.human("run the tests")
    two_subagents(w)
    w.say("Done.")
    t = build_timeline(w.finish(), {})
    assert texts(t, "unknown_version") == [] and texts(t, "unknown_record_types") == []
