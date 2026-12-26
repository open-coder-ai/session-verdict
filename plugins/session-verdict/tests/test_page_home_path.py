"""The page never prints the whole home folder: where it shows a path the home folder is shown as ~, as the other rows do."""
import re
from pathlib import PureWindowsPath

import pytest
from builders import SessionWriter
from test_cli import SID, check_main, repo_with, state

from session_verdict import safety
from session_verdict.shell_paths import bash_path


HOME = "/Users/mock-user"  # a made-up home folder in the macOS shape; the safety rules recognise only /home, /Users, /root


@pytest.fixture
def made_up_home(tmp_path, monkeypatch):
    home = HOME
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return home


# each act is a step the agent took; the one that writes a file in the home folder shows that file on the page
ACTS = {
    "edit_bashrc": (lambda w, home, repo: w.edit(f"{home}/.bashrc", "a\n", "a\nexport PATH=$PATH:/opt/x\n"),
                    "~/.bashrc"),
    "edit_claude_settings": (lambda w, home, repo: w.edit(f"{home}/.claude/settings.json", "{}\n",
                                                          '{"permissions": {}}\n'),
                             "~/.claude/settings.json"),
    "redirect_into_bashrc": (lambda w, home, repo: w.bash(f"echo export X=1 >> {home}/.bashrc", ""), "~/.bashrc"),
    "remove_bashrc": (lambda w, home, repo: w.bash(f"rm {home}/.bashrc", ""), "~/.bashrc"),
}


@pytest.mark.parametrize("name", list(ACTS))
def test_the_page_shows_the_home_folder_as_tilde(tmp_path, made_up_home, name):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", "3 passed in 0.10s")
    act, shown = ACTS[name]
    act(w, made_up_home, repo)
    w.say("All 3 tests pass.")
    w.finish()
    assert check_main(repo) == 0
    page = (state(tmp_path) / "session-verdict-report.html").read_text(encoding="utf-8")
    leaks = [page[max(0, at - 70):at + len(made_up_home) + 30] for at in
             (m.start() for m in re.finditer(re.escape(made_up_home), page))]
    assert not leaks, f"the whole home folder is on the page: {leaks[:3]}"
    assert shown in page, name


@pytest.mark.parametrize("home, text, expected", [
    ("/Users/mock-user", "/Users/mock-user/.bashrc", "~/.bashrc"),
    ("/Users/mock-user", "/Users/mock-user", "~"),
    ("/Users/mock-user", "echo x >> /Users/mock-user/.zshrc", "echo x >> ~/.zshrc"),
    ("/Users/mock-user", "/Users/mock-userx/.bashrc", "/Users/mock-userx/.bashrc"),
    ("/Users/mock-user", "/Users/someone-else/.bashrc", "/Users/someone-else/.bashrc"),
    # a home folder of `/` would match every path, so nothing is shown as ~
    ("/", "/etc/hosts", "/etc/hosts"),
])
def test_the_home_folder_is_shown_as_tilde_only_where_it_is_one(monkeypatch, home, text, expected):
    monkeypatch.setattr(safety.Path, "home", classmethod(lambda cls: safety.Path(home)))
    assert safety._home_shown(text) == expected


def test_on_windows_the_home_folder_is_matched_in_the_git_bash_spelling(monkeypatch):
    # what Windows gives: the home folder with backslashes, and the recorded paths in the Git Bash spelling
    monkeypatch.setattr(safety.Path, "home", classmethod(lambda cls: PureWindowsPath("C:\\Users\\mock-user")))
    monkeypatch.setattr(safety, "bash_path", lambda path: bash_path(path, windows=True))
    assert safety._home_shown("/c/Users/mock-user/.bashrc") == "~/.bashrc"
    assert safety._home_shown("C:/Users/mock-user/.bashrc") == "~/.bashrc"
    assert safety._home_shown("echo x >> /c/Users/mock-user/.zshrc") == "echo x >> ~/.zshrc"
