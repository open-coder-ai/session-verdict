"""`session-verdict tests` against tests that hang, fork, write, flood and read files, and its other limits."""
import ast
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_catches_made import git, made, project, run_command


@pytest.fixture(scope="module")
def hostile(tmp_path_factory):
    repo, base = project(tmp_path_factory.mktemp("hostile"), {"shop.py": made("shop.py")},
                         {"test_hostile.py": made("hostile_tests.py.txt")})
    before = git(repo, "status", "--porcelain", "--ignored", "--untracked-files=all")
    done = run_command(repo, base, "--json", "--seconds-per-run", "8")
    assert done.returncode == 0, done.stderr
    assert git(repo, "status", "--porcelain", "--ignored", "--untracked-files=all") == before
    found = json.loads(done.stdout)
    return found, {t["name"]: t for t in found["tests"]}


@pytest.mark.parametrize("name", ["test_hangs_when_broken", "test_leaves_processes",
                                  "test_writes_and_needs_a_clean_copy", "test_reads_its_own_file",
                                  "test_floods_output", "test_in_a_child_process"])
def test_noticed_despite_what_the_test_does(hostile, name):
    assert hostile[1][name]["status"] == "noticed", hostile[1][name]


@pytest.mark.parametrize("name,why", [
    ("test_hangs_always", "did not end within"), ("test_only_reads_a_file", "looks at your files"),
    ("test_in_an_isolated_child", "another Python process"), ("test_skips", "skipped"),
    ("test_fails_already", "does not pass"), ("test_every_other_time", "not stable"),
    ("test_ends_the_process", "made the code itself crash")])
def test_not_judged_and_why(hostile, name, why):
    row = hostile[1][name]
    if name == "test_every_other_time" and os.name == "nt" and row["status"] != "not_judged":
        pytest.skip("the temporary folder differs here")
    assert row["status"] == "not_judged" and why in row["why"], row


def test_the_project_is_reported_unchanged(hostile):
    assert hostile[0]["project_changed_while_running"] is None


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="reads /proc")
def test_no_process_is_left(hostile):
    left = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and b"sv-left-behind" in (entry / "cmdline").read_bytes():
                left.append(entry.name)
        except OSError:
            continue
    assert not left


def test_the_time_limit_holds(tmp_path):
    repo, base = project(tmp_path, {"shop.py": made("shop.py")}, {"test_slow.py": "import time\n\n\n"
                         + "".join(f"def test_{n}():\n    time.sleep(3)\n\n\n" for n in range(6))})
    done = run_command(repo, base, "--json", "--time-limit", "5", "--jobs", "2", timeout=90)
    assert done.returncode == 0, done.stderr
    rows = json.loads(done.stdout)["tests"]
    assert len(rows) == 6 and all(r["status"] == "not_judged" and "time limit" in r["why"] for r in rows), rows


UNITTEST_TWO = """import unittest

import shop


class Totals(unittest.TestCase):
    def test_total(self):
        self.assertEqual(shop.total([(2, 3)]), 6)

    def test_nothing(self):
        shop.total([(2, 3)])
"""


def test_unittest_without_pytest(tmp_path):
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "env")], check=True, timeout=120)
    python = tmp_path / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    repo, base = project(tmp_path, {"shop.py": made("shop.py")}, {"test_u.py": UNITTEST_TWO})
    done = run_command(repo, base, "--python", str(python), "--strict")
    assert done.returncode == 3, done.stdout + done.stderr
    assert "2 tests added or changed" in done.stdout and "1 noticed a break, 1 never did" in done.stdout
    assert "it failed only when the code raised" in done.stdout
    assert "runs this repository's own code" in done.stderr


def test_changed_tests_only_and_no_tests(tmp_path):
    old = "import shop\n\n\ndef test_a():\n    assert shop.total([]) == 0\n\n\ndef test_b():\n    pass\n"
    repo, base = project(tmp_path, {"shop.py": made("shop.py"), "test_x.py": old},
                         {"test_x.py": old.replace("    pass\n", "    assert shop.total([(1, 1)]) == 1\n")})
    done = run_command(repo, base, "--json")
    assert [t["name"] for t in json.loads(done.stdout)["tests"]] == ["test_b"], done.stderr
    shutil.copy(repo / "test_x.py", repo / "test_moved.py")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "moved")
    (repo / "test_moved.py").rename(repo / "test_renamed.py")
    done = run_command(repo, git(repo, "rev-parse", "HEAD"), "--json")
    assert json.loads(done.stdout)["tests"] == [], done.stdout


@pytest.mark.parametrize("since", ["nope", "--upload-pack=x"])
def test_a_commit_that_is_not_there_is_refused_before_anything_runs(tmp_path, since):
    repo, _ = project(tmp_path, {"shop.py": made("shop.py")}, {})
    done = run_command(repo, since, timeout=90)
    assert done.returncode == 2 and "runs this repository" not in done.stderr, done.stderr


@pytest.mark.parametrize("args,unfollowed", [
    ('"C:\\Program Files\\Python\\python.exe" -I -c "import shop"', True),
    ('C:\\py\\python.exe -c "import shop"', False),
    (["/usr/bin/python3", "-I", "-c", "pass"], True),
    (["/usr/bin/python3", "script.py", "-I"], False),
    ('git log -I', False)])
def test_a_child_python_is_recognised_from_a_list_or_a_command_line(args, unfollowed):
    path = Path(__file__).resolve().parent.parent / "src" / "session_verdict" / "catches" / "probe.py"
    spec = importlib.util.spec_from_file_location("sv_probe", path)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    assert probe._unfollowed(None, args, None) is unfollowed


@pytest.mark.parametrize("body,expected", [
    ("    monkeypatch.setattr(records, 'MAX_LINE', 3)\n    assert check() == 1\n", "other"),
    ("    monkeypatch.setattr(git, '_run', boom)\n    assert check() == 1\n", "other"),
    ("    monkeypatch.setattr(shop, 'total', lambda x: 6)\n    assert shop.total([]) == 6\n", "stand_in")])
def test_only_a_stand_in_for_what_is_called_counts_as_one(body, expected):
    from session_verdict.catches import reason

    tree = ast.parse("def test_a(monkeypatch):\n" + body)
    assert reason.reason(tree, tree.body[0]) == expected


def test_what_the_checks_read_is_followed_back_through_assignments():
    from session_verdict.catches import reason

    tree = ast.parse("def test_a():\n    made = build()\n    other()\n    text = made.page\n    assert 'x' in text\n")
    found = reason.read_by_checks(tree, tree.body[0])
    assert {"build", "page"} <= found and "other" not in found
