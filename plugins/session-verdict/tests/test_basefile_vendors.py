"""SV-V3: `record-base` reads other agents' session-start payloads through adapters (data/hook_adapters.json).

Every payload below is SYNTHETIC: written from the field names in the vendor research records (V0, V0b, V0c, V0d, V0e),
not captured from a running agent. Nothing here is witnessed; each fixture carries a `_synthetic` key the agent would
never send, and the hook ignores it."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from gitfix import commit_all, make_repo, sha

from session_verdict import basefile
from session_verdict.basefile import read_record

BIN = Path(__file__).resolve().parent.parent / "bin" / "session-verdict"
WHEN = "2026-12-01T09:00:00Z"
AT = "2026-12-12T10:00:00Z"
SID = "7b1e5a6f-0000-4000-8000-0000000000e1"
LABEL = "synthetic: field names from the vendor record, not captured from the agent"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME and the state folder in tmp paths; the clock fixed."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(basefile, "_now", lambda: AT)


def payloads(cwd, sid=SID) -> dict:
    """One session-start payload per adapter, field names as the records give them (V0d, V0e, V0c, V0b, V0)."""
    cwd = str(cwd)
    return {
        "goose": {"event": "SessionStart", "session_id": sid},
        "openhands": {"event_type": "SessionStart", "session_id": sid, "working_dir": cwd},
        "grok": {"hookEventName": "SessionStart", "hook_event_name": "SessionStart", "sessionId": sid, "cwd": cwd,
                 "workspaceRoot": cwd, "timestamp": "2026-12-12T10:00:00Z"},
        "copilot": {"sessionId": sid, "timestamp": "2026-12-12T10:00:00Z", "cwd": cwd, "source": "startup"},
        "antigravity": {"conversationId": sid, "workspacePaths": [cwd], "cwd": cwd, "hookEventName": "SessionStart"},
        "cline": {"hookName": "TaskStart", "taskId": sid, "workspaceRoots": [cwd], "clineVersion": "0"},
        "cursor": {"conversation_id": sid, "session_id": sid, "workspace_roots": [cwd], "is_background_agent": False},
    }


def labelled(payload: dict) -> dict:
    """The payload with its synthetic label."""
    return {**payload, "_synthetic": LABEL}


def claude(cwd, source="startup") -> dict:
    """Claude Code's own payload (the shape of tests/fixtures/hook_input)."""
    return {"session_id": SID, "hook_event_name": "SessionStart", "source": source, "cwd": str(cwd),
            "transcript_path": "/x/t.jsonl", "_synthetic": LABEL}


def spawn(tmp_path, payload) -> subprocess.CompletedProcess:
    """Run bin/session-verdict record-base as the hook would, with the test's HOME and state folder."""
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
    env.update({"HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
                "XDG_STATE_HOME": str(tmp_path / "state"),
                "SESSION_VERDICT_TEST_WINDOWS": "1"})  # test-only: the entry script refuses Windows until SV-W8
    return subprocess.run([sys.executable, "-I", str(BIN), "record-base"], input=data, capture_output=True, env=env,
                          cwd=tmp_path, timeout=120, check=False)


def silent(done) -> None:
    """Exit 0, nothing on stdout (it would enter the model's context), nothing on stderr."""
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


def state(tmp_path, sid=SID) -> Path:
    """The session's state folder."""
    return tmp_path / "state" / "session-verdict" / sid


def written(tmp_path) -> bool:
    """Whether anything was written under the state folder."""
    root = tmp_path / "state"
    return root.exists() and any(root.rglob("*"))


def repo_at(tmp_path, name="repo") -> Path:
    """A repo on main with one commit."""
    repo = tmp_path / name
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    return repo


# each adapter round-trips its fixture

@pytest.mark.parametrize("agent", ["openhands", "grok", "copilot", "antigravity", "cline", "cursor"])
def test_each_adapter_round_trips_its_payload_into_a_base(tmp_path, agent):
    repo = repo_at(tmp_path)
    silent(spawn(tmp_path, labelled(payloads(repo)[agent])))
    body = json.loads((state(tmp_path) / "base.json").read_bytes())
    assert body["agent"] == agent
    assert (body["session_id"], body["source"], body["cwd"]) == (SID, "startup", str(repo))
    assert body["repos"][0]["head"] == sha(repo)
    found = read_record(SID, repo, repo)  # the reader accepts the file
    assert (found.state, found.head, found.source) == ("found", sha(repo), "startup")


def test_goose_has_no_cwd_so_nothing_is_recorded(tmp_path):
    payload = labelled(payloads(tmp_path)["goose"])
    assert basefile._which(payload) == "goose"
    assert basefile._hook(payload) is None
    silent(spawn(tmp_path, payload))
    assert not written(tmp_path)


def test_a_session_start_by_each_agents_own_event_name(tmp_path):
    for agent, key, value in (("openhands", "event_type", "SessionStart"), ("cline", "hookName", "TaskStart")):
        hook = basefile._hook(payloads(tmp_path)[agent])
        assert hook is not None and hook["agent"] == agent
        assert {k for k in payloads(tmp_path)[agent] if k in basefile._EVENT_KEYS} == {key}
        assert payloads(tmp_path)[agent][key] == value


def test_a_resume_hook_name_gives_the_resume_source(tmp_path):
    payload = payloads(tmp_path)["cline"]
    payload["hookName"] = "TaskResume"
    hook = basefile._hook(payload)
    assert hook is not None and hook["source"] == "resume"


def test_the_source_field_is_read_where_the_record_has_one(tmp_path):
    payload = payloads(tmp_path)["copilot"]
    payload["source"] = "new"
    hook = basefile._hook(payload)
    assert hook is not None and hook["source"] == "new"


# a later firing never overwrites a base

@pytest.mark.parametrize(("agent", "later"), [("cline", {"hookName": "TaskResume"}), ("copilot", {"source": "resume"}),
                                              ("openhands", {})])
def test_a_resume_firing_leaves_the_base_and_appends_an_event(tmp_path, agent, later):
    repo = repo_at(tmp_path)
    silent(spawn(tmp_path, payloads(repo)[agent]))
    base = (state(tmp_path) / "base.json").read_bytes()
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    commit_all(repo, "later", when=WHEN)
    silent(spawn(tmp_path, {**payloads(repo)[agent], **later}))
    assert (state(tmp_path) / "base.json").read_bytes() == base
    events = [json.loads(ln) for ln in (state(tmp_path) / "base-events.jsonl").read_text().splitlines()]
    assert len(events) == 1 and events[0]["agent"] == agent and events[0]["head"] == sha(repo)
    assert json.loads(base)["repos"][0]["head"] != sha(repo)


def test_a_compact_firing_does_not_overwrite_either(tmp_path):
    repo = repo_at(tmp_path)
    silent(spawn(tmp_path, claude(repo)))
    base = (state(tmp_path) / "base.json").read_bytes()
    silent(spawn(tmp_path, {**payloads(repo)["copilot"], "source": "compact"}))
    assert (state(tmp_path) / "base.json").read_bytes() == base


# Claude Code is unchanged

def test_a_claude_payload_gets_no_agent_field_and_the_reader_takes_one_with_it(tmp_path):
    repo = repo_at(tmp_path)
    silent(spawn(tmp_path, claude(repo)))
    body = json.loads((state(tmp_path) / "base.json").read_bytes())
    assert "agent" not in body
    assert list(body) == ["schema", "session_id", "source", "at", "repos", "cwd", "transcript_path"]
    assert basefile._hook(claude(repo))["agent"] == "claude_code"


def test_a_claude_shaped_payload_with_another_agents_field_is_not_taken_for_claude(tmp_path):
    payload = {**claude(tmp_path), "conversation_id": SID}
    assert basefile._which(payload) == "cursor"


# refused silently

def refusals(tmp_path) -> dict:
    """Payloads that must each record nothing."""
    repo = repo_at(tmp_path)
    other = repo_at(tmp_path, "other")
    good = payloads(repo)
    out = {
        "two event-name fields (claude)": {**claude(repo), "event_type": "SessionStart"},
        "two event-name fields (openhands)": {**good["openhands"], "hook_event_name": "SessionStart"},
        "event names that disagree (grok)": {**good["grok"], "hook_event_name": "Stop"},
        "event name of another event (antigravity)": {**good["antigravity"], "hookEventName": "PreToolUse"},
        "event name of another event (copilot)": {**good["copilot"], "event": "Stop"},
        "over-long session id (claude)": {**claude(repo), "session_id": "a" * 129},
        "over-long session id (cline)": {**good["cline"], "taskId": "a" * 129},
        "over-long session id (grok)": {**good["grok"], "sessionId": "a" * 129},
        "two ids that differ (cursor)": {**good["cursor"], "session_id": "b" * 12},
        "relative cwd (claude)": {**claude(repo), "cwd": "repo"},
        "relative cwd (openhands)": {**good["openhands"], "working_dir": "repo"},
        "relative cwd (cline)": {**good["cline"], "workspaceRoots": ["repo"]},
        "no cwd (goose)": good["goose"],
        "no cwd (cursor)": {**good["cursor"], "workspace_roots": []},
        "cwd not text (grok)": {**good["grok"], "cwd": 7},
        "unknown shape": {"foo": "bar", "session_id": SID, "cwd": str(repo)},
        "two agents' shapes at once": {**good["openhands"], **good["cline"]},
    }
    if os.name != "nt":
        link = tmp_path / "link"
        link.symlink_to(other, target_is_directory=True)
        out["cwd is a symlink into another repo (openhands)"] = {**good["openhands"], "working_dir": str(link)}
        out["cwd is a symlink into another repo (cursor)"] = {**good["cursor"], "workspace_roots": [str(link)]}
    return out


def test_each_refused_payload_records_nothing_and_exits_silently(tmp_path):
    cases = refusals(tmp_path)
    assert len(cases) >= 17
    for name, payload in cases.items():
        silent(spawn(tmp_path, payload))
        assert not written(tmp_path), name


def test_a_payload_that_is_not_json_or_not_an_object_exits_silently(tmp_path):
    for data in (b"", b"{", b"[]", b"\xff\xfe", b"null"):
        silent(spawn(tmp_path, data))
    assert not written(tmp_path)


def test_a_failing_recorder_still_exits_0_with_no_output(tmp_path, monkeypatch):
    repo = repo_at(tmp_path)

    def boom(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr(basefile, "_vendor", boom)
    monkeypatch.setattr(sys, "stdin", type("S", (), {"buffer": __import__("io").BytesIO(
        json.dumps(payloads(repo)["openhands"]).encode())})())
    assert basefile.run() == 0
    assert not written(tmp_path)


def test_a_missing_adapters_file_leaves_only_claude(tmp_path, monkeypatch):
    monkeypatch.setattr(basefile, "_ADAPTERS", {})
    assert basefile._hook(payloads(tmp_path)["openhands"]) is None
    assert basefile._hook(claude(tmp_path)) is not None


def test_every_adapter_names_its_basis():
    adapters = json.loads(Path(basefile.__file__).with_name("data").joinpath("hook_adapters.json").read_text())
    assert set(adapters["adapters"]) == {"goose", "openhands", "grok", "copilot", "antigravity", "cline", "cursor"}
    assert all(a["basis"].startswith(("V0",)) for a in adapters["adapters"].values())
