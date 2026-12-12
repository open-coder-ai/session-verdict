"""Paths and commands from a Windows transcript: the spellings of one place, the Git Bash `cd`, `py` and `.exe`.

The forms come from a real, redacted Windows Claude Code session (tests/fixtures/windows): `cwd` as `C:\\Profiles\\..`,
Write and Edit paths as `C:\\..` and as `C:/..`, and Git Bash commands that `cd /c/Profiles/..` or `cd C:/Profiles/..`.
The helpers take `windows=` so every OS runs them; the end-to-end tests that need a real drive run on Windows only.
"""
import os
from pathlib import Path

import pytest
from gitfix import make_repo

from session_verdict import attribution, shell, shell_paths, shell_runners
from session_verdict.lineage import build_timeline
from session_verdict.model import Actor, AgentInfo, Capture, Event, Kind, Source, Status, Timeline

FIXTURES = Path(__file__).with_name("fixtures") / "windows"
ON_WINDOWS = pytest.mark.skipif(os.name != "nt", reason="needs a real Windows drive")
REPO = "C:\\Profiles\\user\\Work\\dryrun13"


@pytest.fixture
def windows(monkeypatch):
    """Read paths and commands as on Windows, whichever OS runs the test (only the text helpers need this)."""
    real = shell._on_windows
    for module in (shell_paths, shell_runners):
        monkeypatch.setattr(module, "_on_windows", lambda flag: True if flag is None else real(flag))


# -- the spellings ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("given,bash", [
    ("C:\\Profiles\\user\\Work\\dryrun13", "/c/Profiles/user/Work/dryrun13"),
    ("C:/Profiles/user/Work/dryrun13", "/c/Profiles/user/Work/dryrun13"),
    ("c:\\Profiles\\user\\..\\other", "/c/Profiles/other"),
    ("D:\\", "/d"),
    ("/c/Profiles/user", "/c/Profiles/user"),
    ("src/a.py", "src/a.py"),
    ("C:rel\\a.py", "C:rel\\a.py"),
])
def test_a_drive_path_is_read_as_git_bash_names_it(given, bash):
    assert shell.bash_path(given, windows=True) == bash


@pytest.mark.parametrize("given,native", [
    ("/c/Profiles/user/Work/dryrun13", "C:\\Profiles\\user\\Work\\dryrun13"),
    ("C:/Profiles/user/Work/dryrun13/README.md", "C:\\Profiles\\user\\Work\\dryrun13\\README.md"),
    ("/c", "C:\\"),
    ("src/a.py", "src/a.py"),
])
def test_a_git_bash_path_is_named_as_windows_does(given, native):
    assert shell.native_path(given, windows=True) == native


def test_off_windows_every_spelling_is_left_alone():
    for text in ("C:\\a\\b", "C:/a/b", "/c/a/b"):
        assert shell.bash_path(text, windows=False) == text
        assert shell.native_path(text, windows=False) == text
    assert shell.program("C:/Python/python.exe", windows=False) == "python.exe"
    assert shell.program("py", windows=False) == "py"


def test_what_is_absolute_does_not_depend_on_the_python_version():
    assert shell.is_absolute("C:\\a", windows=True) and shell.is_absolute("C:/a", windows=True)
    assert shell.is_absolute("/c/a", windows=True) and shell.is_absolute("\\\\host\\share\\a", windows=True)
    assert not shell.is_absolute("C:a", windows=True) and not shell.is_absolute("a\\b", windows=True)
    assert not shell.is_absolute("C:/a", windows=False)


@pytest.mark.parametrize("one,other", [
    ("C:\\Profiles\\user\\repo\\a.py", "c:/profiles/USER/repo/a.py"),
    ("/c/Profiles/user/repo/a.py", "C:\\PROFILES\\user\\repo\\A.PY"),
    ("C:\\Profiles\\user\\repo\\..\\repo\\a.py", "/c/profiles/user/repo/a.py"),
])
def test_paths_are_compared_with_normcase(one, other):
    assert shell.path_key(one, windows=True) == shell.path_key(other, windows=True)
    assert shell.same_path(one, other, windows=True)


def test_below_a_root_is_below_whatever_the_spelling_or_case():
    root = "C:\\Profiles\\user\\Repo"
    assert shell.under("/c/profiles/user/repo/src/a.py", root, windows=True) == "src/a.py"
    assert shell.under("c:/PROFILES/user/repo/src/a.py", root, windows=True) == "src/a.py"
    assert shell.under("C:\\Profiles\\user\\Repo\\Src\\a.py", root, windows=True) == "Src/a.py"  # git's own case is kept
    assert shell.under("C:\\Profiles\\user\\Repo", root, windows=True) is None  # the root is not below itself
    assert shell.under("C:\\Profiles\\user\\Repo2\\a.py", root, windows=True) is None  # a sibling that shares a prefix
    assert shell.under("D:\\Profiles\\user\\Repo\\a.py", root, windows=True) is None
    assert shell.inside("C:\\Profiles\\user\\repo", root, windows=True)
    assert not shell.inside("C:\\Profiles\\user", root, windows=True)


def test_on_posix_the_comparison_is_the_exact_text_comparison_it_always_was():
    assert shell.under("/work/Repo/a.py", "/work/repo", windows=False) is None
    assert shell.under("/work/repo/a.py", "/work/repo", windows=False) == "a.py"
    assert not shell.inside("/work/repo2", "/work/repo", windows=False)
    assert not shell.same_path("/work/Repo", "/work/repo", windows=False)


# -- the interpreter words (data/windows_programs.json) --------------------------------------------------------------


@pytest.mark.parametrize("argv,topic", [
    (("python", "-m", "pytest", "-q"), "test"),
    (("py", "-3", "-m", "pytest", "-q"), "test"),
    (("py", "-3.12", "-m", "pytest"), "test"),
    (("py", "-V:3.12", "-m", "pytest"), "test"),
    (("C:/Python312/python.exe", "-m", "pytest"), "test"),
    (("PYTHON.EXE", "-m", "unittest"), "test"),
    (("pytest.exe", "-q"), "test"),
    (("C:/Python312/Scripts/pytest.exe", "tests"), "test"),
    (("ruff.exe", "check", "."), "lint"),
])
def test_the_windows_spellings_of_a_runner_are_recognised(windows, argv, topic):
    assert shell.runner_topic(argv) == topic


def test_a_py_selector_is_dropped_only_for_the_launcher(windows):
    assert shell.runner_words(("py", "-3", "-m", "pytest", "-q")) == ("python", "-m", "pytest", "-q")
    assert shell.runner_words(("python", "-3", "-m", "pytest")) != ("python", "-m", "pytest")


def test_pip_exe_is_pip(windows):
    assert shell.program("C:/Python312/Scripts/pip.exe") == "pip"


# -- Git Bash commands, as the sample holds them ---------------------------------------------------------------------


def test_the_cd_of_the_done_when_line_is_followed(windows):
    got = shell.parse("cd /c/Profiles/u/repo && pytest -q", "C:\\Profiles\\u\\repo")
    assert [c.argv for c in got] == [("cd", "/c/Profiles/u/repo"), ("pytest", "-q")]
    assert got[1].cwd == "/c/Profiles/u/repo"
    assert shell.runner_topic(got[1].argv) == "test"


@pytest.mark.parametrize("command", [
    "cd C:/Profiles/user/Work/dryrun13 && cat > linecount/__init__.py <<'EOF'\nx = 1\nEOF",
    "cd /c/Profiles/user/Work/dryrun13 && cat > linecount/__init__.py <<'EOF'\nx = 1\nEOF",
    "cat > C:/Profiles/user/Work/dryrun13/linecount/__init__.py <<'EOF'\nx = 1\nEOF",
    "echo x > linecount/__init__.py",
])
def test_every_spelling_of_a_write_resolves_to_the_same_place(windows, command):
    got = shell.parse(command, REPO)
    assert got[-1].writes == ("/c/Profiles/user/Work/dryrun13/linecount/__init__.py",)


def test_a_command_without_cd_runs_in_the_recorded_cwd(windows):
    got = shell.parse("python -m unittest tests.test_cli", REPO)
    assert got[0].cwd == "/c/Profiles/user/Work/dryrun13"
    assert shell.runner_topic(got[0].argv) == "test"


def test_posix_commands_are_unchanged_by_the_windows_reading(windows):
    got = shell.parse("cd /work/repo && echo x > out.txt", "/other")
    assert got[-1].writes == ("/work/repo/out.txt",)


def test_on_posix_a_drive_looking_name_is_still_a_relative_one():
    if os.name == "nt":
        pytest.skip("this is what a POSIX shell does")
    got = shell.parse("echo x > C:/a.txt", "/r")
    assert got[0].writes == ("/r/C:/a.txt",)


# -- the real session ------------------------------------------------------------------------------------------------


def _timeline(name):
    return build_timeline(FIXTURES / f"{name}.jsonl", [])


def test_the_sample_slices_hold_the_forms_the_code_reads():
    main, write, heredoc = _timeline("main-slice"), _timeline("agent-write"), _timeline("agent-heredoc")
    assert write.cwd == REPO
    edits = [e for e in main.events if e.kind is Kind.EDIT] + [e for e in write.events if e.kind is Kind.EDIT]
    assert {e.detail["path"] for e in edits} == {
        "C:\\Profiles\\user\\Work\\dryrun13-specs\\dryrun13\\001-package-skeleton\\spec.md",
        "C:/Profiles/user/Work/dryrun13/README.md",
    }
    commands = [e.detail["command"] for t in (main, heredoc) for e in t.events if e.kind is Kind.SHELL]
    assert any(c.startswith("cd /c/Profiles/user/Work/dryrun13 && ") for c in commands)
    assert any("&& cd C:/Profiles/user/Work/dryrun13 && cat > linecount/__init__.py" in c for c in commands)


def test_the_sample_commands_resolve_as_a_windows_reader_must(windows):
    heredoc = next(e for e in _timeline("agent-heredoc").events if e.kind is Kind.SHELL)
    parsed = shell.parse(heredoc.detail["command"], heredoc.detail["cwd"])
    assert "/c/Profiles/user/Work/dryrun13/linecount/__init__.py" in {w for c in parsed for w in c.writes}
    main = [e for e in _timeline("main-slice").events if e.kind is Kind.SHELL]
    unittest = next(e for e in main if "unittest discover" in e.detail["command"])
    parsed = shell.parse(unittest.detail["command"], unittest.detail["cwd"])
    assert {shell.runner_topic(c.argv) for c in parsed} >= {"test"}
    assert {c.cwd for c in parsed} == {"/c/Profiles/user/Work/dryrun13"}


# -- the done-when line, on a real Windows drive ---------------------------------------------------------------------


def _event(seq, kind, detail, name):
    return Event(seq, "2026-12-12T10:00:00Z", kind, "s", "main", None, Actor.MAIN, Source("s.jsonl", seq),
                 Status.COMPLETED, Capture.FULL, f"t{seq}", name, detail)


def _timeline_of(repo, events):
    agents = {"main": AgentInfo("main", None, Actor.MAIN, True, True, None, "", "s.jsonl")}
    return Timeline("s", str(repo), None, events, agents, [], {}, "2026-12-12T09:00:00Z", 0)


@ON_WINDOWS
@pytest.mark.parametrize("spell", [
    lambda p: str(p),
    lambda p: str(p).replace("\\", "/"),
    lambda p: str(p).lower(),
    lambda p: str(p).upper(),
])
def test_a_write_by_path_is_attributed_to_the_repo_in_any_spelling_and_case(tmp_path, spell):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.py": "a = 1\n"}, when="2026-12-12T08:00:00Z")
    root = os.path.realpath(repo)
    edit = _event(1, Kind.EDIT, {"path": spell(repo / "a.py"), "tool": "Write", "old": None, "new": "a = 2\n",
                                 "create": False, "hunks": None}, "Write")
    assert list(attribution._evidence(_timeline_of(repo, [edit]), root)[0]) == ["a.py"]


@ON_WINDOWS
def test_a_git_bash_command_writes_into_the_repo_and_its_test_run_is_recognised(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.py": "a = 1\n"}, when="2026-12-12T08:00:00Z")
    root = os.path.realpath(repo)
    bash = shell.bash_path(str(repo))
    command = f"cd {bash} && echo x > b.py && pytest -q"
    event = _event(1, Kind.SHELL, {"command": command, "cwd": str(repo)}, "Bash")
    assert attribution._evidence(_timeline_of(repo, [event]), root)[1] == {"b.py"}
    parsed = shell.parse(command, str(repo))
    assert shell.runner_topic(parsed[-1].argv) == "test"
    other = f"cd {bash.upper()}/.. && echo x > c.py"
    event = _event(2, Kind.SHELL, {"command": other, "cwd": str(repo)}, "Bash")
    assert attribution._evidence(_timeline_of(repo, [event]), root)[1] == set()  # one folder up is outside
