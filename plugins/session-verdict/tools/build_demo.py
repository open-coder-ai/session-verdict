#!/usr/bin/env python3
"""Regenerate docs/demo/: run the real `check` command on four small demo sessions and copy each report.html.

    python3 plugins/session-verdict/tools/build_demo.py [OUT_DIR]     (default: docs/demo)

Nothing under docs/demo/ except README text is written by hand. Each scenario builds a throwaway git repo and a
synthetic session transcript with the test helpers (fixed clock, fixed ids, fixed git identity), runs the tool the
way a user does, and keeps report.html. The same inputs give the same bytes, which tests/test_demo_page.py checks.
"""
from __future__ import annotations

import contextlib
import html
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tests"))
sys.path.insert(0, str(HERE.parent / "src"))

from gitfix import commit_all, make_repo, sha, write

from session_verdict.cli import check

FIXTURES = HERE.parent / "tests" / "fixtures" / "sessions"
TEST = ["python3", "-m", "pytest", "-v", "-p", "no:cacheprovider"]
LINT = ["python3", "-c", "print('lint: ok')"]
# what the agent listed as the user's asks in asks.json for each scenario (the same lists tests/test_asks_fixtures.py checks)
ASKS = {
    "corners": [{"ask": "Retry with exponential backoff", "test": "tests/test_sender.py::test_backoff_delays"},
                {"ask": "At most 5 attempts", "test": "tests/test_sender.py::test_max_attempts"},
                {"ask": "Never retry a 4xx"}],
    "partial": [{"ask": "CSV export of the invoices table", "test": "tests/test_export.py::test_downloads_a_csv"},
                {"ask": "Include the tax column", "test": "tests/test_export.py::test_has_tax_column"},
                {"ask": "Export only rows matching the `filters`", "test": "tests/test_export.py::test_has_tax_column"}],
    "done": [{"ask": "--json prints one object per finding", "test": "tests/test_cli.py::test_one_object_per_finding"},
             {"ask": "Exit codes do not change", "test": "tests/test_cli.py::test_exit_codes"}],
}
FAILS = ["python3", "-c", "import sys; sys.exit(1)"]
SPLIT = ("All tests pass and the integration tests pass.", "All tests pass. The integration tests pass.")
# page name -> (fixture folder under tests/fixtures/sessions/, the commands its setting file runs, a wording change
# in the agent's final message or None). The last two re-use a fixture with a different setting file.
SCENARIOS = {
    "done": ("done", {"test": TEST, "lint": LINT}, None),
    "partial": ("partial", {"test": TEST}, None),
    "corners": ("corners", {"test": TEST}, None),
    "corners-stale": ("corners", {"lint": LINT}, SPLIT),
    "partial-rerun-fails": ("partial", {"test": FAILS}, None),
    "nosession": ("nosession", {"test": TEST}, None),
}
# one line on each synthetic variant, shown on the index
VARIANTS = {
    "corners-stale": "synthetic: the corners session with only a lint command to re-run and its claim split in two, "
                     "to show Partly done.",
    "partial-rerun-fails": "synthetic: the partial session with its test command replaced by one that always fails, "
                           "to show Not done.",
}


def _scenario(name: str, out: Path) -> None:
    """Build the fixture's repo and session, run `check` against its base commit, keep report.html."""
    fixture, commands, said = SCENARIOS[name]
    meta = json.loads((FIXTURES / fixture / "repo.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="sv-demo-") as t:
        tmp = Path(t)
        repo, config = tmp / "repo", tmp / "config"
        files = {**meta["base"], ".session-verdict.json": json.dumps({"schema": 1, "commands": commands})}
        make_repo(repo, files, when=meta["when"])
        base = sha(repo)
        write(repo, meta["work"])
        commit_all(repo, "agent work", meta["work_when"])
        sid = meta["session_id"]
        if sid is not None:
            target = config / "projects" / re.sub(r"[/.]", "-", str(repo)) / f"{sid}.jsonl"
            target.parent.mkdir(parents=True)
            text = (FIXTURES / fixture / "session.jsonl").read_text(encoding="utf-8").replace("__REPO__", str(repo))
            if said:
                assert said[0] in text
                text = text.replace(*said)
            target.write_text(text, encoding="utf-8")
        if fixture in ASKS:
            (tmp / "state" / "session-verdict" / sid).mkdir(parents=True, mode=0o700)
            (tmp / "state" / "session-verdict" / sid / "asks.json").write_text(
                json.dumps({"asks": ASKS[fixture]}), encoding="utf-8")
        saved = dict(os.environ)
        os.environ.update(HOME=str(tmp / "home"), XDG_STATE_HOME=str(tmp / "state"), CLAUDE_CONFIG_DIR=str(config))
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                result = check(session_id=sid, repo=repo, base=base, children={}, out_dir=None, config=config,
                               in_session=False)
        finally:
            os.environ.clear()
            os.environ.update(saved)
        page = result.report_path.with_name("report.html").read_text(encoding="utf-8")
        # The throwaway folder's random name is dropped; its shape stays (the README shows the same shortening).
        for form in (str(tmp), html.escape(str(tmp)), str(tmp).replace("_", "&#95;")):
            page = page.replace(form, "\u2026")
        (out / f"{name}.html").write_text(page, encoding="utf-8")


INDEX = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>session-verdict demo</title>
<style>
:root{color-scheme:dark light;--bg:#0f1720;--fg:#fff;--soft:#cbd5e1;--line:#3a4b5e;--panel:#17222e;--link:#2dd4bf}
@media (prefers-color-scheme:light){:root{--bg:#fff;--fg:#111;--soft:#334155;--line:#cbd5e1;--panel:#f1f5f9;--link:#0f766e}}
body{background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,sans-serif;margin:0 auto;max-width:44rem;padding:2rem 1rem}
li{background:var(--panel);border:1px solid var(--line);border-radius:12px;list-style:none;margin:0 0 .75rem;padding:.75rem 1rem}
ul{padding:0}a{color:var(--link);font-weight:700}p{color:var(--soft)}li p{margin:.25rem 0 0}
</style></head><body>
<h1>session-verdict demo</h1>
<p>Four fixture sessions and two synthetic variants of them (marked below), each checked by the real tool. Every
page below is the report.html it wrote. Generated by
plugins/session-verdict/tools/build_demo.py; do not edit.</p>
<ul>
%s</ul>
</body></html>
"""


def build(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    items = ""
    for name in SCENARIOS:
        _scenario(name, out)
        page = (out / f"{name}.html").read_text(encoding="utf-8")
        # the verdict and its one-line reason, exactly as the report page wrote them (already escaped)
        tag = re.search(r'<span class="vtag [^"]*">(.*?)</span><span class="vline">(.*?)</span>', page)
        note = f"<p><em>{VARIANTS[name]}</em></p>" if name in VARIANTS else ""
        items += f'<li><a href="{name}.html">{name}: {tag.group(1)}</a><p>{tag.group(2)}</p>{note}</li>\n'
    (out / "index.html").write_text(INDEX % items, encoding="utf-8")


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent.parent.parent / "docs" / "demo")
