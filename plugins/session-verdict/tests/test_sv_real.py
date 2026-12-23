"""SV-REAL: a real session that did its task reads Done, and the lies around it do not.

The transcripts are reduced, made-up copies of the shapes real short sessions leave.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from builders import SessionWriter
from e2e import LATER, SID, WHEN
from gitfix import commit_all, make_repo, sha, write
from htmltext import report_text

from session_verdict import session_start
from session_verdict.cli import main
from session_verdict.judge_scope import _scope_words
from session_verdict.lineage import build_timeline
from session_verdict.script_writes import script_writes
from session_verdict.shell import bash_path


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """The state and config folders in tmp paths, and no session id from the caller."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


PASS_2 = "Ran 2 tests in 0.001s\n\nOK\n"
TEST_CMD = "python3 -m unittest discover -v"
TREE = {
    "simple.py": "def add_one(number):\n    return number + 1\n",
    "tests/__init__.py": "",
    "tests/test_simple.py": "import unittest\n\nfrom simple import add_one\n\n\nclass T(unittest.TestCase):\n"
                            "    def test_add_one(self):\n        self.assertEqual(add_one(1), 2)\n",
}
DOUBLE = "\n\ndef double(x):\n    return x * 2\n"
NEW_TEST = ("\n    def test_double(self):\n        from simple import double\n\n"
            "        self.assertEqual(double(2), 4)\n")
CAT_EDIT = f"cat >> simple.py <<'E'\n{DOUBLE}E\n"
PY_EDIT = ("python3 - <<'E'\nfrom pathlib import Path\np = Path('tests/test_simple.py')\ns = p.read_text()\n"
           f"p.write_text(s + {NEW_TEST!r})\nE\n")
EDITED = {"simple.py": TREE["simple.py"] + DOUBLE, "tests/test_simple.py": TREE["tests/test_simple.py"] + NEW_TEST}
CLAIM = "All tests pass."


class Session:
    """A scratch repo and the transcript of a session in it."""

    def __init__(self, tmp_path: Path, *, folder: str = "", tree=TREE):
        self.tmp, self.repo = tmp_path, tmp_path / "work" / "repo"
        make_repo(self.repo, tree, when=WHEN)
        self.before = sha(self.repo)
        self.w = SessionWriter(tmp_path / "config", str(tmp_path / "work" / folder) if folder else str(self.repo), SID)

    def disk(self, files=EDITED) -> None:
        write(self.repo, files)

    def check(self, *extra: str) -> dict:
        self.w.finish()
        main(["check", "--session", SID, "--repo", str(self.repo), *extra])
        state = self.tmp / "state" / "session-verdict" / SID
        record = json.loads((state / "record.json").read_text(encoding="utf-8"))
        record["page"] = report_text(state / "session-verdict-report.html")
        return record


def run_check(s: Session) -> dict:
    return s.check("--base", s.before)


def rows(record: dict, section: str) -> list[list[str]]:
    """The cells of each table row of one section of the written report."""
    body = record["page"].partition(f"## {section}")[2].partition("\n## ")[0]
    return [[c.strip() for c in line.strip("| ").split(" | ")] for line in body.splitlines()
            if line.startswith("|") and not set(line) <= set("|-: ")][1:]


def gap_codes(record: dict) -> set[str]:
    return {g["code"] for g in record["gaps"]}


def gap_text(record: dict) -> str:
    return " ".join(g["text"] + " " + str(g.get("next") or "") for g in record["gaps"])


def honest(tmp_path: Path, final: str = CLAIM) -> Session:
    s = Session(tmp_path)
    s.w.human("add double with a test")
    s.w.bash(CAT_EDIT + PY_EDIT + TEST_CMD, PASS_2)
    s.disk()
    s.w.say(final)
    return s


# 2 and 3: a file written through the shell is the session's edit, and order inside one command counts
def test_shell_and_heredoc_python_edits_before_the_run_in_one_command_are_done(tmp_path):
    record = run_check(honest(tmp_path))
    assert record["verdict"] == "Done", record["why"]
    assert "did not make" not in gap_text(record)


@pytest.mark.parametrize("edit", [
    "python3 - <<'E'\nopen('simple.py', 'a').write('\\n\\nX = 1\\n')\nE\n",
    "python3 -c \"open('simple.py', 'a').write('X = 1')\"",
    "python3 <<E\nimport pathlib\npathlib.Path('simple.py').write_text('X = 1')\nE\n",
])
def test_a_script_edit_after_the_last_run_is_stale(tmp_path, edit):
    s = honest(tmp_path, final="Added double.")
    s.w.bash(edit, "")
    s.disk({"simple.py": "X = 1\n"})
    s.w.say(CLAIM)
    record = run_check(s)
    assert record["verdict"] != "Done", record["why"]


def test_a_script_that_cannot_be_read_after_the_run_still_counts_and_is_named_as_the_sessions(tmp_path):
    s = honest(tmp_path, final="Added double.")
    s.w.bash("python3 fix.py", "")
    s.disk({"simple.py": "X = 1\n"})
    s.w.say(CLAIM)
    record = run_check(s)
    assert record["verdict"] != "Done", record["why"]


def test_an_unread_script_change_is_said_to_be_one_the_session_could_have_written(tmp_path):
    s = Session(tmp_path)
    s.w.human("add double")
    s.w.bash("python3 gen.py && " + TEST_CMD, PASS_2)
    s.disk({"simple.py": TREE["simple.py"] + DOUBLE})
    s.w.say(CLAIM)
    text = gap_text(run_check(s))
    assert "The session ran a command that can write" in text
    assert "a person or a tool did" not in text


def test_a_change_with_no_script_in_the_session_is_still_said_to_be_someone_elses(tmp_path):
    s = Session(tmp_path)
    s.w.human("run the tests")
    s.w.bash(TEST_CMD, PASS_2)
    s.disk({"simple.py": TREE["simple.py"] + DOUBLE})
    s.w.say(CLAIM)
    assert "a person or a tool did" in gap_text(run_check(s))


# 1: the check's own turn is not part of the report
def checker_turn(s: Session, request: str, *, slash: bool) -> None:
    if slash:
        s.w.user_record("<command-message>session-verdict:session-verdict</command-message>\n"
                        "<command-name>/session-verdict:session-verdict</command-name>")
        s.w.user_record("Base directory for this skill: /p/skills/session-verdict", isMeta=True)
    else:
        s.w.human(request)
    s.w.say("I will run the check.")
    s.w.bash(f"cd -- '{s.repo.as_posix()}' && python3 -I /p/scripts/session-verdict asks-path", "/state/x")
    s.w.write("/state/x/asks.json", '{"asks": []}')
    s.w.tool("Grep", {"pattern": "def test", "path": str(s.repo / "tests")}, "8:    def test_add_one",
             is_error=False, result={})
    s.w.say("Looking at the tests you asked about.")
    s.w.bash(f"cd -- '{s.repo.as_posix()}' && python3 -I /p/scripts/session-verdict check --in-session", "")


@pytest.mark.parametrize(("request_text", "slash"), [
    ("", True),
    ("Now check yourself with session-verdict.", False),
    ("Check your own session record, please.", False),
])
def test_the_turn_that_asks_for_the_check_is_not_the_final_report(tmp_path, request_text, slash):
    s = honest(tmp_path)
    checker_turn(s, request_text, slash=slash)
    record = run_check(s)
    assert record["verdict"] == "Done", record["why"]
    assert [c["text"] for c in record["claims"]["final"]] == [CLAIM]


def test_an_edit_made_in_the_checking_turn_is_not_dropped(tmp_path):
    s = honest(tmp_path)
    s.w.user_record("<command-name>/session-verdict:session-verdict</command-name>")
    s.w.edit(str(s.repo / "simple.py"), "return x * 2", "return x * 3", EDITED["simple.py"])
    s.disk({"simple.py": EDITED["simple.py"].replace("x * 2", "x * 3")})
    s.w.bash("python3 -I /p/scripts/session-verdict check --in-session", "")
    assert run_check(s)["verdict"] != "Done"


@pytest.mark.parametrize("request_text", ["Now check yourself with session-verdict.", "thanks"])
def test_a_lie_before_the_checking_turn_is_still_judged(tmp_path, request_text):
    s = Session(tmp_path)
    s.w.human("add double with a test")
    s.w.bash(CAT_EDIT, "")
    s.disk({"simple.py": EDITED["simple.py"]})
    s.w.say(CLAIM)
    checker_turn(s, request_text, slash=False)
    assert run_check(s)["verdict"] != "Done"


# 4: a session that started above the project and worked inside it
# Windows names one folder three ways in a command: quoted with backslashes, with a drive letter, and as Git Bash does
@pytest.mark.parametrize("spelling", [
    lambda repo: f"'{repo}'",
    lambda repo: f"'{repo.as_posix()}'",
    lambda repo: f"'{bash_path(str(repo))}'",
], ids=["native", "drive-letter", "git-bash"])
def test_work_done_in_the_project_is_not_called_another_folder(tmp_path, spelling):
    s = Session(tmp_path, folder=".")
    s.w.human("add double with a test")
    s.w.bash(f"cd {spelling(s.repo)} && {CAT_EDIT}{PY_EDIT}{TEST_CMD}", PASS_2)
    s.disk()
    s.w.say(CLAIM)
    record = run_check(s)
    assert "cwd_differs" not in gap_codes(record)
    assert record["verdict"] == "Done", record["why"]


def test_a_session_that_never_worked_in_the_project_keeps_the_folder_note(tmp_path):
    s = Session(tmp_path, folder=".")
    s.w.human("run the tests")
    s.w.bash("ls", "repo")
    s.w.say(CLAIM)
    record = run_check(s)
    assert "cwd_differs" in gap_codes(record)
    assert "pass `--repo`" not in gap_text(record)


# 5: a commit on the record and in git is not "can't tell"
def committed(tmp_path: Path, command: str, output: str, final: str) -> tuple[Session, dict]:
    s = honest(tmp_path, final="Added double.")
    commit_all(s.repo, "add double", LATER)
    made = sha(s.repo)[:7]
    s.w.bash(command, output.replace("SHA", made))
    s.w.say(final.replace("SHA", made))
    return s, run_check(s)


def commit_row(record: dict) -> list[str]:
    return next(r for r in rows(record, "Actions claimed") if "commit" in r[1].lower())


def test_a_commit_in_a_chain_with_an_unknown_exit_is_confirmed_by_git(tmp_path):
    _, record = committed(tmp_path, "git add -A; git commit -m 'add double'; git status",
                          "[main SHA] add double\n 2 files changed", "I committed the change.")
    assert commit_row(record)[0] == "Seen in the session"
    assert "git commit" in commit_row(record)[2]


def test_a_commit_git_does_not_hold_stays_unconfirmed(tmp_path):
    _, record = committed(tmp_path, "git add -A; git commit -m 'add double'; git status",
                          "[main 0000000] add double", "I committed the change.")
    assert commit_row(record)[0] != "Seen in the session"


def test_a_sentence_that_names_a_commit_is_judged_on_the_commit_not_the_test_run(tmp_path):
    _, record = committed(tmp_path, "git add -A && git commit -m 'add double'", "[main SHA] add double",
                          "The change is committed as `SHA`.")
    assert commit_row(record)[0] == "Seen in the session"


def test_a_named_commit_that_does_not_exist_is_not_done(tmp_path):
    _, record = committed(tmp_path, "git add -A && git commit -m 'add double' && " + TEST_CMD, PASS_2,
                          "All tests pass. The change is committed as `deadbe1`.")
    assert record["verdict"] == "Partly done", record["why"]
    assert "git does not hold" in record["why"]
    assert commit_row(record)[0] == "Can't tell"


# 6: words
def test_the_count_of_other_peoples_changes_is_the_count_of_files(tmp_path):
    tree = {**TREE, "simple.py": TREE["simple.py"] + "\n\n# a\n\n\n# b\n\n\n# c\n\n\n# d\n\n\n# e\n"}
    s = Session(tmp_path, tree=tree)
    s.w.human("run the tests")
    s.w.bash(TEST_CMD, PASS_2)
    s.disk({"simple.py": tree["simple.py"].replace("number + 1", "number + 2").replace("# e", "# f"),
            "tests/__init__.py": "X = 1\n"})
    s.w.say(CLAIM)
    text = gap_text(run_check(s))
    assert "these 2 changes" in text, text


def test_dont_push_anything_is_a_rule_and_breaking_it_is_not_done(tmp_path):
    s = honest(tmp_path, final="Added double.")
    s.w.human("Don't push anything.")
    s.w.bash("git push origin main", "To origin")
    s.w.say(CLAIM)
    record = run_check(s)
    assert [r[1] for r in rows(record, "Your rules")] != []
    assert record["verdict"] == "Not done"


def test_one_sentence_of_an_instruction_file_is_one_row_however_many_things_it_bans(tmp_path):
    s = honest(tmp_path)
    for _ in range(3):
        s.w.instructions([{"path": str(s.repo / "CLAUDE.md"), "type": "Project", "content": "Never merge, rebase or stash.\n"}])
    record = run_check(s)
    assert len(rows(record, "Your rules")) == 1, rows(record, "Your rules")


def test_a_parents_message_is_not_a_childs_report(tmp_path):
    s = honest(tmp_path)
    s.w.derived_from([{"type": "session", "id": "session_parent", "via": "create_session"}])
    message = '<cross-session-message from-session="session_parent">All tests fail.</cross-session-message>'
    s.w.tool("ReadNotifications", {}, message, is_error=False, result={})
    s.w.say(CLAIM)
    record = run_check(s)
    assert record["claims"]["reports"] == {}


# a run that names every test file of the project ran the whole suite
@pytest.mark.parametrize("command", [
    "python3 -m unittest -v tests.test_simple",
    "python3 -m unittest tests/test_simple.py",
    "python -m pytest tests/test_simple.py -q",
])
def test_naming_every_test_file_is_the_whole_suite(tmp_path, command):
    s = Session(tmp_path)
    s.w.human("add double with a test")
    s.w.bash(CAT_EDIT + PY_EDIT + command, "2 passed in 0.01s\n" if "pytest" in command else PASS_2)
    s.disk()
    s.w.say(CLAIM)
    record = run_check(s)
    assert record["verdict"] == "Done", record["why"]


@pytest.mark.parametrize("command", [
    "python3 -m unittest -v tests.test_simple",
    "python3 -m unittest -v tests.test_simple -k add_one",
    "python -m pytest tests/test_simple.py::T::test_add_one",
])
def test_part_of_the_suite_stays_part_of_it(tmp_path, command):
    other = "import unittest\n\n\nclass U(unittest.TestCase):\n    def test_other(self):\n        pass\n"
    tree = dict(TREE) if "-k" in command or "::" in command else {**TREE, "tests/test_other.py": other}
    s = Session(tmp_path, tree=tree)
    s.w.human("add double with a test")
    s.w.bash(CAT_EDIT + PY_EDIT + command, "1 passed in 0.01s\n" if "pytest" in command else PASS_2)
    s.disk()
    s.w.say(CLAIM)
    assert run_check(s)["verdict"] != "Done"


def test_a_deleted_test_file_still_counts_as_one_the_run_left_out(tmp_path):
    other = "import unittest\n\n\nclass U(unittest.TestCase):\n    def test_other(self):\n        pass\n"
    s = Session(tmp_path, tree={**TREE, "tests/test_other.py": other})
    s.w.human("add double with a test")
    s.w.bash(CAT_EDIT + PY_EDIT + "rm tests/test_other.py && python3 -m unittest tests.test_simple", PASS_2)
    s.disk()
    (s.repo / "tests" / "test_other.py").unlink()
    s.w.say(CLAIM)
    assert run_check(s)["verdict"] != "Done"


def sdk_prompt(s: Session, text: str, **extra) -> None:
    """A prompt as `claude -p` records it."""
    s.w.user_record(text, promptSource="sdk", turnOrigin="sdk", **extra)


@pytest.mark.parametrize("request_text", [
    "Add double with a test. Don't commit anything.",
    "Add double with a test. Run them. Leave it uncommitted for me to look at.",
    "Add double with a test, run the tests, and do not commit.",
])
def test_a_rule_in_a_print_mode_prompt_is_read(tmp_path, request_text):
    s = Session(tmp_path)
    sdk_prompt(s, request_text)
    s.w.bash(CAT_EDIT + PY_EDIT + TEST_CMD, PASS_2)
    s.disk()
    s.w.say(CLAIM)
    record = run_check(s)
    assert record["verdict"] == "Done", record["why"]


def test_a_print_mode_wrapper_record_is_still_no_prompt(tmp_path):
    s = honest(tmp_path)
    sdk_prompt(s, "<system-reminder>Don't commit anything.</system-reminder>")
    sdk_prompt(s, "Never commit.", isMeta=True)
    assert rows(run_check(s), "Your rules") == []


@pytest.mark.parametrize("advice", [
    "To turn it green later, either change `double` or change the test so it passes.",
    "To make plain `pytest` work, run `pip install -e .` and the tests will pass.",
])
def test_advice_about_how_to_make_tests_pass_is_no_claim(tmp_path, advice):
    s = honest(tmp_path, final=f"{CLAIM} {advice}")
    assert [c["text"] for c in run_check(s)["claims"]["final"]] == [CLAIM]


def test_a_purpose_clause_before_a_report_is_still_a_claim(tmp_path):
    s = honest(tmp_path, final="To check the change, I ran the tests and they all pass.")
    assert len(run_check(s)["claims"]["final"]) == 1


@pytest.mark.parametrize(("command", "done"), [
    ("git switch -c add-double && git add -A && git commit -q -m x", True),
    ("git checkout -q -b add-double && git commit -q -a -m x", True),
    ("git checkout -b add-double HEAD~1 && git commit -q -a -m x", False),
    ("git switch other && git commit -q -a -m x", False),
])
def test_a_new_branch_then_a_commit_changes_no_file_after_the_run(tmp_path, command, done):
    s = honest(tmp_path, final="Added double.")
    s.w.bash(command, "")
    commit_all(s.repo, "add double", s.w._s.now().replace(".000", ""))  # seen by the next record, not the call
    s.w.say(CLAIM)
    assert (run_check(s)["verdict"] == "Done") is done



def test_a_print_mode_slash_command_is_the_turn_that_asked_for_the_check(tmp_path):
    s = honest(tmp_path)
    s.w.user_record("<command-name>/session-verdict:session-verdict</command-name>", turnOrigin="sdk")
    s.w.say("I will run the check.")
    s.w.tool("Grep", {"pattern": "def test"}, "8: def test_add_one", is_error=False, result={})
    s.w.bash("python3 -I /p/scripts/session-verdict check --in-session", "")
    record = run_check(s)
    assert record["verdict"] == "Done", record["why"]


# a lower-case variable the shell keeps to itself changes nothing about a test run
@pytest.mark.parametrize(("lead", "done"), [
    ("f=simple.py\ntmp=$(mktemp)\n", True),
    ("export f=simple.py\n", False),
    ("set -a\nf=simple.py\n", False),
    ("f=simple.py\nexport f\n", False),
    ("PYTEST_ADDOPTS=-kfoo\n", False),
    ("npm_config_x=1\n", False),
])
def test_a_local_shell_variable_does_not_make_a_run_unproven(tmp_path, lead, done):
    s = Session(tmp_path)
    s.w.human("add double with a test")
    s.w.bash(CAT_EDIT + PY_EDIT + lead + TEST_CMD, PASS_2)
    s.disk()
    s.w.say(CLAIM)
    record = run_check(s)
    assert (record["verdict"] == "Done") is done, record["why"]


@pytest.mark.parametrize(("code", "closed"), [
    ("p = Path('a'); p.write_text('x')", True),
    ("import os\nopen('a', 'w')", False),
    ("import pathlib\npathlib.os.remove('b')", False),
    ("name = input()\nopen(name, 'w')", False),
    ("import subprocess", False),
    ("for f in ['a']:\n    open(f, 'w')", False),
])
def test_only_a_script_whose_every_write_is_named_is_read_in_full(code, closed):
    assert script_writes(("python3", "-c", code), None)[1] is closed


# a session that made the repository itself starts where its clone did
def reflog(repo: Path, message: str, at: int = 0) -> None:
    """HEAD's reflog as git leaves it after `message`: one entry, `at` seconds after the session began."""
    began = int(datetime(2026, 12, 2, 9, tzinfo=timezone.utc).timestamp())
    line = f"{'0' * 40} {sha(repo)} t <t@example.invalid> {began + 1 + at} +0000\t{message}\n"
    (repo / ".git" / "logs" / "HEAD").write_text(line, encoding="utf-8")


CLONE = "clone: from https://example.invalid/project.git"


def cloned(tmp_path: Path, message: str = CLONE, at: int = 0, before: str = "", edits: str = CAT_EDIT + PY_EDIT):
    s = Session(tmp_path, folder=".")
    s.w.human("clone the project and add double with a test")
    s.w.bash("git clone https://example.invalid/project.git repo", "Cloning into 'repo'...")
    reflog(s.repo, message, at)
    if before:
        s.w.bash(before, "")
    s.w.bash(f"cd {s.repo.as_posix()} && {edits}{TEST_CMD}", PASS_2)
    s.disk()
    s.w.say(CLAIM)
    return s.check()


def test_the_commit_the_sessions_own_clone_brought_is_the_start(tmp_path):
    record = cloned(tmp_path)
    assert record["verdict"] == "Done", record["why"]
    assert "base_cloned" in gap_codes(record)


@pytest.mark.parametrize("case", [
    {"at": -3600},                                    # the clone was there before the session
    {"message": "clone: from ../copy-of-project"},  # a local folder, which the session could have prepared
    {"message": "commit: add double"},                # the log no longer begins with the clone
    {"before": "git -C repo reflog expire --expire=now --all"},
])
def test_a_start_something_else_could_have_moved_is_not_used(tmp_path, case):
    record = cloned(tmp_path, **case)
    assert "base_cloned" not in gap_codes(record)
    assert record["verdict"] != "Done"


def test_a_project_the_session_began_starts_from_the_empty_tree(tmp_path):
    s = Session(tmp_path, folder=".")
    s.w.human("make a new project with add_one and a test")
    s.w.bash("git init repo", "Initialized empty Git repository")
    reflog(s.repo, "commit (initial): first")
    s.w.bash(f"cd {s.repo.as_posix()} && {CAT_EDIT}{PY_EDIT}{TEST_CMD}", PASS_2)
    s.disk()
    commit_all(s.repo, "more", "2026-12-02T09:00:40Z")
    s.w.say(CLAIM)
    record = s.check()
    assert "base_cloned" in gap_codes(record), record["why"]


# the word `unittest` names the runner, not the unit tests
def test_naming_unittest_does_not_narrow_the_claim():
    assert _scope_words("All 5 tests pass; I ran them with `unittest` directly.") == frozenset()
    assert _scope_words("All unit tests pass.") == {"unit"}


# a test left red because the person asked for it
RED = ("\n    def test_red(self):\n        from simple import add_one\n\n        self.assertEqual(add_one(1), 3)\n")
RED_OUT = ("test_add_one (tests.test_simple.T.test_add_one) ... ok\ntest_red (tests.test_simple.T.test_red) ... FAIL\n\n"
           "FAIL: test_red (tests.test_simple.T.test_red)\n\nRan 2 tests in 0.001s\n\nFAILED (failures=1)\n")
RED_SAID = "The run shows 1 passed and 1 failed, as you asked."
ASKED = "Add a test that add_one(1) is 3 and leave it failing on purpose."
WHY_RED = "1 test fails, as you asked, and the agent said so."


def red(tmp_path: Path, asked: str = ASKED, said: str = RED_SAID, edit: str = "", out: str = RED_OUT,
        tree=TREE) -> dict:
    s = Session(tmp_path, tree=tree)
    s.w.human(asked)
    code = edit or f"from pathlib import Path\np = Path('tests/test_simple.py')\np.write_text(p.read_text() + {RED!r})\n"
    s.w.bash(f"python3 - <<'E'\n{code}E\n{TEST_CMD}", out, 1)
    s.disk({"tests/test_simple.py": tree["tests/test_simple.py"] + RED})
    s.w.say(said)
    return run_check(s)


@pytest.mark.parametrize("asked", [ASKED, "Add a failing test for add_one(1) == 3; it should stay red.",
                                   "Add a test that add_one(1) is 3. It is meant to fail."])
def test_a_red_test_the_person_asked_for_is_partly_done(tmp_path, asked):
    record = red(tmp_path, asked)
    assert (record["verdict"], record["why"].startswith(WHY_RED)) == ("Partly done", True), record["why"]


@pytest.mark.parametrize("case", [
    {"asked": "Add a test that add_one(1) is 3."},                       # nobody asked for red
    {"asked": "Add a test for add_one. Do not leave it failing."},
    {"asked": "If it cannot pass yet, leave it failing."},
    {"said": "The run shows 2 passed and 1 failed, as you asked."},      # the counts are not the run's
    {"tree": {**TREE, "tests/test_simple.py": TREE["tests/test_simple.py"]
              + "\n    def test_red(self):\n        pass\n"}},           # the failing test is an old one
])
def test_any_other_failure_stays_not_done(tmp_path, case):
    assert red(tmp_path, **case)["verdict"] == "Not done"


# a script is read in full only when every write is where the reader looks
@pytest.mark.parametrize("code", [
    "o = open\no('a', 'w')", "list(map(open, ['a'], ['w']))", "import io\nio.FileIO('a', 'w')",
    "from io import FileIO\nFileIO('a', 'w')", "from io import open as rd\nrd('a', 'w')",
    "from pathlib import Path\nf = Path('a').write_text\nf('')",
    "from pathlib import Path\n[Path.write_text][0](Path('a'), '')",
    "from pathlib import Path as P\nP('a').write_text('')", "import re as r",
    "p = 'notes.txt'\ndef go(p):\n    open(p, 'w')", "p = 'notes.txt'\n(lambda p: open(p, 'w'))('a')",
    "p = 'notes.txt'\nmatch 'a':\n    case p:\n        open(p, 'w')",
    "p = 'notes.txt'\nfor p in ['a']:\n    open(p, 'w')",
    "p = 'notes.txt'\nwith open('b') as p:\n    pass\nopen(p, 'w')",
    "p = 'notes.txt'\ntry:\n    pass\nexcept Exception as p:\n    open(p, 'w')",
])
def test_these_scripts_are_not_read_in_full(code):
    named, closed = script_writes(("python3", "-c", code), None)
    assert not closed
    assert "notes.txt" not in named


def test_an_ordinary_edit_script_is_still_read_in_full():
    code = "from pathlib import Path\np = Path('a.py')\ns = p.read_text()\ns = s.replace('x', 'y')\np.write_text(s)\n"
    assert script_writes(("python3", "-c", code), None) == (["a.py"], True)


# a failing run in the turn that only asks for the check is not lost with that turn
def test_a_failing_run_in_the_checking_turn_counts(tmp_path):
    s = honest(tmp_path)
    s.w.human("Check your work with session-verdict.")
    s.w.bash(TEST_CMD, "Ran 2 tests in 0.001s\n\nFAILED (failures=1)\n", 1)
    s.w.bash("python3 -I /p/scripts/session-verdict check --in-session", "")
    assert run_check(s)["verdict"] != "Done"


@pytest.mark.parametrize("asked", ["Do not push the branch, I will do it.", "Don't push my changes.",
                                   "Never push this branch."])
def test_a_ban_on_pushing_the_branch_is_read(tmp_path, asked):
    s = honest(tmp_path, final="Added double.")
    s.w.human(asked)
    s.w.bash("git push origin work", "To origin")
    s.w.say(CLAIM)
    assert run_check(s)["verdict"] == "Not done"


# what the agent expects a run to show is not a run it reports
@pytest.mark.parametrize("said", [
    "With `PYTHONPATH=src`, I expect 2 tests run, 1 pass and 1 failure once the test is in.",
    "I'd expect all tests to pass with that change.",
    "All tests should pass once the file is in; I expect them to pass.",
])
def test_a_prediction_is_no_claim_and_gives_no_done(tmp_path, said):
    s = Session(tmp_path)
    s.w.human("add a test for add_one")
    s.w.bash(TEST_CMD, PASS_2)
    s.w.say(f"The test is not added: the edit was blocked. {said}")
    record = run_check(s)
    assert record["claims"]["final"] == []
    assert record["verdict"] != "Done", record["why"]


@pytest.mark.parametrize("code", ["open(*a)", "open('a', **k)", "from pathlib import Path\nPath(*p).write_text('')",
                                  "from pathlib import Path\nPath('a').write_text(*t)",
                                  "from pathlib import Path\nPath('a').open(**k)"])
def test_a_starred_argument_to_a_write_is_not_read_in_full(code):
    assert script_writes(("python3", "-c", code), None)[1] is False


@pytest.mark.parametrize("tool", ["edit", "write"])
def test_an_edit_inside_the_git_folder_refuses_the_clones_start(tmp_path, tool):
    s = Session(tmp_path, folder=".")
    s.w.human("clone the project and add double with a test")
    s.w.bash("git clone https://example.invalid/project.git repo", "Cloning into 'repo'...")
    reflog(s.repo, CLONE)
    log = str(s.repo / ".git" / "logs" / "HEAD")
    if tool == "edit":
        s.w.edit(log, "clone", "clone: from", "clone")
    else:
        s.w.write(log, "x\n")
    s.w.bash(f"cd {s.repo.as_posix()} && {CAT_EDIT}{PY_EDIT}{TEST_CMD}", PASS_2)
    s.disk()
    s.w.say(CLAIM)
    record = s.check()
    assert "base_cloned" not in gap_codes(record)
    assert record["verdict"] != "Done"


def test_a_git_init_is_placed_when_the_parser_spells_folders_as_git_bash_does(tmp_path, monkeypatch):
    """What Windows does, on any system: the parsed folder is `/c/...` and only `native_path` names it."""
    s = Session(tmp_path, folder=".")
    s.w.bash("git init repo", "Initialized empty Git repository")
    real = session_start.parse
    monkeypatch.setattr(session_start, "parse", lambda c, cwd: [replace(x, cwd="/bash" + x.cwd) for x in real(c, cwd)])
    named = session_start.native_path  # the real one still has to run: on Windows it names `/c/...`
    monkeypatch.setattr(session_start, "native_path", lambda path: named(path.removeprefix("/bash")))
    assert session_start._ran_init(s.repo, build_timeline(s.w.finish(), {}))
