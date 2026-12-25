"""Shared fixtures: repo paths, and src/ on sys.path."""
import os
import sys
from pathlib import Path

import pytest
from gocache import go_shim

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT / "src"))


@pytest.fixture(autouse=True)
def no_check_time(monkeypatch):
    """The page's "Checked <time>" line is left out, so two checks of the same work give the same bytes. The line
    itself is covered in test_sv_stops.py."""
    from session_verdict import cli

    monkeypatch.setattr(cli, "_checked_at", lambda started: None)


@pytest.fixture(scope="session")
def go_shim_folder(tmp_path_factory):
    """The folder of the test process's `go` shim (gocache.py), or None."""
    return go_shim(tmp_path_factory.mktemp("go-cache"))


@pytest.fixture
def shared_go_cache(go_shim_folder, monkeypatch):
    """`go` on PATH keeps its build cache between the tests that ask for this."""
    if go_shim_folder:
        monkeypatch.setenv("PATH", f"{go_shim_folder}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def plugin_root():
    """Path of plugins/session-verdict."""
    return PLUGIN_ROOT


@pytest.fixture
def repo_root():
    """Path of the repository root."""
    return PLUGIN_ROOT.parent.parent
