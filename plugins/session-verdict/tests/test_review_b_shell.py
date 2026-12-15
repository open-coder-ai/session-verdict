"""Review group B, item 7: the shell parser is linear in the length of an and-or chain."""

from growth import assert_linear

from session_verdict import shell

# item 7: the shell parser


def test_forty_thousand_and_chains_parse_in_under_two_seconds():
    assert len(shell.parse("a && " * 40_000 + "a", "/r")) == 40_001
    assert_linear(lambda command: shell.parse(command, "/r"), lambda n: "a && " * n + "a", 5_000)


def test_chains_with_mixed_operators_still_background_the_whole_and_or_list():
    commands = shell.parse("a && b || c & d; e && f", "/r")
    assert [(c.argv, c.background) for c in commands] == [
        (("a",), True), (("b",), True), (("c",), True), (("d",), False), (("e",), False), (("f",), False)]
