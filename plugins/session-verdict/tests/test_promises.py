"""Promises the docs make about what leaves the machine and what is run, each held by a test that breaking it fails."""
import ast
import io
import json
import socket
import sys

from builders import SessionWriter
from gitfix import make_repo, sha, write

from session_verdict import basefile, recorder
from session_verdict.cli import main

SID = "5d0c8a11-0000-4000-8000-0000000000a1"
WHEN = "2026-12-01T09:00:00Z"
PASS = "3 passed in 0.10s"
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
