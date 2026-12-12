"""Review R9b point 4: git is run by one absolute path under a filtered PATH, and no signature program is started."""
import os
import subprocess

import pytest
from gitfix import _env as fixture_env
from gitfix import make_repo, run
from test_review_b_base import isolated  # noqa: F401

from session_verdict import gitrepo
from session_verdict.gitrepo import UnsafeRepoConfig, git, require_git

T1 = "2026-12-01T09:00:00Z"


def shim(path, marker):
    """Write an executable script at path that records its run in marker and fails."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.mark.parametrize("entry,where", [(".", "git"), ("", "git"), ("bin", "bin/git"), ("./bin", "bin/git")])
def test_a_git_file_in_the_repo_is_never_run_through_a_relative_path_entry(tmp_path, monkeypatch, entry, where):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    marker = tmp_path / "ran"
    shim(repo / where, marker)
    monkeypatch.setenv("PATH", entry + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(gitrepo, "_GIT_VERSION", [])
    require_git()
    assert git(repo, "rev-parse", "--is-inside-work-tree").strip() == "true"
    assert not marker.exists()


def test_the_git_process_is_started_by_an_absolute_path_under_a_filtered_path(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=T1)
    seen = []
    real = gitrepo._run

    def spy(argv, cwd, env):
        seen.append((argv[0], env["PATH"]))
        return real(argv, cwd, env)

    monkeypatch.setattr(gitrepo, "_run", spy)
    monkeypatch.setenv("PATH", f".{os.pathsep}{os.pathsep}bin{os.pathsep}{os.environ['PATH']}")
    git(repo, "status")
    exe, path = seen[0]
    assert os.path.isabs(exe) and os.path.splitext(os.path.basename(exe))[0].lower() == "git"  # git.EXE on Windows
    assert path and all(os.path.isabs(p) for p in path.split(os.pathsep))


def test_the_filter_is_the_one_rerun_uses():
    assert gitrepo.absolute_path() == os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep) if os.path.isabs(p))


def signed_repo(tmp_path):
    """A repo whose only commit carries a gpgsig header (no real key), so `log --show-signature` would start gpg."""
    repo = tmp_path / "repo"
    first = make_repo(repo, {"a.txt": "a\n"}, when=T1)
    raw = run(repo, "cat-file", "commit", first)
    head, _, body = raw.partition("\n\n")
    sig = "gpgsig -----BEGIN PGP SIGNATURE-----\n \n abcdef\n -----END PGP SIGNATURE-----"
    forged = f"{head}\n{sig}\n\n{body}"
    made = subprocess.run(["git", "hash-object", "-t", "commit", "-w", "--stdin"], cwd=repo, input=forged.encode("utf-8"),
                          capture_output=True, check=True, env=fixture_env(None)).stdout.decode("utf-8").strip()
    run(repo, "update-ref", "refs/heads/main", made)
    return repo


@pytest.mark.parametrize("planted", ["before", "after"])
@pytest.mark.parametrize("key", ["log.showSignature", "gpg.program", "gpg.ssh.program", "gpg.x509.program"])
@pytest.mark.parametrize("command", [("log", "-1"), ("show", "-s", "HEAD")])
def test_a_signed_commit_never_starts_a_signature_program(tmp_path, monkeypatch, planted, key, command):
    repo = signed_repo(tmp_path)
    marker = tmp_path / "ran"
    bindir = tmp_path / "abs-bin"
    shim(bindir / "gpg", marker)
    shim(bindir / "ssh-keygen", marker)
    shim(bindir / "gpgsm", marker)
    program = tmp_path / "program"
    shim(program, marker)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ["PATH"])
    if planted == "after":
        git(repo, "status")
    value = "true" if key == "log.showSignature" else str(program)
    with open(repo / ".git" / "config", "a", encoding="utf-8") as f:
        f.write(f'[{key.split(".")[0]}{"" if key.count(".") == 1 else " " + chr(34) + key.split(".")[1] + chr(34)}]'
                f"\n\t{key.rsplit('.', 1)[1]} = {value}\n")
    try:
        git(repo, *command, check=False)
    except UnsafeRepoConfig:
        pass
    assert not marker.exists()
