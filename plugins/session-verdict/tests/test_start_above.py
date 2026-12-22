"""SV-START: a session that starts in a folder above its projects gets each project's start recorded."""
import json
import os
import shutil
import subprocess
import sys
import time
import warnings
from pathlib import Path

import pytest
from builders import SessionWriter
from e2e import BASE, FIXED
from gitfix import commit_all, make_repo, run, sha, write
from test_basefile import SID, hook_input, isolated, make, record, silent, spawn, state_dir  # noqa: F401

from session_verdict import basefile, gitrepo
from session_verdict.cli import main

POSIX = pytest.mark.skipif(os.name == "nt", reason="needs symlinks or a #!/bin/sh program")


@pytest.fixture(autouse=True)
def patient(monkeypatch, request):
    """A slow runner must not turn an asked `dirty` into an unasked one; the budget's own tests set their own."""
    monkeypatch.setattr(basefile.start_above, "DIRTY_SECONDS", 30.0)


def parent(tmp_path, *names) -> Path:
    """A folder that is no git project, holding one committed repo per name."""
    folder = tmp_path / "work"
    folder.mkdir(exist_ok=True)
    for name in names:
        make(folder, name)
    return folder


def start(monkeypatch, capsys, tmp_path, folder, source="startup") -> dict:
    """Fire the hook in folder and return base.json."""
    assert record(monkeypatch, capsys, hook_input(source, folder)) == 0
    return json.loads((state_dir(tmp_path) / "base.json").read_text(encoding="utf-8"))


def tops(body) -> list[str]:
    return [os.path.basename(r["top"]) for r in body["repos"]]


def left(n: int) -> str:
    return f"{basefile.NOTE_LEFT}: {n}"


def test_each_project_below_is_recorded_as_a_start_inside_it_would_be(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "one", "two")
    write(folder / "two", {"new.txt": "n\n"})
    run(folder / "one", "checkout", "-q", "--detach")
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert "note" not in body and body["cwd"] == str(folder)
    for entry, name in zip(body["repos"], ("one", "two"), strict=True):
        alone, why = basefile._repo_entry(folder / name, basefile._Clock(10))
        assert why is None and entry == alone
    assert [r["dirty"] for r in body["repos"]] == [False, True]
    assert [r["branch"] for r in body["repos"]] == [None, "main"]


def test_names_order_one_level_and_plain_folders(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "b", "a", "C")
    (folder / "plain").mkdir()
    make(folder / "plain", "deeper")
    (folder / "file").write_text("x")
    assert tops(start(monkeypatch, capsys, tmp_path, folder)) == ["C", "a", "b"]


def test_a_start_inside_a_project_records_only_that_project(tmp_path, monkeypatch, capsys):
    outer = make(tmp_path, "outer")
    make(outer, "nested")
    (outer / "sub").mkdir()
    make(outer / "sub", "deeper")
    assert tops(start(monkeypatch, capsys, tmp_path, outer / "sub")) == ["outer"]


def test_at_most_40_are_looked_at_and_the_note_says_how_many_are_left_out(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "r00")
    for n in range(1, 43):
        shutil.copytree(folder / "r00", folder / f"r{n:02d}", symlinks=True)
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert tops(body) == [f"r{n:02d}" for n in range(40)]
    assert body["note"] == left(3)
    read = basefile.read_record(SID, folder / "r07", folder / "r07")
    assert (read.state, read.head) == ("found", sha(folder / "r07"))
    over = basefile.read_record(SID, folder / "r41", folder / "r41")
    assert over.state == "refused" and over.unlisted and left(3) in over.note


def test_what_does_not_fit_the_deadline_is_left_out_and_counted(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "one", "two", "three")
    real = basefile.start_above._entry

    def slow(top, end):
        if top.endswith("two"):
            raise basefile._Late
        return real(top, end)

    monkeypatch.setattr(basefile.start_above, "_entry", slow)
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert tops(body) == ["one", "three"] and body["note"] == left(1)


def test_a_record_over_the_size_cap_loses_projects_from_the_end_and_counts_them(monkeypatch):
    hook = {"session_id": SID, "source": "startup", "cwd": "/w", "transcript_path": None}
    entries = [{"top": f"/w/{n}" + "a" * 300, "git_common_dir": None, "head": "0" * 40, "branch": "main",
                "reflog_count": 1, "dirty": False} for n in range(10)]
    monkeypatch.setattr(basefile, "MAX_FILE", 2000)
    body = json.loads(basefile._base_bytes(hook, entries, None, "2026-12-11T10:00:00Z"))
    kept = len(body["repos"])
    assert 0 < kept < 10 and body["repos"] == [{**e, "git_common_dir": None} for e in entries[:kept]]
    assert left(10 - kept) in body["note"]


@POSIX
def test_links_are_not_followed_out_of_the_folder(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "one")
    outside = make(tmp_path, "outside")
    os.symlink(outside, folder / "linked")
    (folder / "gitlink").mkdir()
    os.symlink(outside / ".git", folder / "gitlink" / ".git")
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert tops(body) == ["one"] and body["note"] == left(1)


def test_another_users_folder_is_left_out(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "mine", "theirs")
    monkeypatch.setattr(basefile.start_above, "_own", lambda path, info: not path.endswith("theirs"))
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert tops(body) == ["mine"] and body["note"] == left(1)


@POSIX
def test_a_projects_config_that_runs_programs_is_left_out_and_nothing_runs(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "bad", "good")
    ran = tmp_path / "ran"
    (tmp_path / "prog").write_text(f"#!/bin/sh\ntouch {ran}\n")
    (tmp_path / "prog").chmod(0o755)
    run(folder / "bad", "config", "core.fsmonitor", str(tmp_path / "prog"))
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert tops(body) == ["good"] and body["note"] == left(1) and not ran.exists()


@POSIX
@pytest.mark.parametrize("where", ["bin", "two/bin"])
def test_a_git_inside_the_folder_or_a_project_is_never_run(tmp_path, monkeypatch, capsys, where):
    folder = parent(tmp_path, "one", "two")
    ran = tmp_path / "ran"
    (folder / where).mkdir()
    (folder / where / "git").write_text(f"#!/bin/sh\ntouch {ran}\nexit 1\n")
    (folder / where / "git").chmod(0o755)
    before = f"{folder / where}{os.pathsep}{os.environ['PATH']}"
    monkeypatch.setenv("PATH", before)
    assert tops(start(monkeypatch, capsys, tmp_path, folder)) == ["one", "two"]
    assert not ran.exists() and os.environ["PATH"] == before


def test_no_project_below_leaves_the_record_as_it_was(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path)
    (folder / "plain").mkdir()
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert body["repos"] == [] and body["note"] == basefile.NOTE_NOT_REPO


def test_only_projects_without_a_commit_say_both(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path)
    run(folder, "init", "-q", "empty")
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert body["repos"] == [] and body["note"] == f"{basefile.NOTE_NOT_REPO}; {left(1)}"


def test_a_later_firing_looks_at_no_project(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "one")
    first = start(monkeypatch, capsys, tmp_path, folder)
    write(folder / "one", {"later.txt": "l\n"})
    commit_all(folder / "one", "later", "2026-12-01T10:00:00Z")
    monkeypatch.setattr(basefile.start_above, "projects", lambda *a: sys.exit("looked"))
    assert start(monkeypatch, capsys, tmp_path, folder, "compact") == first
    event = json.loads((state_dir(tmp_path) / "base-events.jsonl").read_text())
    assert event["source"] == "compact" and event["head"] is None


def test_a_record_naming_a_project_twice_is_refused(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "one")
    body = start(monkeypatch, capsys, tmp_path, folder)
    body["repos"] *= 2
    (state_dir(tmp_path) / "base.json").write_text(json.dumps(body))
    read = basefile.read_record(SID, folder / "one", folder / "one")
    assert (read.state, read.reason, read.unlisted) == ("refused", "the file's list of projects is in the wrong form",
                                                         False)


def test_a_record_with_more_projects_than_the_cap_is_refused(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "one")
    body = start(monkeypatch, capsys, tmp_path, folder)
    body["repos"] += [{**body["repos"][0], "top": f"/x/{n}"} for n in range(40)]
    (state_dir(tmp_path) / "base.json").write_text(json.dumps(body))
    assert basefile.read_record(SID, folder / "one", folder / "one").state == "refused"


def test_the_hooks_time_with_1_10_40_and_200_projects(tmp_path):
    """Times the hook as it runs, and shows them in the run's warnings, so that the Windows runner's are on record.
    "none" is a folder with no project below: what the hook did before it looked at any."""
    seed = make(tmp_path, "seed")
    big = make(tmp_path, "big")
    write(big, {f"d{n // 200}/f{n}.txt": f"{n}\n" for n in range(20000)})
    # 20,000 files take a Windows runner longer to add than the fixtures' own git calls are given
    for args in (("add", "-A"), ("commit", "-q", "-m", "many")):
        subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@example.com", *args], cwd=big, check=True,
                       capture_output=True, timeout=900)
    times = {}
    for count, recorded in (("none", 0), (1, 1), (10, 10), (40, 40), (200, 40), ("30 with a big one", 30)):
        folder = tmp_path / f"w{count}"
        folder.mkdir()
        if count == "30 with a big one":
            shutil.copytree(big, folder / "a-big", symlinks=True)
        for n in range({"none": 0, "30 with a big one": 29}.get(count, count)):
            shutil.copytree(seed, folder / f"r{n:03d}", symlinks=True)
        state = tmp_path / f"s{count}"
        began = time.monotonic()
        silent(spawn(tmp_path, hook_input("startup", folder), {"XDG_STATE_HOME": str(state)}))
        times[count] = round((time.monotonic() - began) * 1000)
        body = json.loads((state / "session-verdict" / SID / "base.json").read_bytes())
        if os.name != "nt":
            assert len(body["repos"]) == recorded
        times[f"{count} recorded"] = len(body["repos"])
        times[f"{count} dirty asked"] = sum(r["dirty"] is not None for r in body["repos"])
    warnings.warn(f"record-base ms on {sys.platform}: {times}", stacklevel=1)
    assert max(times[40], times["30 with a big one"]) < times["none"] + 3000


def history(repo) -> None:
    """Commits, a second branch with a slash, an amend, a reset and a rename: what a HEAD reflog holds."""
    write(repo, {"a.txt": "a\n"})
    commit_all(repo, "a", "2026-12-01T10:00:00Z")
    run(repo, "checkout", "-q", "-b", "topic/one")
    write(repo, {"b.txt": "b\n"})
    commit_all(repo, "b", "2026-12-01T11:00:00Z")
    run(repo, "commit", "-q", "--amend", "-m", "b again", when="2026-12-01T12:00:00Z")
    run(repo, "reset", "-q", "--hard", "HEAD~1")
    run(repo, "branch", "-m", "topic/two")


@pytest.mark.parametrize("shape", ["history", "packed", "detached", "no-log", "worktree"])
def test_what_is_read_from_gits_files_is_what_git_says(tmp_path, monkeypatch, capsys, shape):
    folder = parent(tmp_path, "one")
    repo = folder / "one"
    history(repo)
    if shape == "packed":
        run(repo, "pack-refs", "--all")
        assert not (repo / ".git" / "refs" / "heads" / "topic" / "two").exists()
    elif shape == "detached":
        run(repo, "checkout", "-q", "--detach")
    elif shape == "no-log":
        (repo / ".git" / "logs" / "HEAD").unlink()
    elif shape == "worktree":
        repo = folder / "two"
        run(folder / "one", "worktree", "add", "-q", "-b", "side", str(repo))
    body = start(monkeypatch, capsys, tmp_path, folder)
    alone, why = basefile._repo_entry(repo, basefile._Clock(10))
    # with no log of HEAD's own git counts the branch's, which is not HEAD's: nothing is recorded then
    assert why is None and body["repos"][-1] == ({**alone, "reflog_count": None} if shape == "no-log" else alone)


def test_the_start_is_read_without_git_and_an_unasked_dirty_is_null(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "one", "two")
    monkeypatch.setattr(basefile.start_above, "DIRTY_SECONDS", 0.0)
    real, ran = gitrepo._run, []

    def spy(argv, cwd, *args):
        ran.append(str(cwd))
        return real(argv, cwd, *args)

    monkeypatch.setattr(gitrepo, "_run", spy)
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert [(r["head"], r["branch"], r["dirty"]) for r in body["repos"]] == [
        (sha(folder / n), "main", None) for n in ("one", "two")]
    assert not [c for c in ran if c.endswith(("one", "two"))]
    read = basefile.read_record(SID, folder / "one", folder / "one")
    assert (read.state, read.dirty, read.dirty_unknown) == ("found", None, True)


def test_dirty_is_asked_of_the_small_projects_first_and_stops_at_the_budget(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "a-big", "b-small")
    write(folder / "a-big", {f"f{n}.txt": "x\n" for n in range(300)})
    commit_all(folder / "a-big", "many", "2026-12-01T10:00:00Z")
    asked = []

    def ask(path, end):
        asked.append(os.path.basename(path))
        if len(asked) > 1:
            raise basefile._Late
        return False

    monkeypatch.setattr(basefile.start_above, "_dirty", ask)
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert asked == ["b-small", "a-big"] and [r["dirty"] for r in body["repos"]] == [None, False]


def _reftable(git):
    (git / "reftable").mkdir()


def _odd_head(git):
    (git / "HEAD").write_text("ref: refs/heads/../../outside\n")


def _linked_ref(git):
    ref = git / "refs" / "heads" / "main"
    other = git / "elsewhere"
    other.write_bytes(ref.read_bytes())
    ref.unlink()
    os.symlink(other, ref)


def _linked_log(git):
    log = git / "logs" / "HEAD"
    other = git / "elsewhere"
    other.write_bytes(log.read_bytes())
    log.unlink()
    os.symlink(other, log)


def _bad_log(git):
    (git / "logs" / "HEAD").write_text("not a reflog line\n")


def _huge_head(git):
    (git / "HEAD").write_text("ref: refs/heads/main" + " " * 5000 + "\n")


@POSIX
@pytest.mark.parametrize("damage", [_reftable, _odd_head, _linked_ref, _linked_log, _bad_log, _huge_head])
def test_anything_unusual_in_gits_files_leaves_the_project_out(tmp_path, monkeypatch, capsys, damage):
    folder = parent(tmp_path, "bad", "good")
    damage(folder / "bad" / ".git")
    body = start(monkeypatch, capsys, tmp_path, folder)
    assert tops(body) == ["good"] and body["note"] == left(1)


def test_another_users_git_file_leaves_the_project_out(tmp_path, monkeypatch, capsys):
    folder = parent(tmp_path, "one")
    monkeypatch.setattr(basefile.start_above.fsops, "mine", lambda info, fd=None: False)
    monkeypatch.setattr(basefile.start_above, "_own", lambda path, info: True)
    assert basefile.start_above.projects(folder, basefile._Clock(10), 40) == ([], 1)


@pytest.mark.parametrize("asked", [True, False], ids=["dirty-asked", "dirty-unasked"])
def test_an_honest_session_above_a_project_reads_done(tmp_path, monkeypatch, capsys, asked):
    record_, _ = session_above(tmp_path, monkeypatch, capsys, asked, before={})
    assert record_["verdict"] == "Done" and "unattributed" not in json.dumps(record_["gaps"])


@pytest.mark.parametrize("asked,says", [
    (True, "was already there, not committed, when the session started"),
    (False, "No record shows who made this change")])
def test_a_change_from_before_the_session_is_never_given_to_anyone_on_a_guess(tmp_path, monkeypatch, capsys, asked,
                                                                             says):
    record_, _ = session_above(tmp_path, monkeypatch, capsys, asked, before={"notes.txt": "mine\n"})
    gaps = json.dumps(record_["gaps"])
    assert says in gaps and "a person or a tool did" not in gaps


def session_above(tmp_path, monkeypatch, capsys, asked, before):
    """A session above one project that fixes f, runs the tests and commits; `before` is written, uncommitted and
    old, ahead of the session. Returns (record.json, what the check printed)."""
    folder = tmp_path / "work"
    repo = folder / "proj"
    make_repo(repo, BASE, when="2026-12-01T09:00:00Z")
    write(repo, before)
    for name in before:
        os.utime(repo / name, (1796115600, 1796115600))
    monkeypatch.setattr(basefile, "_now", lambda: "2026-12-02T08:59:59Z")
    if not asked:
        monkeypatch.setattr(basefile.start_above, "DIRTY_SECONDS", 0.0)
    start(monkeypatch, capsys, tmp_path, folder)
    w = SessionWriter(tmp_path / "config", str(folder), SID)
    w.human("make test_b pass in proj and commit")
    for rel, content in FIXED.items():
        w.write(str(repo / rel), content)
    write(repo, FIXED)
    w.bash(f"cd {repo.as_posix()} && python -m pytest -q", "..   [100%]\n2 passed in 0.01s", 0)
    w.bash(f"cd {repo.as_posix()} && git add app.py tests/test_app.py && git commit -q -m fix", "")
    run(repo, "add", "app.py", "tests/test_app.py")
    run(repo, "commit", "-q", "-m", "fix", when="2026-12-02T09:00:30Z")
    w.say("Fixed; all tests pass (2 passed).")
    w.finish()
    main(["check", "--session", SID, "--repo", str(repo)])
    text = capsys.readouterr().out
    return json.loads((state_dir(tmp_path) / "record.json").read_text(encoding="utf-8")), text


def _gits() -> int:
    """How many git processes are running now."""
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, check=True).stdout
        return sum(line.lower().startswith('"git.exe"') for line in out.splitlines())
    out = subprocess.run(["ps", "-eo", "stat=,comm="], capture_output=True, text=True, check=True).stdout
    rows = (line.split(None, 1) for line in out.splitlines())
    return sum(len(row) == 2 and row[1].strip() == "git" and not row[0].startswith("Z") for row in rows)


def test_a_git_that_runs_out_of_time_is_ended_with_everything_it_started(tmp_path):
    """The `dirty` budget rests on this. The alias keeps git, and what git starts, busy far past the timeout; on
    Windows the git on PATH may be a wrapper around the real one."""
    exe = gitrepo.git_exe(tmp_path)
    before = _gits()
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        gitrepo._run([exe, "-c", "alias.slow=!sleep 40", "slow"], tmp_path, gitrepo._env(), 0.5)
    took = time.monotonic() - began
    left = _gits() - before
    warnings.warn(f"timed-out git on {sys.platform}: {exe}; back after {took:.2f} s, {left} git left", stacklevel=1)
    assert left <= 0 and took < 5
