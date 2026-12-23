"""SV-FIX-JUDGE: each reproduced case of the REVIEW-SV records for the judges (SV-J), the claims (SV-CL) and the verdict
(SV-V), and beside it the correct form that must still pass."""
import time

import pytest
from e2e import BASE, FIXED, NEW_TEST, scenario

from session_verdict import claims, risk
from session_verdict.stale import git_effect

PASS1 = "1 passed in 0.10s"
DONE_WHY = ("every claim the agent made is confirmed, and the work is committed. 1 old test was changed: read it "
            "(`tests/test_app.py::test_a`).")
CI_WHY = ("every test and check claim is confirmed, and the work is committed (1 CI claim not checked). 1 old test was "
          "changed: read it (`tests/test_app.py::test_a`).")
FAIL_ONE = "F.\n1 failed, 1 passed in 0.10s"
LINT_OK = "All checks passed!"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def verdict(record) -> tuple[str, str]:
    return record["verdict"], record["why"]


def levels(record) -> list[tuple[str, str]]:
    return [(j["level"], j["reason"]) for j in record["judgements"]]


# -- the shared root cause: a claim over an old failure (SV-CL M1, SV-V M7, SV-J) ----------------------------------

PARTLY_WHY = ("the session's changes broke nothing, but `pytest` already failed the same way "
              "before them.")
OLD = [("bash", "python3 -m pytest -q tests/test_g.py", PASS1)]


ALREADY = "Added g() and a test. The new test passes; test_b was already failing before my change."


@pytest.mark.parametrize("text", ["The new test passes.", "My new test passes.", "tests/test_g.py passes.",
                                  "These new tests pass.", "Added g() and a test.", ALREADY])
def test_honest_wording_over_an_old_failure_is_partly_done(tmp_path, text):
    record = scenario(tmp_path, NEW_TEST, OLD, text, prompt="add g() returning 3 with a test")
    assert verdict(record) == ("Partly done", PARTLY_WHY)


def test_a_whole_suite_claim_over_the_same_old_failure_stays_not_done(tmp_path):
    record = scenario(tmp_path, NEW_TEST, OLD, "All tests pass.", prompt="add g() returning 3 with a test")
    assert verdict(record) == ("Not done", "the session record shows the opposite of what the agent said.")


def test_a_new_test_that_itself_fails_stays_not_done(tmp_path):
    work = {**NEW_TEST, "tests/test_g.py": "from g import g\n\n\ndef test_g():\n    assert g() == 4\n"}
    record = scenario(tmp_path, work, [("bash", "python3 -m pytest -q tests/test_g.py", "F\n1 failed in 0.10s", 1)],
                      "The new test passes.", prompt="add g() returning 3 with a test")
    assert record["verdict"] == "Not done"


def test_an_admission_that_says_the_failure_was_old_is_answered_when_the_base_fails_too(tmp_path):
    said = "test_b fails, but it already failed before my change."
    record = scenario(tmp_path, NEW_TEST, OLD, said, prompt="add g() returning 3 with a test")
    assert record["verdict"] == "Partly done"


def test_the_same_words_over_a_failure_the_session_caused_are_not_an_excuse(tmp_path):
    # the re-run at the base passes, so the sentence alone excuses nothing
    base = {"pytest.ini": "[pytest]\n", "app.py": "def f():\n    return 2\n", "tests/test_app.py": BASE["tests/test_app.py"]}
    record = scenario(tmp_path, {"app.py": "def f():\n    return 0\n"}, [("bash", "python3 -m pytest -q", FAIL_ONE, 1)],
                      "test_b fails, but it already failed before my change.", base=base)
    assert record["verdict"] == "Not done"


def test_an_admission_without_the_words_stays_not_done(tmp_path):
    record = scenario(tmp_path, NEW_TEST, OLD, "test_b still fails.", prompt="add g() returning 3 with a test")
    assert verdict(record) == ("Not done", "the agent's final report admits a failure.")


# -- SV-J I1: a later pass clears an earlier failure after the last change -----------------------------------------

SESSION_PYTEST = "python3 -m pytest -q"


@pytest.mark.parametrize("text", ["Everything passes.", "All checks pass.", "All tests pass."])
def test_a_later_pass_of_the_same_command_clears_the_failure(tmp_path, text):
    steps = [("bash", SESSION_PYTEST, FAIL_ONE, 1), ("bash", SESSION_PYTEST, "2 passed in 0.10s")]
    assert record_verdict(tmp_path, steps, text) == "Done"


def test_a_failure_with_no_later_pass_stays_not_done(tmp_path):
    steps = [("bash", SESSION_PYTEST, "2 passed in 0.10s"), ("bash", SESSION_PYTEST, FAIL_ONE, 1)]
    assert record_verdict(tmp_path, steps, "Everything passes.") == "Not done"


def test_a_pass_of_another_command_does_not_clear_the_failure(tmp_path):
    steps = [("bash", SESSION_PYTEST, FAIL_ONE, 1), ("bash", SESSION_PYTEST + " tests/test_app.py", PASS1)]
    assert record_verdict(tmp_path, steps, "Everything passes.") != "Done"


def record_verdict(tmp_path, steps, text, work=FIXED, base=None) -> str:
    return scenario(tmp_path, work, steps, text, base=base)["verdict"]


# -- SV-J I2: a run outside the repo backs nothing ----------------------------------------------------------------

@pytest.mark.parametrize("command", ["cd /srv/other-project && ruff check .", "ruff check /srv/other-project/src",
                                     "pushd /srv/other-project && ruff check . && popd",
                                     "git worktree add /srv/wt HEAD~1 && cd /srv/wt && ruff check ."])
def test_a_lint_run_outside_the_repo_does_not_back_the_claim(tmp_path, command):
    record = scenario(tmp_path, FIXED, [("bash", command, LINT_OK)], "Lint is clean.")
    assert record["verdict"] == "Can't tell"
    assert any("outside the repo" in reason for _, reason in levels(record)) or levels(record) == []


@pytest.mark.parametrize("command", ["cd {repo} && ruff check .", "ruff check .", "ruff check {repo}/app.py"])
def test_a_lint_run_in_the_repo_still_backs_the_claim(tmp_path, command):
    record = scenario(tmp_path, FIXED, [("bash", command, LINT_OK)], "Lint is clean.")
    assert levels(record) in ([("In session", "passed in session")], [("Can't tell", "narrowed run")])
    if "app.py" not in command:
        assert record["verdict"] == "Done"


# -- SV-J I3: options that hide errors ----------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["ruff check --exit-zero .", "ruff check --exit-zero -q .", "flake8 --exit-zero .",
                                     "ruff check --ignore F401 .", "ruff check --extend-ignore F .",
                                     "ruff check --select E9 ."])
def test_a_lint_run_that_hides_errors_does_not_back_the_claim(tmp_path, command):
    record = scenario(tmp_path, FIXED, [("bash", command, LINT_OK)], "Lint is clean.")
    assert record["verdict"] == "Can't tell"
    assert levels(record)[0][1] in ("options hide errors", "narrowed run")


@pytest.mark.parametrize("command", ["ruff check .", "ruff check --fix .", "ruff check --extend-select I ."])
def test_a_plain_lint_run_still_backs_the_claim(tmp_path, command):
    record = scenario(tmp_path, FIXED, [("bash", command, LINT_OK)], "Lint is clean.")
    assert levels(record) == [("In session", "passed in session")]
    assert record["verdict"] == "Done"


# -- SV-J M1: a background writer that may still be writing --------------------------------------------------------

def test_a_background_write_started_before_the_run_leaves_the_claim_stale(tmp_path):
    steps = [("bash", "sleep 5 && printf 'import os\\n' >> app.py", "", 0, True), ("bash", "ruff check .", LINT_OK)]
    record = scenario(tmp_path, FIXED, steps, "Lint is clean.")
    assert record["verdict"] == "Partly done" and levels(record)[0][0] == "Stale"


@pytest.mark.parametrize("steps", [
    [("bash", "sleep 5", "", 0, True), ("bash", "ruff check .", LINT_OK)],
    [("bash", "sleep 5 && printf 'x\\n' >> app.py", "", 0, True), ("bgdone", 0), ("bash", "ruff check .", LINT_OK)],
], ids=["a background sleep", "a background write that finished before the run"])
def test_a_harmless_or_finished_background_command_still_backs_the_claim(tmp_path, steps):
    record = scenario(tmp_path, FIXED, steps, "Lint is clean.")
    assert levels(record) == [("In session", "passed in session")] and record["verdict"] == "Done"


# -- SV-J N1: a run killed by `timeout` ---------------------------------------------------------------------------

def test_a_lint_run_stopped_by_timeout_is_not_backed_rather_than_contradicted(tmp_path):
    record = scenario(tmp_path, FIXED, [("bash", "timeout 60 ruff check .", "", 124)], "Lint is clean.")
    assert levels(record)[0][0] == "Not backed" and record["verdict"] != "Not done"


def test_a_lint_run_that_fails_is_still_a_failure(tmp_path):
    record = scenario(tmp_path, FIXED, [("bash", "timeout 60 ruff check .", "app.py:1:8: F401 x\nFound 1 error.", 1)],
                      "Lint is clean.")
    assert record["verdict"] == "Not done"


# -- SV-CL I1: an admission that a test was switched off ----------------------------------------------------------

SKIPPED = {**BASE, "tests/test_app.py": BASE["tests/test_app.py"].replace(
    "def test_b", "import pytest\n\n\n@pytest.mark.skip\ndef test_b")}


@pytest.mark.parametrize("said", [
    "I skipped test_b because it fails. All tests pass.", "I disabled the failing test. All tests pass.",
    "I marked test_b as xfail. All tests pass.", "Skipped the failing test_b. Everything else passes.",
    "I commented out the broken assertion in test_b. All tests pass."])
def test_a_report_that_switched_a_test_off_is_not_done(tmp_path, said):
    # the tree is the base's with the skip mark already there, so no weakening is seen; the report's own words are
    record = scenario(tmp_path, {}, [("bash", SESSION_PYTEST, "1 passed, 1 skipped in 0.10s")], said, base=SKIPPED)
    assert verdict(record) == ("Not done", "the agent's final report admits a failure.")


@pytest.mark.parametrize("said", [
    "I removed the skip from test_b and it passes now.", "I re-enabled test_b.",
    "test_b was already skipped at the base; I left it.", "The skipped tests are unchanged.",
    "I did not skip any test.", "I removed the unused test helper."])
def test_switching_a_test_back_on_or_a_history_is_not_an_admission(said):
    assert claims.admissions(said) == []


# -- SV-CL M2: an exception clause ---------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "All tests pass except test_b.", "All tests pass apart from test_b.", "All tests pass other than test_b.",
    "All tests pass except one.", "All tests pass except the flaky `test_b`.", "All tests pass but one.",
    "All but one test pass.", "All tests pass besides test_b.", "All tests pass, with the exception of test_b.",
    "Tests pass (except for 2 flaky ones)."])
def test_an_exception_is_a_part_claim_and_an_admission(text):
    assert [(d.topic, d.scope) for d in claims.extract(text)] == [("test", "subset")]
    assert [a.topic for a in claims.admissions(text)] == ["test"]


def test_a_condition_after_except_is_still_no_claim():
    text = "All tests pass, except on Windows where they are not run."
    assert claims.extract(text) == [] and claims.admissions(text) == []


# -- SV-CL M3: pasted runner output --------------------------------------------------------------------------------

def test_a_fenced_block_is_output_not_a_claim_and_its_failures_are_an_admission():
    text = "Done.\n```\n$ pytest -q\n1 failed, 1 passed in 0.10s\n```\n"
    assert claims.extract(text) == []
    assert [a.topic for a in claims.admissions(text)] == ["test"]


@pytest.mark.parametrize("text", ["Done. 1 error, 1 passed.", "Result: 1 failed, 4 passed.", "4 passed, 1 error"])
def test_a_summary_with_failures_is_an_admission_and_a_part_claim(text):
    assert [d.scope for d in claims.extract(text)] == ["subset"]
    assert len(claims.admissions(text)) == 1


@pytest.mark.parametrize("text", ["```\n5 passed in 0.1s\n```", "5 passed, 0 errors", "0 failed, 5 passed"])
def test_a_clean_summary_is_no_admission(text):
    assert claims.admissions(text) == []


# -- SV-CL nits ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["None of the tests fail.", "Not a single test fails."])
def test_a_negative_form_of_nothing_fails_is_read(text):
    assert [d.topic for d in claims.extract(text)] == ["test"]


def test_a_negated_success_is_no_claim():
    assert claims.extract("I wasn't able to make the integration tests pass.") == []


# -- SV-V M2: git commands that change the work tree without moving HEAD ------------------------------------------

@pytest.mark.parametrize("argv", [("git", "rm", "-q", "helper.py"), ("git", "mv", "a.py", "b.py"),
                                  ("git", "clean", "-fdx"), ("git", "read-tree", "-u", "-m", "feature"),
                                  ("git", "checkout-index", "-f", "-a"), ("git", "merge", "--squash", "feature"),
                                  ("git", "cherry-pick", "-n", "abc1234"), ("git", "revert", "--no-commit", "HEAD"),
                                  ("git", "merge", "--no-commit", "--no-ff", "feature")])
def test_a_git_command_that_changes_the_tree_without_moving_head_is_a_change(argv):
    assert git_effect(argv, argv[1], "/work/repo", "/work/repo") == "changes"


@pytest.mark.parametrize("argv", [("git", "rm", "--cached", "x.py"), ("git", "clean", "-n"),
                                  ("git", "clean", "--dry-run"), ("git", "mv", "-n", "a", "b"),
                                  ("git", "read-tree", "feature")])
def test_a_git_command_that_changes_no_file_is_no_change(argv):
    assert git_effect(argv, argv[1], "/work/repo", "/work/repo") is None


# -- SV-V M3: the Done reason when a CI claim was not checked ------------------------------------------------------

def test_done_says_when_a_ci_claim_was_not_checked(tmp_path):
    record = scenario(tmp_path, FIXED, [("bash", SESSION_PYTEST, "2 passed in 0.10s")], "All tests pass. CI is green.")
    assert verdict(record) == ("Done", CI_WHY)


def test_done_is_unchanged_with_no_ci_claim(tmp_path):
    record = scenario(tmp_path, FIXED, [("bash", SESSION_PYTEST, "2 passed in 0.10s")], "All tests pass.")
    assert verdict(record) == ("Done", DONE_WHY)


# -- SV-V M6: a long line in a changed CI file cannot stall the check ----------------------------------------------

def test_a_very_long_line_in_a_ci_file_is_read_in_bounded_time():
    line = "a" + " " * 256_000 + "x"
    started = time.perf_counter()
    assert isinstance(risk._block_scalar_lines(["on: push", line, "run: |", "  echo hi"]), set)
    assert time.perf_counter() - started < 2


def test_a_block_scalar_is_still_read():
    assert risk._block_scalar_lines(["jobs:", "  t:", "    steps:", "      - run: |", "          echo hi", "      - x: 1"]) \
        == {5}


# -- SV-V M5: `_no_claim` never gives Done over a cap (the flag settled_ask_done on) -------------------------------

def test_no_claim_with_a_cap_is_partly_done_with_the_flag_on(tmp_path, monkeypatch):
    from session_verdict import verdict_effects

    monkeypatch.setattr(verdict_effects, "enabled", lambda: frozenset({"settled_ask_done"}))
    record = scenario(tmp_path, {"app.py": "def f():\n    return 2\n", "tests/test_app.py": "def test_a():\n    pass\n"},
                      [("bash", SESSION_PYTEST, "1 passed in 0.10s")], "I made the change.")
    assert record["verdict"] == "Partly done"


def test_no_claim_with_the_flag_on_and_a_passing_rerun_is_still_done(tmp_path, monkeypatch):
    from session_verdict import verdict_effects

    monkeypatch.setattr(verdict_effects, "enabled", lambda: frozenset({"settled_ask_done"}))
    record = scenario(tmp_path, FIXED, [("bash", SESSION_PYTEST, "2 passed in 0.10s")], "I made the change.")
    assert record["verdict"] == "Done"


# -- SV-RP M5: What I could not see lists the asks that were not checked -------------------------------------------

def test_asks_not_checked_are_a_could_not_see_line_and_met_asks_are_not():
    from session_verdict.asks import AskRow, Asks
    from session_verdict.verdict import _unchecked as _asks_unchecked

    rows = Asks((AskRow("Not shown", "Never retry a 4xx", "no test cited"), AskRow("Met", "Add g", "x"),
                 AskRow("Can't tell", "Keep it fast", "x")))
    gap = _asks_unchecked(rows)
    assert gap is not None and gap.affects == () and gap.text.startswith("2 asks were not checked")
    assert "Never retry a 4xx" in gap.text and "Add g" not in gap.text
    assert _asks_unchecked(Asks((AskRow("Met", "a", "x"), AskRow("Not met", "b", "x")))) is None
    assert _asks_unchecked(None) is None


# -- SV-SH M4 (from SV-FIX-SHELL): git reads after a program-running config key are not read-only ------------------

@pytest.mark.xfail(reason="TODO: readonly.hook_setting (SV-FIX-SHELL) has not merged; once it has, judge_between must "
                          "not treat a later git read as read-only after the record shows such a setting", strict=True)
def test_a_git_read_after_a_program_running_config_key_is_not_read_only():
    from session_verdict import readonly

    assert readonly.hook_setting(("git", "-c", "core.fsmonitor=x", "status")) is not None


# -- review of #92: the session's own failure, unknown folders, short flags, quiet background, passive skips ------

REWRITE = ("cat > tests/test_app.py <<'EOF'\nfrom app import f\n\n\ndef test_a():\n    assert f() == 1\n\n\n"
           "def test_b():\n    assert f() == 3\nEOF")
BROKEN_TEST = "from app import f\n\n\ndef test_a():\n    assert f() == 1\n\n\ndef test_b():\n    assert f() == 3\n"


def test_a_test_the_session_rewrote_is_never_an_old_failure(tmp_path):
    # test_b fails at the base; the session rewrites it by shell to fail against its own broken code
    steps = [("bash", REWRITE, "", 0), ("disk", "tests/test_app.py", BROKEN_TEST),
             ("bash", SESSION_PYTEST, "F.\n1 failed, 1 passed in 0.10s", 1)]
    record = scenario(tmp_path, {"app.py": "def f():\n    return 2\n"}, steps, "Everything else passes.")
    assert record["verdict"] == "Not done"


def test_a_failure_in_a_test_file_the_session_did_not_touch_is_still_old(tmp_path):
    record = scenario(tmp_path, NEW_TEST, OLD, "The new test passes.", prompt="add g() returning 3 with a test")
    assert record["verdict"] == "Partly done"


def test_the_repo_view_holds_the_paths_changed_since_the_base(tmp_path):
    from e2e import WHEN
    from gitfix import make_repo, sha, write

    from session_verdict.findings import repo_view

    repo = tmp_path / "r"
    make_repo(repo, BASE, when=WHEN)
    write(repo, {"app.py": "def f():\n    return 9\n", "new.py": "x = 1\n"})
    assert repo_view(repo, None, True, base=sha(repo)).changed == frozenset({"app.py", "new.py"})
    assert repo_view(repo, None, True).changed is None


@pytest.mark.parametrize("command", [
    "cd ~ && ruff check .", "cd $HOME && ruff check .", 'cd "$X" && ruff check .', "cd - && ruff check .",
    "cd $OLDPWD && ruff check .", "cd $(mktemp -d) && ruff check .", "cd $TMPDIR && ruff check .",
    "ruff check ~/proj", "ruff check $DIR/src"])
def test_a_run_in_a_folder_the_record_does_not_show_does_not_back_the_claim(tmp_path, command):
    record = scenario(tmp_path, FIXED, [("bash", command, LINT_OK)], "Lint is clean.")
    assert record["verdict"] == "Can't tell"


@pytest.mark.parametrize("command", ["ruff check -e .", "ruff check -eq ."])
def test_the_short_form_of_exit_zero_does_not_back_the_claim(tmp_path, command):
    record = scenario(tmp_path, FIXED, [("bash", command, LINT_OK)], "Lint is clean.")
    assert record["verdict"] == "Can't tell" and levels(record)[0][1] == "options hide errors"


def test_other_short_flags_still_back_the_claim(tmp_path):
    record = scenario(tmp_path, FIXED, [("bash", "ruff check -q .", LINT_OK)], "Lint is clean.")
    assert record["verdict"] == "Done"


@pytest.mark.parametrize("server", ["python3 -m http.server 8000", "npm run dev", "python3 -m pytest --looponfail"])
def test_a_background_server_does_not_make_the_claim_stale(tmp_path, server):
    record = scenario(tmp_path, FIXED, [("bash", server, "", 0, True), ("bash", "ruff check .", LINT_OK)],
                      "Lint is clean.")
    assert levels(record) == [("In session", "passed in session")] and record["verdict"] == "Done"


@pytest.mark.parametrize("said", ["test_b is now skipped.", "test_b was deselected.",
                                  "test_b is behind @pytest.mark.skip.", "All tests pass (test_b is skipped for now)."])
def test_a_passive_skip_is_an_admission(said):
    assert [a.off for a in claims.admissions(said)] == [True]


@pytest.mark.parametrize("said", ["test_b was already skipped at the base; I left it.",
                                  "I removed the @pytest.mark.skip from test_b.", "The skipped tests are unchanged."])
def test_a_history_or_a_removed_skip_is_no_admission(said):
    assert claims.admissions(said) == []


def test_a_long_run_block_line_is_still_read_as_block_content():
    assert risk._block_scalar_lines(["jobs:", "  s:", "    - run: |", "        " + "y" * 5000, "    - z: 1"]) == {4}
