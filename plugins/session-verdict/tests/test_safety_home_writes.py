"""Touches safety: a shell write under a home folder is listed however the folder is spelled."""

import pytest
import test_safety
from test_safety import isolated  # noqa: F401 - the tmp HOME and config of those tests


def _rows(tmp_path, command):
    return [(line.id, line.key) for line in test_safety.built(tmp_path, [command]).lines]


@pytest.mark.parametrize(("command", "kind", "path"), [
    ("echo x >> $HOME/.bashrc", "runs-at-install", "$HOME/.bashrc"),
    ('echo x >> "$HOME/.bashrc"', "runs-at-install", "$HOME/.bashrc"),
    ("echo x | tee -a ${HOME}/.zshrc", "runs-at-install", "${HOME}/.zshrc"),
    ("cp a.json $HOME/.claude/settings.json", "agent-rules", "$HOME/.claude/settings.json"),
    ("echo x >> ~alex/.bashrc", "runs-at-install", "~alex/.bashrc"),
    ("{ echo x; } >> ~/.bashrc", "runs-at-install", "~/.bashrc"),
    ("(echo x) >> $HOME/.profile", "runs-at-install", "$HOME/.profile"),
])
def test_a_write_under_a_home_folder_is_listed_as_written(tmp_path, command, kind, path):
    assert _rows(tmp_path, command) == [(kind, path)]


@pytest.mark.parametrize("command", [
    "cat $HOME/.bashrc",
    "cat ${HOME}/.zshrc | head -3",
    "grep PATH ~alex/.bashrc",
    "cp $HOME/.bashrc saved.txt",
    "echo x >> '$HOME/.bashrc'",
    'echo x >> "\\$HOME/.bashrc"',
    "echo x >> $XDG_CONFIG_HOME/.bashrc",
    "echo x >> $HOMEDIR/.bashrc",
    "echo x >> $HOME/$NAME",
])
def test_reading_alone_and_a_name_that_is_no_home_path_give_no_row(tmp_path, command):
    assert _rows(tmp_path, command) == []
