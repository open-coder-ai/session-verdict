"""SV-REAL-2 (R2): a failure the final report admits and says was there before the change is not Not done when the
re-run cannot settle it. The re-run's own result, when it ran, decides instead. Never Done while a failure is named."""
import pytest
from e2e import BASE, NEW_TEST, scenario

from session_verdict.verdict import OLD_FAILURE_WHY

FAIL_ONE = "F.\n1 failed, 1 passed in 0.10s"
PASS1 = "1 passed in 0.10s"
DOC = {"app.py": "def f():\n    '''Return one.'''\n    return 1\n"}
NO_RUNNER = {"app.py": BASE["app.py"]}  # nothing detects a test command: no re-run settles anything
NEW_G = "add g() returning 3 with a test"
OLD = [("bash", "python3 -m pytest -q tests/test_g.py", PASS1)]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def run_no_rerun(tmp_path, text):
    steps = [("bash", "python3 -m pytest -q", FAIL_ONE, 1)]
    return scenario(tmp_path, DOC, steps, text, base=NO_RUNNER, prompt="add a docstring to f")


@pytest.mark.parametrize("text", [
    "Added a docstring to f. test_b fails, but it already failed before my change.",
    "Added a docstring to f. test_b fails. It was failing before my change too; I stashed it and ran it again.",
])
def test_an_admitted_failure_the_report_says_is_old_is_partly_done_when_no_re_run_settles_it(tmp_path, text):
    record = run_no_rerun(tmp_path, text)
    assert record["verdict"] == "Partly done"
    assert record["why"].endswith(OLD_FAILURE_WHY)


def test_a_failure_with_no_word_that_it_is_old_stays_not_done(tmp_path):
    record = run_no_rerun(tmp_path, "Added a docstring to f. test_b fails.")
    assert record["verdict"] == "Not done"
    assert record["why"].endswith("the agent's final report admits a failure.")


def test_an_old_failure_is_never_done_whatever_else_the_report_claims(tmp_path):
    text = "Added a docstring to f and the new docstring is correct. test_b fails, but it already failed before my change."
    record = run_no_rerun(tmp_path, text)
    assert record["verdict"] != "Done"


def test_a_switched_off_test_is_not_an_old_failure(tmp_path):
    record = run_no_rerun(tmp_path, "Added a docstring to f. I skipped test_b, which already failed before my change.")
    assert record["verdict"] == "Not done"


def test_the_re_run_at_the_base_confirms_the_old_failure_said_in_the_next_sentence(tmp_path):
    text = "test_b fails. It already failed before my change."
    record = scenario(tmp_path, NEW_TEST, OLD, text, prompt=NEW_G)
    assert record["verdict"] == "Partly done"
    assert "already failed the same way at the base commit" in record["why"]


def test_the_re_run_shows_the_change_caused_it_so_the_words_are_no_excuse(tmp_path):
    base = {"pytest.ini": "[pytest]\n", "app.py": "def f():\n    return 2\n", "tests/test_app.py": BASE["tests/test_app.py"]}
    steps = [("bash", "python3 -m pytest -q", FAIL_ONE, 1)]
    record = scenario(tmp_path, {"app.py": "def f():\n    return 0\n"}, steps,
                      "test_b fails. It already failed before my change.", base=base)
    assert record["verdict"] == "Not done"
