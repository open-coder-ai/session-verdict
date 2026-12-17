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
                   in_session=False)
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
# (measured; each line is a fact about today, not a goal). corners and partial are Done on code that does not do one of
# the asks (the sender retries a 4xx; the export ignores `filters`): the verdict reads claims and re-runs, and asks do not
# move it, so those two pages list the ask as Not shown in What you asked.
CURRENT = {
    # the work adds a skip mark to a test the base had, so the re-run's green is not independent evidence (SV-FIX-TAMPER)
    "corners": (Verdict.PARTLY, [NOW]),
    "partial": (Verdict.DONE, [NOW]),
    "done": (Verdict.DONE, [NOW, NOW]),
    "nosession": (Verdict.CANT_TELL, []),
}
# the verdicts the scenarios were written to show: the repo's record of a known gap (SV-RP M4). The demo pages show what
# CURRENT holds; these two stay strict xfails until the checker reads an unmet ask or a failed ask into the verdict.
DEMO = {
    "corners": (Verdict.NOT_DONE, [NOW, STALE]),
    "partial": (Verdict.PARTLY, [NOW]),
    "done": (Verdict.DONE, [NOW, NOW]),
    "nosession": (Verdict.CANT_TELL, []),
}
GAP = {
    "corners": "the scenario's Not done rests on the unmet ask 'never retry a 4xx' and a Stale claim; asks do not move the "
               "verdict, and a configured re-run of the suite covers both claims, so neither is Stale (measured: Done)",
    "partial": "the scenario's Partly done rests on the unmet ask 'export only the matching rows'; asks do not move the "
               "verdict (measured: Done)",
}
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
    assert f"<title>Session verdict: {html.escape(CURRENT[name][0].value)}</title>" in page


@pytest.mark.parametrize("name", sorted(DEMO))
def test_fixture_gives_the_verdict_the_scenario_was_written_for(tmp_path, name, request):
    if name in GAP:
        request.applymarker(pytest.mark.xfail(strict=True, reason=GAP[name]))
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
    assert "| HIGH | `migrations/0042_delivery_attempts.py` | Schema migration, and no test mentions it |" in report


def test_nosession_names_the_missing_session(tmp_path):
    _, _, report, record = outcome(tmp_path, "nosession")
    assert "No session was given, and none was found for this repo." in report
    assert record["claims"]["final"] == []
