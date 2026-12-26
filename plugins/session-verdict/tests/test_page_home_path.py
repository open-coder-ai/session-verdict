"""The safety rows show the home folder as ~ where they show a path, as the other rows do: on POSIX and on Windows."""
from pathlib import PureWindowsPath

import pytest

from session_verdict import safety
from session_verdict.shell_paths import bash_path


def at_home(monkeypatch, home):
    monkeypatch.setattr(safety.Path, "home", classmethod(lambda cls: safety.Path(home)))


@pytest.mark.parametrize("home, text, expected", [
    ("/srv/mock-home", "/srv/mock-home/.bashrc", "~/.bashrc"),
    ("/srv/mock-home", "/srv/mock-home", "~"),
    ("/srv/mock-home", "echo x >> /srv/mock-home/.zshrc", "echo x >> ~/.zshrc"),
    ("/srv/mock-home", "/srv/mock-homex/.bashrc", "/srv/mock-homex/.bashrc"),
    ("/srv/mock-home", "/srv/someone-else/.bashrc", "/srv/someone-else/.bashrc"),
    # a home folder of `/` would match every path, so nothing is shown as ~
    ("/", "/etc/hosts", "/etc/hosts"),
])
def test_the_home_folder_is_shown_as_tilde_only_where_it_is_one(monkeypatch, home, text, expected):
    at_home(monkeypatch, home)
    assert safety._home_shown(text) == expected


def test_on_windows_the_home_folder_is_matched_in_the_git_bash_spelling(monkeypatch):
    # what Windows gives: the home folder with backslashes, and the recorded paths in the Git Bash spelling
    monkeypatch.setattr(safety.Path, "home", classmethod(lambda cls: PureWindowsPath("C:\\mock-home")))
    monkeypatch.setattr(safety, "bash_path", lambda path: bash_path(path, windows=True))
    assert safety._home_shown("/c/mock-home/.bashrc") == "~/.bashrc"
    assert safety._home_shown("C:/mock-home/.bashrc") == "~/.bashrc"
    assert safety._home_shown("echo x >> /c/mock-home/.zshrc") == "echo x >> ~/.zshrc"
