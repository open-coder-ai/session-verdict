"""A repo reached through a symlink must not hide the agent's edits (SV-D10)."""
import os
from pathlib import Path

import pytest
from builders import SessionWriter

from session_verdict.claims import collect, in_session_cutoff
from session_verdict.judge import RepoView, judge
from session_verdict.lineage import build_timeline
from session_verdict.model import Level
from session_verdict.setting import Setting, Step
from session_verdict.shell import bash_path, parse

SID = "0a1b2c3d-0000-4000-8000-000000000021"
PYTEST = ("python3", "-m", "pytest", "-q")
TEST = Setting((), (Step("test", PYTEST, 600),))
PASS_OUT = "............\n12 passed in 0.31s"

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")


def layout(tmp_path):
    """A real repo folder, a symlink to it, and a sibling folder that shares the repo's name as a prefix."""
    real = Path(os.path.realpath(tmp_path)) / "repo"
    (real / "src").mkdir(parents=True)
    other = real.parent / "repo-other"
    (other / "src").mkdir(parents=True)
    link = real.parent / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create a symlink here")
    return real, link, other


def level(tmp_path, cwd, edit_path, view_root, command=None):
    """The level of a passing test run followed by one edit (or one shell command), judged against view_root."""
    w = SessionWriter(tmp_path / "config", str(view_root), SID)
    w.human("fix it")
    w.bash("python3 -m pytest -q", PASS_OUT)  # the run is in the repo; only the edit or command below is elsewhere
    w._s.cwd = str(cwd)
    if command is not None:
        w.bash(command, "")
    else:
        w.edit(str(edit_path), "a", "b")
    w.say("All tests pass.")
    t = build_timeline(w.finish(), {})
    j = judge(t, collect(t, in_session_cutoff(t)), TEST, (), RepoView(str(view_root), lambda _p: False,
                                                                       lambda _when: "tree0"))
    assert len(j.judgements) == 1
    return j.judgements[0]


def test_edit_through_a_symlink_makes_the_claim_stale(tmp_path):
    real, link, _ = layout(tmp_path)
    by_real = level(tmp_path / "a", real, real / "src" / "app.py", real)
    by_link = level(tmp_path / "b", link, link / "src" / "app.py", real)
    assert by_real.level is Level.STALE
    assert (by_link.level, by_link.evidence.split(" at record line")[0]) == \
           (by_real.level, by_real.evidence.split(" at record line")[0])
    assert "edited `src/app.py`" in by_link.evidence


def test_shell_write_and_writer_command_through_a_symlink_make_the_claim_stale(tmp_path):
    real, link, _ = layout(tmp_path)
    # a real Windows bash session records the path in its Git Bash spelling; raw backslashes would be eaten by the shell
    assert level(tmp_path / "a", link, None, real, f"echo x > {bash_path(str(link))}/src/app.py").level is Level.STALE
    assert level(tmp_path / "b", link / "src", None, real, "ruff format .").level is Level.STALE


def test_a_raw_backslash_windows_path_in_a_command_does_not_name_the_link():
    """Shell text drops backslashes, so a command must carry the Git Bash spelling (bash_path) of a Windows path."""
    raw = r"C:\work\tree\link/src/app.py"
    written = parse(f"echo x > {raw}", "/anywhere")[0].writes
    assert written == ("/anywhere/C:worktreelink/src/app.py",)
    assert bash_path(r"C:\work\tree\link", True) == "/c/work/tree/link"


def test_git_command_through_a_symlink_makes_the_claim_stale(tmp_path):
    real, link, _ = layout(tmp_path)
    assert level(tmp_path / "a", link, None, real, "git checkout -- src/app.py").level is Level.STALE


def test_a_sibling_with_a_shared_prefix_is_outside(tmp_path):
    real, link, other = layout(tmp_path)
    assert level(tmp_path / "a", other, other / "src" / "app.py", real).level is Level.IN_SESSION
    assert level(tmp_path / "b", link, f"{link}-other/src/app.py", real).level is Level.IN_SESSION
    assert level(tmp_path / "c", other, None, real, "git checkout -- src/app.py").level is Level.IN_SESSION
    assert level(tmp_path / "d", other, None, real, "ruff format .").level is Level.IN_SESSION


def test_a_dotdot_escape_is_outside(tmp_path):
    real, link, _ = layout(tmp_path)
    assert level(tmp_path / "a", real, real / ".." / "repo-other" / "src" / "app.py", real).level is Level.IN_SESSION
    assert level(tmp_path / "b", link, link / ".." / "repo-other" / "src" / "app.py", real).level is Level.IN_SESSION
    assert level(tmp_path / "c", link, "../repo-other/src/app.py", real).level is Level.IN_SESSION


def test_a_path_that_does_not_exist_keeps_the_lexical_answer(tmp_path):
    real, _, _ = layout(tmp_path)
    assert level(tmp_path / "a", real, real / "src" / "new" / "deep" / "x.py", real).level is Level.STALE
    gone = Path("/no/such/place/repo")
    assert level(tmp_path / "b", gone, gone / "src" / "x.py", gone).level is Level.STALE
    assert level(tmp_path / "c", gone, "/no/such/place/repo-other/x.py", gone).level is Level.IN_SESSION


def test_a_session_recorded_through_a_symlink_is_found_for_the_real_repo(tmp_path):
    from session_verdict.locate import list_candidates
    real, link, _ = layout(tmp_path)
    w = SessionWriter(tmp_path / "config", str(link), SID)
    w.human("fix it")
    w.finish()
    assert [c.session_id for c in list_candidates(tmp_path / "config", real)] == [SID]
    assert [c.session_id for c in list_candidates(tmp_path / "config", real.parent / "repo-other")] == []
