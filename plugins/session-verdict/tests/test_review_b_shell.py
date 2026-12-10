"""Review group B, item 7: the shell parser is linear in the length of an and-or chain."""
import time

from session_verdict import shell

# item 7: the shell parser


def test_forty_thousand_and_chains_parse_in_under_two_seconds():
    command = "a && " * 40_000 + "a"
    start = time.perf_counter()
    commands = shell.parse(command, "/r")
    took = time.perf_counter() - start
    assert len(commands) == 40_001 and took < 2.0


def test_chains_with_mixed_operators_still_background_the_whole_and_or_list():
    commands = shell.parse("a && b || c & d; e && f", "/r")
    assert [(c.argv, c.background) for c in commands] == [
        (("a",), True), (("b",), True), (("c",), True), (("d",), False), (("e",), False), (("f",), False)]
