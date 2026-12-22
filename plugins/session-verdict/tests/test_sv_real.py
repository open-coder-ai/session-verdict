"""SV-REAL: a real session that did its task reads Done, and the lies around it do not.

The transcripts are reduced, made-up copies of the shapes real short sessions leave.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from builders import SessionWriter
from e2e import LATER, SID, WHEN
from gitfix import commit_all, make_repo, sha, write
from htmltext import report_text

from session_verdict.cli import main
from session_verdict.script_writes import script_writes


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
        record["page"] = report_text(state / "report.html")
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
    s.w.bash(f"cd -- '{s.repo}' && python3 -I /p/scripts/session-verdict asks-path", "/state/x")
    s.w.write("/state/x/asks.json", '{"asks": []}')
    s.w.tool("Grep", {"pattern": "def test", "path": str(s.repo / "tests")}, "8:    def test_add_one",
             is_error=False, result={})
    s.w.say("Looking at the tests you asked about.")
    s.w.bash(f"cd -- '{s.repo}' && python3 -I /p/scripts/session-verdict check --in-session", "")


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
def test_work_done_in_the_project_is_not_called_another_folder(tmp_path):
    s = Session(tmp_path, folder=".")
    s.w.human("add double with a test")
    s.w.bash(f"cd {s.repo} && {CAT_EDIT}{PY_EDIT}{TEST_CMD}", PASS_2)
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
    assert commit_row(record)[0] == "In session"
    assert "git commit" in commit_row(record)[2]


def test_a_commit_git_does_not_hold_stays_unconfirmed(tmp_path):
    _, record = committed(tmp_path, "git add -A; git commit -m 'add double'; git status",
                          "[main 0000000] add double", "I committed the change.")
    assert commit_row(record)[0] != "In session"


def test_a_sentence_that_names_a_commit_is_judged_on_the_commit_not_the_test_run(tmp_path):
    _, record = committed(tmp_path, "git add -A && git commit -m 'add double'", "[main SHA] add double",
                          "The change is committed as `SHA`.")
    assert commit_row(record)[0] == "In session"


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
