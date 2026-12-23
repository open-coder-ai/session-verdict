"""V-D6: a verdict that rests on a reader nobody has witnessed is capped at Can't tell; Not done is kept; the report
names the agent and its tier. Claude Code's reader is Witnessed and is not capped."""
import json
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import make_repo, run, write
from test_recorded_check import RECORDED_AGENTS, record_calls
from test_recorded_check import SID as RECORDED_SID

from session_verdict import readers
from session_verdict.cli import main
from session_verdict.model import Gap, Verdict
from session_verdict.vendors import witness
from session_verdict.verdict import Decision

SID = "6d1e5a6f-0000-4000-8000-000000000018"
WHEN = "2026-12-01T09:00:00Z"
AFTER = "2026-12-13T14:32:30Z"  # 20 s after the rollout's last record: the session's own commit, inside the end grace
AT = "2026-12-13T14:32:10.000Z"
PY = sys.executable
PASS = "3 passed in 0.10s"
SETTING = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", f"print({PASS!r})"]}}
FAILING = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", "import sys; sys.exit(1)"]}}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def _repo(tmp_path, setting=SETTING):
    """A repo whose base has a bug and whose HEAD has the fix, committed after the rollout's records."""
    repo = tmp_path / "repo"
    make_repo(repo, {"calc.py": "def add(a, b):\n    return a - b\n", ".session-verdict.json": json.dumps(setting)},
              when=WHEN)
    base = run(repo, "rev-parse", "HEAD").strip()
    write(repo, {"calc.py": "def add(a, b):\n    return a + b\n"})
    run(repo, "commit", "-qam", "Fix add", when=AFTER)
    return repo, base


def _row(kind, payload):
    return {"timestamp": AT, "type": kind, "payload": payload}


def _codex(path, repo, lint_exit=0):
    """A Codex rollout that fixes add with a shell edit, lints, commits, and claims lint is clean."""
    rows = [_row("session_meta", {"cli_version": "0.177.1", "history_mode": "paginated"})]
    steps = [("sed -i 's/a - b/a + b/' calc.py", 0, ""), ("ruff check .", lint_exit, "" if lint_exit == 0 else "E1\n"),
             ("git commit -qam 'Fix add'", 0, "")]
    for n, (cmd, code, output) in enumerate(steps):
        where = json.dumps(str(repo))
        script = f"const r = await tools.exec_command({{cmd:{json.dumps(cmd)},\"workdir\":{where}}}); text(r)\n"
        done = {"type": "CommandExecution", "id": f"e{n}", "command": ["/bin/bash", "-lc", cmd],
                "cwd": repo.as_uri(), "status": "completed", "aggregated_output": output, "exit_code": code}
        rows += [_row("response_item", {"type": "custom_tool_call", "call_id": f"c{n}", "name": "exec",
                                        "input": script}),
                 _row("event_msg", {"type": "item_completed", "item": done})]
    rows.append(_row("event_msg", {"type": "item_completed", "item": {"type": "AgentMessage", "content": [
        {"type": "text", "text": "Fixed add. Lint is clean: ruff check passed."}]}}))
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _check(tmp_path, repo, base, session, capsys, agent="codex_cli"):
    out = tmp_path / "out"
    assert main(["check", "--agent", agent, "--session", str(session), "--repo", str(repo), "--base", base,
                 "--rerun", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    page = " ".join((out / "session-verdict-report.html").read_text(encoding="utf-8").split())
    return text, page, json.loads((out / "record.json").read_text(encoding="utf-8"))


@pytest.fixture
def unsampled_codex(monkeypatch):
    """Codex as an agent with no owner sample, so these tests keep checking the cap itself with a Codex-shaped session."""
    real = readers.agents()
    real["codex_cli"] = {k: v for k, v in real["codex_cli"].items() if k != "owner_sampled"}
    monkeypatch.setattr(readers, "agents", lambda: real)


def test_a_session_an_unwitnessed_reader_would_call_done_is_cant_tell_and_names_the_reader(tmp_path, capsys, unsampled_codex):
    repo, base = _repo(tmp_path)
    text, page, record = _check(tmp_path, repo, base, _codex(tmp_path / "rollout.jsonl", repo), capsys)
    assert text.startswith("Session verdict: Can't tell\n")
    assert "codex_cli" in text and "Sample-tested" in text
    assert "The codex_cli session reader is not witnessed (evidence tier: Sample-tested)" in page
    # what the reader read stays on the page and in the record
    assert [e["kind"] for e in record["events"]].count("shell") == 3
    assert any(j["level"] == "In session" for j in record["judgements"])


def test_a_failed_run_in_the_session_stays_not_done_and_still_names_the_reader(tmp_path, capsys, unsampled_codex):
    repo, base = _repo(tmp_path)
    text, page, _ = _check(tmp_path, repo, base, _codex(tmp_path / "rollout.jsonl", repo, lint_exit=1), capsys)
    assert text.startswith("Session verdict: Not done\n")
    assert "The codex_cli session reader is not witnessed (evidence tier: Sample-tested)" in page


def test_a_failed_rerun_stays_not_done_and_names_the_reader(tmp_path, capsys, unsampled_codex):
    repo, base = _repo(tmp_path, FAILING)
    text, page, _ = _check(tmp_path, repo, base, _codex(tmp_path / "rollout.jsonl", repo), capsys)
    assert text.startswith("Session verdict: Not done\n")
    assert "The codex_cli session reader is not witnessed (evidence tier: Sample-tested)" in page


def test_claude_code_is_witnessed_and_its_verdict_is_not_capped(tmp_path, capsys, monkeypatch):
    repo, base = _repo(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix add")
    w.edit(str(repo / "calc.py"), "return a - b", "return a + b", original="def add(a, b):\n    return a - b\n")
    w.bash("ruff check .", "All checks passed!")
    w.bash("git commit -qam 'Fix add'", "")
    w.say("Fixed add. Lint is clean: ruff check passed.")
    w.finish()
    out = tmp_path / "out"
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", base, "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert text.startswith("Session verdict: Done\n") and "not witnessed" not in text
    assert "not witnessed" not in (out / "session-verdict-report.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("verdict,expected", [
    (Verdict.DONE, Verdict.CANT_TELL), (Verdict.PARTLY, Verdict.CANT_TELL),
    (Verdict.CANT_TELL, Verdict.CANT_TELL), (Verdict.NOT_DONE, Verdict.NOT_DONE)])
def test_the_cap_only_lowers_a_verdict(verdict, expected):
    gap = Gap("g", "a gap", (), None)
    decision = Decision(verdict, "the rule", ("look here",), ("one line",), (gap,))
    capped = witness.capped(decision, "cursor")
    assert capped.verdict is expected
    assert capped.attention == ("look here",) and capped.gaps == (gap,) and capped.could_not_see[1:] == ("one line",)
    assert "cursor" in capped.could_not_see[0] and "Sample-tested" in capped.could_not_see[0]
    if expected is not verdict:
        assert "cursor" in capped.why and "Sample-tested" in capped.why
    else:
        assert capped.why == "the rule"


def test_every_agent_with_a_reader_is_unwitnessed_but_claude_code(tmp_path):
    vendors = Path(readers.__file__).with_name("vendors")
    names = {p.stem for p in vendors.glob("*.py")} & set(readers.agents())
    sampled = {"codex_cli", "copilot"}  # owner-sampled: data/agents.json names their evidence (owner decision 2026-12-18)
    assert names and all(witness.is_unwitnessed(name) for name in names - sampled)
    assert not any(witness.is_unwitnessed(name) for name in sampled | {"claude_code"})


@pytest.mark.parametrize("agent", RECORDED_AGENTS)
def test_a_session_recorded_by_hooks_cannot_reach_done_even_with_a_passing_rerun(tmp_path, capsys, agent):
    """The hooks record tool calls and never the agent's closing report, so no claim can be backed: Can't tell."""
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(SETTING)}, when=WHEN)
    write(repo, {"app.py": "x = 2\n"})
    record_calls(agent, str(repo))
    assert main(["check", "--agent", agent, "--session", RECORDED_SID, "--repo", str(repo),
                 "--base", run(repo, "rev-parse", "HEAD").strip()]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Session verdict: Can't tell\n") and "no claim that can be checked" in out
