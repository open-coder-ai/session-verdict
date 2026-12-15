"""SV-P2: each agent's session-start hook file runs only `record-base`, never blocks, and records a base.

Every payload below is SYNTHETIC: written by hand from the session-start field lists in the vendor docs named in
`SOURCES`, not captured from a running agent. Nothing here is witnessed; each carries a `_synthetic` key the agent would
never send, and the hook ignores it."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from gitfix import make_repo, sha

from session_verdict import basefile

PLUGIN = Path(__file__).resolve().parent.parent
BIN = PLUGIN / "scripts" / "session-verdict"
HOOKS = PLUGIN / "hooks"
WHEN = "2026-12-01T09:00:00Z"
SID = "7b1e5a6f-0000-4000-8000-0000000000f2"
LABEL = "synthetic: field names from the vendor docs, not captured from the agent"
FILES = {  # agent -> (hook file, event key, where the hook file's timeout is)
    "codex": ("codex-hooks.json", "SessionStart"),
    "droid": ("droid-hooks.json", "SessionStart"),
    "gemini": ("gemini-hooks.json", "SessionStart"),
    "cursor": ("cursor-hooks.json", "sessionStart"),
    "copilot": ("copilot-hooks.json", "sessionStart"),
}
FAIL_CLOSED = re.compile(r"onfailure|failclosed|fail_closed|failonerror|blocking|required", re.IGNORECASE)


def load(name):
    return json.loads((HOOKS / name).read_text(encoding="utf-8"))


def entries(agent):
    """The hook entries (each with its command) under the agent's one event."""
    name, event = FILES[agent]
    top = load(name)["hooks"]
    assert list(top) == [event]
    found = []
    for item in top[event]:
        found += item.get("hooks", [item])
    return found


@pytest.mark.parametrize("agent", FILES)
def test_the_hook_file_has_one_session_start_entry_with_a_timeout_and_no_fail_closed_flag(agent):
    (entry,) = entries(agent)
    assert not FAIL_CLOSED.search(json.dumps(load(FILES[agent][0])).replace("record-base", ""))
    timeout = entry.get("timeout") or entry.get("timeoutSec")
    assert isinstance(timeout, int) and 0 < timeout
    assert timeout in (10, 10000)  # seconds, or milliseconds for Gemini
    assert (timeout == 10000) == (agent == "gemini")
    assert entry.get("type", "command") == "command"


@pytest.mark.parametrize("agent", FILES)
def test_the_hook_command_tries_python3_then_py_then_python_with_the_agents_root_variable(agent):
    (entry,) = entries(agent)
    command = entry.get("command") or entry["bash"]
    root = {"codex": "${PLUGIN_ROOT}", "droid": "${DROID_PLUGIN_ROOT}", "gemini": "${extensionPath}",
            "cursor": "${CURSOR_PLUGIN_ROOT}", "copilot": "${PLUGIN_ROOT}"}[agent]
    one = f'"{root}/scripts/session-verdict" record-base'
    assert command == f"python3 -I {one} || py -3 -I {one} || python -I {one}"


def test_the_claude_hook_names_the_claude_root_variable_and_runs_only_record_base():
    top = load("hooks.json")["hooks"]
    assert list(top) == ["SessionStart"]
    (entry,) = [h for item in top["SessionStart"] for h in item["hooks"]]
    one = '"${CLAUDE_PLUGIN_ROOT}/scripts/session-verdict" record-base'
    assert entry["command"] == f"python3 -I {one} || py -3 -I {one} || python -I {one}"
    assert entry["type"] == "command" and entry["timeout"] == 10


def test_the_copilot_powershell_command_falls_back_and_always_exits_0():
    (entry,) = entries("copilot")
    ps = entry["powershell"]
    assert ps.count("record-base") == 3 and ps.rstrip().endswith("exit 0")
    assert ps.index("python3 -I") < ps.index("py -3 -I") < ps.index("python -I")
    assert "$env:PLUGIN_ROOT/scripts/session-verdict" in ps


def test_the_kimi_block_is_one_session_start_hook_that_only_records_the_base():
    text = (HOOKS / "kimi-hooks.toml").read_text(encoding="utf-8")
    body = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    assert body[0] == "[[hooks]]" and body[1] == 'event = "SessionStart"' and body[-1] == "timeout = 10"
    assert body[2].startswith('command = "python3 -I \\"/ABSOLUTE/PATH/TO/session-verdict/scripts/session-verdict\\" record-base')
    assert len(body) == 4 and re.findall(r"session-verdict\\\" ([\w-]+)", body[2]) == ["record-base"] * 3
    if sys.version_info >= (3, 11):
        import tomllib

        (hook,) = tomllib.loads(text)["hooks"]
        assert (hook["event"], hook["timeout"]) == ("SessionStart", 10) and "matcher" not in hook


# the manifests that name a hook file

@pytest.mark.parametrize(("manifest", "file"), [(".codex-plugin", "codex-hooks.json"),
                                                (".factory-plugin", "droid-hooks.json")])
def test_the_manifest_names_its_agents_hook_file(manifest, file):
    data = json.loads((PLUGIN / manifest / "plugin.json").read_text(encoding="utf-8"))
    assert data["hooks"] == f"./hooks/{file}"


@pytest.mark.parametrize("manifest", [".cursor-plugin", ".devin-plugin"])
def test_the_manifests_without_a_documented_hooks_field_do_not_name_one(manifest):
    assert "hooks" not in json.loads((PLUGIN / manifest / "plugin.json").read_text(encoding="utf-8"))


# each agent's own session-start payload is recorded by `record-base`

def payloads(cwd) -> dict:
    """One session-start payload per agent, as the vendor docs list its fields."""
    cwd = str(cwd)
    return {
        # openai/codex codex-rs/hooks/schema/generated/session-start.command.input.schema.json
        "codex": {"session_id": SID, "transcript_path": None, "cwd": cwd, "hook_event_name": "SessionStart",
                  "model": "m", "permission_mode": "default", "source": "startup"},
        # Factory-AI/factory docs/reference/hooks-reference.mdx, "SessionStart Input"
        "droid": {"session_id": SID, "transcript_path": "~/t.jsonl", "cwd": cwd, "permission_mode": "off",
                  "hook_event_name": "SessionStart", "source": "resume"},
        # google-gemini/gemini-cli docs/hooks/reference.md, base input schema and SessionStart
        "gemini": {"session_id": SID, "transcript_path": "/x/t.json", "cwd": cwd, "hook_event_name": "SessionStart",
                   "timestamp": "2026-12-12T10:00:00Z", "source": "clear"},
        # MoonshotAI/kimi-cli docs/en/customization/hooks.md, input and the SessionStart row
        "kimi": {"session_id": SID, "cwd": cwd, "hook_event_name": "SessionStart", "source": "startup"},
        # github/docs content/copilot/reference/hooks-reference.md, camelCase sessionStart
        "copilot": {"sessionId": SID, "timestamp": 1797000000000, "cwd": cwd, "source": "new",
                    "initialPrompt": "p"},
        # the vendor's hooks page: common input plus the sessionStart fields
        "cursor": {"conversation_id": SID, "session_id": SID, "hook_event_name": "sessionStart",
                   "workspace_roots": [cwd], "is_background_agent": False, "composer_mode": "agent",
                   "transcript_path": None},
    }


def spawn(tmp_path, payload) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
    env.update({"HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
                "XDG_STATE_HOME": str(tmp_path / "state")})
    return subprocess.run([sys.executable, "-I", str(BIN), "record-base"], input=json.dumps(payload).encode(),
                          capture_output=True, env=env, cwd=tmp_path, timeout=120, check=False)


@pytest.mark.parametrize(("agent", "source", "label"), [
    ("codex", "startup", None), ("droid", "resume", None), ("gemini", "clear", None), ("kimi", "startup", None),
    ("copilot", "new", "copilot"), ("cursor", "startup", "cursor")])
def test_each_agents_session_start_payload_is_recorded_as_a_base(tmp_path, monkeypatch, agent, source, label):
    (tmp_path / "home").mkdir()
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    payload = {**payloads(repo)[agent], "_synthetic": LABEL}
    assert basefile._which(payload) == (label or basefile.CLAUDE)  # Claude-shaped payloads share Claude's reader
    done = spawn(tmp_path, payload)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
    body = json.loads((tmp_path / "state" / "session-verdict" / SID / "base.json").read_bytes())
    assert (body["session_id"], body["source"], body["cwd"]) == (SID, source, str(repo))
    assert body["repos"][0]["head"] == sha(repo)
    assert body.get("agent") == label
