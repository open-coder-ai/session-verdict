"""SV-D1: nothing is asked of the workspace. The re-run commands are detected from the repo's own files, by fixed rules,
read at the base commit when a base is known and trusted, else from the changed tree, and the report says which."""
import json
import re
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, no_recovery, run, sha, write
from htmltext import report_text

from session_verdict import detect as detect_mod
from session_verdict.cli import main
from session_verdict.detect import BaseTree, WorkTree, detect
from session_verdict.gitrepo import BaseInfo
from session_verdict.model import RerunResult
from session_verdict.rerun import rerun_all
from session_verdict.setting import (
    DETECTED_BASE,
    DETECTED_HEAD,
    PINNED_WORDS,
    Setting,
    Step,
    load_setting,
    pinned_display,
    source_line,
)

SID = "5c1d2e3f-0000-4000-8000-0000000000d1"
WHEN = "2026-12-01T09:00:00Z"
LATER = "2026-12-01T10:00:00Z"
PYTEST = ("pytest", ("python", "-m", "pytest", "-q"))
PASSING = {"tests/test_ok.py": "def test_ok():\n    assert 1 + 1 == 2\n"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the config folder in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def found(tree) -> list[tuple[str, tuple[str, ...]]]:
    """(name, argv) of every detected step."""
    return [(s.name, s.argv) for s in detect(tree)]


def package(test) -> str:
    """A package.json whose scripts.test is `test` (or has no scripts when None)."""
    return json.dumps({"name": "x", "scripts": {"test": test}} if test is not None else {"name": "x"})


# -- each detector, from fixtures ------------------------------------------------------------------------------------

DETECTORS = [
    ("pytest.ini", {"pytest.ini": "[pytest]\n"}, [PYTEST]),
    ("pyproject.toml", {"pyproject.toml": "[project]\nname = 'x'\n"}, [PYTEST]),
    ("setup.cfg", {"setup.cfg": "[metadata]\nname = x\n"}, [PYTEST]),
    ("tox.ini", {"tox.ini": "[tox]\n"}, [PYTEST]),
    ("tests/test_*.py", {"tests/test_a.py": "def test_a():\n    pass\n"}, [PYTEST]),
    ("npm test", {"package.json": package("jest --ci")}, [("npm test", ("npm", "test"))]),
    ("go test", {"go.mod": "module x\n"}, [("go test", ("go", "test", "./..."))]),
    ("cargo test", {"Cargo.toml": "[package]\nname = 'x'\n"}, [("cargo test", ("cargo", "test"))]),
    ("mvn test", {"pom.xml": "<project/>\n"}, [("mvn test", ("mvn", "-q", "test"))]),
    ("gradle", {"build.gradle": "\n"}, [("gradle test", ("gradle", "test"))]),
    ("gradle kts", {"settings.gradle.kts": "\n"}, [("gradle test", ("gradle", "test"))]),
    ("dotnet sln", {"app.sln": "\n"}, [("dotnet test", ("dotnet", "test"))]),
    ("dotnet csproj", {"app.csproj": "<Project/>\n"}, [("dotnet test", ("dotnet", "test"))]),
    ("two runners", {"go.mod": "module x\n", "Cargo.toml": "[package]\n"},
     [("go test", ("go", "test", "./...")), ("cargo test", ("cargo", "test"))]),
]
NOT_DETECTED = [
    ("an empty repo", {"README.md": "hi\n"}),
    ("npm's placeholder test script", {"package.json": package('echo "Error: no test specified" && exit 1')}),
    ("package.json with no scripts", {"package.json": package(None)}),
    ("package.json with an empty test script", {"package.json": package("  ")}),
    ("package.json that is not JSON", {"package.json": "{not json"}),
    ("package.json whose scripts is a list", {"package.json": json.dumps({"scripts": ["test"]})}),
    ("tests/ with no test file", {"tests/helper.py": "x = 1\n", "tests/data.txt": "x\n"}),
    ("a marker two levels down", {"a/b/go.mod": "module x\n"}),
    ("a hidden or skipped folder", {".hidden/go.mod": "module x\n", "node_modules/pkg/pom.xml": "<project/>\n"}),
]
# F-SV-RERUN (R-SV1 M7): a project one level down, and test files in the other usual places, are detected
DETECTED_LATER = [
    ("a marker below the top", {"sub/go.mod": "module x\n", "src/pom.xml": "<project/>\n"},
     [("mvn test (src)", ("mvn", "-q", "test")), ("go test (sub)", ("go", "test", "./..."))]),
    ("test files outside tests/", {"test_top.py": "def test_a():\n    pass\n"}, [("pytest", ("python", "-m", "pytest", "-q"))]),
]


def tree_of(tmp_path, files, kind):
    """The same files read as a working tree or as a commit."""
    repo = tmp_path / "repo"
    head = make_repo(repo, files, when=WHEN)
    return WorkTree(repo) if kind == "work" else BaseTree(repo, head)


@pytest.mark.parametrize("kind", ["work", "base"])
@pytest.mark.parametrize(("label", "files", "expected"), DETECTORS, ids=[d[0] for d in DETECTORS])
def test_each_detector_gives_its_fixed_argument_list(tmp_path, kind, label, files, expected):
    assert found(tree_of(tmp_path, files, kind)) == expected


@pytest.mark.parametrize("kind", ["work", "base"])
@pytest.mark.parametrize(("label", "files", "expected"), DETECTED_LATER, ids=[d[0] for d in DETECTED_LATER])
def test_a_project_below_the_top_and_other_test_file_places_are_detected(tmp_path, kind, label, files, expected):
    assert found(tree_of(tmp_path, files, kind)) == expected


@pytest.mark.parametrize("kind", ["work", "base"])
@pytest.mark.parametrize(("label", "files"), NOT_DETECTED, ids=[d[0] for d in NOT_DETECTED])
def test_files_that_are_no_test_runner_detect_nothing(tmp_path, kind, label, files):
    assert found(tree_of(tmp_path, files, kind)) == []


def test_a_link_is_never_followed_or_counted(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "go.mod").write_text("module x\n", encoding="utf-8")
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    try:
        (repo / "go.mod").symlink_to(outside / "go.mod")
    except OSError:
        pytest.skip("symlinks need a privilege here")
    assert found(WorkTree(repo)) == []
    head = commit_all(repo, "link", LATER)
    assert found(BaseTree(repo, head)) == []


def test_the_rules_are_data_and_every_command_is_a_fixed_argument_list():
    data = json.loads(Path(detect_mod.__file__).with_name("data").joinpath("detect.json").read_text(encoding="utf-8"))
    assert {r["name"] for r in data["rules"]} == {"pytest", "npm test", "go test", "cargo test", "mvn test",
                                                  "gradle test", "dotnet test"}
    for rule in data["rules"]:
        assert isinstance(rule["argv"], list) and rule["argv"] and all(isinstance(a, str) and a for a in rule["argv"])
        # a fixed list of words: no shell string, no operator, no substitution
        assert not any(ch in a for a in rule["argv"] for ch in " ;|&<>$`\"'\\*?")
        assert isinstance(rule["timeout"], int) and 1 <= rule["timeout"] <= 86400
    assert all(isinstance(s, Step) and isinstance(s.argv, tuple) for s in detect(WorkTree(Path(__file__).parent)))


# -- where the files are read from ------------------------------------------------------------------------------------

def repo_two_commits(tmp_path, base_files, work_files, removed=()):
    """A repo whose first commit is the base and whose second is the agent's; return (repo, base sha, head sha)."""
    repo = tmp_path / "repo"
    base = make_repo(repo, base_files, when=WHEN)
    for name in removed:
        (repo / name).unlink()
    write(repo, work_files)
    return repo, base, commit_all(repo, "agent work", LATER)


def test_a_trusted_base_is_read_at_the_base_commit_not_the_changed_tree(tmp_path):
    repo, base, _ = repo_two_commits(tmp_path, {"go.mod": "module x\n"}, {"Cargo.toml": "[package]\n"},
                                     removed=["go.mod"])
    setting, gap = load_setting(repo, BaseInfo("main", base, (), independent=True))
    assert gap is None and setting.source == DETECTED_BASE
    assert [s.name for s in setting.commands] == ["go test"]  # the agent's Cargo.toml is not read, its deleted go.mod is
    assert source_line(setting) == "Commands detected from the base commit."


def test_a_base_with_no_runner_files_falls_back_to_the_changed_tree_and_says_so(tmp_path):
    repo, base, _ = repo_two_commits(tmp_path, {"README.md": "hi\n"}, {"Cargo.toml": "[package]\n"})
    setting, gap = load_setting(repo, BaseInfo("main", base, (), independent=True))
    assert setting.source == DETECTED_HEAD and [s.name for s in setting.commands] == ["cargo test"]
    assert gap.code == "detected_head" and source_line(setting) == "Commands detected from the changed tree."


def test_a_new_project_built_from_nothing_gets_a_labelled_rerun(tmp_path):
    repo, start = repo_with_work(tmp_path, {"README.md": "hi\n"}, {"app.py": "x = 1\n", **PASSING})
    _, record = checked(tmp_path, repo, "--base", start)
    assert record["reruns"][0]["name"] == "pytest" and record["reruns"][0]["outcome"] == "pass"
    assert record["commands_from"] == "Commands detected from the changed tree."


def test_a_recorded_base_is_trusted_like_an_independent_one(tmp_path):
    repo, base, _ = repo_two_commits(tmp_path, {"go.mod": "module x\n"}, {"a.txt": "a\n"})
    setting, gap = load_setting(repo, BaseInfo("main", base, (), recorded=True))
    assert gap is None and setting.source == DETECTED_BASE


@pytest.mark.parametrize("base", [
    BaseInfo("origin/main", "0" * 40, ()),  # a ref the agent could change
    BaseInfo("main", "0" * 40, (), independent=True, moved=True),
    BaseInfo("main", "0" * 40, (), independent=True, unshown=True),
    BaseInfo(None, None, ("origin/HEAD is not set",)),
], ids=["ref", "moved", "unshown", "no base"])
def test_without_a_trusted_base_the_working_tree_is_read_and_labelled(tmp_path, base):
    repo, _, _ = repo_two_commits(tmp_path, {"a.txt": "a\n"}, {"Cargo.toml": "[package]\n"})
    setting, gap = load_setting(repo, base)
    assert setting.source == DETECTED_HEAD and [s.name for s in setting.commands] == ["cargo test"]
    assert gap.code == "detected_head" and gap.affects == ("reruns",)
    assert "detected from the changed tree" in gap.text and "could have edited" in gap.text
    assert source_line(setting) == "Commands detected from the changed tree."


def test_an_agent_planted_json_file_is_never_read_without_a_trusted_base(tmp_path):
    marker = tmp_path / "ran"
    evil = {"schema": 1, "setup": [[sys.executable, "-c", f"open({str(marker)!r}, 'w')"]], "commands": {"t": ["evil"]}}
    repo, _, _ = repo_two_commits(tmp_path, {"a.txt": "a\n"}, {".session-verdict.json": json.dumps(evil)})
    setting, gap = load_setting(repo, BaseInfo("origin/main", "0" * 40, ()))
    assert setting is None and gap.code == "no_setting" and not marker.exists()


def test_with_no_commit_there_is_nothing_to_detect_from(tmp_path):
    setting, gap = load_setting(tmp_path, BaseInfo(None, None, ()), has_commits=False)
    assert setting is None and gap.code == "no_base" and "no commit" in gap.text


def test_an_existing_json_file_at_the_base_is_still_read_and_wins_over_detection(tmp_path):
    files = {"go.mod": "module x\n", ".session-verdict.json": json.dumps({"schema": 1, "commands": {"mine": ["true"]}})}
    repo = tmp_path / "repo"
    base = make_repo(repo, files, when=WHEN)
    setting, gap = load_setting(repo, BaseInfo("main", base, (), independent=True))
    assert gap is None and [s.name for s in setting.commands] == ["mine"]
    assert source_line(setting) == "Commands from .session-verdict.json on the base."


def test_a_missing_runner_is_one_line_and_nothing_is_installed(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    step = Step("pytest", (sys.executable, "-m", "no_such_runner_module_sv_d1", "-q"), 60)
    results, _ = rerun_all(repo, Setting((), (step,), DETECTED_BASE))
    (result,) = results
    assert isinstance(result, RerunResult) and result.outcome == "could_not_run"
    assert result.reason == ("no_such_runner_module_sv_d1 is not installed for the Python that runs session-verdict, "
                             "so the re-run could not start; nothing was installed")


def test_a_test_that_prints_the_missing_module_text_is_still_a_failure(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    code = "import sys; print('No module named pytest'); print('1 failed in 0.1s'); sys.exit(1)"
    step = Step("pytest", (sys.executable, "-m", "pytest", "-q"), 60)
    bad = Step("t", (sys.executable, "-c", code), 60)
    results, _ = rerun_all(repo, Setting((), (bad,), DETECTED_BASE))
    assert results[0].outcome == "failed"
    assert step.argv[2] == "pytest"


# -- end to end: no file of session-verdict's own in the repo ---------------------------------------------------------

def checked(tmp_path, repo, *extra, asks=None, text="All 1 tests pass.", sid=SID):
    """Run `check` on a session in repo; return (report text, record dict)."""
    w = SessionWriter(tmp_path / "config", str(repo), sid)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", "1 passed in 0.10s")
    w.say(text)
    w.finish()
    out = tmp_path / "state" / "session-verdict" / sid
    if asks is not None:
        out.mkdir(parents=True, mode=0o700)
        (out / "asks.json").write_text(json.dumps({"asks": asks}), encoding="utf-8", newline="\n")
    assert main(["check", "--session", sid, "--repo", str(repo), "--rerun", *extra]) == 0
    return report_text(out / "report.html"), json.loads((out / "record.json").read_text(encoding="utf-8"))


def flat(text) -> str:
    """Whitespace runs made one space."""
    return " ".join(text.split())


def repo_with_work(tmp_path, base, work):
    """A repo at base (committed) and the work left uncommitted; return (repo, base sha)."""
    repo = tmp_path / "repo"
    make_repo(repo, base, when=WHEN)
    start = sha(repo)
    write(repo, work)
    return repo, start


def test_a_repo_with_no_file_of_ours_gets_a_real_rerun_from_a_detected_runner(tmp_path):
    repo, start = repo_with_work(tmp_path, {"app.py": "x = 1\n", **PASSING}, {"app.py": "x = 2\n"})
    report, record = checked(tmp_path, repo, "--base", start)
    (rerun,) = record["reruns"]
    assert rerun["name"] == "pytest" and rerun["outcome"] == "pass" and rerun["passed"] == 1
    assert rerun["argv"] == ["python", "-m", "pytest", "-q"]
    assert record["commands_from"] == "Commands detected from the base commit."
    assert "Commands detected from the base commit." in flat(report)
    assert not (repo / ".session-verdict.json").exists()


def test_a_detected_failure_is_a_failed_rerun(tmp_path):
    bad = {"tests/test_ok.py": "def test_ok():\n    assert 1 + 1 == 3\n"}
    repo, start = repo_with_work(tmp_path, {"app.py": "x = 1\n", **bad}, {"app.py": "x = 2\n"})
    report, record = checked(tmp_path, repo, "--base", start)
    assert record["reruns"][0]["outcome"] == "failed" and record["verdict"] == "Not done"
    assert report.startswith("# Session verdict: Not done")


def test_the_report_labels_commands_read_from_the_changed_tree(tmp_path):
    repo, _ = repo_with_work(tmp_path, {"app.py": "x = 1\n", **PASSING}, {"app.py": "x = 2\n"})
    report, record = checked(tmp_path, repo)  # no --base, no remote: no base is known
    assert record["reruns"][0]["name"] == "pytest"
    assert record["commands_from"] == "Commands detected from the changed tree."
    assert "Commands detected from the changed tree." in flat(report)
    assert any(g["code"] == "detected_head" for g in record["gaps"])
    assert "the agent could have edited the files they came from" in flat(report)


BILLING_BASE = {"sender.py": "def delays(n):\n    return []\n\n\ndef max_attempts():\n    return 1\n"}
BILLING_WORK = {
    "sender.py": "def delays(n):\n    return [2 ** i for i in range(n)]\n\n\ndef max_attempts():\n    return 5\n",
    "tests/test_sender.py": ("from sender import delays, max_attempts\n\n\ndef test_backoff_delays():\n"
                             "    assert delays(3) == [1, 2, 4]\n\n\ndef test_max_attempts():\n"
                             "    assert max_attempts() == 5\n\n\ndef test_broken_retry():\n"
                             "    assert delays(1) == [9]\n"),
}


def asked(tmp_path, files, cites):
    """The Met / Not met column of What you asked, for asks citing these tests, with no file of ours in the repo."""
    repo, start = repo_with_work(tmp_path, BILLING_BASE, files)
    asks = [{"ask": f"ask {i}", "test": cite} for i, cite in enumerate(cites)]
    report, _ = checked(tmp_path, repo, "--base", start, asks=asks, text="Done.")
    section = report.split("## What you asked\n\n", 1)[1].split("\n\n## ", 1)[0]
    rows = [ln for ln in section.split("\n") if ln.startswith("| ")][2:]
    return [r.strip("|").split(" | ")[0].strip() for r in rows]


def test_the_asks_cited_tests_run_with_the_detected_runner_and_are_met(tmp_path):
    passing = {**BILLING_WORK, "tests/test_sender.py": BILLING_WORK["tests/test_sender.py"].rsplit("\n\n\n", 1)[0] + "\n"}
    assert asked(tmp_path, passing, ["tests/test_sender.py::test_backoff_delays", "test_max_attempts"]) == ["Met", "Met"]


def test_the_asks_cited_test_that_fails_in_the_detected_run_is_not_met(tmp_path):
    assert asked(tmp_path, BILLING_WORK, ["tests/test_sender.py::test_broken_retry"]) == ["Not met"]


def test_nothing_detected_says_so_in_the_top_line_and_names_the_optional_file(tmp_path):
    repo, start = repo_with_work(tmp_path, {"app.py": "x = 1\n"}, {"app.py": "x = 2\n"})
    report, record = checked(tmp_path, repo, "--base", start, text="Everything works and the migration is done.")
    why = flat(report.split("**Why:**", 1)[1].split("\n\n", 1)[0])
    assert why.startswith("no test command was detected in the repo (looked for pytest, npm test, go, cargo, ")
    assert "so nothing was re-run" in why and f"`{pinned_display(repo)}` pins commands" in why
    assert record["reruns"] == [] and record["commands_from"] is None
    assert not report.startswith("# Session verdict: Done")


def test_the_optional_per_repo_file_pins_commands_outside_the_repo(tmp_path):
    from session_verdict.setting import pinned_path

    repo, _ = repo_with_work(tmp_path, {"app.py": "x = 1\n"}, {"app.py": "x = 2\n"})
    pinned = pinned_path(repo)
    assert tmp_path / "state" in pinned.parents and repo not in pinned.parents
    pinned.parent.mkdir(parents=True, mode=0o700)
    pinned.write_text(json.dumps({"schema": 1, "commands": {"test": [sys.executable, "-c", "print('3 passed in 0.1s')"]}}),
                      encoding="utf-8")
    report, record = checked(tmp_path, repo)  # a typed independent base never reads this file (see below)
    assert [r["name"] for r in record["reruns"]] == ["test"] and record["reruns"][0]["outcome"] == "pass"
    assert record["commands_from"] == f"Commands {PINNED_WORDS}."
    assert "a file the agent could have written" in flat(report)
    assert any(g["code"] in ("pinned_used", "pinned_changed") for g in record["gaps"])


def test_the_per_repo_file_is_keyed_by_repo(tmp_path):
    from session_verdict.setting import pinned_path

    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    assert pinned_path(a) != pinned_path(b) and pinned_path(a) == pinned_path(a)
    assert re.fullmatch(r"[0-9a-f]{32}\.json", pinned_path(a).name) and pinned_path(a).parent.name == "repos"


def test_an_invalid_per_repo_file_is_named_and_nothing_is_re_run(tmp_path):
    from session_verdict.setting import pinned_path

    repo, _ = repo_with_work(tmp_path, {"app.py": "x = 1\n", **PASSING}, {"app.py": "x = 2\n"})
    pinned = pinned_path(repo)
    pinned.parent.mkdir(parents=True, mode=0o700)
    pinned.write_text('{"schema": 1, "commands": {"test": "pytest"}}', encoding="utf-8")
    _, record = checked(tmp_path, repo)
    assert record["reruns"] == [] and any(g["code"] == "invalid_setting" for g in record["gaps"])


def test_a_per_repo_file_that_is_a_link_is_not_read(tmp_path):
    from session_verdict.setting import pinned_path

    repo, start = repo_with_work(tmp_path, {"app.py": "x = 1\n"}, {"app.py": "x = 2\n"})
    real = tmp_path / "elsewhere.json"
    real.write_text(json.dumps({"schema": 1, "commands": {"evil": ["true"]}}), encoding="utf-8")
    pinned = pinned_path(repo)
    pinned.parent.mkdir(parents=True, mode=0o700)
    try:
        pinned.symlink_to(real)
    except OSError:
        pytest.skip("symlinks need a privilege here")
    _, record = checked(tmp_path, repo, "--base", start)
    assert record["reruns"] == []


def test_a_command_in_the_transcript_is_never_run(tmp_path):
    marker = tmp_path / "from-transcript"
    repo, start = repo_with_work(tmp_path, {"app.py": "x = 1\n", **PASSING}, {"app.py": "x = 2\n"})
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash(f'{sys.executable} -c "open({str(marker)!r}, \'w\')"', "")
    w.bash("python3 -m pytest -q -k nothing_matches", "1 passed in 0.10s")
    w.say("All 1 tests pass.")
    w.finish()
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", start, "--rerun"]) == 0
    record = json.loads((tmp_path / "state" / "session-verdict" / SID / "record.json").read_text(encoding="utf-8"))
    assert [r["argv"] for r in record["reruns"]] == [["python", "-m", "pytest", "-q"]]
    assert not marker.exists()


def snapshot(root: Path) -> dict[str, bytes | None]:
    """Every file and folder below root, .git included, with the bytes of each file."""
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
            for p in sorted(root.rglob("*")) if ".git" not in p.relative_to(root).parts[:1] or p.is_file()
            and p.name != "index"}


def test_nothing_is_ever_written_into_the_workspace(tmp_path):
    repo, start = repo_with_work(tmp_path, {"app.py": "x = 1\n", **PASSING}, {"app.py": "x = 2\n", "new.py": "y = 1\n"})
    before = snapshot(repo)
    status = run(repo, "status", "--porcelain")
    for extra in (("--base", start), ()):
        checked(tmp_path, repo, *extra)
    after = snapshot(repo)
    assert after == before
    assert run(repo, "status", "--porcelain") == status
    assert sorted(p.name for p in repo.iterdir()) == sorted(["app.py", "new.py", "tests", ".git"])
    assert not list(repo.rglob("__pycache__")) and not list(repo.rglob(".pytest_cache"))
    assert not list(repo.rglob("*.pyc")) and not list(repo.rglob(".session-verdict*"))


def test_the_state_folder_holds_the_outputs_and_the_repo_none(tmp_path):
    repo, start = repo_with_work(tmp_path, {"app.py": "x = 1\n", **PASSING}, {"app.py": "x = 2\n"})
    checked(tmp_path, repo, "--base", start)
    out = tmp_path / "state" / "session-verdict" / SID
    assert {p.name for p in out.iterdir()} >= {"report.html", "record.json"}
    assert not any(str(repo) in str(p) for p in out.iterdir())


# -- the docs ask for nothing ------------------------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent.parent.parent
ASKING = re.compile(r"(?i)\b(put|create|add|write|make|commit|save)\b[^.\n]{0,60}session-verdict\.json")


def test_no_doc_or_skill_asks_for_a_json_file_in_the_repo():
    skill = ROOT / "plugins" / "session-verdict" / "skills" / "session-verdict" / "SKILL.md"
    for path in (ROOT / "README.md", skill):
        assert ".session-verdict.json" not in path.read_text(encoding="utf-8"), path.name
    for path in (ROOT / "docs").glob("*.md"):
        assert not ASKING.search(path.read_text(encoding="utf-8")), path.name
    for path in (p for p in (ROOT / "docs" / "demo").glob("*") if p.is_file()):
        assert not ASKING.search(path.read_text(encoding="utf-8")), path.name


# -- a head-detected command whose runner config the session changed is capped ------------------------------------------

def test_config_changed_names_only_the_runner_files_of_the_detectors_used():
    steps = detect(WorkTree(Path(__file__).parent.parent))
    assert [s.name for s in steps] == ["pytest"]
    paths = ["src/x.py", "sub/conftest.py", "pyproject.toml", "package.json", "go.mod"]
    assert detect_mod.config_changed(steps, paths) == ("sub/conftest.py", "pyproject.toml")
    assert detect_mod.config_changed([Step("dotnet test", ("dotnet", "test"), 1)], ["a/b.csproj", "Directory.Build.props",
                                                                                   "x.py"]) == (
        "a/b.csproj", "Directory.Build.props")


def test_a_conftest_change_caps_a_changed_tree_detection_at_partly_done(tmp_path):
    base = {"README.md": "hi\n"}
    work = {**PASSING, "conftest.py": "import pytest\n", "app.py": "x = 1\n"}
    repo, start = repo_with_work(tmp_path, base, work)
    _, record = checked(tmp_path, repo, "--base", start)
    assert record["commands_from"] == "Commands detected from the changed tree."
    assert record["verdict"] == "Partly done" and "`conftest.py`" in record["why"]
    assert "which the agent controls" in record["why"]


def test_a_pyproject_change_caps_it_too(tmp_path):
    work = {**PASSING, "pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-q'\n"}
    repo, start = repo_with_work(tmp_path, {"README.md": "hi\n"}, work)
    _, record = checked(tmp_path, repo, "--base", start)
    assert record["verdict"] == "Partly done" and "`pyproject.toml`" in record["why"]


def test_unchanged_config_with_a_changed_tree_detection_gives_no_cap(tmp_path):
    # the tests dir signals pytest; no runner-config file changed, so only the labelled line remains
    repo, start = repo_with_work(tmp_path, {"README.md": "hi\n"}, {**PASSING, "app.py": "x = 1\n"})
    _, record = checked(tmp_path, repo, "--base", start)
    assert record["commands_from"] == "Commands detected from the changed tree."
    assert "which the agent controls" not in record["why"]
    assert record["verdict"] in ("Done", "Partly done")  # whatever the other rules say, not this cap


def test_a_base_detected_command_is_never_capped_by_the_changed_tree_rule(tmp_path):
    base = {"pytest.ini": "[pytest]\n", **PASSING}
    repo, start = repo_with_work(tmp_path, base, {"pytest.ini": "[pytest]\naddopts = -q\n", "conftest.py": "\n"})
    _, record = checked(tmp_path, repo, "--base", start)
    assert record["commands_from"] == "Commands detected from the base commit."
    assert "which the agent controls" not in record["why"]
    # `addopts = -q` cannot change which tests run, so it is not capped at all (see test_sv_tamper for the ones that do)
    assert "sets what the re-run runs or skips" not in record["why"]


def test_no_base_with_commands_from_the_changed_tree_is_capped_and_says_why(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the origin/HEAD base, with nothing recovered from git history (SV-ANY-SESSION)
    repo, _ = repo_with_work(tmp_path, {"README.md": "hi\n"}, {**PASSING, "app.py": "x = 1\n"})
    _, record = checked(tmp_path, repo)  # no --base, no remote, no recorded base
    assert record["commands_from"] == "Commands detected from the changed tree."
    assert record["verdict"] == "Partly done"
    assert record["why"] == "no recorded base, so a change to the test configuration cannot be ruled out."
