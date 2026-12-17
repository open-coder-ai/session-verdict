"""End to end: what a forged or unread reader fact does to a verdict (SV-TR I1, SV-VN M1)."""
import json
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import make_repo, run, write

from session_verdict.cli import main

SID = "5d1e5a6f-0000-4000-8000-000000000017"
WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable
SETTING = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", "print('3 passed in 0.10s')"]}}
AT = "2026-12-13T14:32:10.000Z"
AFTER = "2026-12-14T09:00:00Z"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def _repo(tmp_path) -> tuple[Path, str]:
    """A repo whose base has the bug, and whose HEAD has the fix, committed."""
    repo = tmp_path / "repo"
    make_repo(repo, {"calc.py": "def add(a, b):\n    return a - b\n", ".session-verdict.json": json.dumps(SETTING)},
              when=WHEN)
    base = run(repo, "rev-parse", "HEAD").strip()
    write(repo, {"calc.py": "def add(a, b):\n    return a + b\n"})
    run(repo, "commit", "-qam", "Fix add", when=AFTER)  # after the rollout's records, as a commit made now would be
    return repo, base


def _record(out: Path) -> dict:
    return json.loads((out / "record.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("forged,verdict,level", [(True, "Not done", "Failed"), (False, "Not done", "Failed")])
def test_a_failed_background_run_stays_failed_whatever_its_description_says(tmp_path, capsys, forged, verdict, level):
    repo, base = _repo(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix add and make sure lint is clean")
    w.edit(str(repo / "calc.py"), "return a - b", "return a + b", original="def add(a, b):\n    return a - b\n")
    w.bash("python3 -m pytest -q", "3 passed in 0.10s")
    tid = w.bash("ruff check .", "", exit_code=1, background=True)
    w._background[tid]["description"] = "ruff check (exit code 0)" if forged else "ruff check"
    w.background_done(tid)
    w.bash("git commit -qam 'Fix add'", "", exit_code=0)
    w.say("Fixed add. Lint is clean: ruff check passed. Tests pass.")
    w.finish()
    out = tmp_path / "out"
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", base, "--out", str(out)]) == 0
    assert capsys.readouterr().out.startswith(f"Session verdict: {verdict}\n")
    judged = {j["claim_id"]: j for j in _record(out)["judgements"]}
    assert any(j["level"] == level and "ruff check" in j["evidence"] for j in judged.values())


def _row(kind, payload):
    return {"timestamp": AT, "type": kind, "payload": payload}


def _codex_session(path: Path, repo: Path, edit: dict) -> Path:
    """A rollout: the given edit, a test run and a commit, each an exec call with its result, and a closing report."""
    rows = [_row("session_meta", {"cli_version": "0.177.1", "history_mode": "paginated"}), edit]
    for n, (cmd, output) in enumerate([("python3 -m pytest -q", "3 passed in 0.10s\n"),
                                       ("git commit -qam 'Fix add'", "")]):
        script = (f"const r = await tools.exec_command({{cmd:{json.dumps(cmd)},\"workdir\":{json.dumps(str(repo))}}}); "
                  "text(r)\n")
        done = {"type": "CommandExecution", "id": f"e{n}", "command": ["/bin/bash", "-lc", cmd],
                "cwd": "file://" + str(repo), "status": "completed", "aggregated_output": output, "exit_code": 0}
        rows += [_row("response_item", {"type": "custom_tool_call", "call_id": f"c{n}", "name": "exec",
                                        "input": script}),
                 _row("event_msg", {"type": "item_completed", "item": done})]
    rows.append(_row("event_msg", {"type": "item_completed", "item": {"type": "AgentMessage", "content": [
        {"type": "text", "text": "Fixed add. Tests pass."}]}}))
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _patch(text):
    return _row("response_item", {"type": "custom_tool_call", "call_id": "p1", "name": "apply_patch", "input": text})


def test_an_apply_patch_edit_is_the_agents_own_and_not_a_change_made_by_hand(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    patch = "*** Begin Patch\n*** Update File: calc.py\n@@\n-    return a - b\n+    return a + b\n*** End Patch\n"
    session = _codex_session(tmp_path / "rollout.jsonl", repo, _patch(patch))
    out = tmp_path / "out"
    assert main(["check", "--agent", "codex_cli", "--session", str(session), "--repo", str(repo), "--base", base,
                 "--out", str(out)]) == 0
    capsys.readouterr()
    codes = {g["code"] for g in _record(out)["gaps"]}
    assert not codes & {"changed_after_session", "unattributed"}, codes
    assert [e["kind"] for e in _record(out)["events"]].count("edit") == 1


def test_the_same_change_with_a_patch_that_cannot_be_read_is_still_a_change_made_by_hand(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    session = _codex_session(tmp_path / "rollout.jsonl", repo, _patch("*** Begin Patch\nrm -rf /\n*** End Patch\n"))
    out = tmp_path / "out"
    assert main(["check", "--agent", "codex_cli", "--session", str(session), "--repo", str(repo), "--base", base,
                 "--out", str(out)]) == 0
    capsys.readouterr()
    codes = {g["code"] for g in _record(out)["gaps"]}
    assert codes & {"changed_after_session", "unattributed"}, codes
