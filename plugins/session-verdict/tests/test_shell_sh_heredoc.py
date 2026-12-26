"""`sh -c` text with `$'..'`, and backslashes in a here-document whose delimiter is not quoted.

Every expected list is what bash 5.2 ran, with stand-in programs, for that line.
"""

import pytest
from growth import assert_linear

from session_verdict.shell_expand import data_heredocs
from session_verdict.shell_unwrap import unwrapped


def _read(line):
    """(the words of each stand-in the reader gives, the reasons it says it could not read)."""
    got = unwrapped(line, "/w")
    return ([u.command.argv for u in got if u.command.argv and u.command.argv[0] in ("p1", "p2", "p3")],
            [u.unreadable for u in got if u.unreadable])


@pytest.mark.parametrize("line", [
    "sh -c \"p1 \\$'b'\"",
    "dash -c \"p1 \\$'b'\"",
    "/bin/sh -ec 'p1 $'\\''a b'\\'''",
    "sh -c \"p1 \\$'x\\' ; p2 '\"",
    "sh -c 'echo \"$(p1 $'\\''a'\\'')\"'",
    "sh -c 'eval p1 \"$'\\''a'\\''\"; x=$(p2 $'\\''b'\\'')'",
    "p1 $'a\\cAb'",
    "p1 $'\\x{41}'",
])
def test_a_text_that_shells_read_differently_is_not_read(line):
    argvs, why = _read(line)
    assert why and not [a for a in argvs if a[0] in ("p1", "p2")]


@pytest.mark.parametrize(("line", "ran"), [
    ("bash -c \"p1 \\$'b c'\"", [("p1", "b c")]),
    ("sh -c $'p1 a'", [("p1", "a")]),
    ("sh -c $'p1\\np2 b'", [("p1",), ("p2", "b")]),
    ("sh -c \"p1 'x$'\"", [("p1", "x$")]),
    ("sh -c 'p1 \"y$\" # $'\\''c'", [("p1", "y$")]),
    ("sh -c 'bash -c \"p1 \\$'\\''b'\\''\"'", [("p1", "b")]),
    ("bash -c $'p1\\0; p2'", [("p1",)]),
    ("p1 $'a\\0b'x c", [("p1", "ax", "c")]),
    ("p1 $'a\\x00b' $'c\\400d' $'e\\u0000f'", [("p1", "a", "c", "e")]),
])
def test_the_words_of_an_ansi_quoted_text_are_those_bash_gives(line, ran):
    assert _read(line) == (ran, [])


@pytest.mark.parametrize(("line", "ran"), [
    ("cat <<EOF\nx\\\nEOF\np1\nEOF\np2", [("p2",)]),
    ("cat <<EOF\nEO\\\nF\np1", [("p1",)]),
    ("cat <<EOF\nEOF\\\n\np1", [("p1",)]),
    ("cat <<-EOF\n\tEO\\\nF\np1", [("p1",)]),
    ("cat <<-EOF\n\tEO\\\n\tF\np1", []),
    ("cat <<-EOF\n\tx\\\n\tEOF\n\tEOF\np1", [("p1",)]),
    ("cat <<EOF\nx\\\\\nEOF\np1", [("p1",)]),
    ("cat <<'EOF'\nx\\\nEOF\np1", [("p1",)]),
    ("cat <<'A' <<B\nx\\\nA\ny\\\nB\nB\np1", [("p1",)]),
    ("echo $(cat <<EOF\nx\\\nEOF\np1\nEOF\n)", []),
    ("echo $(cat <<EOF\nEO\\\nF\n); p1", [("p1",)]),
    ("cat <<EOF\n$\\\n(p1 a)\nEOF", [("p1", "a")]),
    ("cat <<EOF\n$(cat <<X\na\\\nX\np1\nX\n)\nEOF", []),
    ("cat <<EOF\n\\$(p1 a)\n\\`p2\\`\nEOF", []),
    ("cat <<EOF\n\\\\$(p1 a)\nEOF", [("p1", "a")]),
    ("cat <<EOF\n$(p1 '\\$x' \"\\$y\" \\\\)\nEOF", [("p1", "\\$x", "$y", "\\")]),
    ("cat <<EOF\n$(p1 'a\\\nb')\nEOF", [("p1", "ab")]),
    ("cat <<EOF\n$(p1 'x\\\\\ny')\nEOF", [("p1", "x\\\\\ny")]),
    ("cat <<EOF\n`p1 '\\\\$x'`\nEOF", [("p1", "\\$x")]),
    ("cat <<EOF\n<(p1 n) >(p2)\nEOF", []),
    ("cat <<EOF\n$$(p1 a)\n$\\\n$(p2)\nEOF", []),
])
def test_a_here_document_without_quotes_is_read_as_bash_reads_it(line, ran):
    assert _read(line) == (ran, [])


def test_nested_backticks_in_a_here_document_are_both_read():
    argvs, why = _read("cat <<EOF\n`p1 \\`p2\\``\nEOF")
    assert not why and ("p2",) in argvs


def test_a_body_split_over_lines_is_not_taken_for_data():
    assert data_heredocs("cat > a.md <<EOF\n$\\\n(p1)\nEOF") is None
    assert data_heredocs("cat > a.md <<EOF\nx\\\nEOF\n$(p1)\nEOF") is None
    assert data_heredocs("cat > a.md <<EOF\nx \\\n y\nEOF") == ["a.md"]


@pytest.mark.parametrize("make", [
    lambda n: "cat <<EOF\n" + "a\\\n" * n + "EOF\np1",
    lambda n: "cat <<EOF\n" + "\\" * (2 * n) + "\nEOF\np1",
    lambda n: "cat <<EOF\n" + "`" * n + "\\`" * n + "\nEOF\np1",
    lambda n: "cat <<EOF\n" + "$(" * n + "\nEOF\np1",
    lambda n: "cat <<EOF\n" + "\\$(" * n + "\nEOF\np1",
    lambda n: "echo $(cat <<EOF\n" + "a\\\n" * n + "EOF\n)",
    lambda n: "sh -c \"p1 " + "\\$'a' " * n + "\"",
    lambda n: "p1 " + "$'a\\0b'" * n,
], ids=["joins", "backslashes", "ticks", "open", "escaped", "inside", "sh", "nul"])
def test_long_texts_are_read_in_time_that_grows_with_their_length(make):
    size = 8_000
    assert len(make(size * 8)) >= 60_000
    assert_linear(lambda line: (unwrapped(line, "/w"), data_heredocs(line)), make, size)
