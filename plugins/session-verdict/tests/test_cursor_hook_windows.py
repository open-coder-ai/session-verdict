"""SV-CURSOR-HOOK part 3: on Windows the command is handed to PowerShell 5.1 and 7, started in the plugin's folder.

How the Cursor app itself calls it has not been seen: the command string is given to -Command with the payload on stdin,
and also piped into it as `$input`."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from gitfix import make_repo, sha

PLUGIN = Path(__file__).resolve().parent.parent
SID = "7b1e5a6f-0000-4000-8000-0000000000c6"
WHEN = "2026-12-01T09:00:00Z"
pytestmark = pytest.mark.skipif(os.name != "nt", reason="PowerShell on Windows")
SHELLS = ["powershell", "pwsh"]
PIPED = "$input | & ([scriptblock]::Create($env:SV_TEST_COMMAND))"


def command() -> str:
    top = json.loads((PLUGIN / "hooks" / "cursor-hooks.json").read_text(encoding="utf-8"))
    (entry,) = top["hooks"]["sessionStart"]
    return entry["command"]


@pytest.fixture(scope="module")
def marker(tmp_path_factory) -> Path:
    """An .exe that leaves MARK_FILE and exits 0, to stand for a python3 planted in a repo."""
    out = tmp_path_factory.mktemp("marker") / "marker.exe"
    source = ('class P { static void Main() { System.IO.File.WriteAllText('
              'System.Environment.GetEnvironmentVariable("MARK_FILE"), "ran"); } }')
    build = f"Add-Type -TypeDefinition '{source}' -OutputType ConsoleApplication -OutputAssembly '{out}'"
    subprocess.run(["powershell", "-NoProfile", "-Command", build], check=True, timeout=120)
    return out


@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    installed = tmp_path / "installed"
    shutil.copytree(PLUGIN, installed, ignore=shutil.ignore_patterns("tests", "__pycache__", "tools"))
    return tmp_path, repo, installed


def plant(folder: Path, marker: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(marker, folder / "python3.exe")
    return folder


def slashed(path) -> str:
    return "/" + str(path).replace("\\", "/")


def run(world, shell="powershell", project=None, roots=None, plugin=None, path=(), python=True, piped=False, repo=None):
    tmp_path, default, installed = world
    repo = repo or default
    if shutil.which(shell) is None:
        assert shell == "pwsh", "Windows always has powershell"
        pytest.skip("no pwsh here")
    system = Path(os.environ["SystemRoot"], "System32")
    entries = [str(p) for p in path]
    if python:
        entries.append(str(Path(sys.executable).parent))
    entries += [str(Path(shutil.which("git")).parent), str(system), str(system / "WindowsPowerShell" / "v1.0")]
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PATH", "CLAUDE_CODE_SESSION_ID", "VIRTUAL_ENV")}
    env.update({"PATH": ";".join(entries), "MARK_FILE": str(tmp_path / "MARK"), "HOME": str(tmp_path / "home"),
                "USERPROFILE": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state"),
                "CURSOR_PLUGIN_ROOT": str(installed if plugin is None else plugin), "SV_TEST_COMMAND": command()})
    project = str(repo) if project is None else project
    env.pop("CURSOR_PROJECT_DIR", None)
    if project:
        env["CURSOR_PROJECT_DIR"] = project
    body = json.dumps({"conversation_id": SID, "session_id": SID, "hook_event_name": "sessionStart",
                       "workspace_roots": [str(r) for r in (roots or [repo])]}, ensure_ascii=False)
    start = [shutil.which(shell), "-NoProfile", "-Command", PIPED if piped else command()]
    return subprocess.run(start, input=body.encode("utf-8"), capture_output=True, env=env, cwd=installed, timeout=180,
                          check=False)


def base(tmp_path) -> dict | None:
    found = list((tmp_path / "state").rglob("base.json"))
    return json.loads(found[0].read_bytes()) if found else None


def recorded(world, done, repo=None):
    tmp_path = world[0]
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert done.stdout.strip() == b""
    assert not (tmp_path / "MARK").exists()
    body = base(tmp_path)
    assert body, (done.stdout, done.stderr)
    assert (body["agent"], body["repos"][0]["head"]) == ("cursor", sha(repo or world[1]))


def refused(world, done, why=b"so no base was recorded"):
    assert done.returncode == 1, (done.stdout, done.stderr)
    assert why in done.stderr
    assert not (world[0] / "MARK").exists()
    assert base(world[0]) is None


def test_the_stand_in_leaves_its_mark_when_it_is_run(tmp_path, marker):
    subprocess.run([str(marker)], env={**os.environ, "MARK_FILE": str(tmp_path / "MARK")}, check=True, timeout=60)
    assert (tmp_path / "MARK").exists()


@pytest.mark.parametrize("piped", [False, True])
@pytest.mark.parametrize("shell", SHELLS)
def test_the_start_is_recorded_for_the_project(world, shell, piped):
    recorded(world, run(world, shell, piped=piped))


@pytest.mark.parametrize("shell", SHELLS)
def test_the_repos_own_python3_first_on_path_is_not_started(world, marker, shell):
    planted = plant(world[1] / ".venv" / "Scripts", marker)
    recorded(world, run(world, shell, path=[planted]))


@pytest.mark.parametrize("spelling", ["swapped-case", "junction", "relative", "dot-dot"])
def test_a_planted_python3_named_another_way_is_not_started(world, marker, spelling):
    tmp_path, repo, _ = world
    planted = plant(repo / "bin", marker)
    if spelling == "junction":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "entry"), str(planted)], check=True,
                       capture_output=True, timeout=60)
        entry = tmp_path / "entry"
    else:
        (tmp_path / "other").mkdir()
        entry = {"swapped-case": str(planted).swapcase(), "relative": "..\\repo\\bin",
                 "dot-dot": f"{tmp_path}\\other\\..\\repo\\bin"}[spelling]
    recorded(world, run(world, path=[entry]))


def test_a_planted_python3_named_by_its_short_name_is_not_started(world, marker):
    import ctypes

    repo = world[1]
    planted = plant(repo / "a folder with a long name", marker)
    short = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(planted), short, 1024)
    if short.value.lower() == str(planted).lower():
        pytest.skip("this drive makes no short names")
    recorded(world, run(world, path=[short.value]))


def test_a_python_in_the_main_checkout_is_refused_from_a_linked_worktree(world, marker):
    tmp_path, repo, _ = world
    planted = plant(repo / "bin", marker)
    work = tmp_path / "linked"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(work)], check=True, timeout=60)
    recorded(world, run(world, project=str(work), roots=[work], path=[planted]))


@pytest.mark.parametrize("shell", SHELLS)
def test_folders_written_with_a_slash_before_the_drive_are_the_same_folders(world, shell):
    _, repo, installed = world
    recorded(world, run(world, shell, project=slashed(repo), roots=[slashed(repo)], plugin=slashed(installed)))


@pytest.mark.parametrize("shell", SHELLS)
def test_a_project_folder_with_letters_outside_ascii_is_recorded(world, shell):
    tmp_path = world[0]
    repo = tmp_path / "rép ünï"
    make_repo(repo, {"app.py": "x = 2\n"}, when=WHEN)
    recorded(world, run(world, shell, repo=repo), repo)


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("project", ["", "repo", "\\repo", "C:repo", "@missing"])
def test_no_usable_project_folder_records_nothing_and_says_so(world, shell, project):
    project = str(world[0] / "nowhere") if project == "@missing" else project
    refused(world, run(world, shell, project=project))


def test_only_a_planted_python_records_nothing_and_says_so(world, marker):
    planted = plant(world[1] / "bin", marker)
    refused(world, run(world, path=[planted], python=False), b"no safe Python found outside the repo")
