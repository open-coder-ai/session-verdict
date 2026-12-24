"""Shared fixtures: repo paths, and src/ on sys.path."""
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT / "src"))


@pytest.fixture(autouse=True)
def no_check_time(monkeypatch):
    """The page's "Checked <time>" line is left out, so two checks of the same work give the same bytes. The line
    itself is covered in test_sv_stops.py."""
    from session_verdict import cli

    monkeypatch.setattr(cli, "_checked_at", lambda started: None)


@pytest.fixture
def plugin_root():
    """Path of plugins/session-verdict."""
    return PLUGIN_ROOT


@pytest.fixture
def repo_root():
    """Path of the repository root."""
    return PLUGIN_ROOT.parent.parent
