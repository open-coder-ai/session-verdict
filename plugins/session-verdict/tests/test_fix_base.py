"""SV-FIX-BASE: a typed base id is an object and never a ref; one byte budget for untracked files; graft and shallow
files do not rewrite history; the pinned file's change time; deep nesting; file-system errors; the command line.

Each reproduced case has its correct twin: a repo that is fine still gives Done, a full id and an unshadowed short id
still work."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, run, sha, write
from htmltext import report_text

from session_verdict import cli, gitrepo
from session_verdict.cli import main
from session_verdict.gitrepo import (
    BaseInfo,
    commits_after,
    hunks_since,
    resolve_base,
    untracked_budget,
    untracked_unread,
)
from session_verdict.setting import SettingError, load_setting, parse_setting, pinned_path

SID = "5c1d2e3f-0000-4000-8000-0000000000f8"
WHEN = "2026-12-01T09:00:00Z"
LATER = "2026-12-03T10:00:00Z"
FAILS = [sys.executable, "-c", "import sys; sys.exit(1)"]
PASSES = [sys.executable, "-c", "pass"]


def config(command) -> str:
    return json.dumps({"schema": 1, "commands": {"test": command}})


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def failing_base(tmp_path):
    """A repo whose base holds a failing `test` command; the session's commit replaces it with a passing one."""
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n", ".session-verdict.json": config(FAILS)}, when=WHEN)
    start = sha(repo)
    write(repo, {"app.py": "x = 2\n", ".session-verdict.json": config(PASSES)})
    commit_all(repo, "the work", LATER)
    return repo, start


def checked(tmp_path, repo, *extra):
    """Run `check` on a session that claims it is done; return (verdict, report text, record)."""
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.write(str(repo / "app.py"), "x = 2\n")
    w.write(str(repo / ".session-verdict.json"), config(PASSES))  # the session replaced the failing command
    w.bash("python3 -m pytest -q", "3 passed in 0.10s")  # the session's own run backs the claim
    w.say("All 3 tests pass.")
    w.finish()
    out = tmp_path / "state" / "session-verdict" / SID
    code = main(["check", "--session", SID, "--repo", str(repo), "--rerun", *extra])
    assert code == 0
    record = json.loads((out / "record.json").read_text(encoding="utf-8"))
    return record["verdict"], report_text(out / "report.html"), record


# -- SV-G I1 and SV-CLI I1: a ref named like the typed id ------------------------------------------------------------

def test_a_short_id_and_a_full_id_with_no_ref_give_not_done(tmp_path):
    repo, start = failing_base(tmp_path)
    assert checked(tmp_path, repo, "--base", start[:12])[0] == "Not done"
    assert checked(tmp_path, repo, "--base", start)[0] == "Not done"


def test_a_branch_named_like_the_short_id_cannot_turn_not_done_into_done(tmp_path):
    repo, start = failing_base(tmp_path)
    run(repo, "branch", start[:12], "HEAD")  # the agent's shell
    verdict, report, record = checked(tmp_path, repo, "--base", start[:12])
    assert verdict != "Done"
    assert "also the name of the ref" in report and "pass the full commit id" in report
    assert record["reruns"] == []  # nothing was re-run on a base that was refused


def test_a_tag_named_like_the_full_id_cannot_move_or_downgrade_the_base(tmp_path):
    repo, start = failing_base(tmp_path)
    run(repo, "tag", start, "HEAD")
    verdict, report, _ = checked(tmp_path, repo, "--base", start)
    assert verdict == "Not done"
    assert "not independent" not in report and "a ref the agent could change" not in report


def test_a_short_id_resolves_to_the_object_even_with_a_longer_ref_of_another_name(tmp_path):
    repo, start = failing_base(tmp_path)
    run(repo, "branch", "feature-" + start[:12], "HEAD")  # a different name: no shadow
    info = resolve_base(repo, start[:12], None)
    assert (info.commit, info.independent, info.problems) == (start, True, ())


def test_resolve_base_never_reads_a_ref_for_hex(tmp_path):
    repo, start = failing_base(tmp_path)
    head = sha(repo)
    run(repo, "tag", start, "HEAD")
    run(repo, "branch", start[:10], "HEAD")
    full = resolve_base(repo, start, None)
    assert (full.commit, full.independent) == (start, True) and full.commit != head
    short = resolve_base(repo, start[:10], None)
    assert short.commit is None and not short.independent and "also the name of the ref" in short.problems[0]
    upper = resolve_base(repo, start[:7].upper(), None)
    assert (upper.commit, upper.independent) == (start, True)


def test_hex_that_matches_no_commit_is_refused_with_its_own_line(tmp_path):
    repo, _ = failing_base(tmp_path)
    info = resolve_base(repo, "deadbeefdeadbeef", None)
    assert info.commit is None and "was not found in this repo as a commit id" in info.problems[0]


def test_a_name_that_is_not_hex_keeps_its_old_path_and_is_not_independent(tmp_path):
    repo, start = failing_base(tmp_path)
    run(repo, "branch", "keep", start)
    info = resolve_base(repo, "keep", None)
    assert (info.commit, info.independent, info.ref) == (start, False, "keep")
    head = resolve_base(repo, "HEAD", None)
    assert head.commit == sha(repo) and not head.independent


def test_a_recorded_id_is_read_as_an_object_only(tmp_path):
    """Also the test that kills mutant M11 (SV-DT M5): with the id read through `_commit` (a ref, `^{commit}`) and no
    check that the commit is the id itself, the 12-hex branch below stands in for the base and this fails."""
    repo, start = failing_base(tmp_path)
    run(repo, "branch", start[:12], "HEAD")
    rec = SimpleNamespace(head=start[:12], at=None, mtime=None, reflog_count=None, source="startup")
    assert "is not a commit in this repo" in gitrepo._recorded_base(repo, rec)
    rec.head = start
    used = gitrepo._recorded_base(repo, rec)
    assert isinstance(used, BaseInfo) and used.commit == start and used.recorded


# -- SV-G I2: one total byte budget for untracked files ----------------------------------------------------------------

def untracked_repo(tmp_path, count=3, size=100):
    repo = tmp_path / "ur"
    make_repo(repo, {"a.py": "x = 1\n"}, when=WHEN)
    write(repo, {f"u{i}.py": ("y = 1\n" * (size // 6)) for i in range(count)})
    return repo


def test_files_past_the_budget_are_changed_paths_with_no_lines(tmp_path, monkeypatch):
    repo = untracked_repo(tmp_path)
    monkeypatch.setitem(gitrepo._LIMITS, "max_untracked_total_bytes", 250)
    with untracked_budget():
        first = {h.path: h for h in hunks_since(repo, "HEAD")}
        assert [first[f"u{i}.py"].new_lines > 0 for i in range(3)] == [True, True, False]
        assert untracked_unread() == 1
        again = {h.path: h for h in hunks_since(repo, "HEAD")}  # a second call neither re-reads nor re-spends
        assert again == first and untracked_unread() == 1
    assert untracked_unread() == 0


def test_under_the_budget_every_untracked_file_is_read_and_nothing_is_unread(tmp_path):
    repo = untracked_repo(tmp_path)
    with untracked_budget():
        got = {h.path: h for h in hunks_since(repo, "HEAD")}
        assert all(got[f"u{i}.py"].new_lines > 0 for i in range(3)) and untracked_unread() == 0


def test_a_file_changed_between_calls_is_read_again(tmp_path):
    repo = untracked_repo(tmp_path, count=1)
    with untracked_budget():
        before = hunks_since(repo, "HEAD")[0]
        write(repo, {"u0.py": "z = 2\nz = 3\n"})
        after = hunks_since(repo, "HEAD")[0]
        assert before.added != after.added == ("z = 2", "z = 3")


def test_the_check_names_unread_untracked_files_and_the_verdict_is_not_changed(tmp_path, monkeypatch):
    repo, start = failing_base(tmp_path)
    write(repo, {f"data{i}.txt": "row\n" * 100 for i in range(4)})
    monkeypatch.setitem(gitrepo._LIMITS, "max_untracked_total_bytes", 500)
    verdict, _, record = checked(tmp_path, repo, "--base", start)
    gaps = [g for g in record["gaps"] if g["code"] == "untracked_unread"]
    assert gaps and "were counted as changed without being read" in gaps[0]["text"]
    assert verdict == "Not done"  # the failed re-run still decides it


def test_a_normal_check_has_no_unread_gap(tmp_path):
    repo, start = failing_base(tmp_path)
    _, _, record = checked(tmp_path, repo, "--base", start)
    assert not [g for g in record["gaps"] if g["code"] == "untracked_unread"]


# -- SV-G N1: a graft file or a planted shallow file does not rewrite history ---------------------------------------

def three(tmp_path):
    repo = tmp_path / "hist"
    make_repo(repo, {"a": "one\n"}, when=WHEN)
    a = sha(repo)
    write(repo, {"a": "two\n"})
    b = commit_all(repo, "b", LATER)
    write(repo, {"a": "three\n"})
    c = commit_all(repo, "c", "2026-12-04T10:00:00Z")
    return repo, a, b, c


def test_a_graft_file_does_not_hide_a_commit(tmp_path):
    repo, a, b, c = three(tmp_path)
    assert commits_after(repo, a) == [b, c]
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "grafts").write_text(f"{c} {a}\n", encoding="ascii")
    assert commits_after(repo, a) == [b, c]


def test_a_planted_shallow_file_does_not_hide_a_commit(tmp_path):
    repo, a, b, c = three(tmp_path)
    (repo / ".git" / "shallow").write_text(c + "\n", encoding="ascii")
    assert commits_after(repo, a) == [b, c]


def test_a_real_shallow_clone_keeps_its_cut(tmp_path):
    repo, a, _, c = three(tmp_path)
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "clone", "-q", "--depth", "1", repo.as_uri(), str(clone)],
        check=True, capture_output=True, timeout=60)
    assert (clone / ".git" / "shallow").is_file()
    assert gitrepo._shallow_planted(clone, ()) is False
    assert gitrepo.git(clone, "rev-list", "HEAD").split() == [c]  # the cut is honoured: one commit, no error
    assert resolve_base(clone, a[:12], None).commit is None  # the missing base is still not found


# -- SV-CLI M1: change detection by change time ------------------------------------------------------------------------

def pin(repo, text=None):
    path = pinned_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(text or config(PASSES), encoding="utf-8")
    return path


@pytest.mark.skipif(os.name == "nt", reason="on Windows only mtime is read (unmeasured)")
def test_a_pin_with_its_modification_time_set_back_is_still_seen_as_changed(tmp_path):
    repo, _ = failing_base(tmp_path)
    path = pin(repo)
    os.utime(path, (1_500_000_000, 1_500_000_000))  # the agent's shell: touch -d
    _, gap = load_setting(repo, BaseInfo(None, None, ()), session_start="2020-01-01T00:00:00Z")
    assert gap.code == "pinned_changed" and gap.affects == ("every",)


def test_a_pin_older_than_the_session_is_only_pinned_used(tmp_path):
    repo, _ = failing_base(tmp_path)
    pin(repo)
    _, gap = load_setting(repo, BaseInfo(None, None, ()), session_start="2999-01-01T00:00:00Z")
    assert gap.code == "pinned_used" and gap.affects == ()


# -- SV-CLI M2: deep nesting ---

def test_deep_nesting_is_a_setting_error():
    with pytest.raises(SettingError, match="nests too deeply"):
        parse_setting(b"[" * 200_000)
    with pytest.raises(SettingError, match="nests too deeply"):
        parse_setting(b'{"schema": 1, "commands": ' + b"[" * 200_000)


def test_a_nested_pin_gives_invalid_setting_not_a_traceback(tmp_path):
    repo, _ = failing_base(tmp_path)
    pin(repo, "[" * 200_000)
    found, gap = load_setting(repo, BaseInfo(None, None, ()))
    assert found is None and gap.code == "invalid_setting" and "nests too deeply" in gap.text


def test_the_documented_shapes_still_parse():
    assert parse_setting(config(PASSES).encode()).commands[0].name == "test"


# -- SV-CLI M3: a file-system error is one line and exit 2 ---

def test_out_naming_a_file_is_one_line_and_exit_2(tmp_path, capsys):
    repo, start = failing_base(tmp_path)
    SessionWriter(tmp_path / "config", str(repo), SID).finish()
    target = tmp_path / "a-file"
    target.write_text("x", encoding="utf-8")
    code = main(["check", "--session", SID, "--repo", str(repo), "--base", start, "--out", str(target)])
    err = capsys.readouterr().err
    assert code == 2 and err.count("\n") == 1 and err.startswith("session-verdict: a file operation failed")
    assert "Traceback" not in err


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "getuid") and os.getuid() == 0), reason="root ignores modes")
def test_an_unwritable_report_folder_is_refused_before_the_rerun(tmp_path, capsys, monkeypatch):
    repo, start = failing_base(tmp_path)
    out = tmp_path / "ro"
    out.mkdir(mode=0o500)
    called = []
    monkeypatch.setattr(cli, "_repo_side", lambda *a, **k: called.append(1))
    SessionWriter(tmp_path / "config", str(repo), SID).finish()
    code = main(["check", "--session", SID, "--repo", str(repo), "--base", start, "--out", str(out)])
    assert code == 2 and not called and "could not write the report" in capsys.readouterr().err


def test_a_writable_folder_is_not_refused(tmp_path):
    repo, start = failing_base(tmp_path)
    assert checked(tmp_path, repo, "--base", start)[0] == "Not done"


# -- SV-CLI N1: a session sub-folder's access list is vetted on Windows (a mock: real Windows is unmeasured) ---------

@pytest.mark.skipif(os.name == "nt", reason="the mock opens a folder with os.open, which Windows cannot do")
def test_a_windows_subfolder_open_by_descriptor_has_its_access_list_vetted(tmp_path, monkeypatch):
    from session_verdict import fsops, winfs

    sub = tmp_path / "sub"
    sub.mkdir()
    seen = []
    monkeypatch.setattr(fsops, "owned_by_me", lambda target: True)
    fd = os.open(sub, os.O_RDONLY)
    try:
        for answer, refused in (("S-1-1-0 may write", True), (None, False)):
            monkeypatch.setattr(winfs, "writable_by_others", lambda f, a=answer: seen.append(f) or a, raising=False)
            with monkeypatch.context() as m:
                m.setattr(os, "name", "nt")
                if refused:
                    with pytest.raises(cli.UsageError, match="can be written by others"):
                        cli._vet(os.fstat(fd), sub, fd)
                else:
                    cli._vet(os.fstat(fd), sub, fd)
    finally:
        os.close(fd)
    assert len(seen) == 2


# -- SV-CLI N3: an unreadable .git is not "not a git repository" -------------------------------------------------------

@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "getuid") and os.getuid() == 0), reason="root ignores modes")
def test_an_unreadable_dot_git_is_named(tmp_path):
    repo, _ = failing_base(tmp_path)
    (repo / ".git").chmod(0)
    try:
        facts = gitrepo.repo_facts(repo)
    finally:
        (repo / ".git").chmod(0o755)
    assert not facts.is_repo and "could not read the .git entry" in facts.problems[0]


def test_a_folder_with_no_dot_git_keeps_the_old_text(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "not a git repository" in gitrepo.repo_facts(plain).problems[0]


# -- SV-DT M5 (mutant M11): a missing 40-hex recorded id must not be read through a branch of that name ---------------

def test_a_missing_recorded_id_is_not_read_through_a_branch_named_like_it(tmp_path):
    repo, start = failing_base(tmp_path)
    missing = "ab" * 20  # a full-length id that names no object
    run(repo, "branch", missing, "HEAD")  # a branch of that name, at the agent's commit
    rec = SimpleNamespace(head=missing, at=None, mtime=None, reflog_count=None, source="startup")
    assert "is not a commit in this repo" in gitrepo._recorded_base(repo, rec)
    rec.head = start  # the correct twin: the real id is accepted as itself
    used = gitrepo._recorded_base(repo, rec)
    assert isinstance(used, BaseInfo) and used.commit == start


# -- record-base --agent NAME (SV-PK I1) ---

def hook_payload(cwd):
    """A Claude-shaped SessionStart payload, as Codex and Droid send."""
    return {"session_id": SID, "hook_event_name": "SessionStart", "source": "startup", "cwd": str(cwd)}


def test_agent_arg_reads_both_spellings_and_nothing_else():
    from session_verdict.basefile import agent_arg
    assert agent_arg(["--agent", "codex_cli"]) == "codex_cli"
    assert agent_arg(["--agent=factory_droid"]) == "factory_droid"
    assert agent_arg([]) is None and agent_arg(["--other", "x"]) is None
    assert agent_arg(["--agent"]) == ""


def test_a_named_agent_replaces_the_guess_and_no_name_changes_nothing(tmp_path):
    from session_verdict import basefile
    repo, _ = failing_base(tmp_path)
    payload = hook_payload(repo)
    assert basefile._hook(payload)["agent"] == "claude_code"  # no --agent: unchanged
    assert basefile._hook(payload, "codex_cli")["agent"] == "codex_cli"
    assert basefile._hook(payload, "factory_droid")["agent"] == "factory_droid"
    assert basefile._hook(payload, "claude_code")["agent"] == "claude_code"
    assert basefile._hook(payload, "not_an_agent") is None and basefile._hook(payload, "") is None
    bad = {**payload, "hook_event_name": "Stop"}
    assert basefile._hook(bad, "codex_cli") is None  # the payload is still checked


def test_record_base_with_agent_writes_the_named_agent(tmp_path):
    import io

    from session_verdict import basefile
    repo, _ = failing_base(tmp_path)
    data = json.dumps(hook_payload(repo)).encode()
    for args, want in ((["--agent", "codex_cli"], "codex_cli"), ([], "claude_code")):
        state = tmp_path / "state" / "session-verdict" / SID
        if state.exists():
            for f in state.iterdir():
                f.unlink()
        assert basefile.run(io.BytesIO(data), args) == 0
        # a Claude Code file has no agent key, byte for byte as it always was
        assert json.loads((state / "base.json").read_text(encoding="utf-8")).get("agent", "claude_code") == want


# -- security review of #91: M-a, M-b, M-c and a nit -----------------------------------------------------------------

def fixed_config() -> dict:
    env = gitrepo._env()
    return {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}


def test_the_fixed_config_turns_off_the_graft_hint_and_the_commit_graph():
    fixed = fixed_config()
    assert fixed["advice.graftFileDeprecated"] == "false" and fixed["core.commitGraph"] == "false"
    assert fixed["core.fsmonitor"] == "false"  # the earlier keys are still there


def test_a_git_error_names_its_cause_not_the_graft_hint(tmp_path):
    repo, _, _, c = three(tmp_path)
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "grafts").write_text(f"{c} {c}\n", encoding="ascii")
    with pytest.raises(gitrepo.GitError) as err:
        gitrepo.git(repo, "cat-file", "-p", "cd" * 20)
    assert "graft" not in str(err.value).lower()


@pytest.mark.parametrize("suffix", ["^{commit}", "^0", "~0"])
def test_a_peeled_hex_is_read_from_objects_only(tmp_path, suffix):
    repo, start = failing_base(tmp_path)
    plain = resolve_base(repo, start[:12] + suffix, None)
    assert (plain.commit, plain.independent, plain.problems) == (start, True, ())  # the correct twin
    assert resolve_base(repo, start + suffix, None).independent
    run(repo, "branch", start[:12], "HEAD")  # the agent's shell
    shadowed = resolve_base(repo, start[:12] + suffix, None)
    assert shadowed.commit is None and not shadowed.independent and "also the name of the ref" in shadowed.problems[0]
    assert resolve_base(repo, start + suffix, None).commit == start


def test_a_name_with_a_suffix_that_is_not_hex_keeps_the_ref_path(tmp_path):
    repo, start = failing_base(tmp_path)
    run(repo, "branch", "keep", start)
    got = resolve_base(repo, "keep^0", None)
    assert got.commit == start and not got.independent


def test_the_unread_gap_says_its_scope_once(tmp_path, monkeypatch):
    repo, start = failing_base(tmp_path)
    write(repo, {f"data{i}.txt": "row\n" * 100 for i in range(4)})
    monkeypatch.setitem(gitrepo._LIMITS, "max_untracked_total_bytes", 500)
    _, report, _ = checked(tmp_path, repo, "--base", start)
    line = next(ln for ln in report.splitlines() if "without being read" in ln)
    assert line.count("Affects: no final claim") == 1
