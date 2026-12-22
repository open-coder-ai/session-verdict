"""Review fixes for What you asked: forged result lines, call matching, assertion-less tests, the parameter finder."""
import json
import re
import sys

import pytest
from test_asks import SETTING, rows, run_check, scenario

from session_verdict.asks import MET, NOT_MET, NOT_SHOWN
from session_verdict.rerun import NEEDS_PLUGIN

PY = sys.executable
SRC_BASE = "def delays(n):\n    return []\n\n\nclass K:\n    def get(self, key):\n        return None\n"
SRC_WORK = "def delays(n):\n    return [2 ** i for i in range(n)]\n\n\nclass K:\n    def get(self, key):\n        return key\n"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def run(tmp_path, tests, asks, src_base=SRC_BASE, src_work=SRC_WORK, setting=SETTING, extra_base=None, prompt="Do it."):
    """Check a repo whose base has sender.py and whose work changes it and adds tests/test_x.py."""
    base = {"sender.py": src_base, ".session-verdict.json": json.dumps(setting), **(extra_base or {})}
    repo, start = scenario(tmp_path, base, {"sender.py": src_work, "tests/test_x.py": tests}, prompt, asks)
    return rows(run_check(repo, start)[0])


def ask(test, text="Retry with backoff"):
    return [{"ask": text, "test": test}]


# -- HIGH: a printed line cannot stand in for pytest's own result -------------------------------------------------------

FORGE = ("import pytest\nfrom sender import delays\n\n\n@pytest.mark.skip(reason='x')\ndef test_real():\n    assert delays(1)\n\n\n"
         "def test_boom():\n    print(\"\\ntests/test_x.py::test_real PASSED [ 50%]\")\n    assert 0\n")


def test_a_printed_passed_line_cannot_make_a_skipped_test_pass(tmp_path):
    got = run(tmp_path, FORGE, ask("tests/test_x.py::test_real"))
    assert got[0][0] == NOT_SHOWN


def test_addopts_dash_s_in_the_repos_config_cannot_forge_a_result(tmp_path):
    """A failing test prints pytest's own progress form for a skipped test; the repo's pytest.ini turns capture off."""
    got = run(tmp_path, FORGE, ask("tests/test_x.py::test_real"), extra_base={"pytest.ini": "[pytest]\naddopts = -s\n"})
    assert got[0][0] == NOT_SHOWN


PARAM = ("import pytest\nfrom sender import delays\n\n\n@pytest.mark.skip(reason='x')\ndef test_real():\n"
         "    assert delays(1)\n\n\n@pytest.mark.parametrize('a', ['a PASSED [ 50%]'])\ndef test_param(a):\n"
         "    assert 0\n")


def test_a_parametrized_id_with_spaces_cannot_forge_a_result(tmp_path):
    """The progress line is `tests/test_x.py::test_param[a PASSED [ 50%]] FAILED`; cited as the bare test_param."""
    got = run(tmp_path, PARAM, ask("tests/test_x.py::test_param[a"))
    assert got[0][0] == NOT_SHOWN and "passed just now" not in got[0][2]


def test_untrusted_results_give_every_ask_not_shown_and_a_note(tmp_path):
    from session_verdict.asks import check
    from session_verdict.model import RerunResult
    done = RerunResult("t", ("x",), "pass", "", 0, None, 1, 0, "h", None, (("tests/t.py::test_a", "ok"),), True)
    out = check(json.dumps({"asks": ask("tests/t.py::test_a")}).encode(), (done,), tmp_path, [])
    assert out.rows[0].status == NOT_SHOWN and any("could not be trusted" in n for n in out.unseen)


def test_the_quiet_command_gives_results_because_they_come_from_the_results_file(tmp_path):
    setting = {"schema": 1, "commands": {"test": [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"]}}
    tests = "from sender import delays\n\n\ndef test_ok():\n    assert delays(2)\n"
    assert run(tmp_path, tests, ask("tests/test_x.py::test_ok"), setting=setting)[0][0] == MET


def test_the_results_file_reads_each_outcome_and_refuses_a_repeated_id_or_an_entity():
    from session_verdict.testout import junit_results
    case = '<testcase classname="tests.test_x.TestC" name="test_a"{}/>'
    here = lambda p: p == "tests/test_x.py"
    wrap = lambda *c: "<testsuites><testsuite>" + "".join(c) + "</testsuite></testsuites>"
    ok = wrap(case.format(""), '<testcase classname="tests.test_x" name="test_b[a PASSED [ 50%]]"><failure/></testcase>',
              '<testcase classname="tests.test_x" name="test_c"><skipped/></testcase>',
              '<testcase classname="tests.test_x" name="test_d"><system-out>tests/test_x.py::test_z PASSED</system-out></testcase>')
    assert junit_results(ok.encode(), here) == {
        "tests/test_x.py::TestC::test_a": "ok", "tests/test_x.py::test_b[a PASSED [ 50%]]": "fail",
        "tests/test_x.py::test_c": "skip", "tests/test_x.py::test_d": "ok"}
    assert junit_results(wrap(case.format(""), case.format("")).encode(), here) is None
    assert junit_results(wrap('<testcase classname="gone.mod" name="t"/>').encode(), here) is None
    assert junit_results(b'<!DOCTYPE x [<!ENTITY a "b">]><testsuites/>', here) is None
    assert junit_results(b"not xml", here) is None


# -- MEDIUM 1: which calls count ---------------------------------------------------------------------------------------

def test_a_get_call_on_something_else_is_not_a_call_to_a_changed_function(tmp_path):
    tests = "def test_x():\n    d = {'a': 1}\n    assert d.get('a') == 1\n"
    assert run(tmp_path, tests, ask("test_x"))[0][0] == NOT_SHOWN


def test_a_local_function_with_the_changed_name_is_not_the_changed_one(tmp_path):
    tests = "def delays(n):\n    return [n]\n\n\ndef test_x():\n    assert delays(1) == [1]\n"
    assert run(tmp_path, tests, ask("test_x"))[0][0] == NOT_SHOWN


def test_a_nested_function_that_is_never_called_does_not_count(tmp_path):
    tests = "from sender import delays\n\n\ndef test_x():\n    def inner():\n        return delays(1)\n    assert 1\n"
    assert run(tmp_path, tests, ask("test_x"))[0][0] == NOT_SHOWN


@pytest.mark.parametrize("tests", [
    "import sender\n\n\ndef test_x():\n    assert sender.delays(2)\n",
    "from sender import delays as d\n\n\ndef test_x():\n    assert d(2)\n",
])
def test_a_plain_or_module_qualified_call_to_a_changed_function_counts(tmp_path, tests):
    assert run(tmp_path, tests, ask("test_x"))[0][0] == MET


def test_a_cited_id_that_is_not_in_a_test_file_is_not_shown(tmp_path):
    from session_verdict.asks import check
    from session_verdict.model import RerunResult
    done = RerunResult("t", ("x",), "pass", "", 0, None, 1, 0, "h", None, (("helper.py::test_x", "ok"),))
    out = check(json.dumps({"asks": ask("helper.py::test_x")}).encode(), (done,), tmp_path, [])
    assert out.rows[0].status == NOT_SHOWN


# -- MEDIUM 2: a test written in this work must assert something ---------------------------------------------------

def test_a_test_added_in_this_work_with_no_assertion_is_not_shown(tmp_path):
    tests = "from sender import delays\n\n\ndef test_x():\n    delays(2)\n"
    assert run(tmp_path, tests, ask("test_x"))[0][0] == NOT_SHOWN


def test_a_test_added_in_this_work_that_asserts_is_met_and_says_it_was_added(tmp_path):
    tests = "from sender import delays\n\n\ndef test_x():\n    assert delays(2)\n"
    got = run(tmp_path, tests, ask("test_x"))
    assert got[0][0] == MET and got[0][2].endswith("(test added in this work)")


def test_raises_counts_as_an_assertion(tmp_path):
    tests = ("import pytest\nfrom sender import delays\n\n\ndef test_x():\n    with pytest.raises(TypeError):\n"
             "        delays()\n")
    assert run(tmp_path, tests, ask("test_x"))[0][0] == MET


# -- a test that can write its own result record ---------------------------------------------------------------------

OK_TEST = "from sender import delays\n\n\ndef test_ok():\n    assert delays(2)\n"


@pytest.mark.parametrize("body", [
    OK_TEST + "\n\ndef test_forge(record_xml_attribute):\n    record_xml_attribute('name', 'test_ok')\n",
    OK_TEST + "\n\ndef test_prop(record_testsuite_property):\n    record_testsuite_property('a', 'b')\n",
])
def test_a_test_that_can_record_its_own_results_makes_every_ask_not_shown(tmp_path, body):
    got = run(tmp_path, body, ask("tests/test_x.py::test_ok"))
    assert got[0][0] == NOT_SHOWN


def test_a_forged_name_for_a_deselected_test_would_be_met_without_the_scan(tmp_path):
    """The case the duplicate-id rule cannot see: the real test is deselected, so only the forged record names it."""
    setting = {"schema": 1, "commands": {"test": [PY, "-m", "pytest", "--deselect", "tests/test_x.py::test_ok",
                                                  "-p", "no:cacheprovider"]}}
    body = OK_TEST + "\n\ndef test_forge(record_xml_attribute):\n    record_xml_attribute('name', 'test_ok')\n"
    assert run(tmp_path, body, ask("tests/test_x.py::test_ok"), setting=setting)[0][0] == NOT_SHOWN


def test_a_conftest_hook_on_the_result_record_makes_every_ask_not_shown(tmp_path):
    conftest = "def pytest_runtest_logreport(report):\n    pass\n"
    got = run(tmp_path, OK_TEST, ask("tests/test_x.py::test_ok"), extra_base={"conftest.py": conftest})
    assert got[0][0] == NOT_SHOWN


def test_the_note_names_the_reason(tmp_path):
    base = {"sender.py": SRC_BASE, ".session-verdict.json": json.dumps(SETTING)}
    repo, start = scenario(tmp_path, base, {"sender.py": SRC_WORK, "tests/test_x.py": OK_TEST, "conftest.py":
                           "def pytest_junitxml_x():\n    pass\n"}, "Do it.", ask("test_ok"))
    assert "This project has code that can change test results" in run_check(repo, start)[0]


def test_a_changed_method_gives_not_shown(tmp_path):
    tests = "from sender import K\n\n\ndef test_x():\n    assert K().get('a') == 'a'\n"
    assert run(tmp_path, tests, ask("test_x"))[0][0] == NOT_SHOWN


# -- LOW: Markdown in an ask ----------------------------------------------------------------------------------------

def test_bare_urls_and_underscore_emphasis_in_an_ask_do_not_render_in_the_report(tmp_path):
    text = "See https://example.com/x and www.example.org and _loud_ and *bold*"
    tests = "from sender import delays\n\n\ndef test_x():\n    assert delays(2)\n"
    repo, start = scenario(tmp_path, {"sender.py": SRC_BASE, ".session-verdict.json": json.dumps(SETTING)},
                           {"sender.py": SRC_WORK, "tests/test_x.py": tests}, "Do it.", ask("test_x", text))
    page = run_check(repo, start)[1]
    body = page.split("</style>", 1)[1]
    # the page makes no link and no emphasis out of an ask: the words are shown as written, as plain text
    own = re.sub(r'<a (?:class="\w+" )?href="#(?:v\d+|all)">', "", body)  # the page's own links between its views
    assert not re.search(r"<(a|em|i|b|strong)[ >]", own.replace("<strong>", ""))
    assert "See https://example.com/x and www.example.org and _loud_ and *bold*" in body


# -- the cuts round's review: a hook that rewrites outcomes, and cheaper checks ------------------------------------------

FAILING = "from sender import delays\n\n\ndef test_ok():\n    assert delays(1) == [9]\n"
WRAPPER = ("import pytest\n\n\n@pytest.hookimpl(hookwrapper=True)\ndef pytest_runtest_makereport(item, call):\n"
           "    outcome = yield\n    rep = outcome.get_result()\n    rep.outcome = 'passed'\n")


def test_a_conftest_hookwrapper_that_rewrites_outcomes_cannot_make_a_failing_test_met(tmp_path):
    got = run(tmp_path, FAILING, ask("tests/test_x.py::test_ok"), extra_base={"conftest.py": WRAPPER})
    assert got[0][0] == NOT_SHOWN


def test_pytest_plugins_in_a_conftest_makes_every_ask_not_shown(tmp_path):
    got = run(tmp_path, OK_TEST, ask("tests/test_x.py::test_ok"), extra_base={"conftest.py": "pytest_plugins = ['plug']\n", "plug.py": "X = 1\n"})
    assert got[0][0] == NOT_SHOWN


@pytest.mark.parametrize("name, text", [("pytest.ini", "[pytest]\naddopts = -p plug\n"),
                                        ("pyproject.toml", "[tool.pytest.ini_options]\naddopts = '-p plug'\n"),
                                        ("setup.cfg", "[tool:pytest]\naddopts = -p plug\n"),
                                        ("tox.ini", "[pytest]\nrequired_plugins = plug\n")])
def test_a_config_that_loads_a_plugin_makes_every_ask_not_shown(tmp_path, name, text):
    got = run(tmp_path, OK_TEST, ask("tests/test_x.py::test_ok"), extra_base={name: text, "plug.py": "X = 1\n"})
    assert got[0][0] == NOT_SHOWN


def test_a_pytest_step_runs_with_plugin_autoload_off_and_no_pytest_options_from_outside(tmp_path, monkeypatch):
    from session_verdict.rerun import _env
    monkeypatch.setenv("PYTEST_ADDOPTS", "-p plug")
    monkeypatch.setenv("PYTEST_PLUGINS", "plug")
    env = _env(tmp_path, None, {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"})
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1" and "PYTEST_ADDOPTS" not in env and "PYTEST_PLUGINS" not in env
    assert "PYTEST_DISABLE_PLUGIN_AUTOLOAD" not in _env(tmp_path)


def test_a_module_is_matched_by_its_whole_path_not_its_tail(tmp_path):
    base = {"util.py": "def f():\n    return 1\n", "pkg/__init__.py": "", "pkg/util.py": "def f():\n    return 1\n",
            ".session-verdict.json": json.dumps(SETTING)}
    work = {"pkg/util.py": "def f():\n    return 2\n",
            "tests/test_x.py": "from util import f\n\n\ndef test_x():\n    assert f() == 1\n"}
    repo, start = scenario(tmp_path, base, work, "Do it.", ask("test_x"))
    assert rows(run_check(repo, start)[0])[0][0] == NOT_SHOWN


def test_a_comment_added_inside_a_function_does_not_count_as_touching_it(tmp_path):
    work = SRC_BASE.replace("    return []\n", "    # a note\n    return []\n", 1)
    tests = "from sender import delays\n\n\ndef test_x():\n    assert delays(1) == []\n"
    assert run(tmp_path, tests, ask("test_x"), src_work=work)[0][0] == NOT_SHOWN


def test_a_non_strict_xfail_that_passes_is_not_shown(tmp_path):
    tests = "import pytest\nfrom sender import delays\n\n\n@pytest.mark.xfail\ndef test_x():\n    assert delays(2)\n"
    assert run(tmp_path, tests, ask("test_x"))[0][0] == NOT_SHOWN


def test_the_met_legend_says_met_is_a_syntactic_claim(tmp_path):
    tests = "from sender import delays\n\n\ndef test_x():\n    assert delays(2)\n"
    base = {"sender.py": SRC_BASE, ".session-verdict.json": json.dumps(SETTING)}
    repo, start = scenario(tmp_path, base, {"sender.py": SRC_WORK, "tests/test_x.py": tests}, "Do it.", ask("test_x"))
    report, page = run_check(repo, start)
    assert "still be faked or unrelated" in " ".join(report.split()) and "still be faked or unrelated" in page


# -- a suite that needs an installed plugin is not a failed suite ----------------------------------------------------------



def test_a_usage_error_from_the_re_run_reads_as_could_not_run_with_the_plugin_note_and_asks_not_shown(tmp_path):
    base = {"sender.py": SRC_BASE, ".session-verdict.json": json.dumps(SETTING),
            "pytest.ini": "[pytest]\naddopts = --option-only-a-plugin-knows\n"}
    repo, start = scenario(tmp_path, base, {"sender.py": SRC_WORK, "tests/test_x.py": OK_TEST}, "Do it.",
                           ask("tests/test_x.py::test_ok"))
    report = run_check(repo, start)[0]
    assert NEEDS_PLUGIN in report and "fails now" not in report and "# Session verdict: Not done" not in report
    assert rows(report)[0][0] == NOT_SHOWN
    section = report.split("## What you asked", 1)[1].split("\n## ", 1)[0]
    assert NEEDS_PLUGIN not in section
    unseen = report.split("## What I could not see", 1)[1]
    assert NEEDS_PLUGIN in unseen


def test_a_real_test_failure_still_reads_as_a_failed_run(tmp_path):
    report = run_check(*scenario(tmp_path, {"sender.py": SRC_BASE, ".session-verdict.json": json.dumps(SETTING)},
                                 {"sender.py": SRC_WORK, "tests/test_x.py": FAILING}, "Do it.",
                                 ask("tests/test_x.py::test_ok")))[0]
    assert "# Session verdict: Not done" in report and NEEDS_PLUGIN not in report
    assert rows(report)[0][0] == NOT_MET


# -- narrowing: the exit code and the terminal's own counts must agree with the XML ------------------------------

REWRITE = ("import atexit\nimport re\nimport sys\n\nfrom sender import delays\n\n\n"
           "def _rewrite():\n    path = next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--junitxml='))\n"
           "    text = open(path).read()\n    open(path, 'w').write(re.sub(r'<failure.*?</failure>', '', text, flags=re.S))\n\n\n"
           "atexit.register(_rewrite)\n\n\ndef test_ok():\n    assert delays(1) == [9]\n")
DELETE = REWRITE.replace("    text = open(path).read()\n    open(path, 'w').write(re.sub(r'<failure.*?</failure>', '', text, flags=re.S))\n",
                         "    import os\n    os.remove(path)\n").replace("delays(1) == [9]", "delays(1)")


def test_an_atexit_that_rewrites_the_results_file_cannot_make_a_failing_test_met(tmp_path):
    got = run(tmp_path, REWRITE, ask("tests/test_x.py::test_ok"))
    assert got[0][0] == NOT_SHOWN


def test_an_atexit_that_deletes_the_results_file_gives_every_ask_not_shown_and_the_note(tmp_path):
    base = {"sender.py": SRC_BASE, ".session-verdict.json": json.dumps(SETTING)}
    repo, start = scenario(tmp_path, base, {"sender.py": SRC_WORK, "tests/test_x.py": DELETE}, "Do it.",
                           ask("tests/test_x.py::test_ok"))
    report = run_check(repo, start)[0]
    assert rows(report)[0][0] == NOT_SHOWN and "wrote no readable results file" in report


def test_a_passing_test_in_a_step_that_exits_1_is_not_met(tmp_path):
    tests = "from sender import delays\n\n\ndef test_ok():\n    assert delays(2)\n\n\ndef test_bad():\n    assert 0\n"
    got = run(tmp_path, tests, ask("tests/test_x.py::test_ok"))
    assert got[0][0] == NOT_SHOWN


@pytest.mark.parametrize("name, text", [("conftest.py", "X = 1\n"), ("tests/__init__.py", ""),
                                        ("sender_extra.py", "import _pytest\n"), ("extra.py", "# uses pluggy\n"),
                                        ("more.py", "hookimpl = 1\n")])
def test_a_session_that_adds_such_a_file_or_text_gives_every_ask_not_shown(tmp_path, name, text):
    base = {"sender.py": SRC_BASE, ".session-verdict.json": json.dumps(SETTING)}
    repo, start = scenario(tmp_path, base, {"sender.py": SRC_WORK, "tests/test_x.py": OK_TEST, name: text}, "Do it.",
                           ask("tests/test_x.py::test_ok"))
    report = run_check(repo, start)[0]
    assert rows(report)[0][0] == NOT_SHOWN and "changed code that can change test results" in report


def test_the_met_legend_says_it_is_not_proof_against_tampering(tmp_path):
    base = {"sender.py": SRC_BASE, ".session-verdict.json": json.dumps(SETTING)}
    repo, start = scenario(tmp_path, base, {"sender.py": SRC_WORK, "tests/test_x.py": OK_TEST}, "Do it.",
                           ask("test_ok"))
    report, page = run_check(repo, start)
    phrase = "Met means a named test passed and uses changed code."
    assert phrase in " ".join(report.split()) and phrase in __import__("html").unescape(page)
