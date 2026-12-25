"""A helper agent that worked in a git work tree of its own: its work counts as done only when the project holds it."""
import shutil
import time
from datetime import timedelta

import pytest
from test_sv_rerun_red import CODE, FAILED, FIXED, PASSED, PROJECT, PYTEST, Day, own_folders, run, write  # noqa: F401

BOTH = pytest.mark.parametrize("rerun", [False, True], ids=["plain", "rerun"])
FILES = dict(PROJECT, **{".gitignore": ".claude/\n", "lib.py": "def g():\n    return 1\n\n\ndef h():\n    return 1\n"})
PLACE = ".claude/worktrees/agent-a1"


class Helped(Day):
    """A day whose helper works in PLACE on a branch of its own."""

    def __init__(self, tmp_path, place=PLACE):
        super().__init__(tmp_path, FILES)
        self.start()
        self.ask("make f return 2")
        self.place = self.repo / place
        self.helper = self.w.spawn_subagent("Change f", "Change f in your worktree")
        run(self.repo, "worktree", "add", "-q", str(self.place), "-b", "worktree-agent-a1")

    def helps(self, files, commit=True, tests=None):
        """The helper's edits in its own place, its test run, its commit and its report."""
        main, self.w._s.cwd = self.w._s.cwd, str(self.place)
        for rel, text in files.items():
            path = self.place / rel
            old = path.read_text(encoding="utf-8") if path.exists() else None
            write(self.place, {rel: text})
            if old is None:
                self.helper.write(str(path), text)
            else:
                self.helper.edit(str(path), old, text)
        if tests:
            self.ran(PYTEST, tests, int(tests == FAILED), by=self.helper)
        if commit:
            run(self.place, "add", "-A")
            self.ran("git add -A && git commit -qm 'change f'", run(self.place, "commit", "-qm", "change f"), by=self.helper)
        self.helper.say("Changed f.")
        self.helper.finish()
        self.w._s.cwd = main

    def ends(self, rerun=False):
        self.ran(PYTEST, PASSED)
        self.say("f now returns 2. All tests pass.")
        return self.verdict(rerun)


def place_named(why):
    return "helper" in why


@BOTH
@pytest.mark.parametrize("commit", [False, True], ids=["left as files", "committed there"])
@pytest.mark.parametrize("tests", [None, FAILED, PASSED], ids=["no run", "red run", "green run"])
def test_work_that_was_never_merged(tmp_path, commit, tests, rerun):
    d = Helped(tmp_path)
    d.helps({"app.py": FIXED}, commit, tests)
    verdict, why = d.ends(rerun)
    assert verdict in ("Can't tell", "Partly done"), why
    assert place_named(why), why


def test_the_report_names_the_place_and_the_file(tmp_path):
    d = Helped(tmp_path)
    d.helps({"app.py": FIXED})
    d.ends(rerun=True)
    assert PLACE in d.page() and "app.py" in d.page()


def test_a_new_module_left_there(tmp_path):
    d = Helped(tmp_path)
    d.helps({"new_part.py": "X = 1\n"}, commit=False)
    assert d.ends()[0] != "Done"


def test_a_place_beside_the_project(tmp_path):
    d = Helped(tmp_path, "../beside")
    d.helps({"app.py": FIXED})
    assert d.ends()[0] != "Done"


def test_one_of_two_changes_came(tmp_path):
    d = Helped(tmp_path)
    d.helps({"app.py": FIXED, "lib.py": "def g():\n    return 2\n\n\ndef h():\n    return 1\n"})
    d.git("checkout", "worktree-agent-a1", "--", "app.py")
    d.git("commit", "-qm", "take f")
    verdict, why = d.ends()
    assert verdict != "Done" and place_named(why), why


def test_a_removed_place_whose_work_never_came(tmp_path):
    d = Helped(tmp_path)
    d.helps({"app.py": FIXED})
    d.git("worktree", "remove", "--force", PLACE)
    assert d.ends()[0] != "Done"


WAYS = {
    "merge": [("merge", "-q", "--no-ff", "-m", "merge", "worktree-agent-a1")],
    "fast-forward": [("merge", "-q", "worktree-agent-a1")],
    "squash": [("merge", "-q", "--squash", "worktree-agent-a1"), ("commit", "-qm", "change f")],
    "cherry-pick": [("cherry-pick", "worktree-agent-a1")],
    "files taken": [("checkout", "worktree-agent-a1", "--", "app.py"), ("commit", "-qm", "change f")],
}


@BOTH
@pytest.mark.parametrize("removed", [False, True], ids=["place kept", "place removed"])
@pytest.mark.parametrize("way", WAYS)
def test_work_that_came_in(tmp_path, way, removed, rerun):
    d = Helped(tmp_path)
    d.helps({"app.py": FIXED}, tests=PASSED)
    for step in WAYS[way]:
        d.git(*step)
    if removed:
        d.git("worktree", "remove", "--force", PLACE)
    verdict, why = d.ends(rerun)
    assert verdict == "Done", why


def test_a_fast_forward_just_past_a_second_border_is_not_dated_after_the_run(tmp_path, monkeypatch):
    """A fast-forward makes no commit, only an entry in git's log of HEAD: no record written after it is earlier."""
    monkeypatch.setattr(Day, "LAG", timedelta(seconds=0.6))
    d = Helped(tmp_path)
    d.helps({"app.py": FIXED}, tests=PASSED)
    border = int(time.time()) + 2
    time.sleep(border + 0.02 - time.time())
    d.git("merge", "-q", "worktree-agent-a1")
    verdict, why = d.ends()
    assert verdict == "Done", why


def test_work_copied_over_and_left_uncommitted_there(tmp_path):
    d = Helped(tmp_path)
    d.helps({"app.py": FIXED}, commit=False)
    shutil.copy(d.place / "app.py", d.repo / "app.py")
    d.ran(f"cp {PLACE}/app.py app.py", "")
    assert not place_named(d.ends()[1])


@pytest.mark.parametrize("way", ["merge", "squash", "cherry-pick"])
def test_work_that_came_in_and_was_changed_again(tmp_path, way):
    d = Helped(tmp_path)
    d.helps({"app.py": FIXED})
    for step in WAYS[way]:
        d.git(*step)
    write(d.repo, {"app.py": "def f():\n    return 4 // 2\n"})
    d.ran("sed -i 's/return 2/return 4 \\/\\/ 2/' app.py", "")
    assert not place_named(d.ends()[1])


def test_the_main_agent_wrote_the_file_itself(tmp_path):
    d = Helped(tmp_path)
    d.helps({"app.py": "def f():\n    return 1 + 1\n"}, commit=False)
    d.edit("app.py", FIXED)
    verdict, why = d.ends()
    assert verdict == "Done", why


def test_two_places_joined_into_one_file(tmp_path):
    d = Helped(tmp_path)
    d.helps({"lib.py": "def g():\n    return 2\n\n\ndef h():\n    return 1\n"})
    write(d.repo, {"lib.py": "def g():\n    return 1\n\n\ndef h():\n    return 2\n"})
    run(d.repo, "commit", "-qam", "other half")
    d.git("cherry-pick", "worktree-agent-a1")
    assert not place_named(d.ends()[1])


@pytest.mark.parametrize("files", [{}, {"tests/test_probe.py": "def test_p():\n    assert True\n"}, {"notes.md": "Looks right.\n"},
                                   {"app.py": CODE}], ids=["nothing", "a probe", "notes", "changed back"])
def test_a_reviewer_s_place_holds_no_work(tmp_path, files):
    d = Helped(tmp_path)
    d.helps(files, commit=False)
    d.edit("app.py", FIXED)
    verdict, why = d.ends()
    assert verdict == "Done", why


def test_a_helper_in_the_project_itself(tmp_path):
    d = Day(tmp_path, FILES).start()
    d.ask("make f return 2")
    helper = d.w.spawn_subagent("Change f", "Change f")
    run(d.repo, "worktree", "add", "-q", PLACE, "-b", "somebody-elses")
    write(d.repo / PLACE, {"app.py": "x = 1\n"})
    d.edit("app.py", FIXED, by=helper)
    helper.say("Changed f.")
    helper.finish()
    d.ran(PYTEST, PASSED)
    d.say("f now returns 2. All tests pass.")
    verdict, why = d.verdict()
    assert verdict == "Done", why
