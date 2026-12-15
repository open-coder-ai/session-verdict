"""The skill's commands stop in one line when scripts/session-verdict is not a file in the shell.

The commands are read out of SKILL.md, so the doc and the test cannot drift.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
SKILL = PLUGIN / "skills" / "session-verdict"
BASE_PLACEHOLDER = "<this skill's base directory>"

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None, reason="the skill's commands are POSIX shell"
)


def _commands():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```\n(.*?)```", text, re.DOTALL)
    return [b for b in blocks if "scripts/session-verdict" in b]


VERBS = {
    "check --in-session": "check --in-session",
    "check --session": "check --session <id or path>",
    "list": 'session-verdict" list',
    "asks-path": 'session-verdict" asks-path',
}


def _command(verb):
    found = [c for c in _commands() if VERBS[verb] in c]
    assert len(found) == 1, verb
    return found[0]


def _fill(command, base, repo):
    command = re.sub(r"<the repo[^>]*>", repo, command)
    return command.replace(BASE_PLACEHOLDER, base).replace("<id or path>", "x")


def _run(script, cwd, home):
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "XDG_STATE_HOME": str(home / "state")}
    proc = subprocess.run(
        ["bash", "-c", script + "\necho SHELL-ALIVE"],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=60, check=False,
    )
    return proc.stdout, proc.stderr


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(r), *args], check=True, capture_output=True)
    return r


def test_the_four_commands_are_found():
    assert len(_commands()) == 4
    for verb in VERBS:
        _command(verb)


@pytest.mark.parametrize("verb", list(VERBS))
@pytest.mark.parametrize(
    "base",
    ["C:/Work/u/.cursor/plugins/cache/x/skills/session-verdict", "/no/such/folder/skills/session-verdict"],
)
def test_missing_base_prints_one_line_and_the_shell_survives(verb, base, repo, tmp_path):
    out, _ = _run(_fill(_command(verb), base, str(repo)), tmp_path, tmp_path)
    lines = out.splitlines()
    assert lines[-1] == "SHELL-ALIVE"
    assert len(lines) == 2
    assert lines[0] == (
        f"session-verdict: {base}/../../scripts/session-verdict is not a file in this shell; "
        "session-verdict must run where the plugin is installed"
    )


ODD = [
    "/x/with space/skills/session-verdict",
    '/x/dq"/skills/session-verdict',
    "/x/sq'/skills/session-verdict",
    "/x/$(touch CANARY)/skills/session-verdict",
    "/x/`touch CANARY`/skills/session-verdict",
    "/x/$HOME/${HOME}/skills/session-verdict",
    '/x/"; touch CANARY; echo "/skills/session-verdict',
    "/x/a\\b/skills/session-verdict",
]


@pytest.mark.parametrize("verb", list(VERBS))
@pytest.mark.parametrize("base", ODD)
def test_odd_missing_base_executes_nothing(verb, base, repo, tmp_path):
    out, _ = _run(_fill(_command(verb), base, str(repo)), tmp_path, tmp_path)
    assert not (tmp_path / "CANARY").exists()
    assert not (repo / "CANARY").exists()
    lines = out.splitlines()
    assert len(lines) == 2 and lines[1] == "SHELL-ALIVE"
    assert lines[0] == (
        f"session-verdict: {base}/../../scripts/session-verdict is not a file in this shell; "
        "session-verdict must run where the plugin is installed"
    )


@pytest.mark.parametrize("verb", list(VERBS))
def test_real_base_output_equals_the_unguarded_command(verb, repo, tmp_path):
    new = _run(_fill(_command(verb), str(SKILL), str(repo)), tmp_path, tmp_path)
    old_cmd = _command(verb)
    unguarded = re.search(r"^\s*(cd .*)$", old_cmd, re.MULTILINE).group(1).replace(
        '"$base/../../scripts/session-verdict"', f'"{SKILL}/../../scripts/session-verdict"'
    ).replace("$sv_py", "python3")  # the POSIX interpreter the block would choose
    old = _run(_fill(unguarded, str(SKILL), str(repo)), tmp_path, tmp_path)
    assert new == old
    assert "is not a file in this shell" not in new[0]


@pytest.mark.parametrize("verb", list(VERBS))
def test_odd_but_real_base_runs_the_launcher(verb, repo, tmp_path):
    base = tmp_path / "it's a $HOME `x` \"q\"" / "skills" / "session-verdict"
    (base.parent.parent / "scripts").mkdir(parents=True)
    base.mkdir(parents=True)
    (base.parent.parent / "scripts" / "session-verdict").write_text("print('LAUNCHED')\n")
    out, _ = _run(_fill(_command(verb), str(base), str(repo)), tmp_path, tmp_path)
    assert out.splitlines() == ["LAUNCHED", "SHELL-ALIVE"]
