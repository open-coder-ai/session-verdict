"""Scaffold checks: entry point, level words, marketplace, CI pins."""
import json
import os
import re
import subprocess
import sys

from session_verdict.model import Level


def test_entry_runs_isolated(plugin_root):
    """The entry script runs under -I and prints the version."""
    out = subprocess.run(
        [sys.executable, "-I", str(plugin_root / "scripts" / "session-verdict"), "--version"],
        env={**os.environ},
        check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30,
    )
    assert out.returncode == 0
    declared = json.loads((plugin_root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    assert out.stdout.strip() == f"session-verdict {declared}"


def test_level_words_are_the_report_words():
    """Level values are the exact words printed in the report."""
    assert [lv.value for lv in Level] == [
        "Checked now", "In session", "Stale", "Failed", "Not backed", "Can't tell", "Mismatch",
    ]


def test_marketplace_points_at_plugin(repo_root):
    """The marketplace lists the plugin at its folder."""
    m = json.loads((repo_root / ".claude-plugin" / "marketplace.json").read_text())
    assert m["plugins"][0]["name"] == "session-verdict"
    assert m["plugins"][0]["source"] == "./plugins/session-verdict"


def test_ci_actions_pinned_to_sha(repo_root):
    """Every action in CI is pinned to a full commit SHA."""
    uses = re.findall(r"uses:\s*(\S+)", (repo_root / ".github/workflows/ci.yml").read_text())
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses)
