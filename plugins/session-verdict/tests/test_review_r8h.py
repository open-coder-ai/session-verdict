"""Review R8h: redaction cuts to the end of the text when quoting is still open at the end of its line."""
import time

import pytest

from session_verdict.text import redact

PW = "hunter" + "2x"


@pytest.mark.parametrize("command", [
    "curl $'a\nb' -u user:%s h", "curl $'a\r\nb' -u user:%s h", "curl `x\n` -u user:%s", "curl a`x\n`b -u user:%s",
    "mysql $'a\nb' -p%s", 'curl "a" `b\n` --user u:%s', "curl 'open -u u:%s\nnext", 'curl "open; -u u:%s\nnext',
])
def test_a_secret_after_quoting_open_at_the_end_of_its_line_is_not_left_visible(command):
    out = redact(command % PW + "\nlast line")
    assert PW not in out and "last line" not in out and out.count("[REDACTED") == 1


@pytest.mark.parametrize("command", ["curl $'a;b' -u u:%s", "curl `x;y` -u u:%s", "curl 'a;b' `c;d` -u u:%s"])
def test_quoting_closed_on_its_line_keeps_the_end_of_line_cut(command):
    out = redact(command % PW + "\nlast line")
    assert PW not in out and out.endswith("\nlast line")


def test_an_earlier_line_is_kept_before_the_cut():
    assert redact("echo before\ncurl $'a\nb' -u u:x1").startswith("echo before\ncurl ")


@pytest.mark.parametrize("shape", [
    "curl $'a\\nb' " * 300_000, "curl `x\n` -u a:b\n" * 200_000, "curl " + "$'" * 2_000_000,
    "curl " + "`" * 4_000_000, "curl \"a\" " * 400_000 + "'",
], ids=["dollar_quote", "backtick_lines", "dollar_run", "backtick_run", "quote_pairs"])
def test_four_megabytes_of_open_quoting_redact_in_seconds(shape):
    start = time.perf_counter()
    redact(shape)
    assert time.perf_counter() - start < 12
