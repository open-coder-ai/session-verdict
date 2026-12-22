"""The child-process helpers of the timing tests: each call keeps its own limit and its own result."""
import time

from childrun import finishes_each


def _act(what):
    if what == "sleep":
        time.sleep(60)
    elif what == "raise":
        raise ValueError(what)
    elif what == "exit":
        raise SystemExit(7)


def test_each_call_is_judged_by_itself_and_the_next_still_runs():
    calls = [("ok",), ("sleep",), ("ok",), ("raise",), ("exit",), ("ok",)]
    assert finishes_each(_act, calls, 2.0) == [True, False, True, False, False, True]
