"""SV-REAL-2 (R1): the re-run copy is made in a repo whose own config sets a hooks folder, and no hook of it runs.

git 2.45.1 and later refuse `git clone` of such a repo ("active core.hooksPath found in the local repository config"),
which is every repo that carries git hooks of its own. The copy is made by an empty repo and a fetch instead.
"""
import os
import stat
import subprocess
import sys
import warnings
from pathlib import Path

from gitfix import commit_all, make_repo, run, write

from session_verdict.rerun import prepare_copy, rerun_all
from session_verdict.setting import Setting, Step

WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable
HOOKS = ("pre-commit", "post-checkout", "post-merge", "reference-transaction", "pre-push", "post-rewrite", "pre-auto-gc")


def repo_with_hooks_folder(tmp_path):
    """A repo whose local config names its own hooks folder, holding hooks that would each leave a marker file."""
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    marker = tmp_path / "marker.txt"
    folder = repo / "githooks"
    folder.mkdir()
    for name in HOOKS:
        hook = folder / name
        hook.write_text(f"#!/bin/sh\necho {name} >> '{marker.as_posix()}'\n", newline="\n")
        hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
    run(repo, "config", "core.hooksPath", "githooks")
    return repo, marker


def test_the_re_run_runs_in_a_repo_whose_config_sets_a_hooks_folder_and_no_hook_runs(tmp_path):
    repo, marker = repo_with_hooks_folder(tmp_path)
    marker.unlink(missing_ok=True)
    results, info = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert info is not None
    assert [r.outcome for r in results] == ["pass"]
    assert not marker.exists()


def test_the_copy_of_such_a_repo_has_its_own_empty_hooks_folder_and_no_tie_to_the_repo(tmp_path):
    repo, marker = repo_with_hooks_folder(tmp_path)
    write(repo, {"b.txt": "b\n"})
    commit_all(repo, "second", "2026-12-01T09:30:00Z")
    run(repo, "tag", "v1")
    marker.unlink(missing_ok=True)  # the fixture's own git commands ran the repo's hooks
    dest = tmp_path / "copy"
    info = prepare_copy(repo, dest)
    assert (dest / "b.txt").exists() and info.head == run(repo, "rev-parse", "HEAD").strip()
    config = (dest / ".git" / "config").read_text()
    folder = Path(config.split("hookspath = ")[1].splitlines()[0])
    assert folder.is_dir() and list(folder.iterdir()) == [] and folder != repo / "githooks"
    assert "githooks" not in config and str(repo) not in config
    assert not os.path.lexists(dest / ".git" / "FETCH_HEAD") and not (dest / ".git" / "logs").exists()
    assert run(dest, "remote").strip() == ""
    assert run(dest, "tag").split() == ["v1"]  # the real repo's tags and branches are in the copy
    assert not marker.exists()


def test_the_fixture_is_one_that_a_plain_clone_is_refused_on_new_git(tmp_path):
    """Proves the fixture reproduces R1: on git 2.45.1 or newer a plain clone of it is refused, and the git version
    the run used is printed in the warnings summary so a CI log shows whether this ran on such a git."""
    repo, _ = repo_with_hooks_folder(tmp_path)
    version = run(tmp_path, "--version").strip()
    numbers = tuple(int(n) for n in version.split()[2].split(".")[:3] if n.isdigit())
    warnings.warn(f"R1 evidence: {version} on {sys.platform}", stacklevel=1)
    done = subprocess.run(["git", "clone", "-q", "--no-local", "--no-checkout", "--", str(repo), str(tmp_path / "plain")],
                          capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, check=False)
    if numbers >= (2, 45, 1):
        assert done.returncode != 0 and "hookspath" in done.stderr.lower()
    else:
        assert done.returncode == 0  # older git has no such refusal


def test_a_commit_made_on_another_branch_is_in_the_copy(tmp_path):
    repo, marker = repo_with_hooks_folder(tmp_path)
    run(repo, "switch", "-q", "-c", "other")
    write(repo, {"c.txt": "c\n"})
    other = commit_all(repo, "other", "2026-12-01T09:30:00Z")
    run(repo, "switch", "-q", "main")
    marker.unlink(missing_ok=True)
    dest = tmp_path / "copy"
    info = prepare_copy(repo, dest, other)
    assert info.head == other and (dest / "c.txt").exists()
    assert not marker.exists()
