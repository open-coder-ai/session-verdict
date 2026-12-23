"""SV-FIX-PK: the skill's vendor rows, its `list` text, its not-a-repo text and the README's install steps say what the
code does. Each test pairs the wrong text with the right one."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from builders import SessionWriter
from gitfix import make_repo

PLUGIN = Path(__file__).resolve().parent.parent
_DIR = PLUGIN / "skills" / "session-verdict"
# SKILL.md first, then the files its steps say to read
SKILL = "".join(p.read_text(encoding="utf-8") for p in [_DIR / "SKILL.md", *sorted(_DIR.glob("references/*.md"))])
README = (PLUGIN.parent.parent / "docs" / "reference.md").read_text(encoding="utf-8")  # the install section moved here
BIN = PLUGIN / "scripts" / "session-verdict"
PATH = os.pathsep.join([str(Path(sys.executable).parent), str(Path(shutil.which("git")).parent)])


def write_session(tmp_path, folder, session_id):
    """A finished one-prompt Claude Code session whose working folder is `folder`, under the test's own HOME."""
    w = SessionWriter(tmp_path / "home" / ".claude", str(folder), session_id)
    w.human("fix the app")
    w.say("Done.")
    w.finish()


def flat(text):
    return " ".join(text.split())


def test_the_skills_agent_table_lists_only_clients_a_package_ships_to():
    rows = re.findall(r"^\| ([^|]+) \| ([^|]+) \|$", SKILL, re.MULTILINE)
    named = {name.strip() for name, _ in rows}
    assert {"Claude Code", "Codex", "Cursor", "Devin", "Factory Droid", "Kimi Code"} <= named
    assert "Gemini CLI" not in named and "Copilot" not in named
    assert "gemini_cli" not in SKILL and "--agent copilot" not in SKILL


def test_the_skill_says_what_the_in_session_check_can_do_outside_claude_code():
    text = flat(SKILL)
    assert "Only Claude Code gets a verdict on the running session from `--in-session`" in text
    assert "and prints `Can't tell`" in text and "the asks are not judged" in text
    assert "never one another client recorded" in text
    assert "check --agent <agent> --session <the session's id or its file>" in text


def test_the_skill_says_list_reads_claude_code_sessions_only():
    text = flat(SKILL)
    assert "`list` reads Claude Code's sessions only, and takes no agent flag" in text
    assert "in any other client do not run it" in text
    assert "python3 -I '<base>/../../scripts/session-verdict' list" in SKILL  # the Claude Code command is kept


def test_the_skill_does_not_list_a_non_repo_folder_among_the_no_report_lines_and_the_code_agrees(tmp_path):
    sentence = flat(SKILL[SKILL.index("If the command prints a line that starts"):][:400])
    assert "not a git repo" not in sentence
    plain = tmp_path / "plain"
    plain.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(plain)], check=True)  # a real repo with one commit
    (plain / "README.md").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(plain), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(plain), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q",
                    "-m", "init"], check=True)
    env = {**os.environ, "CLAUDE_CODE_SESSION_ID": "7b1e5a6f-0000-4000-8000-0000000000f3",
           "HOME": str(tmp_path / "home"),
           "USERPROFILE": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state"), "PATH": PATH}
    write_session(tmp_path, plain, "7b1e5a6f-0000-4000-8000-0000000000f3")
    done = subprocess.run([sys.executable, "-I", str(BIN), "check", "--in-session"], cwd=plain, env=env,
                          capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0 and done.stdout.startswith("Session verdict: Can't tell\n")
    assert "Report: " in done.stdout


def test_a_git_repo_still_prints_a_verdict(tmp_path):
    """The correct case beside it: a repo prints a verdict and a report too."""
    repo = tmp_path / "repo"
    make_repo(repo, {"app.py": "x = 1\n"}, when="2026-12-01T09:00:00Z")
    (tmp_path / "home").mkdir()
    write_session(tmp_path, repo, "7b1e5a6f-0000-4000-8000-0000000000f4")
    env = {**os.environ, "CLAUDE_CODE_SESSION_ID": "7b1e5a6f-0000-4000-8000-0000000000f4",
           "HOME": str(tmp_path / "home"),
           "USERPROFILE": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state"), "PATH": PATH}
    done = subprocess.run([sys.executable, "-I", str(BIN), "check", "--in-session"], cwd=repo, env=env,
                          capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0 and done.stdout.startswith("Session verdict: ")


def test_the_readme_codex_step_is_the_command_codex_accepts():
    row = next(line for line in README.splitlines() if line.startswith("| Codex |"))
    assert "`codex plugin add session-verdict@session-verdict`" in row
    assert "then install `session-verdict`" not in row


def test_the_readme_install_section_names_the_mac_python_limit_and_the_fallback():
    install = README[README.index("## Install in an agent"):README.index("## Other agents")]
    text = flat(install)
    assert "Apple's own `python3` is 3.9" in text and "needs Python 3.10 or later" in text
    assert "`python3.13` down to `python3.10`" in text


def test_the_launcher_still_gives_a_plain_one_line_message_for_python_older_than_3_10():
    source = BIN.read_text(encoding="utf-8")
    assert "session-verdict: needs Python 3.10 or later; this is %d.%d" in source
