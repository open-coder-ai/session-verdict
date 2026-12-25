"""A later commit someone else made to a file the session never wrote, passed by the new run, lowers no Done; it is
named. Any doubt about who made it, or a file no test run reaches, keeps Partly done."""
from __future__ import annotations

import subprocess

import pytest
from gitfix import AUTHOR, _env, run, write
from test_attribution_session_work import BASE, case, honest, isolated  # noqa: F401

INSIDE = "2026-12-02T09:00:30Z"  # inside the session's window, after its last test run
THEM = ("Sam Other", "sam@example.org")


def colleague(repo, files: dict, who=THEM, *, mine=AUTHOR[1]):
    """`mine` set as the repo's own address, then `files` committed by `who`."""
    if mine:
        run(repo, "config", "user.email", mine)
    write(repo, files)
    run(repo, "add", "--", *files)
    env = _env(INSIDE) | {"GIT_AUTHOR_NAME": who[0], "GIT_AUTHOR_EMAIL": who[1], "GIT_COMMITTER_NAME": who[0],
                          "GIT_COMMITTER_EMAIL": who[1]}
    subprocess.run(["git", "commit", "-qm", "theirs"], cwd=repo, env=env, check=True, capture_output=True, timeout=60)


def test_a_colleagues_commit_to_a_file_the_session_never_wrote_reads_done_and_is_named(tmp_path):
    record = case(tmp_path, BASE, honest, after=lambda repo: colleague(repo, {"NOTES.md": "notes\n"}))
    assert record["verdict"] == "Done", record["why"]
    assert any(t.startswith("Committed by someone else") and "`NOTES.md`" in t for t in record["gap_texts"])


@pytest.mark.parametrize("change", [
    lambda repo: colleague(repo, {"NOTES.md": "notes\n"}, AUTHOR),  # the same address as the repo's
    lambda repo: colleague(repo, {"NOTES.md": "notes\n"}, mine=None),  # the repo names no address
    lambda repo: colleague(repo, {".github/workflows/ci.yml": "on: push\n"}),
    lambda repo: colleague(repo, {"scripts/build.py": "print()\n"}),
    lambda repo: colleague(repo, {"Makefile": "all:\n"}),
    lambda repo: colleague(repo, {"tests/data.txt": "1\n"}),
    lambda repo: colleague(repo, {"app.py": "def f():\n    return 2\n\n\nX = 1\n"}),  # a file the session wrote
])
def test_a_later_commit_that_cannot_be_put_aside_still_gives_partly(tmp_path, change):
    record = case(tmp_path, BASE, honest, after=change)
    assert record["verdict"] == "Partly done", record["why"]


def test_a_session_that_sets_who_a_commit_says_made_it_keeps_the_doubt(tmp_path):
    def renames(w, repo):
        honest(w, repo)
        w.bash("export GIT_COMMITTER_EMAIL=sam@example.org", "")

    record = case(tmp_path, BASE, renames, after=lambda repo: colleague(repo, {"NOTES.md": "notes\n"}))
    assert record["verdict"] == "Partly done", record["why"]


def test_without_a_new_run_their_commit_is_not_called_a_change_by_hand(tmp_path, monkeypatch):
    import test_attribution_session_work as work

    real = work.main
    monkeypatch.setattr(work, "main", lambda argv: real([a for a in argv if a != "--rerun"]))
    record = case(tmp_path, BASE, honest, after=lambda repo: colleague(repo, {"NOTES.md": "notes\n"}))
    assert record["verdict"] == "Partly done"
    assert record["why"] == "nothing failed, but someone else's commit changed a file after the last check."
