"""SV-START: a session that starts in a folder above its projects gets each project's start recorded."""
import json
import os
import shutil
import sys
import time
import warnings
from pathlib import Path

import pytest
from gitfix import commit_all, run, sha, write
from test_basefile import SID, hook_input, isolated, make, record, silent, spawn, state_dir  # noqa: F401

from session_verdict import basefile

POSIX = pytest.mark.skipif(os.name == "nt", reason="needs symlinks or a #!/bin/sh program")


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

    def slow(top, clock):
        if top.endswith("two"):
            raise basefile._Late
        return real(top, clock)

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
    times = {}
    for count, recorded in (("none", 0), (1, 1), (10, 10), (40, 40), (200, 40)):
        folder = tmp_path / f"w{count}"
        folder.mkdir()
        for n in range(0 if count == "none" else count):
            shutil.copytree(seed, folder / f"r{n:03d}", symlinks=True)
        state = tmp_path / f"s{count}"
        began = time.monotonic()
        silent(spawn(tmp_path, hook_input("startup", folder), {"XDG_STATE_HOME": str(state)}))
        times[count] = round((time.monotonic() - began) * 1000)
        body = json.loads((state / "session-verdict" / SID / "base.json").read_bytes())
        if os.name != "nt":
            assert len(body["repos"]) == recorded
        times[f"{count} recorded"] = len(body["repos"])
    warnings.warn(f"record-base ms on {sys.platform}: {times}", stacklevel=1)
    assert times[40] < basefile.SECONDS * 1000 + 5000
