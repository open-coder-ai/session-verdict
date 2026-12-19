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

from session_verdict import gitrepo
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


def test_which_clone_forms_this_git_refuses_for_a_repo_with_a_hooks_folder(tmp_path):
    """Evidence for R1, not a pin: each way the copy could have been cloned, run on the git of this machine, and what
    git answered. The git version and the answers are printed in the warnings summary so a CI log shows them."""
    repo, _ = repo_with_hooks_folder(tmp_path)
    version = run(tmp_path, "--version").strip()
    plain = ["git", "-c", "protocol.file.allow=always", "clone", "-q", "--no-local", "--no-checkout", "--template="]
    forms = {
        "plain": plain + ["--", str(repo), str(tmp_path / "d1")],
        "with a config on the copy": plain + ["--config", f"core.hooksPath={tmp_path / 'empty'}", "--", str(repo),
                                              str(tmp_path / "d2")],
    }
    answers = {}
    for name, argv in forms.items():
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, check=False,
                              cwd=repo)
        answers[name] = (done.returncode, done.stderr.strip().splitlines()[:1])
    # the old copy call: the fixed config for every git process, then the clone with its own hooks folder
    old = gitrepo._git(repo, ("clone", "-q", "--no-local", "--no-checkout", "--template=", "--config",
                              f"core.hooksPath={tmp_path / 'd3' / '.git' / 'x'}", "--", str(repo), str(tmp_path / "d3")),
                       False, True, (tmp_path / "d3",))
    answers["the old copy call"] = (old.returncode, old.stderr.decode(errors="replace").strip().splitlines()[:1])
    warnings.warn(f"R1 evidence: {version} on {sys.platform}: {answers}", stacklevel=1)


def test_a_template_folder_that_sets_a_hooks_folder_reaches_neither_the_copy_nor_the_re_run(tmp_path, monkeypatch):
    """git's clone protection fires when the new repo's own config gets a hooks folder, as an init.templateDir whose config
    sets one would do. The user's global config names such a template; the copy is made with no template at all."""
    repo, marker = repo_with_hooks_folder(tmp_path)
    marker.unlink(missing_ok=True)
    template = tmp_path / "template"
    (template / "hooks").mkdir(parents=True)
    (template / "githooks").mkdir()
    (template / "config").write_text(f"[core]\n\thooksPath = {(template / 'githooks').as_posix()}\n", newline="\n")
    for name in HOOKS:  # hooks of the template, in both its hooks folder and the folder its config names
        for folder in ("hooks", "githooks"):
            (template / folder / name).write_text(f"#!/bin/sh\necho template-{name} >> '{marker.as_posix()}'\n", newline="\n")
            (template / folder / name).chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(f"[init]\n\ttemplateDir = {template.as_posix()}\n", newline="\n")
    for name in ("HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL"):
        monkeypatch.setenv(name, str(home / ".gitconfig") if name == "GIT_CONFIG_GLOBAL" else str(home))
    dest = tmp_path / "copy"
    results, info = rerun_all(repo, Setting((), (Step("t", (PY, "-c", "pass"), 30),)))
    assert info is not None and [r.outcome for r in results] == ["pass"]
    prepare_copy(repo, dest)
    config = (dest / ".git" / "config").read_text()
    folder = Path(config.split("hookspath = ")[1].splitlines()[0])
    assert folder.is_dir() and list(folder.iterdir()) == [] and template.as_posix() not in config
    assert not list((dest / ".git" / "hooks").glob("*"))  # no template hook was copied in
    assert not marker.exists()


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
