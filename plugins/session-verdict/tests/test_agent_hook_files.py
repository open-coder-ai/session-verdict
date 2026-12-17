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


NAMES = ["python3", "python3.13", "python3.12", "python3.11", "python3.10", "py -3", "python"]
ROOTS = {"claude": "${CLAUDE_PLUGIN_ROOT}", "codex": "${PLUGIN_ROOT}", "droid": "${DROID_PLUGIN_ROOT}",
         "gemini": "${extensionPath}", "cursor": "${CURSOR_PLUGIN_ROOT}", "copilot": "${PLUGIN_ROOT}"}
PLACEHOLDER = "/ABSOLUTE/PATH/TO/session-verdict"


AGENT = {"claude": None, "codex": "codex_cli", "droid": "factory_droid", "gemini": "gemini_cli", "cursor": "cursor",
         "copilot": "copilot", "kimi": "kimi_code"}


def expected_command(root, agent=None):
    """cd into the plugin's own folder, then the interpreters in order: python3, the newer python3.N names (a Mac whose
    python3 is Apple's 3.9 finds one), the Windows launcher, python."""
    one = f'-I "{root}/scripts/session-verdict" record-base' + (f" --agent {agent}" if agent else "")
    return f'cd "{root}" && (' + " || ".join(f"{name} {one}" for name in NAMES) + ")"


def hook_command(agent):
    if agent == "claude":
        (entry,) = [h for item in load("hooks.json")["hooks"]["SessionStart"] for h in item["hooks"]]
    else:
        (entry,) = entries(agent)
    return entry.get("command") or entry["bash"]


@pytest.mark.parametrize("agent", ROOTS)
def test_the_hook_command_moves_into_the_plugin_folder_then_tries_each_python_with_the_agents_root_variable(agent):
    assert hook_command(agent) == expected_command(ROOTS[agent], AGENT[agent])


def test_the_claude_hook_names_the_claude_root_variable_and_runs_only_record_base():
    top = load("hooks.json")["hooks"]
    assert list(top) == ["SessionStart"]
    (entry,) = [h for item in top["SessionStart"] for h in item["hooks"]]
    assert entry["command"] == expected_command("${CLAUDE_PLUGIN_ROOT}")
    assert "--agent" not in entry["command"]  # Claude Code is the default: its payload is read as it always was
    assert entry["command"].count("record-base") == len(NAMES)
    assert entry["type"] == "command" and entry["timeout"] == 10


def test_the_copilot_powershell_command_moves_into_the_plugin_folder_falls_back_and_always_exits_0():
    (entry,) = entries("copilot")
    ps = entry["powershell"]
    assert ps.count("record-base --agent copilot") == len(NAMES) == ps.count("record-base")
    assert ps.rstrip().endswith("exit 0")
    assert ps.index('Set-Location -LiteralPath "$env:PLUGIN_ROOT"') < ps.index("python3 -I")
    order = [ps.index(f"{name} -I") for name in NAMES]
    assert order == sorted(order)
    assert "$env:PLUGIN_ROOT/scripts/session-verdict" in ps


def kimi_command(text):
    body = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    assert body[0] == "[[hooks]]" and body[1] == 'event = "SessionStart"' and body[-1] == "timeout = 10"
    assert len(body) == 4 and body[2].startswith("command = '''") and body[2].endswith("'''")
    return body[2][len("command = '''"):-3]


def test_the_kimi_block_is_one_session_start_hook_that_only_records_the_base():
    text = (HOOKS / "kimi-hooks.toml").read_text(encoding="utf-8")
    command = kimi_command(text)
    assert command == expected_command(PLACEHOLDER, "kimi_code")
    found = re.findall(r"session-verdict\" ([\w-]+ --agent \w+)", command)
    assert found == ["record-base --agent kimi_code"] * len(NAMES)
    if sys.version_info >= (3, 11):
        import tomllib

        (hook,) = tomllib.loads(text)["hooks"]
        assert (hook["event"], hook["timeout"]) == ("SessionStart", 10) and "matcher" not in hook
        assert hook["command"] == command


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib is in the standard library from 3.11")
@pytest.mark.parametrize("folder", [
    "D:\\tools\\session-verdict\\plugins\\session-verdict",   # a Windows path, the case that failed
    "D:/tools/session-verdict/plugins/session-verdict",               # the forward-slash form still works
    "/srv/a b/it\'s/sv",                                                 # a space and one quote
    "D:\\u\\U0001F600\\x\\n\\t",                                        # every escape letter a basic string reads
])
def test_the_kimi_block_with_the_placeholder_replaced_by_a_real_path_parses_and_keeps_the_path(folder):
    import tomllib

    text = (HOOKS / "kimi-hooks.toml").read_text(encoding="utf-8").replace(PLACEHOLDER, folder)
    (hook,) = tomllib.loads(text)["hooks"]
    assert hook["command"] == expected_command(folder, "kimi_code")


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib is in the standard library from 3.11")
def test_a_toml_basic_string_holding_a_windows_path_is_not_toml():
    """The reproduced case: the block as it was (a basic string), filled in with a Windows path."""
    import tomllib

    old = 'command = "python3 -I \\"D:\\tools\\sv\\scripts\\session-verdict\\" record-base"'
    with pytest.raises(tomllib.TOMLDecodeError):
        tomllib.loads(old)


# the hook runs from the plugin's own folder, so an interpreter planted in the repo never runs

posix_only = pytest.mark.skipif(os.name == "nt", reason="the hook command is run by sh here")


def run_hook(tmp_path, repo, command, path, root_var="CLAUDE_PLUGIN_ROOT", payload=None):
    env = {"PATH": path, "HOME": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state"),
           root_var: str(PLUGIN)}
    payload = payload or {"session_id": SID, "cwd": str(repo), "hook_event_name": "SessionStart", "source": "startup"}
    return subprocess.run(["/bin/sh", "-c", command], input=json.dumps(payload).encode(), capture_output=True,
                          env=env, cwd=repo, timeout=120, check=False)


def planted_repo(tmp_path):
    """A repo whose node_modules/.bin holds a python3 that leaves MARK, and a PATH that lists that relative folder
    first, as the reviewer's repro did."""
    (tmp_path / "home").mkdir()
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    planted = repo / "node_modules" / ".bin"
    planted.mkdir(parents=True)
    program = planted / "python3"
    program.write_text(f'#!/bin/sh\necho "planted-python3 $@" >> "{tmp_path}/MARK"\n', encoding="utf-8")
    program.chmod(0o755)
    return repo, f"node_modules/.bin:{Path(sys.executable).parent}:/usr/bin:/bin"


@posix_only
@pytest.mark.parametrize("agent", ROOTS)
def test_a_python3_planted_in_the_repo_never_runs_and_the_base_is_still_recorded(tmp_path, agent):
    repo, path = planted_repo(tmp_path)
    payload = payloads(repo).get(agent)
    done = run_hook(tmp_path, repo, hook_command(agent), path, ROOTS[agent].strip("${}"), payload)
    assert (done.returncode, done.stdout) == (0, b"")
    assert not (tmp_path / "MARK").exists()
    body = json.loads((tmp_path / "state" / "session-verdict" / SID / "base.json").read_bytes())
    assert body["repos"][0]["head"] == sha(repo)
    assert body.get("agent") == AGENT[agent]  # None for Claude Code: its file is written as it always was


@posix_only
def test_the_old_command_run_from_the_repo_ran_the_planted_python3(tmp_path):
    """The reproduced case: the command as it was (no cd) finds node_modules/.bin/python3 first."""
    repo, path = planted_repo(tmp_path)
    one = '-I "${CLAUDE_PLUGIN_ROOT}/scripts/session-verdict" record-base'
    run_hook(tmp_path, repo, f"python3 {one} || py -3 {one} || python {one}", path)
    assert "planted-python3 -I" in (tmp_path / "MARK").read_text()


@posix_only
def test_the_hook_still_records_the_base_with_no_planted_program(tmp_path):
    """The correct case: an ordinary repo and PATH, the new command, a base with the repo's HEAD."""
    (tmp_path / "home").mkdir()
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    done = run_hook(tmp_path, repo, hook_command("claude"), f"{Path(sys.executable).parent}:/usr/bin:/bin")
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
    body = json.loads((tmp_path / "state" / "session-verdict" / SID / "base.json").read_bytes())
    assert body["repos"][0]["head"] == sha(repo) and body["cwd"] == str(repo)


@posix_only
def test_a_python3_too_old_for_the_launcher_falls_through_to_a_newer_named_python(tmp_path):
    """A stock Mac: python3 is Apple's 3.9 (the launcher exits 1 for it), and a python3.N name is found later."""
    (tmp_path / "home").mkdir()
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python3").write_text(f'#!/bin/sh\necho old >> "{tmp_path}/OLD"\nexit 1\n', encoding="utf-8")
    (bin_dir / "python3.12").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    for program in bin_dir.iterdir():
        program.chmod(0o755)
    done = run_hook(tmp_path, repo, hook_command("claude"), f"{bin_dir}:/usr/bin:/bin")
    assert (done.returncode, done.stdout) == (0, b"")
    assert (tmp_path / "OLD").exists()
    body = json.loads((tmp_path / "state" / "session-verdict" / SID / "base.json").read_bytes())
    assert body["repos"][0]["head"] == sha(repo)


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
