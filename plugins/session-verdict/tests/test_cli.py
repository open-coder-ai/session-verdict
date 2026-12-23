"""The check command end to end: real temporary repos, fixture transcripts, outputs kept outside the repo."""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, run, sha, write
from htmltext import report_text

from session_verdict import findings, gitrepo
from session_verdict.claims import collect, in_session_cutoff
from session_verdict.cli import check, main
from session_verdict.judge import judge
from session_verdict.lineage import build_timeline
from session_verdict.model import Verdict
from session_verdict.report import MADE_BY
from session_verdict.shell import bash_path

SID = "7b1e5a6f-0000-4000-8000-000000000015"
SID2 = "4c2a9d0e-0000-4000-8000-000000000015"
CHILD = "session_01childAAAA"
CHILD_SID = "9e8d7c6b-0000-4000-8000-000000000015"
WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable
PASS = "3 passed in 0.10s"
SETTING = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", f"print({PASS!r})"]}}
CHECKER = 'python3 -I "/plugin/skills/session-verdict/../../scripts/session-verdict" check --in-session'
SKILL_CHECKER = "cd -- '/work/repo' && python3 -I '/plugin/skills/session-verdict/../../scripts/session-verdict' check --in-session"
SKILL_CHECKER_AGENT = SKILL_CHECKER + " --agent codex_cli"
SKILL = Path(__file__).resolve().parent.parent / "skills" / "session-verdict" / "SKILL.md"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return home


def repo_with(tmp_path, files=None, setting=SETTING, name="repo") -> Path:
    """A repo on main with app.py, the setting (unless None) and files, committed before the session."""
    repo = tmp_path / name
    base = {"app.py": "x = 1\n"}
    if setting is not None:
        base[".session-verdict.json"] = json.dumps(setting)
    make_repo(repo, {**base, **(files or {})}, when=WHEN)
    return repo


def session(tmp_path, cwd, sid=SID) -> SessionWriter:
    """A session in cwd: a prompt, then a passing test run."""
    w = SessionWriter(tmp_path / "config", str(cwd), sid)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", PASS)
    return w


def done_session(tmp_path, repo, sid=SID) -> Path:
    """A session whose final report claims the tests it ran pass."""
    w = session(tmp_path, repo, sid)
    w.say("All 3 tests pass.")
    return w.finish()


def check_main(repo, *extra, sid=SID) -> int:
    """main() for an independent check of repo against base main."""
    return main(["check", "--session", sid, "--repo", str(repo), "--base", sha(repo), "--rerun", *extra])


def state(tmp_path, sid=SID) -> Path:
    """The default output folder for a session."""
    return tmp_path / "state" / "session-verdict" / sid


def flat(text: str) -> str:
    """Text with every run of whitespace made one space, so wrapped lines read as one."""
    return " ".join(text.split())


# a check without a session

def test_no_session_lists_candidates_and_stops(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    done_session(tmp_path, repo, SID2)
    rc = main(["check", "--repo", str(repo)])
    out = capsys.readouterr().out
    assert rc == 2 and "--session" in out
    assert SID in out and SID2 in out and '"fix the app"' in out
    assert not (tmp_path / "state").exists()


def test_in_session_prints_five_lines(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    w = session(tmp_path, repo)
    w.say("All 3 tests pass.")
    w.human("/session-verdict")
    w.bash(CHECKER, "")
    w.say("Everything works and the migration is done.")
    w.finish()
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    rc = main(["check", "--in-session", "--base", sha(repo)])
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert rc == 0 and len(lines) == 5 and lines[4] == MADE_BY
    assert lines[0] == "Session verdict: Done" and lines[1].startswith("Why: ") and lines[2].startswith("Report: ")
    assert lines[2].endswith("session-verdict-report.html")
    assert re.fullmatch(r"SHA-256: [0-9a-f]{64}", lines[3])
    assert hashlib.sha256(Path(lines[2][8:]).read_bytes()).hexdigest() == lines[3][9:]
    report = report_text(Path(lines[2][8:]))
    assert report.startswith("# Session verdict: Done\n\n**Why:** " + lines[1][5:] + "\n")
    # the cut-off: only the report before the checker's call is judged
    assert "## What it said (1)" in report and '"All 3 tests pass"' in report and "migration" not in report
    assert "run in-session" in report


def test_repo_is_never_taken_from_transcript(tmp_path, capsys, monkeypatch):
    marker = tmp_path / "other-setting-ran"
    other = repo_with(tmp_path, setting={"schema": 1, "commands": {"test": [PY, "-c", f"open({str(marker)!r}, 'w')"]}},
                      name="other")
    repo = repo_with(tmp_path)
    done_session(tmp_path, other)
    assert check_main(repo) == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert not marker.exists()
    assert f"The session ran in a different folder (`{other}`) from the one checked." in flat(report)
    assert "Affects: every claim. Next: check that this is the project the session worked in." in flat(report)
    assert report.startswith("# Session verdict: Partly done\n")
    capsys.readouterr()
    monkeypatch.chdir(repo)
    assert main(["check", "--session", SID, "--base", sha(repo), "--rerun"]) == 0
    assert not marker.exists() and "from the one checked" in flat(report_text(state(tmp_path) / "session-verdict-report.html"))
    assert capsys.readouterr().out.startswith("Session verdict: Partly done\nWhy: ")


def test_child_mapping_merges_export(tmp_path, capsys):
    repo = repo_with(tmp_path, setting=None)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("start a child")
    w.child_session("run the suite remotely", CHILD)
    w.child_report(CHILD, "All 3 tests pass.")
    w.say("The child reports all 3 tests pass.")
    w.finish()
    assert check_main(repo) == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert "| Can't tell | " in report and "depends on linked session 01ch..., whose record was not read" in report
    assert f"`--child {CHILD}=<file>`" in flat(report)

    child = SessionWriter(tmp_path / "export", "/remote/repo", CHILD_SID, start="2026-12-02T08:00:00Z")
    child.human("run the suite remotely")
    child.bash("pytest -q", PASS)
    child.say("All 3 tests pass.")
    export = child.finish()
    assert check_main(repo, "--child", f"{CHILD}={export}") == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    record = json.loads(state(tmp_path).joinpath("record.json").read_text(encoding="utf-8"))
    assert "| Seen in the session | " in report and "repeated from linked session 01ch..." in report
    assert "record not read" not in report and "--child" not in report
    actors = {e["actor"] for e in record["events"]}
    assert "child_session" in actors
    assert f"child:{CHILD}" in record["transcript_hashes"]


def test_running_twice_same_bytes(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    out = state(tmp_path)
    assert check_main(repo) == 0
    first_report, first_record = out.joinpath("session-verdict-report.html").read_bytes(), out.joinpath("record.json").read_bytes()
    info = json.loads(out.joinpath("run-info.json").read_text(encoding="utf-8"))
    assert check_main(repo) == 0
    second_report, second_record = out.joinpath("session-verdict-report.html").read_bytes(), out.joinpath("record.json").read_bytes()
    assert first_report == second_report and first_record == second_record
    page = out.joinpath("session-verdict-report.html").read_bytes()
    assert page.startswith(b"<!doctype html>") and b"<title>Session verdict: " in page
    assert check_main(repo) == 0 and out.joinpath("session-verdict-report.html").read_bytes() == page
    assert set(info) == {"run_info_schema", "started", "durations"} and info["durations"]
    assert info["started"].encode() not in first_report + first_record


def test_outputs_outside_repo(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    assert check_main(repo) == 0
    assert sorted(p.name for p in state(tmp_path).iterdir()) == ["record.json", "run-info.json", "session-verdict-report.html"]
    assert run(repo, "status", "--porcelain", "--ignored") == ""
    capsys.readouterr()

    (repo / "sub").mkdir()
    (tmp_path / "outside").mkdir()
    os.symlink(repo / "sub", tmp_path / "outside" / "sym")
    places = [repo / "out", repo, repo / "sub" / ".." / "x"]
    if os.name != "nt":  # Windows resolves `sym\..` lexically to `outside`, which is outside the repo; POSIX follows the link
        places.append(tmp_path / "outside" / "sym" / "..")
    for inside in places:
        assert check_main(repo, "--out", str(inside)) == 2
        assert "inside the repo" in capsys.readouterr().err
    assert run(repo, "status", "--porcelain", "--ignored") == ""

    elsewhere = tmp_path / "elsewhere"
    assert check_main(repo, "--out", str(elsewhere)) == 0
    assert sorted(p.name for p in elsewhere.iterdir()) == ["record.json", "run-info.json", "session-verdict-report.html"]


# the outputs

def default_state(home, monkeypatch) -> tuple[Path, str]:
    """The state root that applies with no XDG_STATE_HOME, and how the report shows it below the home folder."""
    if os.name == "nt":
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        monkeypatch.setenv("USERPROFILE", str(home))
        return home / "AppData" / "Local", "~\\AppData\\Local\\session-verdict\\7b1e...\\record.json"
    return home / ".local" / "state", "~/.local/state/session-verdict/7b1e.../record.json"


def test_report_path_display_and_independent_output(tmp_path, capsys, monkeypatch, isolated):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    monkeypatch.delenv("XDG_STATE_HOME")
    root, shown = default_state(isolated, monkeypatch)
    assert check_main(repo) == 0
    out = capsys.readouterr().out
    folder = root / "session-verdict" / SID
    report = report_text(folder / "session-verdict-report.html")
    digest = hashlib.sha256((folder / "session-verdict-report.html").read_bytes()).hexdigest()
    # five lines, the same in or out of a session: the verdict, its reason, the page, its hash and the version
    why = report.split("\n")[2].removeprefix("**Why:** ")
    page = folder / "session-verdict-report.html"
    assert out == f"Session verdict: Done\nWhy: {why}\nReport: {page}\nSHA-256: {digest}\n{MADE_BY}\n"
    assert why and "\n" not in why
    assert report.endswith(f"Report format 1 | record: {shown}\n{MADE_BY}\n")
    assert "| setup | exit 0 | head " in report and "| test | exit 0, 3 passed | head " in report
    assert "run independently" in report


def test_relative_state_home_is_ignored(tmp_path, capsys, monkeypatch, isolated):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", "relative/state")
    root, _ = default_state(isolated, monkeypatch)
    assert check_main(repo) == 0
    assert (root / "session-verdict" / SID / "session-verdict-report.html").is_file()
    assert not (tmp_path / "relative").exists()


@pytest.mark.skipif(os.name == "nt", reason="LOCALAPPDATA is the Windows default; test_winfs.py covers it there")
def test_localappdata_is_not_the_state_folder_off_windows(monkeypatch, isolated):
    from session_verdict.cli import _out_dir

    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("LOCALAPPDATA", str(isolated / "elsewhere"))
    assert _out_dir(None, SID) == Path.home() / ".local" / "state" / "session-verdict" / SID


def test_outputs_replace_a_planted_link_without_following_it(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    target = tmp_path / "victim.txt"
    target.write_text("keep\n")
    state(tmp_path).mkdir(parents=True)
    os.symlink(target, state(tmp_path) / "session-verdict-report.html")
    assert check_main(repo) == 0
    assert target.read_text() == "keep\n" and not os.path.islink(state(tmp_path) / "session-verdict-report.html")


def test_an_old_report_html_is_left_as_it_is(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    state(tmp_path).mkdir(parents=True)
    old = state(tmp_path) / "report.html"
    old.write_text("another tool's page\n")
    assert check_main(repo) == 0
    printed = capsys.readouterr().out
    assert f"Report: {state(tmp_path) / 'session-verdict-report.html'}\n" in printed
    assert old.read_text() == "another tool's page\n"


def test_check_returns_the_result(tmp_path):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    result = check(session_id=SID, repo=repo, base=sha(repo), children={}, out_dir=None, config=tmp_path / "config",
                   in_session=False)
    assert result.verdict is Verdict.DONE
    assert result.report_path == state(tmp_path) / "session-verdict-report.html" and result.record_path == state(tmp_path) / "record.json"
    assert result.sha256 == hashlib.sha256(result.report_path.read_bytes()).hexdigest()


# usage and locate errors

@pytest.mark.parametrize("argv, message", [
    (["check", "--session", "../etc"], "not a valid session id"),
    (["check", "--in-session"], "CLAUDE_CODE_SESSION_ID"),
    (["check", "--in-session", "--session", SID], "--in-session"),
    (["check", "--in-session", "--repo", "."], "--in-session"),
    (["check", "--session", "0a1b2c3d-0000-4000-8000-0000000000ff"], "no session"),
    (["check", "--session", "/nowhere/0a1b2c3d-0000-4000-8000-0000000000ff.jsonl"], "no transcript file"),
    (["check", "--session", SID, "--child", "nochild"], "ID=FILE"),
    (["check", "--session", SID, "--child", "bad/id=x"], "child id"),
    (["check", "--session", SID, "--child", f"{CHILD}=missing.jsonl"], "not a file"),
    (["check", "--session", SID, "--repo", "missing-folder"], "not a folder"),
    (["frobnicate"], "usage"),
    ([], "usage"),
])
def test_usage_and_locate_errors_exit_2(tmp_path, capsys, monkeypatch, argv, message):
    monkeypatch.chdir(tmp_path)
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    assert main(argv) == 2
    captured = capsys.readouterr()
    assert message in captured.err + captured.out
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("argv", [["check", "--session", "../etc"], ["check", "--session", "a/b/c"],
                                  ["check", "--session", "notes.txt"], ["check", "--session", "x.jsonl"]])
def test_a_value_that_is_neither_an_id_nor_a_valid_transcript_name_is_a_usage_error(tmp_path, capsys, monkeypatch, argv):
    monkeypatch.chdir(tmp_path)
    repo = repo_with(tmp_path)
    assert main([*argv, "--repo", str(repo)]) == 2
    assert "not a valid session id" in capsys.readouterr().err
    assert not (tmp_path / "state").exists()


def test_child_given_twice_is_refused(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    export = tmp_path / "c.jsonl"
    export.write_text("")
    assert check_main(repo, "--child", f"{CHILD}={export}", "--child", f"{CHILD}={export}") == 2
    assert "more than once" in capsys.readouterr().err


def test_version_still_works(capsys, plugin_root):
    declared = json.loads((plugin_root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    assert main(["--version"]) == 0
    assert capsys.readouterr().out == f"session-verdict {declared}\n"


def test_list_command(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    w = SessionWriter(tmp_path / "config", str(repo), SID2)
    w.human("say \x1b[31mhi\u009b and more")
    w.finish()
    assert main(["list", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert SID in out and SID2 in out and "\x1b" not in out and "\u009b" not in out
    assert main(["list", "--repo", str(tmp_path)]) == 0
    assert "No sessions" in capsys.readouterr().out


# controller rulings

def test_unsafe_repo_config_is_a_gap_and_runs_nothing(tmp_path, capsys, monkeypatch):
    marker, ran = tmp_path / "fsmonitor-ran", tmp_path / "setup-ran"
    setting = {"schema": 1, "setup": [[PY, "-c", f"open({str(ran)!r}, 'w')"]],
               "commands": {"test": [PY, "-c", f"print({PASS!r})"]}}
    repo = repo_with(tmp_path, setting=setting)
    done_session(tmp_path, repo)
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    hook.chmod(0o755)
    with open(repo / ".git" / "config", "a", encoding="utf-8") as f:
        f.write(f"[core]\n\tfsmonitor = {hook.as_posix()}\n")
    places, real = [], gitrepo._run

    def spy(argv, cwd, env):
        """Record where each git process starts."""
        places.append(Path(cwd))
        return real(argv, cwd, env)

    monkeypatch.setattr(gitrepo, "_run", spy)
    assert check_main(repo) == 0
    assert not marker.exists() and not ran.exists()
    assert all(repo not in (p, *p.parents) for p in places)
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert report.startswith("# Session verdict: Can't tell\n")
    assert "could not check: the project's git settings can run programs (`core.fsmonitor`)." in report
    assert "## Checks run again" not in report
    assert "same tree" not in report and "`python3 -m pytest -q` exit 0, record line" in report
    assert "the project files could not be read" in report


def test_unsafe_config_written_by_a_rerun_stops_further_git(tmp_path, capsys):
    marker = tmp_path / "pager-ran"
    config = tmp_path / "repo" / ".git" / "config"
    plant = f"open({str(config)!r}, 'a').write('[core]\\n\\tpager = touch {marker.as_posix()}\\n')"
    repo = repo_with(tmp_path, setting={"schema": 1, "commands": {"test": [PY, "-c", plant]}})
    done_session(tmp_path, repo)
    assert check_main(repo) == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert report.startswith("# Session verdict: Can't tell\n")
    assert "could not check: the project's git settings can run programs (`core.pager`)." in report
    assert not marker.exists()


def submodule_repo(tmp_path) -> Path:
    """A repo with a gitlink at inner, committed before the session."""
    repo = repo_with(tmp_path)
    make_repo(repo / "inner", {"i.txt": "i\n"}, when=WHEN)
    run(repo, "add", "inner")
    commit_all(repo, "add a submodule", WHEN)
    return repo


def test_submodule_with_no_work_gives_no_gap(tmp_path, capsys):
    repo = submodule_repo(tmp_path)
    done_session(tmp_path, repo)
    assert check_main(repo) == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert report.startswith("# Session verdict: Done\n") and "inside nested project" not in report
    # the session changed nothing, and the report says only that
    assert "No file changed since the starting commit" in report


def test_submodule_with_an_agent_edit_gives_the_gap(tmp_path, capsys):
    repo = submodule_repo(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.edit(f"{repo}/inner/i.txt", "i\n", "j\n")
    w.bash("python3 -m pytest -q", PASS)
    w.say("All 3 tests pass.")
    w.finish()
    assert check_main(repo) == 0
    report = flat(report_text(state(tmp_path).joinpath("session-verdict-report.html")))
    assert report.startswith("# Session verdict: Partly done ")
    assert ('The check could not look inside nested project `inner`. Affects: every claim. Next: commit the changes there and check it on its own.') in report


def test_submodule_work_by_write_or_cwd(tmp_path):
    repo = submodule_repo(tmp_path)
    for command in ("echo x > inner/new.txt", "cd inner && git status", "git -C inner commit -am x"):
        w = SessionWriter(tmp_path / "config", str(repo), SID)
        w.human("fix")
        w.bash(command, "")
        timeline = build_timeline(w.finish(), {})
        assert findings.submodule_work(timeline, repo, ("inner",)) == ("inner",), command
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix")
    w.bash("cat inner/i.txt > /dev/null && echo x > innerx.txt && cd /elsewhere/inner", "")
    timeline = build_timeline(w.finish(), {})
    assert findings.submodule_work(timeline, repo, ("inner",)) == ()


def test_head_tree_at_in_the_check_is_unknown_in_the_same_second(tmp_path):
    repo = repo_with(tmp_path)
    tree = gitrepo.tree_of(repo, "HEAD")
    view = findings.repo_view(repo, None)
    assert view.root == str(repo)
    assert view.head_tree_at("2026-12-01T09:00:00.400Z") is None
    assert view.head_tree_at("2026-12-01T09:00:01.000Z") == tree
    assert findings.repo_view(repo, gitrepo.UnsafeRepoConfig("core.pager")).head_tree_at("2026-12-02T00:00:00Z") is None


MAKEFILE = "test:\n\tpytest -q\n\tmypy src\n"


def test_wrapper_gap_for_a_claim_backed_by_make_test(tmp_path, capsys):
    repo = repo_with(tmp_path, {"Makefile": MAKEFILE}, setting=None)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("make test", PASS)
    w.say("All tests pass.")
    w.finish()
    assert check_main(repo) == 0
    report = flat(report_text(state(tmp_path).joinpath("session-verdict-report.html")))
    assert re.search(r"- `make test` \(line \d+\) ran inner steps the record does not show: `pytest`, `mypy` \(from the "
                     r"Makefile, one level\)\. Affects: \"All tests pass\"\.", report)


def judged_in(timeline, repo):
    """The record's final claims judged with no setting and no re-run."""
    return judge(timeline, collect(timeline, None), None, (), findings.repo_view(repo, None))


def test_wrapper_gap_lists_only_steps_not_in_the_record(tmp_path):
    package = '{"scripts": {"test": "pytest -q && eslint ."}}'
    repo = repo_with(tmp_path, {"Makefile": MAKEFILE, "package.json": package}, setting=None)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("pytest -q -x", PASS)
    w.bash("npm test", PASS)
    w.bash("make test", PASS)
    w.say("All tests pass.")
    timeline = build_timeline(w.finish(), {})
    gaps = findings.wrapper_gaps(timeline, judged_in(timeline, repo).judgements, repo)
    # npm test backs no final claim: its gap affects none
    assert [(g.code, g.affects) for g in gaps] == [("wrapper_not_in_record", ()), ("wrapper_not_in_record", ("c1",))]
    assert "`npm test`" in gaps[0].text and "`eslint`" in gaps[0].text and "`pytest`" not in gaps[0].text
    assert "`mypy`" in gaps[1].text and "`pytest`" not in gaps[1].text and "`make test`" in gaps[1].text


def test_wrapper_steps_all_in_the_record_give_no_gap(tmp_path, capsys):
    repo = repo_with(tmp_path, {"Makefile": MAKEFILE}, setting=None)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("pytest -q && mypy src", PASS)
    w.bash("make test", PASS)
    w.say("All tests pass.")
    w.finish()
    assert check_main(repo) == 0
    assert "inner steps" not in report_text(state(tmp_path).joinpath("session-verdict-report.html"))


def test_wrapper_outside_the_repo_reads_no_makefile(tmp_path):
    repo = repo_with(tmp_path, {"Makefile": MAKEFILE}, setting=None)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("cd /elsewhere && make test", PASS)
    w.say("All tests pass.")
    timeline = build_timeline(w.finish(), {})
    judged = judged_in(timeline, repo)
    assert judged.judgements and findings.wrapper_gaps(timeline, judged.judgements, repo) == []


# the skill

def test_skill_wraps_the_script_and_holds_no_private_text():
    text = SKILL.read_text(encoding="utf-8")
    head, _, body = text.removeprefix("---\n").partition("\n---\n")
    fields = dict(line.split(": ", 1) for line in head.splitlines())
    assert fields["name"] == "session-verdict"
    assert "verdict" in fields["description"] and "this session" in fields["description"]
    assert "python3 -I '<base>/../../scripts/session-verdict' check --in-session <agent>" in body
    assert "<this skill's base directory>" not in body and "<<" not in body and "IFS" not in body
    assert "unchanged" in body and "summarise" in body
    assert "saved by the plugin, not independent" in body and "session-verdict check --session" not in body
    # written in pieces so this file holds none of the strings it looks for
    private = re.compile(r"/(?:ho" r"me|ro" r"ot|tm" r"p|use" r"rs)/|claude\.ai/co" r"de|session_|claude-|"
                         r"\b(?:op" r"us|son" r"net|hai" r"ku)\b", re.IGNORECASE)
    assert private.search(text) is None


@pytest.mark.parametrize("command", [CHECKER, SKILL_CHECKER, SKILL_CHECKER_AGENT], ids=["bare", "skill", "skill_agent"])
def test_skill_command_is_seen_as_the_checker(tmp_path, command):
    w = SessionWriter(tmp_path / "config", "/work/repo", SID)
    w.human("fix the app")
    w.say("All tests pass.")
    w.bash(command, "")
    timeline = build_timeline(w.finish(), {})
    cutoff = next(e.seq for e in timeline.events if e.detail.get("command") == command)
    assert in_session_cutoff(timeline) == cutoff


def test_the_entry_script_runs_a_check_isolated(tmp_path, plugin_root):
    import subprocess

    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CLAUDE_"))}
    env.update(HOME=str(tmp_path / "home"), USERPROFILE=str(tmp_path / "home"), XDG_STATE_HOME=str(tmp_path / "state"),
               LOCALAPPDATA=str(tmp_path / "local"), CLAUDE_CONFIG_DIR=str(tmp_path / "config"),
               CLAUDE_CODE_SESSION_ID=SID)
    done = subprocess.run([sys.executable, "-I", str(plugin_root / "scripts" / "session-verdict"), "check",
                           "--in-session", "--base", sha(repo)], cwd=repo, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[0] == "Session verdict: Done"


def test_cwd_differs_only_outside_the_repo(tmp_path):
    repo = repo_with(tmp_path)
    (repo / "src").mkdir()
    assert not findings.cwd_differs(None, repo)
    assert not findings.cwd_differs(str(repo), repo) and not findings.cwd_differs(f"{repo}/src", repo)
    assert findings.cwd_differs(f"{repo}x", repo) and findings.cwd_differs("/elsewhere", repo)
    assert not findings.cwd_differs("relative/path", repo)


def test_example_4_wrapper_line_backs_no_claim(tmp_path, capsys):
    repo = repo_with(tmp_path, {"Makefile": MAKEFILE}, setting=None)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    for _ in range(59):
        w.bash("true", "")  # two record lines each, so make test lands on line 120 as in example 4
    w.bash("make test", PASS)
    w.say("Everything works.")
    timeline = build_timeline(w.finish(), {})
    assert next(e.source.line for e in timeline.events if e.detail.get("command") == "make test") == 120
    assert check_main(repo) == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert "| Can't tell | \"Everything works\" | no command is set up; the record shows no matching run |" in report
    assert ("- `make test` (line 120) ran inner steps the record does not show: `pytest`, `mypy` (from the Makefile, one "
            "level). Affects: no claim by the agent.\n") in report


CSI = "\u009b31m"


def test_control_characters_are_escaped_in_every_output(tmp_path, capsys):
    repo = repo_with(tmp_path, setting=None)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash(f"python3 -m pytest -q -o '{CSI}x \x1b[2J'", PASS)
    w.bash("python3 -m pytest -q", PASS)
    w.edit(f"{repo}/a{CSI}b.py", "x", "y")
    w.say(f"All tests pass {CSI}red\x7f.")
    w.finish()
    assert check_main(repo) == 0
    out = capsys.readouterr().out
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    record = state(tmp_path).joinpath("record.json").read_text(encoding="utf-8")
    for text in (out, report, record):
        assert not any(ch in text for ch in "\x1b\x7f\u009b")
    # the agent's option is no longer suggested (SV-RP M1), so it is in the record only; the file name and claim are in both
    assert "31mx" not in report and "a\\x9b31mb.py" in report and "\\x9b31mred" in report
    assert "\\u009b31mx" in record and "\\u001b[2J" in record and "\\u007f" in record
    assert json.loads(record)["claims"]["final"][0]["text"] == f"All tests pass {CSI}red\x7f."


def later_commit(repo, when):
    """An empty commit on the checked branch at when."""
    run(repo, "commit", "-q", "--allow-empty", "-m", "later", when=when)


BRANCH_MOVED = ('Branch `main` moved after the session ended. The code checked may not be the code the session left. Affects: every claim.')


def elsewhere_session(tmp_path) -> tuple[Path, Path]:
    """A repo to check and a session recorded in another folder; returns (repo, session file)."""
    other = tmp_path / "other"
    other.mkdir()
    return repo_with(tmp_path), done_session(tmp_path, other)


def flat_report(tmp_path) -> str:
    """The text of the written report, on one line."""
    return flat(report_text(state(tmp_path).joinpath("session-verdict-report.html")))


def test_developer_commit_of_the_agents_work_after_the_session_gives_no_line(tmp_path, capsys):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.edit(f"{repo}/app.py", "x = 1\n", "x = 2\n")
    w.bash("python3 -m pytest -q", PASS)
    w.say("All 3 tests pass.")
    w.finish()
    (repo / "app.py").write_text("x = 2\n")
    commit_all(repo, "the agent's work", "2026-12-03T09:00:00Z")
    assert check_main(repo) == 0
    report = flat_report(tmp_path)
    assert "moved after the session" not in report and report.startswith("# Session verdict: Done ")


def test_branch_moved_after_the_session_when_the_cwd_differs(tmp_path, capsys):
    repo, _ = elsewhere_session(tmp_path)
    later_commit(repo, "2026-12-03T09:00:00Z")
    assert check_main(repo) == 0
    report = flat_report(tmp_path)
    assert "from the one checked" in report and BRANCH_MOVED in report


def test_branch_not_moved_gives_no_line(tmp_path, capsys):
    repo, _ = elsewhere_session(tmp_path)
    assert check_main(repo) == 0
    report = flat_report(tmp_path)
    assert "from the one checked" in report and "moved after the session" not in report


def test_branch_moved_within_the_grace_gives_no_line(tmp_path, capsys):
    repo, path = elsewhere_session(tmp_path)
    last = max(e.timestamp for e in build_timeline(path, {}).events)
    later_commit(repo, gitrepo.iso(gitrepo.epoch(last) + 59))
    assert check_main(repo) == 0
    assert "moved after the session" not in flat_report(tmp_path)
    later_commit(repo, gitrepo.iso(gitrepo.epoch(last) + 62))
    assert check_main(repo) == 0
    assert BRANCH_MOVED in flat_report(tmp_path)


def test_detached_head_gives_no_branch_moved_line(tmp_path, capsys):
    repo, _ = elsewhere_session(tmp_path)
    later_commit(repo, "2026-12-03T09:00:00Z")
    run(repo, "checkout", "-q", "--detach", "HEAD~1", when="2026-12-04T09:00:00Z")
    assert check_main(repo) == 0
    report = flat_report(tmp_path)
    assert "detached head" in report.lower() and "moved after the session" not in report


def test_branch_with_no_reflog_gives_no_line(tmp_path, capsys):
    repo, _ = elsewhere_session(tmp_path)
    later_commit(repo, "2026-12-03T09:00:00Z")
    for log in (repo / ".git" / "logs").rglob("*"):
        if log.is_file():
            log.unlink()
    assert check_main(repo) == 0
    report = flat_report(tmp_path)
    assert "from the one checked" in report and "moved after the session" not in report


def test_no_differs_line_when_git_is_stopped_and_repo_is_a_subfolder(tmp_path, capsys):
    repo = repo_with(tmp_path)
    (repo / "src").mkdir()
    done_session(tmp_path, repo)
    with open(repo / ".git" / "config", "a", encoding="utf-8") as f:
        f.write("[core]\n\tpager = touch never\n")
    assert check_main(repo / "src") == 0
    report = flat_report(tmp_path)
    assert "the project's git settings can run programs" in report and "from the one checked" not in report


def test_a_repo_with_no_commits_keeps_ignore_rules_but_no_tree(tmp_path):
    repo = tmp_path / "fresh"
    repo.mkdir()
    run(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text("build/\n")
    view = findings.repo_view(repo, None, has_commits=False)
    assert view.is_ignored("build/x.o") is True and view.is_ignored("src/a.py") is False
    assert view.readable is False and view.head_tree_at("2026-12-02T09:00:00Z") is None


GLOBAL_DATA = json.loads((Path(findings.__file__).with_name("data") / "global_git.json").read_text(encoding="utf-8"))


def _global_session(tmp_path, home, act):
    """A session whose agent acts on the user's global git files; returns its timeline."""
    repo = repo_with(tmp_path, {}, setting=None)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    act(w, home)
    w.say("All tests pass.")
    return build_timeline(w.finish(), {})


@pytest.mark.parametrize("act", [
    lambda w, home: w.bash("echo '.idea/' >> ~/.gitignore_global", ""),
    lambda w, home: w.bash("printf '[core]\\n' | tee -a ~/.gitconfig", ""),
    lambda w, home: w.bash(f"echo x > {bash_path(str(home))}/.config/git/config", ""),
    lambda w, home: w.write(str(home / ".gitignore_global"), "work/\n"),
    lambda w, home: w.bash("git config --global core.excludesFile ~/.other", ""),
])
def test_a_recorded_write_to_a_global_git_file_caps_the_verdict(tmp_path, monkeypatch, act):
    home = tmp_path / "home"
    write(home, {".gitconfig": "[core]\n\texcludesFile = ~/.gitignore_global\n", ".gitignore_global": ".idea/\n"})
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # ~ in a recorded command resolves from this on Windows
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    gaps = findings.global_ignore_gaps(_global_session(tmp_path, home, act), gitrepo.global_ignore())
    assert [(g.code, g.affects) for g in gaps] == [("global_ignore_written", ("every",))]
    assert gaps[0].text.startswith("The session changed your global git settings (")
    assert "new files could be hidden" in gaps[0].text


@pytest.mark.parametrize("act", [
    lambda w, home: w.bash("git config --global --get core.excludesFile && cat ~/.gitconfig", ""),
    lambda w, home: w.bash("git config --global core.excludesFile", ""),
    lambda w, home: w.bash("echo x > ~/notes.txt && git config user.name x", ""),
])
def test_reading_global_git_files_or_writing_elsewhere_is_no_gap(tmp_path, monkeypatch, act):
    home = tmp_path / "home"
    write(home, {".gitconfig": "[core]\n\texcludesFile = ~/.gitignore_global\n"})
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert findings.global_ignore_gaps(_global_session(tmp_path, home, act), gitrepo.global_ignore()) == []


@pytest.mark.parametrize("option", GLOBAL_DATA["config_read_only"])
def test_each_read_only_git_config_option_writes_nothing(tmp_path, monkeypatch, option):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    act = lambda w, home: w.bash(f"git config --global {option} core.excludesFile", "")
    assert findings.global_ignore_gaps(_global_session(tmp_path, home, act), gitrepo.global_ignore()) == []


def test_an_unreadable_global_config_is_a_gap_that_moves_no_claim(tmp_path, monkeypatch):
    home = tmp_path / "home"
    write(home, {".gitconfig": "[core\n"})
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    gaps = findings.global_ignore_gaps(_global_session(tmp_path, home, lambda w, h: None), gitrepo.global_ignore())
    assert [(g.code, g.affects, g.text) for g in gaps] == [
        ("global_ignore_unread", (), (f"The global git config `~{os.sep}.gitconfig` could not be read, so ignore rules set "
                                      "there were not applied."))]


@pytest.mark.parametrize("option", GLOBAL_DATA["config_writes"])
def test_each_git_config_write_option_is_a_write(tmp_path, monkeypatch, option):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    act = lambda w, home: w.bash(f"git config --global {option} core.excludesFile", "")
    gaps = findings.global_ignore_gaps(_global_session(tmp_path, home, act), gitrepo.global_ignore())
    assert [g.code for g in gaps] == ["global_ignore_written"]


def _failing_git(monkeypatch, fail):
    """Every git process the checker starts fails the given way (the fixture's own git is untouched)."""
    def run_git(argv, cwd, env):
        """Fail as git missing or git hanging would."""
        if fail == "missing":
            raise FileNotFoundError(2, "No such file or directory")
        raise subprocess.TimeoutExpired(argv, 60)
    monkeypatch.setattr(gitrepo, "_run", run_git)


@pytest.mark.parametrize("fail, why", [("missing", "could not start: No such file or directory"),
                                       ("hangs", "timed out after 60 s")])
def test_git_failing_is_a_gap_and_a_written_verdict(tmp_path, monkeypatch, capsys, fail, why):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("pytest -q", PASS)
    w.say("All tests pass.")
    w.finish()
    _failing_git(monkeypatch, fail)
    assert check_main(repo) == 0
    report = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert report.startswith("# Session verdict: Can't tell\n\n**Why:** Git could not run on the project, so nothing was checked.")
    assert f"- Git could not run on the project (git rev-parse {why}). Affects: every claim. Next: check that git " \
           "runs in the project, then check again." in flat(report)
    assert "Traceback" not in capsys.readouterr().err


def test_git_failing_after_the_repo_was_read_is_a_gap(tmp_path, monkeypatch):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("pytest -q", PASS)
    w.say("All tests pass.")
    w.finish()
    def timed_out(top):
        """git ls-files hanging past its timeout."""
        raise gitrepo.GitError("git ls-files timed out after 60 s")
    monkeypatch.setattr("session_verdict.cli.gitlinks", timed_out)
    assert check_main(repo) == 0
    report = flat(report_text(state(tmp_path).joinpath("session-verdict-report.html")))
    assert 'Git could not run on the project (git ls-files timed out after 60 s).' in report
    assert report.startswith("# Session verdict: Can't tell")


def test_a_git_error_escaping_the_check_is_a_message_not_a_traceback(tmp_path, monkeypatch, capsys):
    def broken(**kwargs):
        """A check whose git failed where no gap catches it."""
        raise gitrepo.GitError("git status timed out after 60 s")
    monkeypatch.setattr("session_verdict.cli.check", broken)
    assert check_main(repo_with(tmp_path)) == 1
    assert capsys.readouterr().err == "session-verdict: git failed: git status timed out after 60 s\n"


def test_report_ranks_the_changed_files_in_both_outputs(tmp_path, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    (repo / "db" / "migrations").mkdir(parents=True)
    (repo / "db" / "migrations" / "0001_a.py").write_text("pass\n", encoding="utf-8")
    (repo / "NOTES.md").write_text("notes\n", encoding="utf-8")
    assert check_main(repo) == 0
    out = state(tmp_path)
    text = report_text(out.joinpath("session-verdict-report.html"))
    assert ("## Read before you commit\n\n| Risk | File | Why |\n| --- | --- | --- |\n"
            "| HIGH | `db/migrations/0001_a.py` | Database change, and no test mentions it |\n"
            "| LOW | `NOTES.md` | Documentation |\n") in text
    page = out.joinpath("session-verdict-report.html").read_text(encoding="utf-8")
    assert '<span class="tg g-high">HIGH</span>' in page and "db/migrations/0001_a.py" in page
    # the same repo gives the same bytes
    assert check_main(repo) == 0 and report_text(out.joinpath("session-verdict-report.html")) == text

# SV-P4c: no session given and none found for this repo

NO_SESSION_WHY = "Without the agent's session I can't check what you asked"
NO_SESSION_DIR = ("state", "session-verdict", "no-session")


def no_session_report(tmp_path) -> str:
    """The report a check wrote with no session, from the default state folder."""
    return report_text(tmp_path.joinpath(*NO_SESSION_DIR, "session-verdict-report.html"))


def changed_repo(tmp_path, **kw) -> Path:
    """A repo with one tracked file edited and one new file, both uncommitted."""
    repo = repo_with(tmp_path, **kw)
    write(repo, {"app.py": "x = 2\n", "new_feature.py": "y = 1\n"})
    return repo


def run_no_session(repo, *extra) -> int:
    """main() for a check of repo with no session, against base main."""
    return main(["check", "--repo", str(repo), "--base", sha(repo), "--rerun", *extra])


def test_no_session_reruns_lists_changed_files_and_cant_tell(tmp_path):
    repo = changed_repo(tmp_path)
    assert run_no_session(repo) == 0
    report = no_session_report(tmp_path)
    assert report.startswith("# Session verdict: Can't tell\n")
    assert f"**Why:** {NO_SESSION_WHY}" in flat(report)
    assert "## Checks run again" in report and "exit 0, 3 passed" in report
    assert "## Read before you commit" in report and "| `app.py` |" in report and "| `new_feature.py` |" in report
    assert "## What the agent said" not in report
    assert "## Needs your attention" not in report
    record = json.loads(tmp_path.joinpath(*NO_SESSION_DIR, "record.json").read_text())
    assert record["verdict"] == "Can't tell"


def test_ranked_files_have_their_own_section_not_the_attention_list(tmp_path):
    repo = changed_repo(tmp_path)
    assert run_no_session(repo) == 0
    report = no_session_report(tmp_path)
    assert "## Needs your attention" not in report
    assert report.index("## Read before you commit") < report.index("## Checks run again") < report.index("## What I could not see")


def test_no_changed_files_means_no_read_before_you_commit_section(tmp_path):
    repo = repo_with(tmp_path)
    assert run_no_session(repo) == 0
    report = no_session_report(tmp_path)
    assert "## Read before you commit" not in report and "## Needs your attention" not in report


def test_no_session_what_i_could_not_see_names_the_session_and_the_next_step(tmp_path):
    repo = changed_repo(tmp_path)
    assert run_no_session(repo) == 0
    seen = flat(no_session_report(tmp_path).split("## What I could not see")[1])
    assert "No session was given, and none was found for this project." in seen
    assert "run it inside the agent's session, or pass `--session` with a session id or a file path" in seen


def test_a_session_for_another_repo_does_not_stop_the_no_session_report(tmp_path):
    repo = repo_with(tmp_path)
    other = repo_with(tmp_path, name="other")
    done_session(tmp_path, other)
    assert run_no_session(repo) == 0
    assert no_session_report(tmp_path).startswith("# Session verdict: Can't tell\n")


def test_no_session_never_gives_a_verdict_above_cant_tell(tmp_path):
    # a clean repo, a passing re-run, nothing to complain about: the strongest case for Done
    repo = repo_with(tmp_path)
    result = check(session_id=None, repo=repo, base=sha(repo), children={}, out_dir=tmp_path / "out",
                   config=tmp_path / "config", in_session=False)
    assert result.verdict is Verdict.CANT_TELL
    assert report_text(tmp_path / "out" / "session-verdict-report.html").startswith("# Session verdict: Can't tell\n")


@pytest.mark.parametrize("above", [Verdict.DONE, Verdict.PARTLY])
def test_a_verdict_above_cant_tell_is_refused_without_a_session(above):
    from session_verdict.cli import without_session
    from session_verdict.verdict import Decision
    decided = without_session(Decision(above, "all good.", (), ()), "No session.")
    assert decided.verdict is Verdict.CANT_TELL and decided.why == NO_SESSION_WHY[0].lower() + NO_SESSION_WHY[1:]


def test_no_session_with_a_failing_rerun_is_not_done_whether_or_not_a_session_was_read(tmp_path):
    bad = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", "import sys; sys.exit(1)"]}}
    repo = changed_repo(tmp_path, setting=bad)
    assert run_no_session(repo) == 0
    report = no_session_report(tmp_path)
    assert report.startswith("# Session verdict: Not done\n")
    assert "Your `test` command fails on a fresh copy" in report and "exit 1" in report
    assert "## Read before you commit" in report and "`new_feature.py`" in report


def test_no_session_with_no_setting_says_nothing_was_re_run(tmp_path):
    repo = changed_repo(tmp_path, setting=None)
    assert run_no_session(repo) == 0
    report = no_session_report(tmp_path)
    assert report.startswith("# Session verdict: Can't tell\n") and "## Checks run again" not in report
    assert "`new_feature.py`" in report


def test_no_session_lists_only_the_first_ten_ranked_files_and_counts_the_rest(tmp_path):
    repo = repo_with(tmp_path)
    write(repo, {f"f{n:02d}.py": "1\n" for n in range(53)})
    assert run_no_session(repo) == 0
    report = flat(no_session_report(tmp_path))
    assert "## Read before you commit" in report and "`f09.py`" in report and "`f10.py`" not in report
    assert "And 43 more, not shown: 0 HIGH, 43 MEDIUM, 0 LOW." in report


def test_no_session_report_is_byte_for_byte_repeatable(tmp_path):
    repo = changed_repo(tmp_path)
    assert run_no_session(repo) == 0
    first = no_session_report(tmp_path)
    assert run_no_session(repo) == 0
    assert no_session_report(tmp_path) == first


def test_no_session_html_matches_its_golden_and_ranks_the_changed_files(tmp_path):
    repo = changed_repo(tmp_path)
    assert run_no_session(repo) == 0
    page = tmp_path.joinpath(*NO_SESSION_DIR, "session-verdict-report.html").read_text(encoding="utf-8")
    assert "Read before you commit" in page and "<code>app.py</code>" in page and "<code>new_feature.py</code>" in page
    golden = Path(__file__).parent / "snapshots" / "no_session.html"
    text = re.sub(r"<div>Report format.*</div>", "<div>Report format</div>", page)
    text = re.sub(r"<div>Session no-s.*?</div>", "<div>Session</div>", text)
    text = text.replace(f"<div>{MADE_BY}</div>", "<div>Made by Session verdict</div>")
    text = re.sub(r"\b[0-9a-f]{7}\b", "<id>", text)
    assert text == golden.read_text(encoding="utf-8")


def test_in_session_without_an_id_is_still_a_usage_error_not_a_no_session_report(tmp_path, capsys):
    repo = repo_with(tmp_path)
    assert main(["check", "--in-session", "--repo", str(repo)]) == 2
    assert not (tmp_path / "state").exists()


def test_a_stale_in_session_id_is_still_a_usage_error(tmp_path, capsys, monkeypatch):
    repo = repo_with(tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "0a1b2c3d-0000-4000-8000-0000000000ff")
    assert main(["check", "--in-session"]) == 2
    assert "no session" in capsys.readouterr().err
    assert not (tmp_path / "state").exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows refuses < and > in a file name (not fixable; a name with them "
                    "cannot exist there, so there is nothing to escape)")
def test_untrusted_changed_file_names_are_escaped_in_the_no_session_report(tmp_path):
    repo = repo_with(tmp_path)
    write(repo, {"we<b>ird.py": "1\n", "tick`s.py": "1\n"})
    assert run_no_session(repo) == 0
    report = no_session_report(tmp_path)
    assert not re.search(r"(?<!\\)<b>", report.split("## Read before you commit")[1].split("## What")[0].replace("`we<b>", ""))
    assert "tick's.py" in report and "tick`s" not in report


# the file-path form of --session

def transcript_copy(tmp_path, repo, where: Path) -> Path:
    """The session's transcript copied to where, under its own id as the file name."""
    done_session(tmp_path, repo)
    source = next((tmp_path / "config" / "projects").glob(f"*/{SID}.jsonl"))
    where.mkdir(parents=True, exist_ok=True)
    target = where / source.name
    target.write_bytes(source.read_bytes())
    return target


def path_folders(tmp_path) -> list[str]:
    """The state folders written so far."""
    root = tmp_path / "state" / "session-verdict"
    return sorted(p.name for p in root.iterdir() if p.is_dir()) if root.exists() else []


def test_session_may_be_a_transcript_file_path_and_the_report_names_the_file(tmp_path):
    repo = repo_with(tmp_path)
    path = transcript_copy(tmp_path, repo, tmp_path / "elsewhere")
    assert main(["check", "--session", str(path), "--repo", str(repo), "--base", sha(repo)]) == 0
    [folder] = path_folders(tmp_path)
    report = report_text(tmp_path / "state" / "session-verdict" / folder / "session-verdict-report.html")
    assert report.startswith("# Session verdict: Done\n") and "## What it said (1)" in report
    assert "Session record read from the file" in flat(report) and SID in report
    assert "read from the file" not in report.split("## What I could not see")[1].split("\n---\n")[0]


def test_the_path_form_never_writes_to_the_located_sessions_own_folder(tmp_path):
    repo = repo_with(tmp_path)
    path = transcript_copy(tmp_path, repo, tmp_path / "elsewhere")
    assert check_main(repo) == 0
    before = state(tmp_path).joinpath("session-verdict-report.html").read_bytes()
    assert main(["check", "--session", str(path), "--repo", str(repo), "--base", sha(repo)]) == 0
    assert state(tmp_path).joinpath("session-verdict-report.html").read_bytes() == before
    folders = path_folders(tmp_path)
    assert SID in folders and len(folders) == 2 and any(f.startswith("file-") for f in folders)


def test_a_transcript_file_path_gives_the_same_judgement_as_its_id(tmp_path):
    repo = repo_with(tmp_path)
    path = transcript_copy(tmp_path, repo, tmp_path / "elsewhere")
    assert check_main(repo, "--out", str(tmp_path / "by-id")) == 0
    assert main(["check", "--session", str(path), "--repo", str(repo), "--base", sha(repo),
                 "--out", str(tmp_path / "by-path"), "--rerun"]) == 0
    by_id = report_text(tmp_path / "by-id" / "session-verdict-report.html").replace("by-id", "X")
    by_path = report_text(tmp_path / "by-path" / "session-verdict-report.html").replace("by-path", "X")
    # the path form's report differs only by the one line naming the file it read
    assert "Session record read from the file" in by_path and "read from the file" not in by_id
    kept, skipping = [], False
    for ln in by_path.splitlines():
        skipping = "read from the file" in ln or (skipping and ln.startswith("  "))
        if not skipping:
            kept.append(ln)
    assert [ln for ln in kept if ln.strip() not in ("Nothing.", "")] == [ln for ln in by_id.splitlines()
                                                                         if ln.strip() not in ("Nothing.", "")]


@pytest.mark.skipif(os.name == "nt", reason='Windows refuses < > and " in a folder name (not fixable; the name '
                    'being escaped cannot exist there)')
def test_the_file_note_is_escaped(tmp_path):
    repo = repo_with(tmp_path)
    path = transcript_copy(tmp_path, repo, tmp_path / "dir<b>x</b>`t`")
    assert main(["check", "--session", str(path), "--repo", str(repo), "--base", sha(repo)]) == 0
    [folder] = path_folders(tmp_path)
    page = (tmp_path / "state" / "session-verdict" / folder / "session-verdict-report.html").read_text(encoding="utf-8")
    note = next(ln for ln in page.splitlines() if "read from the file" in ln)
    assert "<b>" not in note and "&lt;b&gt;" in note and "`t`" not in note and "<code>t</code>" not in note


def test_a_transcript_inside_the_repo_is_refused(tmp_path, capsys):
    repo = repo_with(tmp_path)
    path = transcript_copy(tmp_path, repo, repo / "notes")
    assert main(["check", "--session", str(path), "--repo", str(repo), "--base", sha(repo)]) == 2
    assert "inside the repo" in capsys.readouterr().err
    assert not (tmp_path / "state").exists()


def test_a_link_to_a_transcript_inside_the_repo_is_not_followed(tmp_path, capsys):
    repo = repo_with(tmp_path)
    inside = transcript_copy(tmp_path, repo, repo / "notes")
    link = tmp_path / "links" / inside.name
    link.parent.mkdir()
    link.symlink_to(inside)
    assert main(["check", "--session", str(link), "--repo", str(repo), "--base", sha(repo)]) == 2
    assert not (tmp_path / "state").exists()


def test_a_transcript_link_leading_out_of_its_folder_is_refused(tmp_path, capsys):
    repo = repo_with(tmp_path)
    real = transcript_copy(tmp_path, repo, tmp_path / "real")
    link = tmp_path / "links" / real.name
    link.parent.mkdir()
    link.symlink_to(real)
    assert main(["check", "--session", str(link), "--repo", str(repo), "--base", sha(repo)]) == 2
    assert not (tmp_path / "state").exists()


def test_an_oversize_transcript_file_is_bounded_and_not_trusted(tmp_path, monkeypatch):
    from session_verdict import records
    repo = repo_with(tmp_path)
    path = transcript_copy(tmp_path, repo, tmp_path / "elsewhere")
    monkeypatch.setattr(records, "MAX_FILE_BYTES", 100)
    assert main(["check", "--session", str(path), "--repo", str(repo), "--base", sha(repo)]) == 0
    [folder] = path_folders(tmp_path)
    report = report_text(tmp_path / "state" / "session-verdict" / folder / "session-verdict-report.html")
    assert report.splitlines()[0] == "# Session verdict: Can't tell"


# the cutoff at the checker's own invocation applies in both modes (SV-F3)

REPORT = "All 3 tests pass."


def _final_texts(tmp_path, repo, in_session) -> list[str]:
    """The texts of the final claims a check of the session wrote to its record."""
    out = tmp_path / ("in" if in_session else "ind")
    result = check(session_id=SID, repo=repo, base=sha(repo), children={}, out_dir=out, config=tmp_path / "config",
                   in_session=in_session)
    return [c["text"] for c in json.loads(result.record_path.read_text())["claims"]["final"]]


def _invoked_session(tmp_path, repo, invoke) -> None:
    """A session with a real report, then an invocation of the checker, then chatter about it."""
    w = session(tmp_path, repo)
    w.say(REPORT)
    invoke(w)
    w.say("I will set up the asks file for session-verdict first.")
    w.bash("mkdir -p ~/.local/state/session-verdict/run", "", exit_code=1)
    w.say("Everything is set for the checker; running it now.")
    w.finish()


@pytest.mark.parametrize("invoke", [lambda w: w.human("/session-verdict"), lambda w: w.bash(CHECKER, "ran"),
                                    lambda w: w.bash(SKILL_CHECKER, "ran")],
                         ids=["typed_command", "script_call", "skill_call"])
def test_a_check_from_a_terminal_ends_the_record_at_the_sessions_own_invocation(tmp_path, invoke):
    repo = repo_with(tmp_path)
    _invoked_session(tmp_path, repo, invoke)
    independent = _final_texts(tmp_path, repo, False)
    assert independent == _final_texts(tmp_path, repo, True)
    assert independent and all(REPORT in t for t in independent)
    assert not any("asks file" in t or "Everything is set" in t for t in independent)


def test_a_session_that_never_invoked_the_checker_is_judged_the_same_in_both_modes(tmp_path):
    repo = repo_with(tmp_path)
    w = session(tmp_path, repo)
    w.say(REPORT)
    w.say("Thanks, that is all from me.")
    w.finish()
    independent = _final_texts(tmp_path, repo, False)
    assert independent == _final_texts(tmp_path, repo, True)
    assert any("Thanks, that is all" in t or REPORT in t for t in independent)
