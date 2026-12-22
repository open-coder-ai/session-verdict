"""Build small git repos for tests with a fixed author and clock, isolated from any user or system git config."""
from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

AUTHOR = ("Fixture Author", "fixture@example.invalid")


def _env(when: str | None) -> dict:
    """An environment with no inherited GIT_* variables, no global or system config, and fixed identity and dates."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME=AUTHOR[0],
        GIT_AUTHOR_EMAIL=AUTHOR[1],
        GIT_COMMITTER_NAME=AUTHOR[0],
        GIT_COMMITTER_EMAIL=AUTHOR[1],
        GIT_TERMINAL_PROMPT="0",
    )
    if when is not None:
        env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    return env


def run(path: Path, *args: str, when: str | None = None) -> str:
    """Run one fixture git command in path and return its stdout."""
    done = subprocess.run(
        ["git", *args], cwd=path, env=_env(when), stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=60, check=True,
    )
    return done.stdout


def fetched(path: Path, when: str, ref: str = "refs/remotes/origin/main") -> None:
    """Give a remote-tracking ref the reflog entry a fetch writes (a plain clone writes none for it)."""
    value = run(path, "rev-parse", ref).strip()
    away = run(path, "commit-tree", "-m", "elsewhere", f"{value}^{{tree}}", when=when).strip()
    for target in (away, value):  # an update to the value it already holds logs nothing, so leave and come back
        run(path, "update-ref", "--create-reflog", "-m", "fetch origin: fast-forward", ref, target, when=when)


def write(path: Path, files: dict[str, str]) -> None:
    """Write files (relative path to text) under path, creating folders."""
    for name, text in files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")  # a Windows text write would turn each \n into \r\n


def commit_all(path: Path, message: str, when: str) -> str:
    """Stage everything and commit it at the given time; return the commit id."""
    run(path, "add", "-A")
    run(path, "commit", "-q", "--allow-empty", "-m", message, when=when)
    return run(path, "rev-parse", "HEAD").strip()


def make_repo(path: Path, files: dict[str, str], *, when: str) -> str:
    """Create a repo on branch main holding files in one commit made at when; return the commit id."""
    path.mkdir(parents=True, exist_ok=True)
    run(path, "init", "-q", "-b", "main")
    write(path, files)
    return commit_all(path, "initial", when)


_TEMPLATES: dict[str, tuple[Path, str]] = {}  # (files, when) -> a repo make_repo built, and its commit


def copy_repo(path: Path, files: dict[str, str], *, when: str) -> str:
    """As make_repo, but each distinct (files, when) is built once per process and copied to path: the same commit and
    reflog, with no git process for the copy. The copied files are stamped now, as freshly written ones are."""
    key = json.dumps([files, when], sort_keys=True)
    if key not in _TEMPLATES:
        folder = Path(tempfile.mkdtemp(prefix="session-verdict-template-"))
        atexit.register(shutil.rmtree, folder, ignore_errors=True)
        _TEMPLATES[key] = (folder / "repo", make_repo(folder / "repo", files, when=when))
    template, commit = _TEMPLATES[key]
    shutil.copytree(template, path, copy_function=shutil.copyfile, symlinks=True)
    return commit


def sha(path: Path, ref: str = "main") -> str:
    """The full commit id a ref names now: the only kind of base a check re-runs on."""
    return run(path, "rev-parse", ref).strip()


def no_recovery(monkeypatch) -> None:
    """Make a base recovered from git history unavailable, to pin what a check does with no base at all."""
    from session_verdict import recover

    monkeypatch.setattr(recover, "recover", lambda top, timeline, started=None: recover.Recovered(None, None, "off"))
