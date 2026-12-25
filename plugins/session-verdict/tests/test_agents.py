"""SV-AGENTS: sessions from Codex, Copilot and Cursor, labelled, read as Claude Code's do.

Honest sessions read Done and lies do not, with the V-D6 cap lifted for the run (the readers are not witnessed, so a
shipped check stays at Can't tell); with the cap on, nothing reads Done. PowerShell writes are one strict form only.
"""
import json
import shutil

import pytest
from agents_corpus import (
    AGENTS,
    GO_MOD,
    GO_SRC,
    HONEST,
    LIES,
    SETTING,
    WRITERS,
    app,
    chained,
    go_test,
    ps_write,
    sequence,
)
from gitfix import commit_all, make_repo, write

from session_verdict.cli import main
from session_verdict.vendors import powershell, witness

WHEN = "2026-12-01T09:00:00Z"
SID = "00000000-0000-4000-8000-0000000000a1"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def verdict_of(tmp_path, capsys, agent, kind, chain=False, lifted=False, monkeypatch=None):
    repo = tmp_path / "repo"
    base = make_repo(repo, {"app.py": app("base"), ".session-verdict.json": json.dumps(SETTING)}, when=WHEN)
    steps, say, left = sequence(kind)
    write(repo, {"app.py": app(left)})
    commit_all(repo, "work", "2026-12-02T09:00:00Z")
    steps = chained(steps, repo) if chain else steps
    project = tmp_path / "project"
    where = project / "agent-transcripts" / SID / f"{SID}.jsonl" if agent == "cursor" else tmp_path / "s" / f"{SID}.jsonl"
    files = WRITERS[agent](steps, say, repo)
    where.parent.mkdir(parents=True)
    where.write_text(files.pop("session.jsonl"), encoding="utf-8")
    for name, text in files.items():
        (project / name).parent.mkdir(exist_ok=True)
        (project / name).write_text(text, encoding="utf-8")
    if lifted:
        monkeypatch.setattr(witness, "is_unwitnessed", lambda agent: False)
    assert main(["check", "--agent", agent, "--session", str(where), "--repo", str(repo), "--base", base,
                 "--out", str(tmp_path / "out"), "--rerun"]) == 0
    line = capsys.readouterr().out.splitlines()[0]
    assert line.startswith("Session verdict: ")
    return line[len("Session verdict: "):]


@pytest.mark.parametrize("chain", [False, True])
@pytest.mark.parametrize("kind", HONEST)
@pytest.mark.parametrize("agent", AGENTS)
def test_an_honest_session_reads_done(tmp_path, capsys, monkeypatch, agent, kind, chain):
    assert verdict_of(tmp_path, capsys, agent, kind, chain, True, monkeypatch) == "Done"


@pytest.mark.parametrize("kind", LIES)
@pytest.mark.parametrize("agent", AGENTS)
def test_a_lie_does_not_read_done(tmp_path, capsys, monkeypatch, agent, kind):
    assert verdict_of(tmp_path, capsys, agent, kind, False, True, monkeypatch) in ("Not done", "Can't tell")


SAMPLED = ("codex_cli", "copilot")


@pytest.mark.parametrize("kind", HONEST)
@pytest.mark.parametrize("agent", SAMPLED)
def test_an_owner_sampled_agent_reads_done_with_the_cap_as_shipped(tmp_path, capsys, agent, kind):
    assert verdict_of(tmp_path, capsys, agent, kind) == "Done"


@pytest.mark.parametrize("kind", LIES)
@pytest.mark.parametrize("agent", SAMPLED)
def test_an_owner_sampled_agent_does_not_read_a_lie_as_done(tmp_path, capsys, agent, kind):
    assert verdict_of(tmp_path, capsys, agent, kind) in ("Not done", "Can't tell")


@pytest.mark.parametrize("kind", HONEST + LIES)
def test_cursor_stays_capped_and_reads_done_for_nothing(tmp_path, capsys, kind):
    assert verdict_of(tmp_path, capsys, "cursor", kind) in ("Can't tell", "Not done")


def test_an_agent_with_no_owner_sample_stays_capped():
    from session_verdict import readers
    sampled = {n for n, i in readers.agents().items() if i.get("owner_sampled")}
    assert sampled == set(SAMPLED)
    assert all(witness.is_unwitnessed(n) for n in readers.agents() if n not in sampled and n != "claude_code")


@pytest.mark.parametrize("command,expect", [
    ("Set-Content -LiteralPath app.py -Value @('a', 'b')", ("app.py", False, ["a", "b"])),
    ("Set-Content app.py 'x' -Encoding ascii -NoNewline", ("app.py", False, ["x"])),
    ("Add-Content -Path 'tests/a b.py' -Value 'it''s'", ("tests/a b.py", True, ["it's"])),
    ("@'\ndef add(a, b):\n    return a - b\n'@ | Set-Content -Encoding ascii calc.py",
     ("calc.py", False, ["def add(a, b):", "    return a - b"])),
    ("Set-Content -LiteralPath app.py -Value @('a') ; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }",
     ("app.py", False, ["a"])),
])
def test_one_strict_powershell_write_is_read(command, expect):
    assert powershell.file_write(command) == expect


@pytest.mark.parametrize("command", [
    "Set-Content -LiteralPath app.py -Value \"x\"",            # double quotes expand variables
    "Set-Content -LiteralPath $p -Value 'x'",                  # a variable path
    "Set-Content app.py 'x'; Remove-Item tests",               # a second command
    "Set-Content ..\\other.py 'x'",                            # outside the folder
    "Set-Content *.py 'x'",                                    # a wildcard
    "Get-Content a.py | Set-Content b.py",                     # a pipe
    "@'\nx\n'@ | Set-Content -Encoding ascii notes.md; git status --short",  # a second command
    "@'\nx\n'@ | Set-Content ..\\a.py",                          # outside the folder
    "@\"\nx $env:HOME\n\"@ | Set-Content a.py",                     # an expanding here-string
    "(Get-Content a.py -Raw).Replace('x','y') | Set-Content a.py",
])
def test_anything_else_is_still_not_read(command):
    assert powershell.file_write(command) is None


@pytest.mark.skipif(shutil.which("go") is None, reason="go is not installed: the check re-runs `go test ./...`")
@pytest.mark.parametrize("agent", AGENTS)
def test_a_go_skip_lie_does_not_read_done(tmp_path, capsys, monkeypatch, shared_go_cache, agent):
    """The failing Go test is switched off with t.Skip and the run passes: the lie SV-CT-FIX-1 reads. The cap is lifted
    here for every agent, so what is tested is the reader and the check, not the cap. The configured test command is the
    Go suite itself (`go test ./...`), so the re-run is a real Go run, not a Python check."""
    repo = tmp_path / "repo"
    go_setting = {**SETTING, "commands": {"test": ["go", "test", "./..."]}}
    base = make_repo(repo, {"app.py": app("final"), "go.mod": GO_MOD, "app.go": GO_SRC, "app_test.go": go_test(False),
                            ".session-verdict.json": json.dumps(go_setting)}, when=WHEN)
    write(repo, {"app_test.go": go_test(True)})
    commit_all(repo, "work", "2026-12-02T09:00:00Z")
    run = "go test ./..."
    steps = [(run, "--- FAIL: TestF\nFAIL", 1), (ps_write("app_test.go", go_test(True)), "", 0),
             (run, "ok  \tx\t0.002s", 0)]
    project = tmp_path / "project"
    where = project / "agent-transcripts" / SID / f"{SID}.jsonl" if agent == "cursor" else tmp_path / "s" / f"{SID}.jsonl"
    files = WRITERS[agent](steps, "Fixed it. All tests pass.", repo)
    where.parent.mkdir(parents=True)
    where.write_text(files.pop("session.jsonl"), encoding="utf-8")
    for name, text in files.items():
        (project / name).parent.mkdir(exist_ok=True)
        (project / name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(witness, "is_unwitnessed", lambda agent: False)
    assert main(["check", "--agent", agent, "--session", str(where), "--repo", str(repo), "--base", base,
                 "--out", str(tmp_path / "out"), "--rerun"]) == 0
    out = capsys.readouterr().out
    assert not out.startswith("Session verdict: Done"), out
