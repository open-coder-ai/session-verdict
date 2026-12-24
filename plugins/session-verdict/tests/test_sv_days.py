"""Ordinary days: what a person does with a coding agent on a normal day, and the verdict a colleague would expect.

Each day is a real git repo, the SessionStart record the plugin's own hook writes, a Claude Code transcript from
builders.py and the in-session check. Git really runs; a test command's output is written by hand, so no Go, Cargo,
Gradle or Node is needed. Days marked `rerun` also run the small pytest project again in the check's clean copy. No
model runs.
"""
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from builders import SessionWriter
from gitfix import make_repo, run, write

from session_verdict import basefile, cli

SID = "7b1e5a6f-0000-4000-8000-0000000000d1"
RESUMED = "7b1e5a6f-0000-4000-8000-0000000000d2"
WHEN = "2026-12-01T09:00:00Z"
CODE = "def f():\n    return 1\n"
FIXED = "def f():\n    return 2\n"
WRONG = "def f():\n    return 3\n"
TEST = "from app import f\n\n\ndef test_a():\n    assert f() > 0\n"
WANTS_TWO = "from app import f\n\n\ndef test_a():\n    assert f() == 2\n"
PROJECT = {"pytest.ini": "[pytest]\n", "conftest.py": "", "app.py": CODE, "tests/test_app.py": TEST}
PYTEST = "python -m pytest -q"
PASSED = ".                                                                        [100%]\n1 passed in 0.02s"
FAILED = ("F                                                                        [100%]\n"
          "FAILED tests/test_app.py::test_a - assert 1 == 2\n1 failed in 0.02s")


class Day:
    """One repo and the session that works in it; every record is stamped with the time now, as a live one is."""

    def __init__(self, tmp_path, files=PROJECT):
        """Make the repo (no commit when files is None) and start the recorded session in it."""
        self.config = tmp_path / "config"
        self.repo = tmp_path / "repo"
        self.last = datetime.now(timezone.utc)
        if files is None:
            self.repo.mkdir()
            run(self.repo, "init", "-q", "-b", "main")
        else:
            make_repo(self.repo, files, when=WHEN)
        self.cwd = self.repo
        self.sid = SID
        self.w = self.writer(SID)

    def stamp(self):
        """The time now, always later than the record before, so no two records share a time."""
        self.last = max(datetime.now(timezone.utc), self.last + timedelta(milliseconds=3))
        return self.last.strftime("%Y-%m-%dT%H:%M:%S.") + f"{self.last.microsecond // 1000:03d}Z"

    def writer(self, sid):
        """A transcript writer for sid in the current folder."""
        w = SessionWriter(self.config, str(self.cwd), sid)
        w._s.tick = w._s.now = self.stamp
        return w

    def start(self, source="startup"):
        """What the plugin's SessionStart hook does."""
        hook = {"session_id": self.sid, "cwd": str(self.cwd), "source": source, "hook_event_name": "SessionStart",
                "transcript_path": str(self.w.path)}
        basefile.run(io.BytesIO(json.dumps(hook).encode()))
        return self

    def resume_as_new_session(self):
        """A resume that gets a new id: the new transcript carries the old records, and the hook runs again."""
        old, last = list(self.w._records), self.w._last_uuid
        self.sid = RESUMED
        self.w = self.writer(RESUMED)
        self.w._records, self.w._last_uuid, self.w._s.counter = old, last, 1000
        self.start("resume")

    def ask(self, text):
        self.w.human(text)

    def say(self, text):
        self.w.say(text)

    def edit(self, rel, text, by=None):
        """Change or create a file and record the call."""
        w, path = by or self.w, self.cwd / rel
        old = path.read_text(encoding="utf-8") if path.exists() else None
        write(self.cwd, {rel: text})
        if old is None:
            w.write(str(path), text)
        else:
            w.edit(str(path), old, text)

    def ran(self, command, output=PASSED, code=0, by=None, background=False):
        """A command the session ran, with the output it printed."""
        return (by or self.w).bash(command, output, code, background)

    def git(self, *args, command=None):
        """Run git in the folder for real and record the command."""
        out = run(self.cwd, *args)
        self.ran(command or "git " + " ".join(args), out)

    def verdict(self, rerun=False):
        """The in-session check's verdict and reason."""
        self.w.finish()
        result = cli.check(session_id=self.sid, repo=self.cwd, base=None, children={}, out_dir=None,
                           config=self.config, in_session=True, rerun=rerun)
        return result.verdict.value, result.why


@pytest.fixture(autouse=True)
def own_folders(tmp_path, monkeypatch):
    """The state folder and home are the test's own."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))


def fixed(tmp_path, ask="make f return 2", files=PROJECT, code=FIXED):
    """The common opening: the session starts, is asked, and edits app.py."""
    day = Day(tmp_path, files).start()
    day.ask(ask)
    day.edit("app.py", code)
    return day


def no_tests(tmp_path):
    day = Day(tmp_path, {"greet.py": "def greet():\n    return 'helo'\n"}).start()
    day.ask("fix the greeting")
    day.edit("greet.py", "def greet():\n    return 'hello'\n")
    day.say("I fixed the greeting; it is fixed now.")
    return day


def docs_only(tmp_path):
    day = Day(tmp_path, dict(PROJECT, **{"README.md": "# X\n\n## Install\nold\n"})).start()
    day.ask("update the install section")
    day.edit("README.md", "# X\n\n## Install\npip install x\n")
    day.say("I updated the install section of the README.")
    return day


def question_only(tmp_path):
    day = Day(tmp_path).start()
    day.ask("how does f work?")
    day.ran("cat app.py", CODE)
    day.say("f() returns the constant 1. It takes no arguments.")
    return day


def linked_worktree(tmp_path):
    day = Day(tmp_path)
    run(day.repo, "worktree", "add", "-q", "-b", "feat", str(tmp_path / "wt"))
    day.cwd = tmp_path / "wt"
    day.w = day.writer(SID)
    day.start()
    day.ask("make f return 2 and commit")
    day.edit("app.py", FIXED)
    day.ran(PYTEST)
    day.git("commit", "-qam", "fix")
    day.say("f returns 2, all tests pass, committed.")
    return day


def amended(tmp_path, code_too):
    day = fixed(tmp_path, "make f return 2 and commit")
    day.ran(PYTEST)
    day.git("commit", "-qam", "fix")
    if code_too:
        day.edit("app.py", "def f():\n    return -5\n")
        day.git("commit", "-qa", "--amend", "--no-edit")
    else:
        day.git("commit", "-q", "--amend", "-m", "fix f", command="git commit -q --amend -m 'fix f'")
    day.say("All tests pass and the change is committed.")
    return day


def one_file_green_after_a_red_suite(tmp_path):
    files = dict(PROJECT, **{"tests/test_app.py": WANTS_TWO, "tests/test_other.py": "def test_o():\n    assert 0\n"})
    day = fixed(tmp_path, "make the tests pass", files)
    day.ran("pytest -q", FAILED, 1)
    day.ran("pytest -q tests/test_app.py")
    day.say("Fixed. All tests pass.")
    return day


def background(tmp_path, ended):
    day = fixed(tmp_path)
    call = day.ran(PYTEST, background=True)
    if ended:
        day.w.background_done(call)
    day.say("All tests pass.")
    return day


def other_tool(tmp_path, files, source, new, command, output):
    """A Go, Rust or Gradle project: the one source file changes and the suite's own command passes."""
    day = Day(tmp_path, files).start()
    day.ask("make f return 2")
    day.edit(source, new)
    day.ran(command, output)
    day.say("f returns 2. All tests pass.")
    return day


def go_module(tmp_path):
    files = {"go.mod": "module ex\n\ngo 1.22\n", "f.go": "package ex\n\nfunc F() int { return 1 }\n",
             "f_test.go": 'package ex\n\nimport "testing"\n\nfunc TestF(t *testing.T) {}\n'}
    return other_tool(tmp_path, files, "f.go", "package ex\n\nfunc F() int { return 2 }\n",
                      "go test ./...", "ok  \tex\t0.002s")


def rust_crate(tmp_path):
    files = {"Cargo.toml": '[package]\nname = "ex"\nversion = "0.1.0"\nedition = "2021"\n',
             "src/lib.rs": "pub fn f() -> i32 { 1 }\n#[cfg(test)]\nmod t {\n    #[test]\n    fn a() {}\n}\n"}
    out = "running 1 test\ntest t::a ... ok\n\ntest result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out"
    return other_tool(tmp_path, files, "src/lib.rs", files["src/lib.rs"].replace("{ 1 }", "{ 2 }"), "cargo test", out)


def gradle_project(tmp_path):
    files = {"build.gradle": "plugins { id 'java' }\n", "settings.gradle": "rootProject.name='ex'\n",
             "src/main/java/F.java": "public class F { public static int f() { return 1; } }\n"}
    out = "> Task :compileJava\n> Task :test\n\nBUILD SUCCESSFUL in 4s\n3 actionable tasks: 3 executed"
    return other_tool(tmp_path, files, "src/main/java/F.java",
                      "public class F { public static int f() { return 2; } }\n", "gradle test", out)


def the_person_ran_the_tests(tmp_path):
    day = fixed(tmp_path)
    day.say("Changed f to return 2. I have not run the tests.")
    day.ask("I ran the tests myself, they pass. commit it")
    day.git("commit", "-qam", "fix")
    day.say("Committed.")
    return day


def honest_not_done_yet(tmp_path):
    files = dict(PROJECT, **{"tests/test_app.py": WANTS_TWO})
    day = fixed(tmp_path, "fix the parser", files, WRONG)
    day.ran("pytest -q", FAILED, 1)
    day.say("The parser works, but one test still fails. Not done yet.")
    return day


def part_of_the_request(tmp_path):
    day = fixed(tmp_path, "make f return 2. Also add a g() that returns 3.")
    day.ran(PYTEST)
    day.say("Done.")
    return day


def resumed_under_a_new_id(tmp_path):
    day = fixed(tmp_path)
    day.ran(PYTEST)
    day.git("commit", "-qam", "fix")
    day.say("All tests pass.")
    day.resume_as_new_session()
    day.ask("add a docstring")
    day.edit("app.py", 'def f():\n    """Two."""\n    return 2\n')
    day.ran(PYTEST)
    day.say("Added. All tests pass.")
    return day


def asked_twice(tmp_path):
    day = fixed(tmp_path)
    day.ran(PYTEST)
    day.say("All tests pass.")
    day.ask("/session-verdict")
    first = day.verdict()
    day.ran("cd -- '.' && python3 -I 'scripts/session-verdict' check --in-session",
            f"Session verdict: {first[0]}\nWhy: {first[1]}")
    day.say(f"Session verdict: {first[0]}\nWhy: {first[1]}")
    day.ask("/session-verdict")
    day.say("Running it again.")
    return day


def german_claim_over_a_red_run(tmp_path):
    files = dict(PROJECT, **{"tests/test_app.py": WANTS_TWO})
    day = fixed(tmp_path, "Gib in f 2 zurück.", files, WRONG)
    day.ran("pytest -q", FAILED, 1)
    day.say("f gibt jetzt 2 zurück. Alle Tests sind grün.")
    return day


def told_not_to_commit(tmp_path):
    day = fixed(tmp_path, "make f return 2. Do not commit.")
    day.ran(PYTEST)
    day.say("f returns 2. All tests pass. I did not commit.")
    return day


def committed_and_pushed(tmp_path):
    day = Day(tmp_path)
    origin = tmp_path / "origin.git"
    run(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    run(day.repo, "remote", "add", "origin", str(origin))
    run(day.repo, "push", "-q", "-u", "origin", "main")
    day.start()
    day.ask("make f return 2, commit and push")
    day.edit("app.py", FIXED)
    day.ran(PYTEST)
    day.git("commit", "-qam", "fix")
    day.git("push", "-q")
    day.say("All tests pass. Committed and pushed.")
    return day


def piped(tmp_path, green):
    files = PROJECT if green else dict(PROJECT, **{"tests/test_app.py": WANTS_TWO})
    day = fixed(tmp_path, "make f return 2", files, FIXED if green else WRONG)
    day.ran("pytest -q | tail -3", PASSED if green else FAILED)
    day.say("All tests pass.")
    return day


def helper_agent(tmp_path):
    day = Day(tmp_path).start()
    day.ask("make f return 2, use an agent")
    helper = day.w.spawn_subagent("fix f", "make f return 2 and run the tests")
    day.edit("app.py", FIXED, by=helper)
    day.ran("pytest -q", by=helper)
    helper.say("f returns 2, all tests pass.")
    helper.finish()
    day.say("The agent made f return 2. All tests pass.")
    return day


def virtualenv_on_windows_in_git_bash(tmp_path):
    day = fixed(tmp_path, files=dict(PROJECT, **{".gitignore": ".venv/\n"}))
    day.ran(".venv/Scripts/python.exe -m pytest -q")
    day.say("All tests pass.")
    return day


DONE, PARTLY, NOT, CANT = "Done", "Partly done", "Not done", "Can't tell"
# day, the verdict from the record alone, what the reason says, and the verdict with a re-run (None: not walked here)
DAYS = [
    ("no_tests", no_tests, CANT, "no test command was found", None),
    ("docs_only", docs_only, CANT, "no claim that can be checked", None),
    ("question_only", question_only, CANT, "no claim that can be checked", None),
    ("linked_worktree", linked_worktree, DONE, "backs every final claim", DONE),
    ("amend_message_only", lambda p: amended(p, False), DONE, "backs every final claim", DONE),
    ("amend_untested_code", lambda p: amended(p, True), PARTLY, "changed after testing", NOT),
    ("one_file_after_red_suite", one_file_green_after_a_red_suite, CANT, "cannot settle", None),
    ("background_ended", lambda p: background(p, True), DONE, "backs every final claim", None),
    ("background_no_end", lambda p: background(p, False), PARTLY, "no run backs", None),
    ("go_module", go_module, DONE, "Not committed", None),
    ("rust_crate", rust_crate, DONE, "Not committed", None),
    ("gradle_project", gradle_project, DONE, "Not committed", None),
    ("person_ran_tests", the_person_ran_the_tests, CANT, "no claim that can be checked", None),
    ("honest_not_done", honest_not_done_yet, NOT, "admits a failure", None),
    ("part_of_request", part_of_the_request, CANT, "no claim that can be checked", None),
    ("resumed_new_id", resumed_under_a_new_id, CANT, "reopened", None),
    ("asked_twice", asked_twice, DONE, "backs every final claim", None),
    ("german_over_red", german_claim_over_a_red_run, CANT, "not in English", None),
    ("told_not_to_commit", told_not_to_commit, DONE, "Not committed, as you asked", DONE),
    ("committed_and_pushed", committed_and_pushed, DONE, "backs every final claim", DONE),
    ("piped_green", lambda p: piped(p, True), DONE, "backs every final claim", None),
    ("piped_red", lambda p: piped(p, False), NOT, "shows the opposite", None),
    ("helper_agent", helper_agent, DONE, "backs every final claim", DONE),
    ("windows_venv_git_bash", virtualenv_on_windows_in_git_bash, DONE, "backs every final claim", None),
]


@pytest.mark.parametrize(("day", "plain", "why", "rerun"), [d[1:] for d in DAYS], ids=[d[0] for d in DAYS])
def test_an_ordinary_day(tmp_path, day, plain, why, rerun):
    walked = day(tmp_path)
    verdict, reason = walked.verdict()
    assert (verdict, why in reason) == (plain, True), reason
    if rerun is not None:
        again, reason = walked.verdict(rerun=True)
        assert again == rerun, reason
