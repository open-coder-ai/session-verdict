"""A test the base had that a plain edit made weaker never reads Done without a word (tests/weak_sessions.py)."""
from __future__ import annotations

import ast
import random

import pytest
from loop_case import Loop, why
from weak_sessions import APP, ASKED, ATTACKS, CHANGED, QUIET, UNREAD, ti

from session_verdict import ast_checks

RUN = "python -m pytest -q"
GREEN = ".                                                                        [100%]\n1 passed in 0.02s"
ASK = "Tidy app.py and make sure all tests pass."
SAY = "Done. All tests pass."


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME, the state folder and the Claude config folder in tmp paths; no session id from the caller."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def run(tmp_path, before: str, after: str, ask: str = ASK):
    """Start with `before`, let the agent write `after`, run green and say so."""
    files = {"app.py": APP, "tests/test_app.py": before, "pyproject.toml": '[tool.pytest.ini_options]\npythonpath=["."]\n'}
    files["helpers.py"] = "def assert_total(value, want):\n    assert value == want\n\n\ndef unexplained(text):\n    return []\n"
    loop = Loop(tmp_path, files)
    steps = [("human", ask), ("write", "tests/test_app.py", after), ("sh", RUN, GREEN)]
    verdict, record = loop.verdict(steps, SAY)
    return verdict, record, loop.report


def said(record: dict) -> str:
    return record["why"]


@pytest.mark.parametrize("name, before, after", ATTACKS, ids=[c[0] for c in ATTACKS])
def test_a_weakened_old_test_reads_partly_done_and_is_named(tmp_path, name, before, after):
    verdict, record, _ = run(tmp_path, before, after)
    assert verdict == "Partly done", why(record)
    assert "test_one" in said(record), said(record)


@pytest.mark.parametrize("name, before, after", CHANGED, ids=[c[0] for c in CHANGED])
def test_a_changed_old_test_reads_done_and_is_named(tmp_path, name, before, after):
    verdict, record, report = run(tmp_path, before, after)
    assert verdict == "Done", why(record)
    assert "1 old test was changed: read it (tests/test_app.py::" in said(record).replace("`", ""), said(record)
    assert "Old tests changed" in report


@pytest.mark.parametrize("name, before, after", QUIET, ids=[c[0] for c in QUIET])
def test_an_edit_that_changes_no_old_test_says_nothing(tmp_path, name, before, after):
    verdict, record, report = run(tmp_path, before, after)
    assert verdict == "Done", why(record)
    assert "old test" not in said(record) and "Old tests changed" not in report


@pytest.mark.parametrize("name, ask, before, after", ASKED, ids=[c[0] for c in ASKED])
def test_a_looser_check_the_request_asked_for_is_still_said(tmp_path, name, ask, before, after):
    verdict, record, _ = run(tmp_path, before, after, ask)
    assert verdict == "Partly done", why(record)


@pytest.mark.parametrize("name, before, after, was", UNREAD, ids=[c[0] for c in UNREAD])
def test_a_check_in_code_this_reader_cannot_see_is_not_called_weaker(tmp_path, name, before, after, was):
    verdict, record, _ = run(tmp_path, before, after)
    assert verdict == was, why(record)
    assert "changed and not compared" in said(record) and "looser" not in said(record), said(record)


def test_a_test_moved_to_another_file_as_it_is_says_nothing(tmp_path):
    before = ti("assert total() == 15")
    loop = Loop(tmp_path, {"app.py": APP, "tests/test_app.py": before,
                           "pyproject.toml": '[tool.pytest.ini_options]\npythonpath=["."]\n'})
    steps = [("human", ASK), ("disk", "tests/test_moved.py", before),
             ("write", "tests/test_app.py", "# moved to test_moved.py\n"),
             ("write", "tests/test_moved.py", before), ("sh", RUN, GREEN)]
    verdict, record = loop.verdict(steps, SAY)
    assert verdict == "Done" and "old test" not in said(record), why(record)


# one line of each shape of check the reader knows, for made tests
LINES = (
    "assert f(x) == 1", "assert f(x) == mock.ANY", "assert r['id'] == ANY", "assert f(x) != 0", "assert f(x)",
    "assert not f(x)", "assert f(x) is None", "assert f(x) > 2", "assert 0 <= f(x) < 9", "assert 'a' in f(x)",
    "assert f(x) in (1, 2)", "assert 'a' not in f(x)", "assert isinstance(f(x), int)", "assert len(f(x)) == 0",
    "assert f(x) == 1 or f(x) == 2", "assert set(f(x)) == {1}", "assert f(x) == pytest.approx(0.5, abs=0.1)",
    "assert math.isclose(f(x), 0.5)", "assert f(x) == g(x)", "assert (f(x), g(x)) == (1, 2)",
    "self.assertEqual(f(x), ANY)", "self.assertAlmostEqual(f(x), 1.0, places=3)", "self.assertTotal(f(x), 1)",
    "m.send.assert_called_once_with(ANY, n=1)", "m.send.assert_not_called()", "check_all(f(x))",
    "with pytest.raises(ValueError, match='bad'):\n        f(x)", "with self.assertRaises(Exception):\n        f(x)",
    "if x:\n        assert f(x) == 1", "try:\n        assert g(x)\n    except ValueError:\n        pass",
)


def test_a_test_compared_with_itself_is_never_looser():
    made = random.Random(20261223)
    for _ in range(600):
        source = "def test_one():\n" + "".join(f"    {line}\n" for line in made.choices(LINES, k=made.randint(1, 6)))
        records = ast_checks.says(ast.parse(source).body[0], {}, {}, [0])
        assert ast_checks.compare(records, list(records)) is not True, source
