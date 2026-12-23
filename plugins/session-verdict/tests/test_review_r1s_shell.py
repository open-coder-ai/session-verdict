"""PR 11 security S4 and L1: shell parser size caps; over a cap the command is left unparsed, never read slowly."""
import time

from builders import SessionWriter
from growth import assert_linear
from review_c import PASS, SID, check_main, repo_with, state

from session_verdict import shell


def timed(command):
    """parse(command) and the seconds it took."""
    start = time.perf_counter()
    result = shell.parse(command, "/r")
    return result, time.perf_counter() - start


def unparsed(result):
    """Whether parse answered with the single unparsed marker."""
    return len(result) == 1 and result[0].unparsed and result[0].argv == () and result[0].unresolved_writes == 1


def test_env_chain_160kb_is_unparsed_fast():
    result, took = timed("env " * 40_000)
    assert unparsed(result) and took < 5.0


def test_wrapper_depth_cap_leaves_a_deep_wrapper_unparsed_and_a_shallow_one_read():
    assert shell.parse("env " * 5 + "pytest -q", "/r")[0].argv[-2:] == ("pytest", "-q")
    assert unparsed(shell.parse("env " * 40 + "pytest -q", "/r"))
    assert shell.runner_topic(tuple("env" for _ in range(40)) + ("pytest",)) is None


def test_forty_thousand_cd_segments_parse_fast_and_with_bounded_paths():
    result, took = timed("cd a;" * 40_000)
    assert took < 10.0 and len(result) == 40_000
    assert max(len(c.cwd or "") for c in result) < 8192


def test_over_the_segment_cap_is_unparsed():
    result, took = timed("a|" * 100_000 + "b")
    assert unparsed(result) and took < 10.0


def test_one_fifteen_megabyte_token_is_unparsed_fast():
    result, took = timed("x" * (15 * 1024 * 1024))
    assert unparsed(result) and took < 5.0


def test_a_command_just_under_the_length_cap_is_parsed():
    result = shell.parse("echo " + "x" * 200_000, "/r")
    assert not result[0].unparsed and result[0].argv[0] == "echo"


def test_eighty_thousand_assignments_unwrap_in_linear_time():
    words = [("A=1", False)] * 80_000 + [("pytest", False)]
    assert shell._unwrap(words) == [("pytest", False)]
    assert_linear(shell._unwrap, lambda n: [("A=1", False)] * n + [("pytest", False)], 10_000)
    result, _ = timed("A=1 " * 80_000 + "pytest")
    assert unparsed(result) or result[0].argv == ("pytest",)
    result, _ = timed("A=1 " * 60_000 + "pytest")
    assert result[0].argv == ("pytest",)
    assert_linear(lambda text: shell.parse(text, "/r"), lambda n: "A=1 " * n + "pytest", 6_000)


def test_a_command_too_large_to_read_is_a_gap_and_the_run_still_ends(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", PASS)
    w.bash("x" * 300_000, "")
    w.say("All 3 tests pass.")
    w.finish()
    assert check_main(repo) == 0
    report = (state(tmp_path) / "session-verdict-report.html").read_text()
    assert "too large to read" in report and not report.startswith("# Session verdict: Done")
