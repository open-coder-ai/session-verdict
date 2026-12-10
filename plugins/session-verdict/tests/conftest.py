"""Shared fixtures: repo paths, and src/ on sys.path."""
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT / "src"))


@pytest.fixture
def plugin_root():
    """Path of plugins/session-verdict."""
    return PLUGIN_ROOT


@pytest.fixture
def repo_root():
    """Path of the repository root."""
    return PLUGIN_ROOT.parent.parent
