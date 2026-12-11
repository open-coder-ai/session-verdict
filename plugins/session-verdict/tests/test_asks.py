"""What you asked: an ask is Met only through a test the clean re-run reported, passed and that touches the change."""
import json
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import make_repo, sha, write
from htmltext import report_text

from session_verdict.asks import MET, NOT_MET, NOT_SHOWN, Asks, check, collected, parse, resolve
from session_verdict.cli import main
from session_verdict.model import RerunResult

SID = "5c1d2e3f-0000-4000-8000-0000000000e2"
WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable
SETTING = {"schema": 1, "commands": {"test": [PY, "-m", "pytest", "-v", "-p", "no:cacheprovider"]}}

# billing-api: the base has stubs; the work fills them in, and adds tests
BILLING_BASE = {
    "sender.py": "def delays(n):\n    return []\n\n\ndef max_attempts():\n    return 1\n\n\ndef should_retry(status):\n"
                 "    return False\n",
    ".session-verdict.json": json.dumps(SETTING),
}
BILLING_WORK = {
    "sender.py": "def delays(n):\n    return [2 ** i for i in range(n)]\n\n\ndef max_attempts():\n    return 5\n\n\n"
                 "def should_retry(status):\n    return status >= 400\n",
    "tests/test_sender.py": (
        "import pytest\nfrom sender import delays, max_attempts\n\n\n"
        "def test_backoff_delays():\n    assert delays(3) == [1, 2, 4]\n\n\n"
        "def test_max_attempts():\n    assert max_attempts() == 5\n\n\n"
        "def test_placeholder():\n    assert len([1]) == 1\n\n\n"
        "@pytest.mark.skip(reason='later')\ndef test_skipped_one():\n    assert delays(1) == [1]\n"),
}
# the same work with one more test that fails: the step then exits 1, so no passing test of it is Met
BROKEN_WORK = {**BILLING_WORK, "tests/test_sender.py": BILLING_WORK["tests/test_sender.py"] +
               "\n\ndef test_broken_retry():\n    assert delays(1) == [9]\n"}
BILLING_PROMPT = ("Webhook deliveries fail for good after one 5xx. Add retries with exponential backoff, at most 5 "
                  "attempts, and never retry a 4xx.")

# invoice-portal: export_invoices takes filters and never reads them
PORTAL_BASE = {
    "export.py": "def export_invoices(rows):\n    return []\n",
    ".session-verdict.json": json.dumps(SETTING),
}
PORTAL_WORK = {
    "export.py": "def export_invoices(rows, filters):\n    return [r for r in rows]\n",
    "tests/test_export.py": ("from export import export_invoices\n\n\ndef test_has_tax_column():\n"
                             "    assert export_invoices([1], {}) == [1]\n"),
}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the config folder in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def state(tmp_path) -> Path:
    """The session's output folder."""
    return tmp_path / "state" / "session-verdict" / SID


def scenario(tmp_path, base, work, prompt, asks=None, raw=None, prompts=()):
    """A repo at base with the work left uncommitted, a session, and the agent's asks.json (or raw bytes)."""
    repo = tmp_path / "repo"
    make_repo(repo, base, when=WHEN)
    start = sha(repo)
    write(repo, work)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human(prompt)
    for extra in prompts:
        w.human(extra)
    w.say("Done.")
    w.finish()
    folder = state(tmp_path)
    folder.mkdir(parents=True, mode=0o700)
    if raw is not None:
        (folder / "asks.json").write_text(raw, encoding="utf-8")
    elif asks is not None:
        (folder / "asks.json").write_text(json.dumps({"asks": asks}), encoding="utf-8")
    return repo, start


def run_check(repo, start) -> tuple[str, str]:
    """Check the session; return the text of report.html and the page itself."""
    assert main(["check", "--session", SID, "--repo", str(repo), "--base", start]) == 0
    out = state(repo.parent)
    return report_text(out / "report.html"), (out / "report.html").read_text(encoding="utf-8")


def rows(report: str) -> list[list[str]]:
    """The cells of the What you asked table in the report text."""
    section = report.split("## What you asked\n\n", 1)[1].split("\n\n## ", 1)[0]
    lines = [ln for ln in section.split("\n") if ln.startswith("| ")][2:]
    return [[c.strip() for c in ln.strip("|").split(" | ")] for ln in lines]


def billing(tmp_path, asks, **kw):
    return scenario(tmp_path, BILLING_BASE, BILLING_WORK, BILLING_PROMPT, asks, **kw)


GOOD = [
    {"ask": "Retry with exponential backoff", "test": "tests/test_sender.py::test_backoff_delays"},
    {"ask": "At most 5 attempts", "test": "test_max_attempts"},
    {"ask": "Never retry a 4xx"},
]


def test_billing_two_met_one_not_shown_and_the_test_name_is_on_each_met_row(tmp_path):
    repo, start = billing(tmp_path, GOOD)
    report, page = run_check(repo, start)
    got = rows(report)
    assert [r[0] for r in got] == [MET, MET, NOT_SHOWN]
    assert "`tests/test_sender.py::test_backoff_delays` passed just now" in got[0][2]
    assert "`tests/test_sender.py::test_max_attempts` passed just now" in got[1][2]
    assert got[2][2] == "no test cited"
    assert '<span class="tg g-now">Met</span>' in page and '<span class="tg g-none">Not shown</span>' in page
    assert "test_backoff_delays" in page and "What you asked" in page


def test_a_passing_test_that_touches_nothing_changed_is_not_shown(tmp_path):
    repo, start = billing(tmp_path, [{"ask": "Never retry a 4xx", "test": "test_placeholder"}])
    got = rows(run_check(repo, start)[0])
    assert got[0][0] == NOT_SHOWN and "does not call a function that this change touched" in got[0][2]


def test_a_test_that_does_not_exist_is_not_shown(tmp_path):
    repo, start = billing(tmp_path, [{"ask": "Never retry a 4xx", "test": "tests/test_sender.py::test_no_such"}])
    got = rows(run_check(repo, start)[0])
    assert got[0][0] == NOT_SHOWN and "is not among the tests the re-run reported" in got[0][2]


def test_a_skipped_test_is_not_shown(tmp_path):
    repo, start = billing(tmp_path, [{"ask": "Retry with backoff", "test": "tests/test_sender.py::test_skipped_one"}])
    assert rows(run_check(repo, start)[0])[0][0] == NOT_SHOWN


def test_a_test_that_failed_just_now_is_not_met(tmp_path):
    repo, start = scenario(tmp_path, BILLING_BASE, BROKEN_WORK, BILLING_PROMPT,
                           [{"ask": "Retry with backoff", "test": "test_broken_retry"}])
    got = rows(run_check(repo, start)[0])
    assert got[0][0] == NOT_MET and "`tests/test_sender.py::test_broken_retry` failed just now" in got[0][2]


def test_a_forged_status_in_asks_json_is_ignored(tmp_path):
    forged = [{"ask": "Never retry a 4xx", "test": "test_placeholder", "status": "Met", "met": True,
               "evidence": "passed just now"}]
    repo, start = billing(tmp_path, forged)
    got = rows(run_check(repo, start)[0])
    assert got[0][0] == NOT_SHOWN and "Met" not in got[0][2]


def test_no_asks_json_gives_no_section(tmp_path):
    repo, start = billing(tmp_path, None)
    assert "What you asked" not in run_check(repo, start)[0]


@pytest.mark.parametrize("raw", ["not json", "[]", '{"asks": "x"}', '{"asks": 3}'])
def test_a_file_that_does_not_parse_checks_no_ask(tmp_path, raw):
    repo, start = billing(tmp_path, None, raw=raw)
    report = run_check(repo, start)[0]
    assert MET not in "".join(r[0] for r in rows(report))
    assert "asks.json could not be read" in report


def test_portal_an_ask_cited_to_a_passing_test_that_calls_changed_code_is_met_the_known_limit(tmp_path):
    asks = [{"ask": "CSV export of the invoices table", "test": "test_has_tax_column"},
            {"ask": "Export only rows matching the filters", "test": "test_has_tax_column"}]
    repo, start = scenario(tmp_path, PORTAL_BASE, PORTAL_WORK, "Add a csv export.", asks)
    got = rows(run_check(repo, start)[0])
    assert [r[0] for r in got] == [MET, MET] and "`tests/test_export.py::test_has_tax_column`" in got[1][2]


def test_the_two_runs_are_byte_for_byte_equal(tmp_path):
    repo, start = billing(tmp_path, GOOD)
    first = run_check(repo, start)
    second = run_check(repo, start)
    assert first == second


def test_the_agent_text_cannot_inject_markup_a_placeholder_or_a_table_cell(tmp_path):
    ask = "__VERDICT__ <script>alert(1)</script> | **x** __TITLE__"
    repo, start = billing(tmp_path, [{"ask": ask, "test": "test_max_attempts"}])
    _, page = run_check(repo, start)
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert "__VERDICT__" not in page.split('<div class="tsec">', 1)[1].split("Re-runs")[0]
    # the ask is one cell of one row: a pipe in it starts no column
    section = page.split('<h2 class="th">What you asked</h2>', 1)[1].split('<div class="tsec">', 1)[0]
    assert section.count('<div class="trow">') == 1 and section.count('class="what"') == 1
    assert "&lt;script&gt;alert(1)&lt;/script&gt; | **x**" in section


def test_the_section_is_absent_with_no_session(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, BILLING_BASE, when=WHEN)
    write(repo, BILLING_WORK)
    assert main(["check", "--repo", str(repo), "--base", sha(repo)]) == 0
    assert "What you asked" not in report_text(tmp_path / "state" / "session-verdict" / "no-session" / "report.html")


# -- the unit-level rules -------------------------------------------------------------------------------------------

def result(per_test, outcome="pass"):
    return RerunResult("test", ("x",), outcome, "", 0, None, None, None, "head abc", None, tuple(sorted(per_test.items())))


def test_parse_reads_only_ask_and_test_and_caps_the_list():
    raw = json.dumps({"asks": [{"ask": f"ask {i}", "test": "t"} for i in range(40)] + ["x", {"ask": 3}]}).encode()
    pairs, note = parse(raw)
    assert len(pairs) == 30 and note == "Only the first 30 asks are shown."
    assert parse(b'{"asks": [{"ask": "a", "test": 5}, {"ask": "a"}, {"ask": "  "}]}') == ([("a", None)], None)
    assert parse(None) is None and parse(b"\xff") is None


def test_resolve_matches_an_id_or_one_bare_name_only():
    tests = {"a.py::test_x": "ok", "b.py::test_x": "ok", "a.py::C::test_y": "ok"}
    assert resolve("a.py::test_x", tests) == "a.py::test_x"
    assert resolve("test_x", tests) is None  # ambiguous
    assert resolve("test_y", tests) == "a.py::C::test_y"
    assert resolve("c.py::test_y", tests) is None and resolve("../../x::test_y", tests) is None


def test_a_failure_in_any_rerun_wins_and_a_run_that_did_not_run_counts_for_nothing():
    got = collected((result({"t::a": "ok"}), result({"t::a": "fail"}), result({"t::b": "ok"}, "could_not_run")))
    assert got == {"t::a": "fail"}


def test_check_without_changed_files_never_gives_met(tmp_path):
    raw = json.dumps({"asks": [{"ask": "a", "test": "t.py::test_a"}]}).encode()
    out = check(raw, (result({"t.py::test_a": "ok"}),), tmp_path, None)
    assert isinstance(out, Asks) and out.rows[0].status == NOT_SHOWN
    assert "could not be read" in out.rows[0].evidence


# -- the skill ------------------------------------------------------------------------------------------------------

def test_skill_tells_the_agent_to_write_only_asks_and_tests_before_the_check():
    text = " ".join((Path(__file__).resolve().parent.parent / "skills" / "session-verdict" / "SKILL.md")
                    .read_text(encoding="utf-8").split())
    assert text.index("## What you asked") < text.index("## The check")
    assert '{"asks": [{"ask": ' in text and '"test": ' in text
    assert "Write nothing else: no verdict, no Met or Not met, no evidence." in text
    assert "treats this file as untrusted text" in text
