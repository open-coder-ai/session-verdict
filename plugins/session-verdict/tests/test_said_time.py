"""Reading a call's output takes time in proportion to it, and the look at helpers' work trees has a bound."""
import time

import pytest
from growth import assert_linear
from test_helper_work import Helped, run, write
from test_sv_rerun_red import FIXED, own_folders  # noqa: F401

from session_verdict import helper_work
from session_verdict.judge_call import _FAMILIES, _results
from session_verdict.said import shown
from session_verdict.testout import last_tally, tallies

READERS = {"shown": lambda t: shown([t], []), "results": lambda t: _results(t, _FAMILIES), "tallies": tallies, "last": last_tally}
TEXTS = {
    "blank lines": lambda n: " \n" * n, "empty lines": lambda n: "\n" * n, "tabs": lambda n: "\t \n" * n,
    "red lines": lambda n: "src/a.ts(1,1): error TS2322: no\n" * n, "two checkers": lambda n: "ok  \tx\t0.1s\n--- FAIL: T\na.py:1:1: F401 x\n" * n,
    "summaries": lambda n: "3 passed in 0.1s\n Tests  3 passed (3)\n" * n, "words then blanks": lambda n: "Tests:\n \n \n" * n,
}


@pytest.mark.parametrize("make", TEXTS.values(), ids=TEXTS)
@pytest.mark.parametrize("read", READERS.values(), ids=READERS)
def test_reading_an_output_is_linear(read, make):
    assert_linear(read, make, 500, repeats=2)


def test_five_megabytes_of_error_lines_take_seconds():
    text = "src/a.ts(1,1): error TS2322: Type 'string' is not assignable.\n" * (5_000_000 // 62)
    started = time.perf_counter()
    found = _results(text, tuple(f for f in _FAMILIES if f.id == "tsc"))
    assert [s.bad for s in found] == [True] and found[0].text == text[:-1]
    assert time.perf_counter() - started < 20


def many(tmp_path, n=6):
    """A helper that left n changed files in a place of its own."""
    d = Helped(tmp_path)
    d.helps({f"new{i}.py": f"X = {i}\n" for i in range(n)} | {"app.py": FIXED})
    return d


@pytest.mark.parametrize(("name", "bound"), [("MAX_ASKS", 1), ("MAX_SECONDS", -1.0)])
def test_a_look_at_its_bound_claims_nothing_and_says_so_once(tmp_path, monkeypatch, name, bound):
    monkeypatch.setattr(helper_work, name, bound)
    d = many(tmp_path)
    verdict, why = d.ends()
    assert verdict == "Done", why
    assert d.page().count("too big to compare") >= 1 and "is not in the project (" not in d.page()


def test_what_was_compared_before_the_bound_stands(tmp_path, monkeypatch):
    monkeypatch.setattr(helper_work, "MAX_ASKS", 10)
    d = many(tmp_path)
    assert d.ends()[0] != "Done"
    assert "too big to compare" in d.page() and "is not in the project" in d.page()


def test_a_long_history_costs_one_call_a_file(tmp_path, monkeypatch):
    d = many(tmp_path, 3)
    d.git("merge", "-q", "worktree-agent-a1")
    for i in range(30):
        write(d.repo, {"app.py": f"def f():\n    return 2 + {i} - {i}\n"})
        run(d.repo, "commit", "-qam", f"step {i}")
    asks = []
    real = helper_work._Asker._spend
    monkeypatch.setattr(helper_work._Asker, "_spend", lambda self, n: (asks.append(n), real(self, n))[1])
    verdict, why = d.ends()
    assert verdict == "Done", why
    assert sum(asks) <= 20
