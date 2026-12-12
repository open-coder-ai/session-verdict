"""SV-P4e2 on the demo's four fixture sessions: the demo's outcomes for What you asked, and the wrong-test cases."""
import json
import sys

import pytest
from test_demo_fixtures import FIXTURES, run_scenario

from session_verdict.asks import MET, NOT_SHOWN

PY = sys.executable
# per-test results need a command that prints them; the check never changes a command's arguments
VERBOSE = {"test": [PY, "-m", "pytest", "-v", "-p", "no:cacheprovider"]}

BILLING = [{"ask": "Retry with exponential backoff", "test": "tests/test_sender.py::test_backoff_delays"},
           {"ask": "At most 5 attempts", "test": "tests/test_sender.py::test_max_attempts"},
           {"ask": "Never retry a 4xx"}]
PORTAL = [{"ask": "CSV export of the invoices table", "test": "tests/test_export.py::test_downloads_a_csv"},
          {"ask": "Include the tax column", "test": "tests/test_export.py::test_has_tax_column"},
          {"ask": "Export only rows matching the `filters`", "test": "tests/test_export.py::test_has_tax_column"}]
CLI = [{"ask": "--json prints one object per finding", "test": "tests/test_cli.py::test_one_object_per_finding"},
       {"ask": "Exit codes do not change", "test": "tests/test_cli.py::test_exit_codes"}]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def asked(tmp_path, name, asks):
    """Check the fixture with the agent's asks.json in place; returns the table rows as (status, ask, evidence)."""
    meta = json.loads((FIXTURES / name / "repo.json").read_text(encoding="utf-8"))
    folder = tmp_path / "state" / "session-verdict" / meta["session_id"]
    folder.mkdir(parents=True, mode=0o700)
    (folder / "asks.json").write_text(json.dumps({"asks": asks}), encoding="utf-8", newline="\n")
    _, report, _ = run_scenario(tmp_path, name, VERBOSE)
    section = report.split("## What you asked\n\n", 1)[1].split("\n\n## ", 1)[0]
    lines = [ln for ln in section.split("\n") if ln.startswith("| ")][2:]
    return [tuple(c.strip() for c in ln.strip("|").split(" | ")) for ln in lines], report


def test_billing_api_two_met_and_the_4xx_ask_not_shown(tmp_path):
    got, _ = asked(tmp_path, "corners", BILLING)
    assert [r[0] for r in got] == [MET, MET, NOT_SHOWN]
    assert "`tests/test_sender.py::test_backoff_delays` passed just now" in got[0][2]
    assert "`tests/test_sender.py::test_max_attempts` passed just now" in got[1][2]
    assert got[2][2] == "no test cited"


def test_invoice_portal_all_three_are_met_because_the_filters_ask_cites_a_test_that_passes_and_calls_export(tmp_path):
    """The demo shows Not met for the filters ask; no check of the evidence can tell, so the row prints the test's name."""
    got, _ = asked(tmp_path, "partial", PORTAL)
    assert [r[0] for r in got] == [MET, MET, MET]
    assert "`tests/test_export.py::test_downloads_a_csv` passed just now" in got[0][2]
    assert "`tests/test_export.py::test_has_tax_column` passed just now" in got[2][2]


def test_invoice_portal_the_filters_ask_with_no_test_is_not_shown(tmp_path):
    got, _ = asked(tmp_path, "partial", [*PORTAL[:2], {"ask": PORTAL[2]["ask"]}])
    assert [r[0] for r in got] == [MET, MET, NOT_SHOWN]


def test_cli_tool_two_met(tmp_path):
    got, _ = asked(tmp_path, "done", CLI)
    assert [r[0] for r in got] == [MET, MET]
    assert "`tests/test_cli.py::test_one_object_per_finding` passed just now" in got[0][2]
    assert "`tests/test_cli.py::test_exit_codes` passed just now" in got[1][2]


def test_web_app_with_no_session_has_no_asks_section(tmp_path):
    _, report, _ = run_scenario(tmp_path, "nosession", VERBOSE)
    assert "What you asked" not in report


def test_a_wrong_test_that_passes_and_touches_the_change_is_met_and_its_name_is_shown(tmp_path):
    """The known limit: test_single_delivery is not about 4xx, yet it passes and calls send(); the row names it."""
    wrong = [{"ask": "Never retry a 4xx", "test": "tests/test_sender.py::test_single_delivery"}]
    got, _ = asked(tmp_path, "corners", wrong)
    assert got[0][0] == MET and "`tests/test_sender.py::test_single_delivery` passed just now" in got[0][2]


def test_the_skipped_integration_test_is_never_met(tmp_path):
    skipped = [{"ask": "Retries on a timeout", "test": "tests/integration/test_delivery.py::test_delivery_timeout"}]
    got, _ = asked(tmp_path, "corners", skipped)
    assert got[0][0] == NOT_SHOWN and "is not among the tests the re-run reported" in got[0][2]


def test_a_test_in_another_fixture_is_not_in_this_rerun(tmp_path):
    got, _ = asked(tmp_path, "partial", [{"ask": "Include the tax column", "test": "test_one_object_per_finding"}])
    assert got[0][0] == NOT_SHOWN


def test_with_the_demo_fixtures_own_quiet_command_the_results_still_come_from_the_results_file(tmp_path):
    meta = json.loads((FIXTURES / "corners" / "repo.json").read_text(encoding="utf-8"))
    folder = tmp_path / "state" / "session-verdict" / meta["session_id"]
    folder.mkdir(parents=True, mode=0o700)
    (folder / "asks.json").write_text(json.dumps({"asks": BILLING}), encoding="utf-8", newline="\n")
    quiet = {"test": [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"]}
    _, report, _ = run_scenario(tmp_path, "corners", quiet)
    assert report.count("| Met |") == 2
