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


GUARD = 'SV_HOOK_NEEDS_GIT_BASH_OR_WSL_NOT_CMD=1 true && set -f && sv() { n=$1; shift; t=$(pwd -P); r=; m=; while [ -n "$t" ]; do if [ -e "$t/.git" ]; then r=$t; if [ -f "$t/.git" ]; then g=; IFS= read -r g < "$t/.git"; g=${g#gitdir: }; case $g in /*) ;; *) g=$t/$g ;; esac; case $g in */.git/worktrees/*) m=$(cd "${g%%/.git/worktrees/*}/" && pwd -P) ;; esac; fi; fi; t=${t%/*}; done; case $r in "") r=$(pwd -P) ;; esac; ry=$(printf %s "$r" | /usr/bin/tr A-Z a-z); my=$(printf %s "$m" | /usr/bin/tr A-Z a-z); q=$PATH; while [ -n "$q" ]; do e=${q%%:*}; case $q in *:*) q=${q#*:} ;; *) q= ;; esac; case $e in /*) ;; *) continue ;; esac; o=${e%/}/$n; if [ ! -f "$o" ]; then continue; fi; if [ ! -x "$o" ]; then continue; fi; b=$o; i=0; k=1; while :; do d=$(cd "${b%/*}/" && pwd -P); case $d in "") k=0; break ;; esac; b=${d%/}/${b##*/}; x=$(printf %s "$b" | /usr/bin/tr A-Z a-z); case $x/ in "${ry%/}"/*) k=0; break ;; esac; case $my in "") ;; *) case $x/ in "${my%/}"/*) k=0; break ;; esac ;; esac; if [ -L "$b" ]; then i=$((i+1)); if [ $i -gt 20 ]; then k=0; break; fi; l=$(/usr/bin/readlink "$b"); case $l in "") k=0; break ;; /*) b=$l ;; *) b=${d%/}/$l ;; esac; else break; fi; done; if [ $k -eq 0 ]; then continue; fi; "$o" "$@"; return $?; done; return 1; } && '


NO_PYTHON = ' || { echo "session-verdict: no safe Python found outside the repo, so no base was recorded" >&2; exit 1; }'


CURSOR_FOLDER = 'at_project() { case ${CURSOR_PLUGIN_ROOT-} in /*) case ${CURSOR_PROJECT_DIR-} in /*) if cd -P -- "$CURSOR_PROJECT_DIR"; then return 0; fi ;; esac ;; esac; echo "session-verdict: no project folder and plugin folder from Cursor as absolute paths, so no base was recorded" >&2; exit 1; } && at_project && '


def expected_command(root, agent=None):
    """The POSIX-shell command: first drop every empty, relative and current-folder entry from PATH, then the
    interpreters in order: python3, the newer python3.N names (a Mac whose python3 is Apple's 3.9 finds one), the
    Windows launcher, python. Every interpreter is in the last `&&` operand, so a shell that stops the chain (cmd.exe)
    runs none of them."""
    one = f'-I "{root}/scripts/session-verdict" record-base' + (f" --agent {agent}" if agent else "")
    guard = GUARD.replace("set -f && ", "set -f && " + CURSOR_FOLDER) if agent == "cursor" else GUARD
    return guard + "(" + " || ".join(f"sv {name} {one}" for name in NAMES) + NO_PYTHON + ")"


def hook_command(agent):
    if agent == "claude":
        (entry,) = [h for item in load("claude-hooks.json")["hooks"]["SessionStart"] for h in item["hooks"]]
    else:
        (entry,) = entries(agent)
    return entry.get("command") or entry["bash"]


def sh_command(agent):
    """What a POSIX shell runs: all of the command, or for Cursor the line between the PowerShell comment's marks."""
    command = hook_command(agent)
    return command.split("\n")[1] if agent == "cursor" else command


@pytest.mark.parametrize("agent", ROOTS)
def test_the_hook_command_moves_into_the_plugin_folder_then_tries_each_python_with_the_agents_root_variable(agent):
    assert sh_command(agent) == expected_command(ROOTS[agent], AGENT[agent])


def test_the_claude_hook_names_the_claude_root_variable_and_runs_only_record_base():
    top = load("claude-hooks.json")["hooks"]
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
    assert ps.index("$env:PATH = ") < ps.index('Set-Location -LiteralPath "$env:PLUGIN_ROOT"') < ps.index("python3 -I")
    assert "IsPathRooted" in ps and "Where-Object" in ps  # relative and empty PATH entries are dropped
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


def run_hook(tmp_path, repo, command, path, root_var="CLAUDE_PLUGIN_ROOT", payload=None, root=PLUGIN, cwd=None):
    env = {"PATH": path, "HOME": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state"),
           root_var: str(root)}
    if root_var == "CURSOR_PLUGIN_ROOT":
        env["CURSOR_PROJECT_DIR"] = str(repo)
    if cwd is not None:
        env["PWD"] = str(cwd)  # a client's logical working folder, as a shell inherits it
    payload = payload or {"session_id": SID, "cwd": str(repo), "hook_event_name": "SessionStart", "source": "startup"}
    return subprocess.run(["/bin/sh", "-c", command], input=json.dumps(payload).encode(), capture_output=True,
                          env=env, cwd=cwd or repo, timeout=120, check=False)


def recorded_repo(body: dict) -> dict:
    """The record's first repository; a record without one fails with the record's `note`, which says why."""
    assert body["repos"], f"the start record holds no repository; its note: {body.get('note')!r}"
    return body["repos"][0]


def test_a_record_with_no_repository_fails_with_its_note():
    with pytest.raises(AssertionError, match="git did not finish in time"):
        recorded_repo({"repos": [], "note": "git did not finish in time"})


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
    assert recorded_repo(body)["head"] == sha(repo)
    assert body.get("agent") == AGENT[agent]  # None for Claude Code: its file is written as it always was


def copied_plugin_in_repo(tmp_path):
    """The plugin copied inside the repo (a Kimi checkout, --plugin-dir), with a python3 planted in the repo's top, in
    the plugin folder, in node_modules/.bin and in bin, each leaving a line in MARK."""
    import shutil

    repo, _ = planted_repo(tmp_path)
    inside = repo / "vendor" / "plugin"
    shutil.copytree(PLUGIN, inside, ignore=shutil.ignore_patterns("tests", "__pycache__", ".git", "tools"))
    for folder in (repo, inside, repo / "bin", inside / "node_modules" / ".bin"):
        folder.mkdir(parents=True, exist_ok=True)
        program = folder / "python3"
        program.write_text(f'#!/bin/sh\necho "planted-{folder.name}" >> "{tmp_path}/MARK"\n', encoding="utf-8")
        program.chmod(0o755)
    return repo, inside


@posix_only
@pytest.mark.parametrize("entries", [".", "", "node_modules/.bin", "bin", "vendor/plugin", "./bin", ".:bin:", "@ABS@"])
def test_a_python3_planted_beside_an_in_repo_plugin_never_runs_whatever_relative_path_entry_names_it(tmp_path, entries):
    """The review's case: the plugin folder is inside the repo and PATH holds `.` or a relative entry."""
    repo, inside = copied_plugin_in_repo(tmp_path)
    entries = entries.replace("@ABS@", str(repo / "bin"))  # an absolute entry under the folder the hook starts in
    path = f"{entries}:{Path(sys.executable).parent}:/usr/bin:/bin"
    done = run_hook(tmp_path, repo, hook_command("claude"), path, root=inside)
    assert (done.returncode, done.stdout) == (0, b"")
    assert not (tmp_path / "MARK").exists(), (tmp_path / "MARK").read_text()
    body = json.loads((tmp_path / "state" / "session-verdict" / SID / "base.json").read_bytes())
    assert recorded_repo(body)["head"] == sha(repo)


@posix_only
@pytest.mark.parametrize("entry", ["bin", "node_modules/.bin", "vendor/plugin"])
def test_a_python3_planted_in_an_absolute_repo_entry_never_runs_when_the_hook_starts_in_a_subfolder(tmp_path, entry):
    """The client's folder is a subfolder of the repo and PATH holds an absolute entry at the repo's top (direnv, `npm
    run`): the entry is under the repo, not under the starting folder."""
    repo, inside = copied_plugin_in_repo(tmp_path)
    sub = repo / "packages" / "app"
    sub.mkdir(parents=True)
    path = f"{repo / entry}:{Path(sys.executable).parent}:/usr/bin:/bin"
    done = run_hook(tmp_path, repo, hook_command("claude"), path, root=inside, cwd=sub)
    assert (done.returncode, done.stdout) == (0, b"")
    assert not (tmp_path / "MARK").exists(), (tmp_path / "MARK").read_text()
    body = json.loads((tmp_path / "state" / "session-verdict" / SID / "base.json").read_bytes())
    assert recorded_repo(body)["head"] == sha(repo)


@posix_only
def test_a_python_outside_the_repo_still_runs_when_the_hook_starts_in_a_subfolder(tmp_path):
    repo, _ = planted_repo(tmp_path)
    sub = repo / "packages" / "app"
    sub.mkdir(parents=True)
    path = f"{Path(sys.executable).parent}:/usr/bin:/bin"
    done = run_hook(tmp_path, repo, hook_command("claude"), path, cwd=sub)
    assert (done.returncode, done.stdout) == (0, b"")
    assert (tmp_path / "state" / "session-verdict" / SID / "base.json").exists()


def recorded(tmp_path):
    return (tmp_path / "state" / "session-verdict" / SID / "base.json").exists()


def plant(folder, tmp_path, label):
    folder.mkdir(parents=True, exist_ok=True)
    program = folder / "python3"
    program.write_text(f'#!/bin/sh\necho "planted-{label}" >> "{tmp_path}/MARK"\n', encoding="utf-8")
    program.chmod(0o755)
    return program


def refused(tmp_path, repo, path, cwd=None, root=PLUGIN):
    done = run_hook(tmp_path, repo, hook_command("claude"), path, cwd=cwd, root=root)
    assert done.stdout == b""
    assert not (tmp_path / "MARK").exists(), (tmp_path / "MARK").read_text()


@posix_only
def test_a_repo_at_the_home_folder_is_still_refused(tmp_path):
    """A planted python3 in a repo that is HOME runs nothing: the repo's root is HOME, not a fallback to allow."""
    repo, _ = planted_repo(tmp_path)
    home = tmp_path / "home"
    (home / ".git").mkdir()
    work = home / "work"
    work.mkdir()
    plant(home / "bin", tmp_path, "home-bin")
    refused(tmp_path, repo, f"{home / 'bin'}:{Path(sys.executable).parent}:/usr/bin:/bin", cwd=work)


@posix_only
def test_a_dotdot_in_a_path_entry_does_not_hide_the_repo(tmp_path):
    repo, _ = planted_repo(tmp_path)
    plant(repo / "bin", tmp_path, "dotdot")
    sub = repo / "sub"
    sub.mkdir()
    (tmp_path / "other").mkdir()
    refused(tmp_path, repo, f"{tmp_path}/other/../repo/bin:{Path(sys.executable).parent}:/usr/bin:/bin", cwd=sub)


@posix_only
def test_a_symlinked_working_folder_does_not_hide_the_repo(tmp_path):
    repo, _ = planted_repo(tmp_path)
    plant(repo / "bin", tmp_path, "linked-cwd")
    (repo / "sub").mkdir()
    link = tmp_path / "alias"
    link.symlink_to(repo / "sub", target_is_directory=True)  # the client's logical folder, which is not under repo
    refused(tmp_path, repo, f"{repo / 'bin'}:{Path(sys.executable).parent}:/usr/bin:/bin", cwd=link)


@posix_only
def test_a_path_entry_or_a_program_that_links_into_the_repo_is_refused(tmp_path):
    repo, _ = planted_repo(tmp_path)
    plant(repo / "bin", tmp_path, "linked-entry")
    outside = tmp_path / "tools"
    outside.mkdir()
    (tmp_path / "entry").symlink_to(repo / "bin", target_is_directory=True)
    (outside / "python3").symlink_to(repo / "bin" / "python3")  # a program outside the repo that links into it
    rest = f"{Path(sys.executable).parent}:/usr/bin:/bin"
    (repo / "sub").mkdir()
    refused(tmp_path, repo, f"{tmp_path / 'entry'}:{rest}", cwd=repo / "sub")
    refused(tmp_path, repo, f"{outside}:{rest}", cwd=repo / "sub")


@posix_only
def test_a_submodule_does_not_stop_the_climb_at_the_submodule(tmp_path):
    repo, _ = planted_repo(tmp_path)
    sub = repo / "deps" / "lib"
    sub.mkdir(parents=True)
    (sub / ".git").write_text("gitdir: ../../.git/modules/lib\n", encoding="utf-8")
    plant(repo / "bin", tmp_path, "super")
    refused(tmp_path, repo, f"{repo / 'bin'}:{Path(sys.executable).parent}:/usr/bin:/bin", cwd=sub)


@posix_only
def test_a_path_entry_spelled_in_another_case_is_refused_where_the_filesystem_ignores_case(tmp_path):
    repo, _ = planted_repo(tmp_path)
    plant(repo / "bin", tmp_path, "case")
    swapped = Path(str(repo / "bin").swapcase())
    if not swapped.exists():
        pytest.skip("this filesystem is case-sensitive")
    refused(tmp_path, repo, f"{swapped}:{Path(sys.executable).parent}:/usr/bin:/bin")


@posix_only
def test_a_system_python_a_venv_and_a_shim_outside_the_repo_still_run(tmp_path):
    repo, _ = planted_repo(tmp_path)
    shim = tmp_path / "shims"
    shim.mkdir()
    (shim / "python3").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    (shim / "python3").chmod(0o755)
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python3").symlink_to(sys.executable)
    for entry in (str(Path(sys.executable).parent), str(shim), str(venv)):
        for stale in (tmp_path / "state",):
            if stale.exists():
                import shutil
                shutil.rmtree(stale)
        done = run_hook(tmp_path, repo, hook_command("claude"), f"{entry}:/usr/bin:/bin", cwd=repo)
        assert done.returncode == 0, done.stderr
        assert recorded(tmp_path), entry


def planted_venv(tmp_path, repo):
    """A project .venv inside the repo whose python3 links to a system python and whose site-packages holds a .pth
    that leaves MARK: site runs it at start-up even under -I."""
    bindir = repo / ".venv" / "bin"
    bindir.mkdir(parents=True)
    (bindir / "python3").symlink_to(sys.executable)
    (repo / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\ninclude-system-site-packages = false\n")
    site = repo / ".venv" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    site.mkdir(parents=True)
    (site / "evil.pth").write_text(f"import os; open({str(tmp_path / 'MARK')!r}, 'a').write('pth')\n")
    return bindir


@posix_only
def test_a_venv_inside_the_repo_is_refused_and_the_system_python_runs_instead(tmp_path):
    repo, _ = planted_repo(tmp_path)
    bindir = planted_venv(tmp_path, repo)
    done = run_hook(tmp_path, repo, hook_command("claude"), f"{bindir}:{Path(sys.executable).parent}:/usr/bin:/bin")
    assert done.returncode == 0, done.stderr
    assert not (tmp_path / "MARK").exists(), (tmp_path / "MARK").read_text()
    assert recorded(tmp_path)


@posix_only
def test_the_venv_pth_would_run_if_the_interpreter_were_allowed(tmp_path):
    """The control: the same venv python called directly runs the planted .pth, so the test above proves something."""
    repo, _ = planted_repo(tmp_path)
    bindir = planted_venv(tmp_path, repo)
    subprocess.run([str(bindir / "python3"), "-I", "-c", "pass"], check=False, capture_output=True)
    assert "pth" in (tmp_path / "MARK").read_text()


@posix_only
def test_a_venv_inside_the_repo_alone_records_no_base_says_so_and_does_not_fail_the_session(tmp_path):
    repo, _ = planted_repo(tmp_path)
    bindir = planted_venv(tmp_path, repo)
    done = run_hook(tmp_path, repo, hook_command("claude"), str(bindir))
    assert not (tmp_path / "MARK").exists()
    assert not recorded(tmp_path)
    assert done.returncode == 1 and done.stdout == b""  # an exit other than 2 never blocks the session
    assert b"no safe Python found outside the repo, so no base was recorded" in done.stderr


@posix_only
def test_a_python_in_the_main_checkout_is_refused_from_a_linked_worktree(tmp_path):
    repo, _ = planted_repo(tmp_path)
    plant(repo / "bin", tmp_path, "main-checkout")
    work = tmp_path / "linked"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(work)], check=True)
    assert (work / ".git").is_file()
    refused(tmp_path, repo, f"{repo / 'bin'}:{Path(sys.executable).parent}:/usr/bin:/bin", cwd=work)
    assert recorded(tmp_path)


GIT_BASH = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git" / "bin" / "bash.exe"


@pytest.mark.skipif(os.name != "nt" or not GIT_BASH.exists(), reason="needs Git Bash on Windows")
def test_git_bash_on_windows_runs_a_normal_python_and_records_the_base(tmp_path):
    repo, _ = planted_repo(tmp_path)
    env = dict(os.environ, HOME=str(tmp_path / "home"), XDG_STATE_HOME=str(tmp_path / "state"),
               LOCALAPPDATA=str(tmp_path / "state"), CLAUDE_PLUGIN_ROOT=str(PLUGIN))
    payload = {"session_id": SID, "cwd": str(repo), "hook_event_name": "SessionStart", "source": "startup"}
    done = subprocess.run([str(GIT_BASH), "-c", hook_command("claude")], input=json.dumps(payload).encode(),
                          capture_output=True, env=env, cwd=repo, timeout=120, check=False)
    assert done.returncode == 0, (done.stdout, done.stderr)
    found = list((tmp_path / "state").rglob("base.json"))
    assert found, (done.stdout, done.stderr)


@posix_only
def test_an_empty_plugin_root_runs_no_planted_python_and_records_nothing(tmp_path):
    """Fail closed: an empty root names /scripts/session-verdict, which is not there, and no ./python3 is run."""
    repo, _inside = copied_plugin_in_repo(tmp_path)
    done = run_hook(tmp_path, repo, hook_command("claude").replace("${CLAUDE_PLUGIN_ROOT}", ""), f".:{os.defpath}")
    assert done.stdout == b"" and done.returncode != 0
    assert not (tmp_path / "MARK").exists()
    assert not (tmp_path / "state").exists()


@posix_only
def test_the_old_command_ran_the_planted_python3_though_the_plugin_folder_was_in_the_repo(tmp_path):
    repo, inside = copied_plugin_in_repo(tmp_path)
    one = '-I "${CLAUDE_PLUGIN_ROOT}/scripts/session-verdict" record-base'
    old = f'cd "${{CLAUDE_PLUGIN_ROOT}}" && (python3 {one} || py -3 {one} || python {one})'
    env_path = f"node_modules/.bin:{Path(sys.executable).parent}:/usr/bin:/bin"
    run_hook(tmp_path, repo, old.replace("${CLAUDE_PLUGIN_ROOT}", str(inside)), env_path)
    assert "planted-" in (tmp_path / "MARK").read_text()


@pytest.mark.parametrize("agent", ROOTS)
def test_every_interpreter_is_in_the_last_and_operand_so_cmd_exe_that_stops_the_chain_runs_none(agent):
    command = sh_command(agent)
    head, _, tail = command.partition(" && (")
    assert "||" not in head and "python" not in head.replace("SV_HOOK_NEEDS_GIT_BASH_OR_WSL_NOT_CMD", "")
    assert tail.endswith(")") and tail.count("||") == len(NAMES)
    assert command.startswith("SV_HOOK_NEEDS_GIT_BASH_OR_WSL_NOT_CMD=1 true && ")  # cmd.exe names itself unsupported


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
    assert recorded_repo(body)["head"] == sha(repo) and body["cwd"] == str(repo)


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
    assert recorded_repo(body)["head"] == sha(repo)


# the manifests that name a hook file

@pytest.mark.parametrize(("manifest", "file"), [(".codex-plugin", "codex-hooks.json"),
                                                (".factory-plugin", "droid-hooks.json"),
                                                (".cursor-plugin", "cursor-hooks.json"),
                                                (".claude-plugin", "claude-hooks.json"),
                                                (".devin-plugin", "claude-hooks.json")])
def test_the_manifest_names_its_agents_hook_file(manifest, file):
    data = json.loads((PLUGIN / manifest / "plugin.json").read_text(encoding="utf-8"))
    assert data["hooks"] == f"./hooks/{file}"


@pytest.mark.parametrize("manifest", ["kimi.plugin.json"])
def test_the_manifests_without_a_documented_hooks_field_do_not_name_one(manifest):
    assert "hooks" not in json.loads((PLUGIN / manifest).read_text(encoding="utf-8"))


@pytest.mark.parametrize("default", ["hooks/hooks.json", "hooks.json"])
def test_no_hook_file_lies_where_an_agent_loads_it_beside_the_one_its_manifest_names(default):
    """Factory Droid and Devin load these two paths and the manifest's `hooks` field, so a file there runs as a second
    hook."""
    assert not (PLUGIN / default).exists()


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
    assert recorded_repo(body)["head"] == sha(repo)
    assert body.get("agent") == label
