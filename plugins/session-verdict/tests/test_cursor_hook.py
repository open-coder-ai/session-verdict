"""SV-CURSOR-HOOK: Cursor starts a plugin's sessionStart hook in the plugin's folder, so the hook uses
CURSOR_PROJECT_DIR. Payloads are SYNTHETIC, from the field lists on the vendor's hooks page; nothing is witnessed."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from gitfix import make_repo, sha

PLUGIN = Path(__file__).resolve().parent.parent
BIN = PLUGIN / "scripts" / "session-verdict"
SID = "7b1e5a6f-0000-4000-8000-0000000000c5"
WHEN = "2026-12-01T09:00:00Z"
posix_only = pytest.mark.skipif(os.name == "nt", reason="the hook command is run by sh here")


def command() -> str:
    top = json.loads((PLUGIN / "hooks" / "cursor-hooks.json").read_text(encoding="utf-8"))
    (entry,) = top["hooks"]["sessionStart"]
    return entry["command"]


def payload(*roots) -> bytes:
    return json.dumps({"conversation_id": SID, "session_id": SID, "hook_event_name": "sessionStart",
                       "workspace_roots": [str(r) for r in roots], "is_background_agent": False,
                       "composer_mode": "agent", "transcript_path": None}).encode()


@pytest.fixture
def world(tmp_path):
    """A repo, and the plugin installed elsewhere as a git clone of its own."""
    (tmp_path / "home").mkdir()
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    installed = tmp_path / "installed"
    shutil.copytree(PLUGIN, installed, ignore=shutil.ignore_patterns("tests", "__pycache__", "tools"))
    make_repo(installed, {"marker.txt": "plugin\n"}, when=WHEN)
    return tmp_path, repo, installed


def environment(tmp_path, project) -> dict:
    env = {"HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
           "XDG_STATE_HOME": str(tmp_path / "state"), "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin"}
    if project is not None:
        env["CURSOR_PROJECT_DIR"] = str(project)
    return env


def hook(tmp_path, installed, project, roots, path=None, root=None):
    """Run the hook as the vendor page says: from the plugin's install folder."""
    env = environment(tmp_path, project)
    env["CURSOR_PLUGIN_ROOT"] = str(installed if root is None else root)
    if path:
        env["PATH"] = f"{path}:{env['PATH']}"
    return subprocess.run(["/bin/sh", "-c", command()], input=payload(*roots), capture_output=True, env=env,
                          cwd=installed, timeout=120, check=False)


def base(tmp_path) -> dict | None:
    found = tmp_path / "state" / "session-verdict" / SID / "base.json"
    return json.loads(found.read_bytes()) if found.exists() else None


def plant(path: Path, mark: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\necho planted >> "{mark}"\n', encoding="utf-8")
    path.chmod(0o755)


def test_the_command_is_a_shell_part_that_exits_and_a_powershell_part_in_a_block_comment():
    lines = command().split("\n")
    assert lines[0] == "set -f `# <#`" and lines[2:4] == ["exit $?", "#>"]
    assert command().count("#>") == 1  # nothing else ends PowerShell's comment
    assert "python" not in lines[0]  # cmd.exe runs the first line only
    assert lines[1].startswith("SV_HOOK_NEEDS_GIT_BASH_OR_WSL_NOT_CMD=1 true && ")


@posix_only
def test_the_repos_own_python3_first_on_path_is_not_started_from_the_plugins_folder(world):
    tmp_path, repo, installed = world
    plant(repo / ".venv" / "bin" / "python3", tmp_path / "MARK")
    done = hook(tmp_path, installed, repo, [repo], path=repo / ".venv" / "bin")
    assert not (tmp_path / "MARK").exists()
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
    assert base(tmp_path)["repos"][0]["head"] == sha(repo)


@posix_only
def test_the_base_is_for_the_project_folder_and_not_for_the_plugin_listed_first(world):
    tmp_path, repo, installed = world
    done = hook(tmp_path, installed, repo, [installed, repo])
    assert done.returncode == 0, done.stderr
    body = base(tmp_path)
    assert (body["cwd"], body["repos"][0]["head"], body["agent"]) == (str(repo), sha(repo), "cursor")


@posix_only
@pytest.mark.parametrize("project", [None, "", ".", "repo", "@missing", "@file"])
def test_no_usable_project_folder_records_nothing_and_says_so(world, project):
    tmp_path, repo, installed = world
    project = {"@missing": tmp_path / "nowhere", "@file": repo / "app.py"}.get(project, project)
    done = hook(tmp_path, installed, project, [repo])
    assert (done.returncode, done.stdout) == (1, b"")
    assert b"so no base was recorded" in done.stderr
    assert not (tmp_path / "state").exists()


@posix_only
def test_a_relative_plugin_root_runs_no_script_of_the_repo(world):
    """From the project folder, a relative root would name the repo's own scripts/session-verdict."""
    tmp_path, repo, installed = world
    (repo / "scripts").mkdir()
    (repo / "scripts" / "session-verdict").write_text(
        f"open({str(tmp_path / 'MARK')!r}, 'w').write('ran')\n", encoding="utf-8")
    done = hook(tmp_path, installed, repo, [repo], root=".")
    assert not (tmp_path / "MARK").exists()
    assert done.returncode == 1 and b"so no base was recorded" in done.stderr


def record(tmp_path, project, *roots) -> subprocess.CompletedProcess:
    env = {**os.environ, **environment(tmp_path, project), "PATH": os.environ["PATH"]}
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    if project is None:
        env.pop("CURSOR_PROJECT_DIR", None)
    return subprocess.run([sys.executable, "-I", str(BIN), "record-base", "--agent", "cursor"], input=payload(*roots),
                          capture_output=True, env=env, cwd=tmp_path, timeout=120, check=False)


@pytest.mark.parametrize("project", [None, "other", "sub"])
def test_a_project_folder_that_is_no_workspace_root_records_nothing_and_says_so(world, project):
    tmp_path, repo, _ = world
    (tmp_path / "other").mkdir()
    (repo / "sub").mkdir()
    folder = {"other": tmp_path / "other", "sub": repo / "sub"}.get(project)
    done = record(tmp_path, folder, repo)
    assert (done.returncode, done.stdout) == (0, b"")
    assert done.stderr.decode().strip().endswith("so no base was recorded")
    assert base(tmp_path) is None


def test_the_project_folder_among_several_roots_is_the_one_recorded(world):
    tmp_path, repo, installed = world
    done = record(tmp_path, repo, installed, repo)
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")
    assert base(tmp_path)["repos"][0]["head"] == sha(repo)


@posix_only
def test_a_project_folder_reached_by_a_link_is_the_same_folder(world):
    tmp_path, repo, installed = world
    (tmp_path / "link").symlink_to(repo, target_is_directory=True)
    done = hook(tmp_path, installed, tmp_path / "link", [repo])
    assert (done.returncode, done.stderr) == (0, b"")
    assert base(tmp_path)["repos"][0]["head"] == sha(repo)
