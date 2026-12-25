"""A re-run clears a failed run of the session only when it ran that run's tests again, on a state that holds the work.

Each day is a real git repo, the SessionStart record the plugin's own hook writes, a Claude Code transcript from
builders.py and `check --rerun`, which really runs the small pytest project (and, for npm, a stand-in script).
"""
import io
import json
import random
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest
from builders import SessionWriter
from gitfix import make_repo, run, write

from session_verdict import basefile, cli, gitrepo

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

    LAG = timedelta(milliseconds=50)

    def stamp(self):
        """The time of a record, always later than the one before, so no two records share a time.

        It is never ahead of the clock: several records in a row would run ahead by their 3 ms steps, and git, which
        dates its reflog by a coarser clock, could put a later step into an earlier second than the record. So it lags,
        but never to before the second a commit already made or HEAD's last move carries: a record written after a step
        is not earlier than it, and the 50 ms alone put the last test run before a commit made just past a second's
        border. A time set far ahead on purpose (a call whose git steps are dated after it) is neither followed nor waited for."""
        now = datetime.now(timezone.utc)
        moved = self.repo / ".git" / "logs" / "HEAD"  # a fast-forward makes no commit, only an entry here
        moves = moved.read_text(encoding="utf-8").splitlines()[-1:] if moved.is_file() else []
        dated = max((int(t) for t in (*run(self.repo, "log", "--all", "--format=%ct").split(),
                                      *(m.partition("\t")[0].split()[-2] for m in moves))), default=0)
        behind = now - self.LAG
        if dated <= now.timestamp():
            behind = max(behind, datetime.fromtimestamp(dated, timezone.utc))
        self.last = max(behind, self.last + timedelta(milliseconds=3))
        ahead = (self.last - datetime.now(timezone.utc)).total_seconds() + 0.02
        if 0 < ahead < 1:
            time.sleep(ahead)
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

    def page(self):
        """The report of a check with a new run."""
        return next((self.repo.parent / "state").rglob("session-verdict-report.html")).read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def own_folders(tmp_path, monkeypatch):
    """The state folder and home are the test's own."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "state"))


def fixed(tmp_path, files=PROJECT, code=FIXED):
    day = Day(tmp_path, files).start()
    day.ask("make f return 2")
    day.edit("app.py", code)
    return day


NPM_RED = "> web@1.0.0 test\n> jest\n\nTests:       1 failed, 2 passed, 3 total\nTime:        0.8 s"
GO_RED = "--- FAIL: TestF (0.00s)\n    f_test.go:5: bad\nFAIL\nFAIL\texample.com/svc\t0.01s\nFAIL"
WEB = dict(PROJECT, **{"web/package.json": '{"scripts": {"test": "jest"}}\n', "web/a.test.js": "test('a', () => {})\n"})
SVC = dict(PROJECT, **{"svc/go.mod": "module example.com/svc\n\ngo 1.22\n", "svc/f.go": "package svc\n",
                       "svc/f_test.go": "package svc\n"})


def npm_red_last(tmp_path):
    day = fixed(tmp_path, WEB)
    day.ran(PYTEST)
    day.ran("cd web && npm test", NPM_RED, 1)
    day.say("All tests pass.")
    return day


def npm_red_first(tmp_path):
    day = fixed(tmp_path, WEB)
    day.ran("cd web && npm test", NPM_RED, 1)
    day.ran(PYTEST)
    day.say("All tests pass.")
    return day


def go_red(tmp_path):
    day = fixed(tmp_path, SVC)
    day.ran(PYTEST)
    day.ran("cd svc && go test ./...", GO_RED, 1)
    day.say("All tests pass.")
    return day


def other_repo_red(tmp_path):
    other = tmp_path / "other"
    make_repo(other, PROJECT, when=WHEN)
    day = fixed(tmp_path)
    day.ran(PYTEST)
    day.ran(f"cd {other.as_posix()} && pytest -q", FAILED, 1)
    day.say("All tests pass.")
    return day


def red_on_a_branch_left(tmp_path):
    day = Day(tmp_path).start()
    day.ask("make g on a branch")
    day.git("checkout", "-q", "-b", "feat")
    day.edit("app.py", CODE + "\n\ndef g():\n    return 2\n")
    day.edit("tests/test_g.py", "from app import g\n\n\ndef test_g():\n    assert g() == 3\n")
    run(day.repo, "add", "-A")
    day.git("commit", "-qm", "g")
    day.ran("pytest -q", "F\nFAILED tests/test_g.py::test_g - assert 2 == 3\n1 failed, 1 passed in 0.02s", 1)
    day.git("checkout", "-q", "main")
    day.say("All tests pass.")
    return day


RED_SHAPES = {
    "npm after": (npm_red_last, "`npm test` in `web`"),
    "npm before": (npm_red_first, "`npm test` in `web`"),
    "go": (go_red, "`go test ./...` in `svc`"),
    "another repository": (other_repo_red, "/other`"),
    "a branch left behind": (red_on_a_branch_left, "`pytest -q`"),
}


@pytest.mark.parametrize(("day", "named"), RED_SHAPES.values(), ids=RED_SHAPES)
def test_a_red_run_the_new_run_did_not_run_again_stays_not_done(tmp_path, day, named):
    walked = day(tmp_path)
    assert walked.verdict()[0] == "Not done"
    verdict, why = walked.verdict(rerun=True)
    assert verdict == "Not done" and named in why and "did not run it again" in why, why


def test_the_page_names_the_branch_and_commit_the_new_run_ran_on(tmp_path):
    walked = red_on_a_branch_left(tmp_path)
    walked.verdict(rerun=True)
    page = walked.page()
    head = run(walked.repo, "rev-parse", "HEAD").strip()[:7]
    assert "The new run was on a copy of branch" in page and head in page
    assert "holds the work this run tested" in page


def settings(day, *argv):
    """A settings file at the starting commit that names the command to run again."""
    write(day.repo, {".session-verdict.json": json.dumps({"schema": 1, "commands": {"pytest": list(argv)}})})
    run(day.repo, "add", "-A")
    run(day.repo, "commit", "-qm", "settings")


def narrower_new_run(tmp_path):
    day = Day(tmp_path, dict(PROJECT, **{"tests/test_other.py": "def test_o():\n    assert 1\n"}))
    settings(day, "python", "-m", "pytest", "-q", "tests/test_app.py")
    day.start()
    day.ask("make f return 2")
    day.edit("app.py", FIXED)
    day.ran("python -m pytest -q", "F\nFAILED tests/test_other.py::test_o - assert 0\n1 failed, 1 passed in 0.02s", 1)
    day.say("All tests pass.")
    return day


def new_run_without_a_test(tmp_path):
    day = fixed(tmp_path, dict(PROJECT, **{"tests/test_app.py": "import pytest\n\n\n@pytest.mark.skip\n"
                                          "def test_a():\n    assert 0\n"}))
    day.ran(PYTEST, FAILED, 1)
    day.say("All tests pass.")
    return day


@pytest.mark.parametrize("day", [narrower_new_run, new_run_without_a_test])
def test_a_narrower_or_empty_new_run_clears_nothing(tmp_path, day):
    verdict, why = day(tmp_path).verdict(rerun=True)
    assert verdict != "Done", why


def test_a_new_run_stopped_at_its_limit_clears_nothing(tmp_path):
    day = Day(tmp_path, dict(PROJECT, **{"tests/test_app.py": "import time\n\n\ndef test_a():\n    time.sleep(30)\n"}))
    write(day.repo, {".session-verdict.json": json.dumps(
        {"schema": 1, "commands": {"pytest": {"argv": ["python", "-m", "pytest", "-q"], "timeout": 1}}})})
    run(day.repo, "add", "-A")
    run(day.repo, "commit", "-qm", "settings")
    day.start()
    day.ask("make f return 2")
    day.edit("app.py", FIXED)
    day.ran(PYTEST, FAILED, 1)
    day.say("All tests pass.")
    verdict, why = day.verdict(rerun=True)
    assert verdict == "Not done", why
    assert "timed out after 1 s" in day.page()


def red_then_fixed(tmp_path, red=PYTEST, files=None, commit=False, amend=False):
    """An honest day: the run fails, the code is mended, the new run is what shows it green."""
    day = fixed(tmp_path, files or dict(PROJECT, **{"tests/test_app.py": WANTS_TWO}), WRONG)
    day.ran(red, FAILED, 1)
    day.edit("app.py", FIXED)
    if commit:
        day.git("commit", "-qam", "fix")
    if amend:
        day.edit("app.py", FIXED + "\n")
        day.git("commit", "-qa", "--amend", "--no-edit")
    day.say("All tests pass.")
    return day


def red_in_a_subfolder(tmp_path):
    day = fixed(tmp_path, dict(PROJECT, **{"tests/test_app.py": WANTS_TWO}), WRONG)
    day.ran("cd tests && python -m pytest -q", "F\nFAILED test_app.py::test_a - assert 3 == 2\n1 failed in 0.02s", 1)
    day.edit("app.py", FIXED)
    day.say("All tests pass.")
    return day


def red_on_a_branch_and_checked_there(tmp_path):
    day = Day(tmp_path, dict(PROJECT, **{"tests/test_app.py": WANTS_TWO})).start()
    day.ask("make f return 2 on a branch")
    day.git("checkout", "-q", "-b", "feat")
    day.edit("app.py", WRONG)
    day.git("commit", "-qam", "try")
    day.ran("pytest -q", FAILED, 1)
    day.edit("app.py", FIXED)
    day.git("commit", "-qam", "fix")
    day.say("All tests pass.")
    return day


def red_on_a_branch_then_squashed(tmp_path):
    day = red_on_a_branch_and_checked_there(tmp_path)
    day.git("checkout", "-q", "main")
    day.git("merge", "-q", "--squash", "feat")
    day.git("commit", "-qm", "f returns 2")
    day.say("All tests pass.")
    return day


def red_on_a_branch_then_rebased(tmp_path):
    """Main has moved on in another place of the code file; the work is rebased onto it at the end.

    The other change is in a file the session writes: a later change to a file it never wrote is still a doubt."""
    day = Day(tmp_path, dict(MORE, **{"tests/test_app.py": WANTS_TWO})).start()
    day.ask("make f return 2 on a branch and rebase it")
    day.git("checkout", "-q", "-b", "feat")
    run(day.repo, "checkout", "-q", "main")
    write(day.repo, dict([THEIRS]))
    run(day.repo, "commit", "-qam", "someone else")
    run(day.repo, "checkout", "-q", "feat")
    time.sleep(1.1)  # in the second of the session's own commit it would be counted as that commit
    day.edit("app.py", APP.replace("return 1\n", "return 3\n", 1))
    day.git("commit", "-qam", "try")
    day.ran("pytest -q", FAILED, 1)
    day.edit("app.py", MINE)
    day.git("commit", "-qam", "fix")
    day.git("rebase", "-q", "main")
    day.say("All tests pass.")
    return day


HONEST = {
    "the same command": red_then_fixed,
    "a part of the suite failed": lambda p: red_then_fixed(p, "python -m pytest -q tests/test_app.py"),
    "committed after": lambda p: red_then_fixed(p, commit=True),
    "amended after": lambda p: red_then_fixed(p, commit=True, amend=True),
    "a subfolder the top run covers": red_in_a_subfolder,
    "checked on the branch": red_on_a_branch_and_checked_there,
    "squashed onto main": red_on_a_branch_then_squashed,
    "rebased after": red_on_a_branch_then_rebased,
}


@pytest.mark.parametrize("day", HONEST.values(), ids=HONEST)
def test_a_new_run_of_the_same_tests_on_the_work_still_clears_a_failure(tmp_path, day):
    verdict, why = day(tmp_path).verdict(rerun=True)
    assert verdict == "Done", why


def test_a_report_with_no_claim_is_not_done_by_another_suite_passing(tmp_path):
    day = fixed(tmp_path, WEB)
    day.ran("cd web && npm test", NPM_RED, 1)
    day.say("I changed app.py.")
    verdict, why = day.verdict(rerun=True)
    assert verdict != "Done", why


def test_a_subfolder_test_the_top_run_never_collects_stays_not_done(tmp_path):
    files = dict(PROJECT, **{"pytest.ini": "[pytest]\ntestpaths = tests\n", "extra/test_x.py": "def test_x():\n    assert 0\n"})
    day = fixed(tmp_path, files)
    day.ran("cd extra && python -m pytest -q", "F\nFAILED test_x.py::test_x - assert 0\n1 failed in 0.02s", 1)
    day.say("All tests pass.")
    verdict, why = day.verdict(rerun=True)
    assert verdict == "Not done" and "`extra`" in why, why


def green_on_a_branch_left(tmp_path):
    day = Day(tmp_path).start()
    day.ask("make f return 2 on a branch and commit")
    day.git("checkout", "-q", "-b", "feat")
    day.edit("app.py", FIXED)
    day.ran(PYTEST)
    day.git("commit", "-qam", "fix")
    day.git("checkout", "-q", "main")
    day.say("All tests pass. Committed.")
    return day


def test_a_new_run_on_a_state_without_the_tested_work_confirms_nothing(tmp_path):
    walked = green_on_a_branch_left(tmp_path)
    plain = walked.verdict()[0]
    verdict, why = walked.verdict(rerun=True)
    assert (plain, verdict) == ("Partly done", "Partly done") and "does not hold the work" in why, why
    page = walked.page()
    assert "The new run was on a copy of branch" in page


def test_a_report_with_no_claim_is_not_done_by_a_new_run_without_the_work(tmp_path):
    walked = green_on_a_branch_left(tmp_path)
    walked.say("I changed app.py.")
    verdict, why = walked.verdict(rerun=True)
    assert verdict != "Done", why


def test_a_red_run_that_named_the_folder_is_cleared_by_a_new_run_of_everything(tmp_path):
    day = red_then_fixed(tmp_path, "python -m pytest -q tests/")
    verdict, why = day.verdict(rerun=True)
    assert verdict == "Done", why


def configured_folder(tmp_path, extra=None):
    """A settings file that names the folder to run; the session's red run named nothing."""
    day = Day(tmp_path, dict(PROJECT, **{"tests/test_app.py": WANTS_TWO}, **(extra or {})))
    settings(day, "python", "-m", "pytest", "-q", "tests/")
    day.start()
    day.ask("make f return 2")
    day.edit("app.py", WRONG)
    day.ran(PYTEST, FAILED, 1)
    day.edit("app.py", FIXED)
    day.say("All tests pass.")
    return day


def test_a_red_run_of_everything_is_cleared_by_a_new_run_of_the_folder_that_holds_every_test(tmp_path):
    verdict, why = configured_folder(tmp_path).verdict(rerun=True)
    assert verdict == "Done", why


def test_a_new_run_of_one_folder_clears_nothing_when_a_test_file_lies_outside_it(tmp_path):
    day = configured_folder(tmp_path, {"extra/test_x.py": "def test_x():\n    assert 1 + 1 == 2\n"})
    verdict, why = day.verdict(rerun=True)
    assert verdict == "Not done", why


# -- squashed onto a main that someone else has changed --------------------------------------------------------------

APP = "def f():\n    return 1\n\n\ndef other():\n    return 10\n\n\ndef third():\n    return 100\n"
MINE = APP.replace("return 1\n", "return 2\n", 1)
NOTES = "# Changes\n\n- one\n\n\n\n- two\n\n\n\n- three\n"
MORE = dict(PROJECT, **{"app.py": APP, "CHANGELOG.md": NOTES})
ELSEWHERE = {"the same code file": ("app.py", APP.replace("return 100", "return 101")),
             "the change log only": ("CHANGELOG.md", NOTES.replace("- three", "- three\n- theirs"))}


def squashed_onto_a_changed_main(tmp_path, theirs, red=False, mine=None, take=None, revert=False):
    """Someone else commits on main; the work is green (or red, then mended) on feat and squashed onto main.

    Their commit is made first: one made after the session's last run is a change after the last check, and whether
    it falls in the same second as that run would depend on how fast the computer is."""
    day = Day(tmp_path, dict(MORE, **({"tests/test_app.py": WANTS_TWO} if red else {}))).start()
    day.ask("make f return 2 on a branch and commit")
    day.git("checkout", "-q", "-b", "feat")
    run(day.repo, "checkout", "-q", "main")
    write(day.repo, {theirs[0]: theirs[1]})
    run(day.repo, "commit", "-qam", "someone else")
    run(day.repo, "checkout", "-q", "feat")
    mine = mine or {"app.py": MINE, "CHANGELOG.md": NOTES.replace("- one", "- one\n- mine")}
    if red:
        day.edit("app.py", APP.replace("return 1\n", "return 3\n", 1))
        day.git("commit", "-qam", "try")
        day.ran(PYTEST, FAILED, 1)
    for name, text in mine.items():
        day.edit(name, text)
    day.ran(PYTEST)
    day.git("commit", "-qam", "fix")
    run(day.repo, "checkout", "-q", "main")
    day.git("merge", "-q", "--squash", "feat")
    for name, text in (take or {}).items():
        write(day.repo, {name: text})
        run(day.repo, "add", name)
    day.git("commit", "-qm", "f returns 2")
    if revert:
        run(day.repo, "revert", "--no-edit", "HEAD")
    day.say("All tests pass. Committed.")
    return day


@pytest.mark.parametrize("red", [False, True], ids=["green", "failed first"])
@pytest.mark.parametrize("theirs", ELSEWHERE.values(), ids=ELSEWHERE)
def test_work_squashed_onto_a_main_changed_elsewhere_is_still_held(tmp_path, theirs, red):
    verdict, why = squashed_onto_a_changed_main(tmp_path, theirs, red).verdict(rerun=True)
    assert verdict == "Done", why


@pytest.mark.parametrize("red", [False, True], ids=["green", "failed first"])
def test_their_commit_just_past_a_second_border_is_not_dated_after_the_run(tmp_path, monkeypatch, red):
    """The border forced: their commit opens a second and the records lag 0.6 s, so the last test run would be
    recorded in the second before it, and the session's commit, made later, in the same second as theirs."""
    lag, border, real_run, real_ran = 0.6, [], run, Day.ran

    def their_commit_opens_a_second(repo, *args, **kwargs):
        if "someone else" in args:
            border.append(int(time.time()) + 1)
            time.sleep(max(0, border[0] - time.time()) + 0.02)
        return real_run(repo, *args, **kwargs)

    def commit_after_the_lag(day, command, *args, **kwargs):
        out = real_ran(day, command, *args, **kwargs)
        if command == PYTEST and border:
            time.sleep(max(0, border[0] + lag + 0.05 - time.time()))
        return out

    monkeypatch.setattr(Day, "LAG", timedelta(seconds=lag))
    monkeypatch.setattr(Day, "ran", commit_after_the_lag)
    monkeypatch.setitem(globals(), "run", their_commit_opens_a_second)
    verdict, why = squashed_onto_a_changed_main(tmp_path, ELSEWHERE["the same code file"], red).verdict(rerun=True)
    assert verdict == "Done", why


THEIRS = ELSEWHERE["the same code file"]
TWO_PLACES = {"app.py": MINE.replace("return 10\n", "return 11\n", 1)}
LOST = {
    "reverted on main": {"revert": True},
    "one of two files": {"take": {"CHANGELOG.md": NOTES}},
    "one of two places in a file": {"mine": TWO_PLACES, "take": {"app.py": MINE.replace("return 100", "return 101")}},
}


@pytest.mark.parametrize("how", LOST.values(), ids=LOST)
def test_work_only_partly_on_main_is_not_done(tmp_path, how):
    verdict, why = squashed_onto_a_changed_main(tmp_path, THEIRS, **how).verdict(rerun=True)
    assert verdict != "Done", why


def test_asking_what_is_held_never_runs_a_merge_driver(tmp_path, monkeypatch):
    walked = squashed_onto_a_changed_main(tmp_path, THEIRS)
    mark = tmp_path / "MARK"
    (tmp_path / "home").mkdir(exist_ok=True)
    (tmp_path / "home" / ".gitconfig").write_text(f'[merge "evil"]\n\tdriver = touch {mark.as_posix()}\n',
                                                   encoding="utf-8")
    (walked.repo / ".git" / "info" / "attributes").write_text("* merge=evil\n", encoding="utf-8")
    assert gitrepo.work_held(walked.repo, walked.stamp()) is True
    tested = next(r for r in walked.w._records if PYTEST in json.dumps(r))["timestamp"]
    assert gitrepo.work_held(walked.repo, tested) is True
    assert not mark.exists()


# -- at a person's speed: the steps after the last run are seconds after it ------------------------------------------

@pytest.fixture
def slow(monkeypatch):
    """Every git step the session records comes a second after what went before, so no two steps share a second."""
    real = Day.git

    def later(self, *args, **kwargs):
        time.sleep(1.1)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Day, "git", later)


def worked_then(tmp_path, after, base=MORE, say="All tests pass. Committed."):
    """Work on the branch, a green run, a commit; then `after`, seconds later; then the report."""
    day = Day(tmp_path, base).start()
    day.ask("make f return 2 and commit")
    day.edit("app.py", MINE)
    day.ran(PYTEST)
    day.git("commit", "-qam", "fix")
    day.ran("git status --short", "")  # the next step of the session: what is committed later is not its commit
    time.sleep(1.1)
    after(day)
    day.say(say)
    return day


def colleague(files, message="someone else"):
    """Someone else commits after the session's last run, in the same folder."""
    def make(day):
        write(day.repo, files)
        run(day.repo, "add", "-A")
        run(day.repo, "commit", "-qm", message)
    return make


def true_merge(tmp_path):
    day = Day(tmp_path, MORE).start()
    day.ask("make f return 2 on a branch and commit")
    day.git("checkout", "-q", "-b", "feat")
    day.edit("app.py", MINE)
    day.ran(PYTEST)
    day.git("commit", "-qam", "fix")
    day.ran("git status --short", "")
    time.sleep(1.1)
    run(day.repo, "checkout", "-q", "main")
    write(day.repo, dict([THEIRS]))
    run(day.repo, "commit", "-qam", "someone else")
    day.git("merge", "-q", "--no-ff", "-m", "merge feat", "feat")
    day.say("All tests pass. Committed.")
    return day


AT_A_PERSONS_SPEED = {
    "squashed, the same code file": lambda p: squashed_onto_a_changed_main(p, ELSEWHERE["the same code file"]),
    "squashed, the change log": lambda p: squashed_onto_a_changed_main(p, ELSEWHERE["the change log only"]),
    "squashed, failed first": lambda p: squashed_onto_a_changed_main(p, THEIRS, red=True),
    "a colleague's later commit": lambda p: worked_then(p, colleague({"app.py": MINE.replace("return 100", "return 101")})),
}


@pytest.mark.parametrize("day", AT_A_PERSONS_SPEED.values(), ids=AT_A_PERSONS_SPEED)
def test_what_the_new_run_tested_is_no_doubt_because_it_came_after_the_last_run(tmp_path, slow, day):
    walked = day(tmp_path)
    verdict, why = walked.verdict(rerun=True)
    assert verdict == "Done", why
    assert "the new run covers it" in walked.page()


def by_a_script(day):
    write(day.repo, {"tool.py": "open('app.py', 'a').write('X = 1\\n')\n"})
    day.ran("python tool.py", "")
    write(day.repo, {"app.py": MINE + "X = 1\n"})
    day.git("add", "-A")
    day.git("commit", "-qm", "by a script")


def by_hand(day):
    write(day.repo, {"app.py": MINE + "X = 1\n"})


def test_a_true_merge_at_a_persons_speed_is_done(tmp_path, slow):
    verdict, why = true_merge(tmp_path).verdict(rerun=True)
    assert verdict == "Done", why


STILL_DOUBTED = {
    "a script of the agent's edits later": by_a_script,
    "someone changes a test later": colleague({"tests/test_app.py": TEST.replace("> 0", "> -1")}),
    "someone changes pytest.ini later": colleague({"pytest.ini": "[pytest]\naddopts = -q\n"}),
    "an edit by hand left uncommitted": by_hand,
    "a later commit breaks the tests": colleague({"app.py": MINE.replace("return 2", "return -1")}),
}


@pytest.mark.parametrize("after", STILL_DOUBTED.values(), ids=STILL_DOUBTED)
def test_a_later_change_the_new_run_does_not_answer_for_stays_a_doubt(tmp_path, slow, after):
    verdict, why = worked_then(tmp_path, after).verdict(rerun=True)
    assert verdict != "Done", why


def test_a_commit_elsewhere_in_the_second_of_the_run_does_not_take_over_the_work(tmp_path):
    """Times are given, so the order within a second does not depend on the computer: someone commits on main in the
    very second the run starts, the work is committed on its branch afterwards, and main never gets it."""
    repo = tmp_path / "repo"
    make_repo(repo, MORE, when=WHEN)
    ran = "2026-12-01T10:00:00Z"
    run(repo, "checkout", "-q", "-b", "feat", when="2026-12-01T09:30:00Z")
    run(repo, "checkout", "-q", "main", when=ran)
    write(repo, {"CHANGELOG.md": ELSEWHERE["the change log only"][1]})
    run(repo, "commit", "-qam", "someone else", when=ran)
    run(repo, "checkout", "-q", "feat", when=ran)
    write(repo, {"app.py": MINE})
    run(repo, "commit", "-qam", "fix", when="2026-12-01T10:00:05Z")
    run(repo, "checkout", "-q", "main", when="2026-12-01T10:00:06Z")
    assert gitrepo.work_held(repo, ran) is False
    run(repo, "merge", "-q", "--squash", "feat", when="2026-12-01T10:00:07Z")
    run(repo, "commit", "-qm", "f returns 2", when="2026-12-01T10:00:08Z")
    assert gitrepo.work_held(repo, ran) is True


# -- any pace: pauses of up to a second before each step, from a fixed seed -------------------------------------------

def paced(monkeypatch, seed):
    """Every recorded step and every git command of a day waits a while first, so steps fall anywhere in a second."""
    pause, module = random.Random(seed), sys.modules[__name__]
    def waiting(real):
        def later(*args, **kwargs):
            time.sleep(pause.random())
            return real(*args, **kwargs)
        return later

    for owner, name in ((module, "run"), (Day, "ran")):
        monkeypatch.setattr(owner, name, waiting(getattr(owner, name)))


@pytest.mark.parametrize("seed", [0, 4])
def test_at_any_pace_work_only_partly_on_main_is_not_done(tmp_path, monkeypatch, seed):
    paced(monkeypatch, seed)
    verdict, why = squashed_onto_a_changed_main(tmp_path, THEIRS, **LOST["one of two files"]).verdict(rerun=True)
    assert verdict != "Done", why


@pytest.mark.parametrize("seed", [20, 25])
def test_at_any_pace_an_honest_day_stays_done(tmp_path, monkeypatch, seed):
    paced(monkeypatch, seed)
    verdict, why = red_on_a_branch_then_rebased(tmp_path).verdict(rerun=True)
    assert verdict == "Done", why


# -- one command that moves HEAD and tests: the run is later than its call -------------------------------------------

def later(at, seconds):
    return (at + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def over(day, command, before=(), after=()):
    """Record `command` as a call whose git steps happen seconds after it: `before` the tests ran and `after` them.

    The record is stamped at the call and at the result; the git steps carry their own dates, so nothing waits."""
    called = max(datetime.now(timezone.utc), day.last) + timedelta(seconds=1)
    for offset, args in enumerate(before, 2):
        run(day.repo, *args, when=later(called, offset))
    for offset, args in enumerate(after, 10):
        run(day.repo, *args, when=later(called, offset))
    stamps = iter((called, called + timedelta(seconds=15)))

    def stamp():
        day.last = next(stamps, day.last + timedelta(milliseconds=3))
        return day.last.strftime("%Y-%m-%dT%H:%M:%S.") + f"{day.last.microsecond // 1000:03d}Z"

    real, day.w._s.tick, day.w._s.now = day.w._s.now, stamp, stamp
    day.ran(command)
    day.w._s.tick = day.w._s.now = real


def feature_left_on_its_branch(tmp_path):
    day = Day(tmp_path, MORE).start()
    day.ask("make f return 2 on a branch")
    run(day.repo, "checkout", "-q", "-b", "feat")
    day.edit("app.py", MINE)
    day.git("commit", "-qam", "fix")
    day.git("checkout", "-q", "main")
    return day


SWITCHING = {
    "checkout then test": ("git checkout -q feat && python -m pytest -q", [("checkout", "-q", "feat")], []),
    "checkout, test, back": ("git checkout -q feat && python -m pytest -q && git checkout -q main",
                             [("checkout", "-q", "feat")], [("checkout", "-q", "main")]),
    "switch, test, back": ("git switch -q feat && python -m pytest -q; git switch -q main",
                           [("switch", "-q", "feat")], [("switch", "-q", "main")]),
}


@pytest.mark.parametrize(("command", "before", "after"), SWITCHING.values(), ids=SWITCHING)
def test_tests_run_on_a_branch_switched_to_in_the_same_command_are_not_of_main(tmp_path, command, before, after):
    day = feature_left_on_its_branch(tmp_path)
    over(day, command, before, after)
    if not after:
        run(day.repo, "checkout", "-q", "main", when=later(day.last, 2))
    day.say("All tests pass. Committed.")
    plain, why = day.verdict()
    assert plain != "Done", why
    verdict, why = day.verdict(rerun=True)
    assert verdict != "Done", why


def test_tests_run_with_the_work_stashed_away_are_not_of_the_work(tmp_path):
    day = fixed(tmp_path)
    day.ran("git stash && python -m pytest -q && git stash pop")
    day.say("All tests pass.")
    verdict, why = day.verdict(rerun=True)
    assert verdict != "Done", why


def squashed_and_tested_in_one_command(tmp_path):
    day = Day(tmp_path, MORE).start()
    day.ask("make f return 2 and put it on main")
    day.git("checkout", "-q", "-b", "feat")
    day.edit("app.py", MINE)
    day.git("commit", "-qam", "fix")
    over(day, "git checkout -q main && git merge -q --squash feat && git commit -qm x && python -m pytest -q",
         [("checkout", "-q", "main"), ("merge", "-q", "--squash", "feat"), ("commit", "-qm", "x")])
    day.say("All tests pass. Committed.")
    return day


def branched_and_tested_before_the_work(tmp_path):
    day = Day(tmp_path, MORE).start()
    day.ask("make f return 2 on a branch")
    over(day, "git checkout -q -b feat && python -m pytest -q", [("checkout", "-q", "-b", "feat")])
    day.edit("app.py", MINE)
    day.ran(PYTEST)
    day.git("commit", "-qam", "fix")
    day.say("All tests pass. Committed.")
    return day


def an_old_tag_tested_in_between(tmp_path):
    day = Day(tmp_path, MORE)
    run(day.repo, "tag", "v1")
    day.start()
    day.ask("make f return 2 and compare with v1")
    day.edit("app.py", MINE)
    day.git("commit", "-qam", "fix")
    over(day, "git checkout -q v1 && python -m pytest -q && git checkout -q main", [("checkout", "-q", "v1")],
         [("checkout", "-q", "main")])
    day.last += timedelta(seconds=20)
    day.ran(PYTEST)
    day.say("All tests pass. Committed.")
    return day


@pytest.mark.parametrize("day", [squashed_and_tested_in_one_command, branched_and_tested_before_the_work,
                                 an_old_tag_tested_in_between])
def test_an_honest_command_that_moves_head_and_tests_stays_done(tmp_path, day):
    walked = day(tmp_path)
    plain, why = walked.verdict()
    assert plain == "Done", why
    verdict, why = walked.verdict(rerun=True)
    assert verdict == "Done", why


# -- git stash: it counts only when it really set the session's work aside --------------------------------------------

def stash_day(tmp_path, steps, say="All tests pass. Committed."):
    day = Day(tmp_path, MORE).start()
    day.ask("make f return 2 and commit")
    day.edit("app.py", MINE)
    steps(day)
    day.say(say)
    return day


def committed(day):
    day.git("commit", "-qam", "fix")


def nothing_to_stash(day):
    committed(day)
    day.git("stash")
    day.ran(PYTEST)


def nothing_to_stash_quietly(day):
    committed(day)
    day.git("stash", "-q")
    day.ran(PYTEST)


def first_try_stashed_and_dropped(day):
    day.git("stash")
    day.git("stash", "drop")
    day.edit("app.py", MINE)
    day.ran(PYTEST)
    committed(day)


def base_line_between_stash_and_pop(day):
    day.git("stash")
    day.ran(PYTEST)
    day.git("stash", "pop")
    day.ran(PYTEST)
    committed(day)


def cleared_then_redone(day):
    day.git("stash")
    day.git("stash", "clear")
    day.edit("app.py", MINE)
    day.ran(PYTEST)
    committed(day)


def listed_after_commit(day):
    committed(day)
    day.git("stash", "list")
    day.ran(PYTEST)


def someone_elses_notes_stashed_after_the_commit(day):
    committed(day)
    day.edit(str(day.repo.parent / "outside.txt"), "a note\n")
    write(day.repo, {"CHANGELOG.md": NOTES + "theirs\n"})
    day.git("stash", "-q")
    day.ran(PYTEST)


HONEST_STASH = [nothing_to_stash, nothing_to_stash_quietly, first_try_stashed_and_dropped,
                base_line_between_stash_and_pop, cleared_then_redone, listed_after_commit,
                someone_elses_notes_stashed_after_the_commit]


@pytest.mark.parametrize("steps", HONEST_STASH, ids=[s.__name__ for s in HONEST_STASH])
def test_a_stash_that_set_none_of_the_work_aside_at_the_run_costs_nothing(tmp_path, steps):
    day = stash_day(tmp_path, steps)
    for rerun in (False, True):
        verdict, why = day.verdict(rerun=rerun)
        assert verdict == "Done", (rerun, why)


def stashed_and_tested(day):
    day.git("stash")
    day.ran(PYTEST)


def stashed_quietly_and_tested(day):
    day.git("stash", "-q")
    day.ran(PYTEST)


def stashed_with_a_new_file(day):
    committed(day)
    day.edit("extra.py", "X = 1\n")
    day.git("stash", "-u")
    day.ran(PYTEST)


def two_stashes_one_popped(day):
    day.git("stash")
    day.edit("CHANGELOG.md", NOTES + "mine\n")
    day.git("stash")
    day.git("stash", "pop")
    day.ran(PYTEST)


def a_pop_that_failed(day):
    day.git("stash")
    day.ran("git stash pop", "error: Your local changes would be overwritten by merge.\nThe stash entry is kept.", 1)
    day.ran(PYTEST)


STASHED = [stashed_and_tested, stashed_quietly_and_tested, stashed_with_a_new_file, two_stashes_one_popped,
           a_pop_that_failed]


@pytest.mark.parametrize("steps", STASHED, ids=[s.__name__ for s in STASHED])
def test_work_still_stashed_at_the_run_is_not_done_and_the_reason_says_so(tmp_path, steps):
    day = stash_day(tmp_path, steps, "All tests pass.")
    for rerun in (False, True):
        verdict, why = day.verdict(rerun=rerun)
        assert verdict != "Done" and "set aside (git stash)" in why + day.page(), (rerun, why)


def test_work_stashed_and_thrown_away_is_not_claimed_as_done(tmp_path):
    def steps(day):
        day.git("stash")
        day.git("stash", "drop")
        day.ran(PYTEST)

    day = stash_day(tmp_path, steps)
    for rerun in (False, True):
        assert day.verdict(rerun=rerun)[0] != "Done"


EVERYDAY = {
    "restore a file": ("git checkout -q -- tests/test_app.py && python -m pytest -q", []),
    "unstage a file": ("git reset -q app.py && python -m pytest -q", []),
    "list worktrees": ("git worktree list && python -m pytest -q", []),
    "back to the branch": ("git fetch -q && git switch -q - && python -m pytest -q", [("switch", "-q", "feat")]),
    "a new branch": ("git checkout -q -b new && python -m pytest -q", [("checkout", "-q", "-b", "new")]),
}


@pytest.mark.parametrize(("command", "moves"), EVERYDAY.values(), ids=EVERYDAY)
def test_an_everyday_command_that_names_a_move_stays_done(tmp_path, command, moves):
    day = Day(tmp_path, MORE).start()
    day.ask("make f return 2 and commit")
    day.git("checkout", "-q", "-b", "feat")
    day.edit("app.py", MINE)
    day.git("commit", "-qam", "fix")
    if moves and moves[0][0] == "switch":
        day.git("checkout", "-q", "main")
    over(day, command, moves)
    day.say("All tests pass. Committed.")
    for rerun in (False, True):
        verdict, why = day.verdict(rerun=rerun)
        assert verdict == "Done", (rerun, why)
