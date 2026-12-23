"""The skill's commands: plain, one line each, safe for any path, and right for every agent they are installed in.

The commands are read out of SKILL.md, so the doc and the test cannot drift. They run in bash, on Windows in Git Bash.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from gitfix import make_repo

PLUGIN = Path(__file__).resolve().parent.parent
SKILL = PLUGIN / "skills" / "session-verdict"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "hook_input"
SID = "7b1e5a6f-0000-4000-8000-0000000000a1"
WHEN = "2026-12-01T09:00:00Z"


def _bash():
    """A bash that reads the skill's commands: bash on PATH, or on Windows the one next to Git (never WSL's)."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    if git is None:
        return None
    for rel in ("../bin/bash.exe", "../../bin/bash.exe", "../../usr/bin/bash.exe"):
        candidate = (Path(git).parent / rel).resolve()
        if candidate.is_file():
            return str(candidate)
    return None


BASH = _bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="the skill's commands are POSIX shell and need bash")


def _text():
    """SKILL.md first, then the files its steps say to read."""
    return "".join(p.read_text(encoding="utf-8") for p in [SKILL / "SKILL.md", *sorted(SKILL.glob("references/*.md"))])


def _commands():
    blocks = re.findall(r"```\n(.*?)```", _text(), re.DOTALL)
    return [b.strip() for b in blocks if "scripts/session-verdict" in b]


VERBS = {
    "check --in-session": "check --in-session",
    "check --session": "check --session",
    "list": "session-verdict' list",
    "asks-path": "session-verdict' asks-path",
}


def _command(verb):
    found = [c for c in _commands() if VERBS[verb] in c]
    assert len(found) == 1, verb
    return found[0]


def _agent_rows():
    """(client, agent name or None) for each row of the skill's agent table."""
    rows = re.findall(r"^\| ([^|]+) \| (nothing|`--agent (\w+)`) \|$", _text(), re.MULTILINE)
    return [(client.strip(), name or None) for client, _, name in rows]


def _q(path):
    """A path as it goes between single quotes."""
    text = str(path).replace("\\", "/") if os.name == "nt" else str(path)
    return text.replace("'", "'\\''")


def _fill(command, base, repo, agent=None):
    """The command as an agent fills it in: both paths between single quotes, the interpreter this test runs on."""
    flag = f"--agent {agent}" if agent else ""
    out = command.replace("<base>", _q(base)).replace("<repo>", _q(repo)).replace("<id or path>", "x")
    out = out.replace(" <agent>", f" {flag}" if flag else "")
    return out.replace("python3 -I", f"'{_q(sys.executable)}' -I", 1)


def _env(home, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CLAUDE_", "KIMI_"))}
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_STATE_HOME=str(home / "state"),
               LOCALAPPDATA=str(home / "local"), CLAUDE_CONFIG_DIR=str(home / "config"))
    env.update(extra)
    return env


def _run(script, cwd, home, **extra):
    proc = subprocess.run([BASH, "-c", script + "\necho SHELL-ALIVE"], cwd=cwd, env=_env(home, **extra),
                          capture_output=True, text=True, timeout=120, check=False)
    return proc.stdout.replace("\r\n", "\n"), proc.stderr


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    make_repo(r, {"app.py": "x = 1\n"}, when=WHEN)
    return r


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


def test_the_four_commands_are_found():
    assert len(_commands()) == 4
    for verb in VERBS:
        _command(verb)


@pytest.mark.parametrize("verb", list(VERBS))
def test_each_command_is_one_plain_line_a_permission_rule_can_match(verb):
    """No construct a parser cannot model: no assignment before the command, no here-document, no substitution, no
    variable, no `if`, no `;` or pipe. What is left is `cd -- '<repo>'` then one `python3 -I '<script>' ...` call."""
    command = _command(verb)
    assert "\n" not in command
    for bad in ("IFS", "<<", "$", "`", ";", "|", "if ", "export ", "read "):
        assert bad not in command, (verb, bad)
    assert re.fullmatch(r"cd -- '<repo>' && python3 -I '<base>/\.\./\.\./scripts/session-verdict' [^&]+", command)


# ---- the repo path and the base are data, never shell text -------------------------------------------------------

NAMES = [
    "with space",
    "it's",
    "$(touch CANARY)",
    "`touch CANARY`",
    "$HOME ${HOME}",
    "a;touch CANARY;b",
    "x&&touch CANARY",
]
if os.name != "nt":
    NAMES += ['dq"x', "back\\slash", "$(touch CANARY)'; touch CANARY; echo '"]


@pytest.mark.parametrize("verb", list(VERBS))
@pytest.mark.parametrize("name", NAMES)
def test_a_hostile_folder_name_reaches_the_script_as_one_argument_and_nothing_runs(verb, name, tmp_path, home):
    base = tmp_path / name / "skills" / "session-verdict"
    (base.parent.parent / "scripts").mkdir(parents=True)
    (base.parent.parent / "scripts" / "session-verdict").write_text(
        "import json, os, sys\nprint(json.dumps([os.path.basename(os.getcwd()), sys.argv[1:]]))\n", encoding="utf-8")
    base.mkdir(parents=True)
    work = tmp_path / ("w " + name)
    work.mkdir()
    out, _ = _run(_fill(_command(verb), base, work, "codex_cli"), tmp_path, home)
    assert not (tmp_path / "CANARY").exists() and not (work / "CANARY").exists()
    lines = out.splitlines()
    assert lines[-1] == "SHELL-ALIVE"
    expected = {"check --in-session": ["check", "--in-session"], "check --session": ["check", "--session", "x"],
                "list": ["list"], "asks-path": ["asks-path"]}[verb]
    if verb != "list":
        expected += ["--agent", "codex_cli"]
    assert json.loads(lines[0]) == [work.name, expected]


@pytest.mark.parametrize("verb", list(VERBS))
def test_a_base_that_is_not_in_this_shell_stops_in_one_python_line_and_the_shell_survives(verb, repo, tmp_path, home):
    base = "/no/such/folder/skills/session-verdict"
    out, err = _run(_fill(_command(verb), base, repo), tmp_path, home)
    assert out.splitlines() == ["SHELL-ALIVE"]
    flat_err = re.sub(r"[\\/]+", "/", err)  # Git Bash on Windows maps /no/such to a drive path, with mixed slashes
    assert "scripts/session-verdict" in flat_err and "No such file" in flat_err
    assert not (repo / "CANARY").exists()


def _same(text, *roots):
    """Output with each state root written as <H>, so a run in one folder compares with a run in another."""
    for root in roots:
        for form in (str(root), str(root).replace("\\", "/")):
            text = text.replace(form, "<H>")
    return text.replace("\\", "/")


@pytest.mark.parametrize("verb", ["list", "asks-path", "check --in-session"])
def test_the_real_script_through_the_command_prints_what_the_script_prints_directly(verb, repo, tmp_path):
    """Each run has its own state root: a state folder made by one process kind is not judged by another here."""
    session = {"CLAUDE_CODE_SESSION_ID": SID}
    args = {"list": ["list"], "asks-path": ["asks-path"], "check --in-session": ["check", "--in-session"]}[verb]
    script = SKILL.parent.parent / "scripts" / "session-verdict"
    direct_home, shell_home = tmp_path / "direct", tmp_path / "shell"
    direct_home.mkdir()
    shell_home.mkdir()
    direct = subprocess.run([sys.executable, "-I", str(script), *args], cwd=repo, env=_env(direct_home, **session),
                            capture_output=True, text=True, timeout=120, check=False)
    out, err = _run(_fill(_command(verb), SKILL, repo), tmp_path, shell_home, **session)
    assert out.splitlines()[-1] == "SHELL-ALIVE"
    shown = _same("\n".join(out.splitlines()[:-1]), shell_home)
    expected = _same(direct.stdout.replace("\r\n", "\n").rstrip("\n"), direct_home)
    if verb == "check --in-session":  # the report hash covers the state path, so only the first two lines compare
        shown, expected = "\n".join(shown.splitlines()[:2]), "\n".join(expected.splitlines()[:2])
    assert shown == expected, err
    if verb != "check --in-session":
        assert direct.stdout.strip(), direct.stderr


# ---- the agent flag: each client's skill passes its own -----------------------------------------------------------

# the plugin folder of each manifest that ships this skill, and the agent it must name
MANIFEST_AGENTS = {
    ".codex-plugin": "codex_cli",
    ".cursor-plugin": "cursor",
    ".devin-plugin": "devin",
    ".factory-plugin": "factory_droid",
}


def test_the_table_has_a_row_for_the_default_and_for_every_manifest_that_ships_the_skill():
    rows = {name: client for client, name in _agent_rows()}
    assert None in rows and rows[None] == "Claude Code"
    agents = json.loads((PLUGIN / "src" / "session_verdict" / "data" / "agents.json").read_text(encoding="utf-8"))
    for name in (n for n in rows if n):
        assert name in agents["agents"], name
    for manifest, name in MANIFEST_AGENTS.items():
        assert (PLUGIN / manifest / "plugin.json").is_file()
        assert name in rows, manifest
    assert (PLUGIN / "kimi.plugin.json").is_file() and "kimi_code" in rows


def test_the_front_matter_keeps_the_model_from_starting_the_check_on_its_own():
    head = _text().split("\n---\n", 1)[0]
    assert "disable-model-invocation: true" in head.splitlines()


def test_the_skill_says_how_long_a_check_may_run_and_how_to_run_a_long_one():
    text = " ".join(_text().split())
    assert "timeout set to the most that tool allows" in text
    assert "background" in text and "never start it a second time" in text


@pytest.fixture
def started(tmp_path, home, repo):
    """A session start for the repo, recorded by the plugin's hook command run in the same shell kind as the skill."""
    payload = (FIXTURES / "session_start_startup.json").read_text(encoding="utf-8")
    payload = json.loads(payload.replace("@CWD@", json.dumps(str(repo))[1:-1]))
    payload.pop("_provenance", None)
    payload["session_id"] = SID
    stdin = tmp_path / "hook-input.json"
    stdin.write_text(json.dumps(payload), encoding="utf-8")
    script = PLUGIN / "scripts" / "session-verdict"
    out, err = _run(f"'{_q(sys.executable)}' -I '{_q(script)}' record-base < '{_q(stdin)}'", tmp_path, home)
    assert out == "SHELL-ALIVE\n", (out, err)
    return repo


def _cursor_started(tmp_path, home, repo):
    """A session start from a Cursor-shaped payload, which the hook labels `cursor`, run in the skill's shell kind."""
    payload = {"conversation_id": SID, "session_id": SID, "hook_event_name": "sessionStart",
               "workspace_roots": [str(repo)], "cwd": str(repo), "is_background_agent": False,
               "composer_mode": "agent", "transcript_path": None}
    stdin = tmp_path / "cursor-input.json"
    stdin.write_text(json.dumps(payload), encoding="utf-8")
    script = PLUGIN / "scripts" / "session-verdict"
    return _run(f"'{_q(sys.executable)}' -I '{_q(script)}' record-base < '{_q(stdin)}'", tmp_path, home)


NON_CLAUDE = [r for r in _agent_rows() if r[1] and r[1] != "kimi_code"]


@pytest.mark.parametrize(("client", "agent"), [r for r in NON_CLAUDE if r[1] == "cursor"], ids=lambda v: str(v))
def test_a_client_finds_the_session_its_own_hook_recorded_with_its_own_agent_flag(client, agent, repo, tmp_path, home):
    out, err = _cursor_started(tmp_path, home, repo)
    assert out == "SHELL-ALIVE\n", (out, err)
    folder, err = _run(_fill(_command("asks-path"), SKILL, repo, agent), tmp_path, home)
    first = folder.splitlines()[0]
    assert folder.splitlines()[-1] == "SHELL-ALIVE" and SID in first, (client, folder, err)
    check, _ = _run(_fill(_command("check --in-session"), SKILL, repo, agent), tmp_path, home)
    assert check.splitlines()[0].startswith("Session verdict: "), (client, check)
    # without its flag the same client stops at the Claude Code variable: the failure this table removes
    plain, err = _run(_fill(_command("asks-path"), SKILL, repo), tmp_path, home)
    assert "needs CLAUDE_CODE_SESSION_ID" in plain + err and SID not in plain


@pytest.mark.parametrize(("client", "agent"), [r for r in NON_CLAUDE if r[1] != "cursor"], ids=lambda v: str(v))
def test_a_client_never_takes_a_base_claude_code_recorded_and_the_skill_says_what_to_do(client, agent, started,
                                                                                      tmp_path, home):
    """The reproduced case: the only recorded base was written by Claude Code (a Claude-shaped payload)."""
    before = sorted(str(p.relative_to(home)) for p in (home / "state").rglob("*"))
    assert any(p.endswith("base.json") for p in before)  # the Claude Code base is there, and stays untouched
    for kind in ("asks-path", "check --in-session"):
        out, err = _run(_fill(_command(kind), SKILL, started, agent), tmp_path, home)
        text = out + err
        assert f"--in-session cannot find a {agent} session" in text, (client, kind, text)
        assert f"check --agent {agent} --session <its id or file>" in text
        assert "Session verdict:" not in text and "Report:" not in text
    assert sorted(str(p.relative_to(home)) for p in (home / "state").rglob("*")) == before


def test_kimi_code_asks_path_and_check_use_its_session_variable(started, tmp_path, home):
    env = {"KIMI_CODE_SESSION_ID": SID}
    folder, _ = _run(_fill(_command("asks-path"), SKILL, started, "kimi_code"), tmp_path, home, **env)
    assert SID in folder.splitlines()[0]
    check, _ = _run(_fill(_command("check --in-session"), SKILL, started, "kimi_code"), tmp_path, home, **env)
    assert check.splitlines()[0].startswith("Session verdict: ")


def test_claude_code_asks_path_needs_no_flag(started, tmp_path, home):
    folder, _ = _run(_fill(_command("asks-path"), SKILL, started), tmp_path, home, CLAUDE_CODE_SESSION_ID=SID)
    assert SID in folder.splitlines()[0]
