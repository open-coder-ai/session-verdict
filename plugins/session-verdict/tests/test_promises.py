"""Promises the docs make about what leaves the machine and what is run, each held by a test that breaking it fails."""
import ast
import io
import json
import os
import socket
import sys

import pytest
from builders import SessionWriter
from gitfix import make_repo, run, sha, write

from session_verdict import basefile, cli, recorder, rerun, rerun_env, setting
from session_verdict.cli import main

SID = "5d0c8a11-0000-4000-8000-0000000000a1"
WHEN = "2026-12-01T09:00:00Z"
PASS = "3 passed in 0.10s"
TOKEN = "ghp_" + "a1B2" * 9
NETWORK_MODULES = {"socket", "ssl", "http", "urllib.request", "ftplib", "smtplib", "poplib", "imaplib", "nntplib",
                   "telnetlib", "xmlrpc", "webbrowser", "asyncio", "socketserver", "requests", "httpx", "urllib3"}


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def _repo(tmp_path):
    repo = tmp_path / "repo"
    setting = {"schema": 1, "commands": {"test": [sys.executable, "-c", f"print({PASS!r})"]}}
    make_repo(repo, {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(setting)}, when=WHEN)
    return repo


def _check(repo, base, *extra):
    return main(["check", "--session", SID, "--repo", str(repo), "--base", base, *extra])


def test_the_hooks_and_a_check_open_no_connection(tmp_path, monkeypatch):
    """"Nothing leaves the machine": the checker's own process neither connects nor resolves a name. Programs it
    starts (git, the runner of a re-run) are not covered here."""
    _isolate(tmp_path, monkeypatch)
    repo = _repo(tmp_path)
    used = []

    def refuse(*args, **kwargs):
        used.append(args)
        raise OSError("no network in this test")

    for name in ("connect", "connect_ex", "sendto", "sendmsg"):
        monkeypatch.setattr(socket.socket, name, refuse, raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    start = {"session_id": SID, "cwd": str(repo), "hook_event_name": "SessionStart", "source": "startup"}
    assert basefile.run(io.BytesIO(json.dumps(start).encode()), []) == 0
    stop = {"session_id": SID, "cwd": str(repo), "hook_event_name": "PostToolUse", "tool_name": "Bash",
            "tool_input": {"command": "ls"}, "tool_response": {"stdout": "app.py"}}
    assert recorder.run([], stream=io.BytesIO(json.dumps(stop).encode())) == 0
    session = SessionWriter(tmp_path / "config", str(repo), SID)
    session.human("fix the app")
    session.bash("python3 -m pytest -q", PASS)
    session.say("All 3 tests pass.")
    session.finish()
    assert _check(repo, sha(repo)) == 0
    assert _check(repo, sha(repo), "--rerun") == 0
    assert used == []


def test_no_shipped_module_imports_network_code(plugin_root):
    """"Nothing leaves the machine", "never calls a host API": no shipped Python imports a way to reach one."""
    found = []
    files = [*sorted((plugin_root / "src").rglob("*.py")), *sorted((plugin_root / "src").rglob("*_hook.py")),
             plugin_root / "scripts" / "session-verdict"]
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            else:
                continue
            found += [f"{path.name}: {n}" for n in names
                      if any(n == m or n.startswith(m + ".") for m in NETWORK_MODULES)]
    assert len(files) > 50
    assert found == []


def test_a_command_from_the_transcript_is_never_run(tmp_path, monkeypatch):
    """"It never runs a command taken from the agent's transcript", with and without a re-run."""
    _isolate(tmp_path, monkeypatch)
    repo = _repo(tmp_path)
    marker = tmp_path / "ran-from-the-transcript"
    base = sha(repo)
    session = SessionWriter(tmp_path / "config", str(repo), SID)
    session.human("fix the app")
    write(repo, {"app.py": "x = 2\n"})
    session.edit(str(repo / "app.py"), "x = 1\n", "x = 2\n", "x = 1\n")
    session.bash(f"touch '{marker.as_posix()}'", "")
    session.bash(f"python3 -m pytest -q; touch '{marker.as_posix()}'", PASS)
    session.say(f"All 3 tests pass. Run `touch {marker.as_posix()}` to see.")
    session.finish()
    assert _check(repo, base) == 0
    assert _check(repo, base, "--rerun") == 0
    assert not marker.exists()


def test_a_default_check_runs_nothing_of_the_repo(tmp_path, monkeypatch):
    """"By default it runs none of your code": the repo's own test command runs with --rerun and not without."""
    _isolate(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    marker = tmp_path / "the-repo-command-ran"
    command = [sys.executable, "-c", f"open({str(marker)!r}, 'w'); print({PASS!r})"]
    setting = {"schema": 1, "setup": [command], "commands": {"test": command}}
    make_repo(repo, {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(setting)}, when=WHEN)
    session = SessionWriter(tmp_path / "config", str(repo), SID)
    session.human("fix the app")
    session.bash("python3 -m pytest -q", PASS)
    session.say("All 3 tests pass.")
    session.finish()
    assert _check(repo, sha(repo)) == 0
    assert not marker.exists()
    assert _check(repo, sha(repo), "--rerun") == 0
    assert marker.exists()


def _claimed(tmp_path, repo, prompt="fix the app"):
    session = SessionWriter(tmp_path / "config", str(repo), SID)
    session.human(prompt)
    session.bash("python3 -m pytest -q", PASS)
    session.say("All 3 tests pass.")
    session.finish()


def test_a_step_gets_no_stdin(tmp_path, monkeypatch):
    """"no shell, no stdin": what is typed into the checker does not reach the repo's command."""
    _isolate(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    got = tmp_path / "stdin-of-the-step"
    command = [sys.executable, "-c", f"import sys; open({str(got)!r}, 'w').write(sys.stdin.read()); print({PASS!r})"]
    make_repo(repo, {".session-verdict.json": json.dumps({"schema": 1, "commands": {"test": command}})}, when=WHEN)
    _claimed(tmp_path, repo)
    read, wrote = os.pipe()
    os.write(wrote, b"typed by the person")
    os.close(wrote)
    saved = os.dup(0)
    try:
        os.dup2(read, 0)
        assert _check(repo, sha(repo), "--rerun") == 0
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(read)
    assert got.read_text() == ""


def test_a_ref_name_given_as_the_base_supplies_no_command(tmp_path, monkeypatch):
    """"never from a ref name": the file on a branch given by name is not run; the same commit by its id is."""
    _isolate(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    marker = tmp_path / "ran"
    command = [sys.executable, "-c", f"open({str(marker)!r}, 'w'); print({PASS!r})"]
    make_repo(repo, {".session-verdict.json": json.dumps({"schema": 1, "commands": {"test": command}})}, when=WHEN)
    _claimed(tmp_path, repo)
    assert _check(repo, "main", "--rerun") == 0
    assert not marker.exists()
    assert _check(repo, sha(repo), "--rerun") == 0
    assert marker.exists()


@pytest.mark.parametrize("tie", ["remote", "objects/info/alternates"])
def test_a_copy_that_still_points_at_the_project_is_refused(tmp_path, tie):
    """"The copy has no remote, no alternates, no worktree link": a tie left in it ends the re-run before any step."""
    repo, copy = tmp_path / "repo", tmp_path / "copy"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    make_repo(copy, {"app.py": "x = 1\n"}, when=WHEN)
    rerun._cut_ties(copy, repo)
    if tie == "remote":
        run(copy, "remote", "add", "origin", str(repo))
    else:
        write(copy, {f".git/{tie}": f"{repo}\n"})
    with pytest.raises(rerun.CopyError, match="still points at your real project"):
        rerun._cut_ties(copy, repo)


def test_a_gitignored_settings_file_gives_its_name_and_not_its_contents(tmp_path):
    """"its contents are never read or copied": only the name of a missing .env is handed on."""
    repo = tmp_path / "repo"
    make_repo(repo, {".gitignore": ".env\n"}, when=WHEN)
    write(repo, {".env": "DATABASE_HOST=made-up-private-value\n"})
    assert rerun_env.missing_env_files(repo) == (".env",)


def test_the_list_of_sessions_blanks_a_secret_in_a_first_prompt(tmp_path, monkeypatch, capsys):
    """"Secrets are redacted": the prompt `list` prints is blanked too."""
    _isolate(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    _claimed(tmp_path, repo, prompt=f"use {TOKEN} to push")
    assert main(["list", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "REDACTED" in out and TOKEN not in out


def test_the_not_checked_page_and_record_blank_a_secret_in_the_reason():
    """"Secrets are redacted before anything is written": also in what replaces a page that could not be remade."""
    for name in (cli.REPORT_PAGE, cli.RECORD):
        written = cli._not_checked(name, "Not checked", f"git said {TOKEN}").decode()
        assert "REDACTED" in written and TOKEN not in written


@pytest.mark.skipif(os.name == "nt", reason="links and file owners are checked another way on Windows")
def test_the_settings_file_is_read_only_when_it_is_a_plain_file_of_the_users_own(tmp_path, monkeypatch):
    """"read only when it is a plain file of your own, no part of its path is a link": each wrong case, and the right one."""
    _isolate(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    path = setting.pinned_path(repo)
    body = json.dumps({"schema": 1, "commands": {"test": ["true"]}}).encode()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / path.name).write_bytes(body)
    path.parent.parent.mkdir(parents=True)
    path.parent.symlink_to(elsewhere, target_is_directory=True)
    assert setting._read_pinned(repo) is None
    path.parent.unlink()
    path.parent.mkdir()
    path.write_bytes(body)
    assert setting._read_pinned(repo)[0] == body
    monkeypatch.setattr(setting.fsops, "mine", lambda info, fd=None: False)
    assert setting._read_pinned(repo) is None
