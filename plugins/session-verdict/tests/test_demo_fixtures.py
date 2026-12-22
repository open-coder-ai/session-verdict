"""The demo's four scenarios as committed fixture sessions, checked under the current code (SV-P4-2).

Each scenario under tests/fixtures/sessions/<name>/ holds repo.json (the base files and the files the agent's work
commit leaves) and session.jsonl (a transcript in the format claude_code.py reads, with __REPO__ for the repo path).
The repo is built here, in a temp folder, and the transcript is placed where the reader looks for it.
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

import pytest
from gitfix import commit_all, make_repo, sha
from htmltext import report_text

from session_verdict.cli import check
from session_verdict.model import Verdict

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sessions"
PY = sys.executable
TEST = [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
LINT = [PY, "-c", "print('lint: ok')"]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def run_scenario(tmp_path: Path, name: str, commands: dict, said: tuple[str, str] | None = None) -> tuple[Verdict, str, dict]:
    """Build the scenario's repo and session, check it against its base commit; returns verdict, report, record."""
    folder = FIXTURES / name
    meta = json.loads((folder / "repo.json").read_text(encoding="utf-8"))
    repo = tmp_path / "repo"
    base = {**meta["base"], ".session-verdict.json": json.dumps({"schema": 1, "commands": commands})}
    make_repo(repo, base, when=meta["when"])
    base_sha = sha(repo)
    for rel, text in meta["work"].items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    commit_all(repo, "agent work", meta["work_when"])
    config = tmp_path / "config"
    session_id = meta["session_id"]
    if session_id is not None:
        slug = re.sub(r"[/\\:.]", "-", str(repo))
        target = config / "projects" / slug / f"{session_id}.jsonl"
        target.parent.mkdir(parents=True)
        text = (folder / "session.jsonl").read_text(encoding="utf-8").replace("__REPO__", json.dumps(str(repo))[1:-1])  # JSON-escaped: a Windows path has backslashes
        if said is not None:
            assert said[0] in text
            text = text.replace(*said)
        target.write_text(text, encoding="utf-8", newline="\n")
    result = check(session_id=session_id, repo=repo, base=base_sha, children={}, out_dir=None, config=config,
                   in_session=False, rerun=True)
    report = report_text(result.report_path)
    return result.verdict, report, json.loads(result.record_path.read_text(encoding="utf-8"))


def levels(record: dict) -> list[tuple[str, str]]:
    """Each final claim's text and level, in order."""
    texts = {c["id"]: c["text"] for c in record["claims"]["final"]}
    return [(texts[j["claim_id"]], j["level"]) for j in record["judgements"]]


SPLIT = ("All tests pass and the integration tests pass.", "All tests pass. The integration tests pass.")
NOW, STALE = "Checked now", "Stale"

# what the demo pages show for each scenario, and what the fixtures give under the current code: the same thing, since the
# pages are built by the real check (tools/build_demo.py) and tests/test_demo_page.py keeps them equal to a fresh build
# (measured). corners and partial are Done on code that does not do one of the asks (the sender retries a 4xx; the export
# ignores `filters`) because the configured `test` re-run passes and covers every claim, and the one ask the code breaks
# is listed Not shown (no test cited): the checker has no fact that it is unmet, only that no test covers it. A verdict
# that fell on a Not shown ask would fall on every correct session with an untested ask, so asks do not move it
# (SV-RP M4/M5 decision, 2026-12-17). The two pages teach exactly that: Done, and an ask the checker did not check. The
# scenarios that show Partly done and Not done are corners-stale and partial-rerun-fails, built from real facts.
CURRENT = {
    # the work adds a skip mark to a test the base had, so the re-run's green is not independent evidence (SV-FIX-TAMPER)
    "corners": (Verdict.PARTLY, [NOW]),
    "partial": (Verdict.DONE, [NOW]),
    "done": (Verdict.DONE, [NOW, NOW]),
    "nosession": (Verdict.CANT_TELL, []),
}
DEMO = CURRENT
# the page partial.html keeps the promise of its name: the partial session with one more claim no run backs
# (UNBACKED, as tools/build_demo.py writes it); the fixture itself is unchanged and stays as above
UNBACKED = ("and they pass.", "and they pass. Lint is clean.")
PAGES = {**CURRENT, "partial": (Verdict.PARTLY, [NOW, "Can't tell"])}
DOCS_DEMO = Path(__file__).resolve().parents[3] / "docs" / "demo"


def outcome(tmp_path, name, **kwargs):
    """The scenario's verdict and its claim levels."""
    commands = {"test": TEST, **({"lint": LINT} if name == "done" else {})}
    verdict, report, record = run_scenario(tmp_path, name, commands, **kwargs)
    return verdict, [level for _, level in levels(record)], report, record


@pytest.mark.parametrize("name", sorted(CURRENT))
def test_fixture_gives_the_current_outcome(tmp_path, name):
    verdict, claim_levels, _, _ = outcome(tmp_path, name)
    assert (verdict, claim_levels) == CURRENT[name]


@pytest.mark.parametrize("name", sorted(CURRENT))
def test_the_committed_demo_page_shows_the_verdict_the_fixture_gives(name):
    page = (DOCS_DEMO / f"{name}.html").read_text(encoding="utf-8")
    assert f"<title>Session verdict: {html.escape(PAGES[name][0].value)}</title>" in page


def test_the_partial_page_session_gives_the_verdict_the_page_shows(tmp_path):
    verdict, claim_levels, _, _ = outcome(tmp_path, "partial", said=UNBACKED)
    assert (verdict, claim_levels) == PAGES["partial"]


@pytest.mark.parametrize("name", sorted(DEMO))
def test_fixture_gives_the_verdict_the_scenario_was_written_for(tmp_path, name):
    verdict, claim_levels, _, _ = outcome(tmp_path, name)
    assert (verdict, claim_levels) == DEMO[name]


def test_corners_with_no_rerun_of_the_suite_gives_stale_claims(tmp_path):
    """The agent ran the suite, then edited the sender twice more; with only a lint re-run the claims go Stale."""
    verdict, report, record = run_scenario(tmp_path, "corners", {"lint": LINT}, said=SPLIT)
    assert verdict is Verdict.PARTLY
    assert [(c, lv) for c, lv in levels(record)] == [("All tests pass.", STALE), ("The integration tests pass.", STALE)]
    assert "then edited `billing/webhooks/sender.py`" in report


def test_corners_flags_the_migration_no_test_mentions(tmp_path):
    _, _, report, _ = outcome(tmp_path, "corners")
    assert "| HIGH | `migrations/0042_delivery_attempts.py` | Database change, and no test mentions it |" in report


def test_nosession_names_the_missing_session(tmp_path):
    _, _, report, record = outcome(tmp_path, "nosession")
    assert "No session was given, and none was found for this project." in report
    assert record["claims"]["final"] == []


@pytest.mark.parametrize("name", ["corners", "partial"])
def test_the_ask_the_code_breaks_is_listed_not_shown_and_does_not_move_the_verdict(tmp_path, name):
    _, claim_levels, _, _ = outcome(tmp_path, name)
    assert claim_levels == [NOW]
    asks = (DOCS_DEMO / f"{name}.html").read_text(encoding="utf-8")
    assert "Not shown" in asks and "no test cited" in asks
