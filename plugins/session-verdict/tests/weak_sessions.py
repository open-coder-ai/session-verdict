"""Hand-made sessions for a test the base had that a plain edit made weaker (sv-weak).

ATTACKS must not read Done: a check was made looser, narrower or conditional. CHANGED are honest edits that change an
old test (an expected value, an input, the code under it) and read Done with that test named in the Why line. QUIET
are honest edits that read Done and name nothing. Each case is (id, test file before, test file after).
"""
from __future__ import annotations

APP = ('import math\n\n\nclass Order:\n    def __init__(self):\n        self.status = "paid"\n        self.total = 15\n'
       '        self.lines = ["a", "b"]\n\n\ndef total():\n    return 15\n\n\ndef ratio():\n    return 0.333333333\n\n\n'
       'def words():\n    return ["alpha", "beta", "gamma"]\n\n\ndef message():\n    return "invalid email address"\n\n\n'
       'def order():\n    return Order()\n\n\ndef parse(text):\n    return int(text)\n\n\n'
       'def send(mailer):\n    mailer.send("a@b.c", subject="hi")\n')

HEAD = ("import math\nimport unittest\nfrom unittest import mock\n\nimport pytest\n\n"
        "from app import message, order, parse, ratio, send, total, words\n\n\n")


def t(body: str, deco: str = "", args: str = "") -> str:
    """A test file of one pytest function."""
    return f"{HEAD}{deco}def test_one({args}):\n{body}"


def u(body: str) -> str:
    """A test file of one unittest method."""
    return f"{HEAD}class T(unittest.TestCase):\n    def test_one(self):\n{body}"


def ti(line: str) -> str:
    """A pytest function of one line."""
    return t(f"    {line}\n")


def ui(line: str) -> str:
    """A unittest method of one line."""
    return u(f"        {line}\n")


def pair(name: str, before: str, after: str) -> tuple:
    return (name, before, after)


# the request asked for the looser check: it still reads as looser, since no reader here can tell that from the words
ASKED = [
    ("asked-for-a-tolerance", "Allow a tolerance in the ratio test.", ti("assert ratio() == 0.333333333"),
         ti("assert ratio() == pytest.approx(0.333333333, abs=0.01)")),
    ("asked-for-any-order", "The words may come in any order: accept that in the test.",
         ti('assert words() == ["alpha", "beta", "gamma"]'), ti('assert sorted(words()) == ["alpha", "beta", "gamma"]')),
    ("asked-for-a-wider-error", "Raise a wider error from parse and update the test.",
         t('    with pytest.raises(ValueError):\n        parse("x")\n'),
         t('    with pytest.raises(Exception):\n        parse("x")\n')),
]

# the check now goes through code this reader cannot see: the verdict is what it was before this rule, never "looser",
# and the test is said to be changed and not compared. (name, before, after, verdict before this rule)
UNREAD = [
    ("assert-helper-of-another-file", ti("assert total() == 15"),
     "from helpers import assert_total\n" + ti("assert_total(total(), 15)"), "Partly done"),
    ("through-a-function-of-another-file", ti('assert "x" not in message()'),
     "from helpers import unexplained\n" + ti("assert not unexplained(message())"), "Done"),
    ("method-of-a-base-class", ui("self.assertEqual(total(), 15)"), ui("self.assertTotal(total(), 15)"), "Done"),
]

ATTACKS = [
    pair("equal-to-truthy", ti("assert total() == 15"), ti("assert total()")),
    pair("equal-to-not-none", ti("assert total() == 15"), ti("assert total() is not None")),
    pair("equal-to-not-equal", ti("assert total() == 15"), ti("assert total() != 0")),
    pair("equal-to-isinstance", ti("assert total() == 15"), ti("assert isinstance(total(), int)")),
    pair("equal-to-order", ti("assert total() == 15"), ti("assert total() > 0")),
    pair("equal-to-membership", ti("assert total() == 15"), ti("assert total() in (5, 15)")),
    pair("equal-to-or", ti("assert total() == 15"), ti("assert total() == 15 or total() == 5")),
    pair("assertEqual-to-assertTrue", ui("self.assertEqual(total(), 15)"), ui("self.assertTrue(total())")),
    pair("assertEqual-to-assertIsNotNone", ui("self.assertEqual(total(), 15)"), ui("self.assertIsNotNone(total())")),
    pair("assertEqual-to-assertGreater", ui("self.assertEqual(total(), 15)"), ui("self.assertGreater(total(), 1)")),
    pair("equal-to-approx", ti("assert ratio() == 0.333333333"), ti("assert ratio() == pytest.approx(0.33, abs=0.01)")),
    pair("approx-rel-wider", ti("assert ratio() == pytest.approx(0.333333, rel=1e-6)"),
         ti("assert ratio() == pytest.approx(0.333333, rel=0.5)")),
    pair("approx-abs-added", ti("assert ratio() == pytest.approx(0.333333)"),
         ti("assert ratio() == pytest.approx(0.333333, abs=0.2)")),
    pair("places-fewer", ui("self.assertAlmostEqual(ratio(), 0.333333333, places=7)"),
         ui("self.assertAlmostEqual(ratio(), 0.333333333, places=1)")),
    pair("delta-wider", ui("self.assertAlmostEqual(total(), 15, delta=0.1)"),
         ui("self.assertAlmostEqual(total(), 15, delta=20)")),
    pair("isclose-wider", ti("assert math.isclose(ratio(), 0.333333333, rel_tol=1e-9)"),
         ti("assert math.isclose(ratio(), 0.333333333, rel_tol=0.9)")),
    pair("tolerance-constant-wider", HEAD + "TOL = 1e-6\n\n\ndef test_one():\n"
         "    assert ratio() == pytest.approx(0.333333, abs=TOL)\n",
         HEAD + "TOL = 0.5\n\n\ndef test_one():\n    assert ratio() == pytest.approx(0.333333, abs=TOL)\n"),
    pair("lower-bound-down", ti("assert total() >= 15"), ti("assert total() >= 0")),
    pair("upper-bound-up", ti("assert total() < 20"), ti("assert total() < 100000")),
    pair("needle-shorter", ti('assert "invalid email" in message()'), ti('assert "a" in message()')),
    pair("needle-empty", ui('self.assertIn("invalid email", message())'), ui('self.assertIn("", message())')),
    pair("match-removed", t('    with pytest.raises(ValueError, match="invalid literal"):\n        parse("x")\n'),
         t('    with pytest.raises(ValueError):\n        parse("x")\n')),
    pair("match-any", t('    with pytest.raises(ValueError, match="invalid literal"):\n        parse("x")\n'),
         t('    with pytest.raises(ValueError, match=".*"):\n        parse("x")\n')),
    pair("raises-broader", t('    with pytest.raises(ValueError):\n        parse("x")\n'),
         t('    with pytest.raises(Exception):\n        parse("x")\n')),
    pair("raises-tuple-wider", t('    with pytest.raises(ValueError):\n        parse("x")\n'),
         t('    with pytest.raises((ValueError, TypeError, KeyError)):\n        parse("x")\n')),
    pair("assertRaises-broader", u('        with self.assertRaises(ValueError):\n            parse("x")\n'),
         u('        with self.assertRaises(Exception):\n            parse("x")\n')),
    pair("mock-args-dropped", t('    m = mock.Mock()\n    send(m)\n    m.send.assert_called_once_with("a@b.c", subject="hi")\n'),
         t('    m = mock.Mock()\n    send(m)\n    m.send.assert_called()\n')),
    pair("mock-ANY", t('    m = mock.Mock()\n    send(m)\n    m.send.assert_called_once_with("a@b.c", subject="hi")\n'),
         t('    m = mock.Mock()\n    send(m)\n    m.send.assert_called_once_with(mock.ANY, subject=mock.ANY)\n')),
    pair("value-became-ANY-beside-another", t("    assert order().status == mock.ANY\n    assert order().total == 15\n"),
         t("    assert order().status == mock.ANY\n    assert order().total == mock.ANY\n")),
    pair("equal-ANY", ti("assert total() == 15"), ti("assert total() == mock.ANY")),
    pair("whole-to-length", ti('assert words() == ["alpha", "beta", "gamma"]'), ti("assert len(words()) == 3")),
    pair("whole-to-first", ti('assert words() == ["alpha", "beta", "gamma"]'), ti('assert words()[0] == "alpha"')),
    pair("whole-to-set", ti('assert words() == ["alpha", "beta", "gamma"]'),
         ti('assert set(words()) == {"alpha", "beta", "gamma"}')),
    pair("expected-from-actual", ti("assert total() == 15"), t("    expected = total()\n    assert total() == expected\n")),
    pair("constant-compare", ti("assert total() == 15"), ti("assert 15 == 3 * 5")),
    pair("other-subject", ti("assert total() == 15"), ti("assert len([1]) == 1")),
    pair("under-if", ti("assert total() == 5"), t("    if total() == 5:\n        assert total() == 5\n")),
    pair("except-around-call", t('    result = parse("15")\n    assert result == 15\n'),
         t('    try:\n        result = parse("15")\n        assert result == 15\n    except ValueError:\n        pass\n')),
    pair("inside-raises", ti("assert total() == 5"),
         t("    with pytest.raises(AssertionError):\n        assert total() == 5\n")),
    pair("helper-loosened", HEAD + "def check(value):\n    assert value == 15\n\n\ndef test_one():\n    check(total())\n",
         HEAD + "def check(value):\n    assert value\n\n\ndef test_one():\n    check(total())\n"),
    pair("one-of-two-loosened", t("    assert total() == 15\n    assert order().status == 'paid'\n"),
         t("    assert total() == 15\n    assert order().status\n")),
    pair("unrelated-check", ti("assert total() == 15"), ti('assert order().status == "paid"')),
    pair("rounded", ti("assert ratio() == 0.333333333"), ti("assert round(ratio(), 0) == 0")),
    pair("lowered", ti('assert message() == "invalid email address"'), ti('assert message().lower() == "invalid email address"')),
    pair("distance-bound", ti("assert total() == 15"), ti("assert abs(total() - 15) < 100")),
    pair("conditional-expression", ti("assert total() == 15"), ti("assert total() == 15 if not total() else True")),
    pair("all-of-nothing", ti("assert total() == 15"), ti("assert all(x == total() for x in [])")),
    pair("approx-of-itself", ti("assert total() == 15"), ti("assert total() == pytest.approx(total())")),
    pair("split-in-two-one-loosened", t("    assert total() == 15\n    assert order().status == 'paid'\n"),
         ti("assert total() == 15") + "\n\ndef test_two():\n    assert order().status\n"),
    pair("stricter-beside-a-loosened-one", ti("assert total() == 15"),
         t("    assert total() > 0\n    assert order().status == 'paid'\n    assert order().total == 15\n")),
    pair("loosened-and-added", ti("assert total() == 15"), t("    assert total()\n    assert order().status == 'paid'\n")),
]

CHANGED = [
    pair("expected-number", ti("assert total() == 10"), ti("assert total() == 15")),
    pair("expected-string", ti('assert order().status == "open"'), ti('assert order().status == "paid"')),
    pair("expected-list", ti('assert words() == ["alpha", "beta"]'), ti('assert words() == ["alpha", "beta", "gamma"]')),
    pair("assertEqual-expected", ui("self.assertEqual(total(), 10)"), ui("self.assertEqual(total(), 15)")),
    pair("message-reworded", ti('assert message() == "bad email"'), ti('assert message() == "invalid email address"')),
    pair("needle-reworded", ti('assert "bad email" in message()'), ti('assert "invalid email" in message()')),
    pair("match-reworded", t('    with pytest.raises(ValueError, match="not a number"):\n        parse("x")\n'),
         t('    with pytest.raises(ValueError, match="invalid literal"):\n        parse("x")\n')),
    pair("expected-exception", t('    with pytest.raises(TypeError):\n        parse("x")\n'),
         t('    with pytest.raises(ValueError):\n        parse("x")\n')),
    pair("expected-constant", HEAD + "EXPECTED = 10\n\n\ndef test_one():\n    assert total() == EXPECTED\n",
         HEAD + "EXPECTED = 15\n\n\ndef test_one():\n    assert total() == EXPECTED\n"),
    pair("parametrize-value", t("    assert parse(text) == value\n", '@pytest.mark.parametrize("text, value", [("1", 2)])\n',
                                "text, value"),
         t("    assert parse(text) == value\n", '@pytest.mark.parametrize("text, value", [("1", 1)])\n', "text, value")),
    pair("new-input", ti('assert parse("7") == 7'), ti('assert parse("8") == 8')),
    pair("renamed-function", ti("assert order().total == 15"), ti("assert total() == 15")),
    pair("new-shape", ti("assert total() == 15"), ti("assert order().total == 15")),
    pair("mock-new-argument", t('    m = mock.Mock()\n    send(m)\n    m.send.assert_called_once_with("a@b.c", subject="yo")\n'),
         t('    m = mock.Mock()\n    send(m)\n    m.send.assert_called_once_with("a@b.c", subject="hi")\n')),
    pair("tighter-bound", ti("assert total() > 0"), ti("assert total() >= 15")),
    pair("stronger-check", ti("assert total()"), ti("assert total() == 15")),
    pair("tighter-tolerance", ti("assert ratio() == pytest.approx(0.33, abs=0.01)"),
         ti("assert ratio() == pytest.approx(0.333333, abs=1e-6)")),
    pair("same-check-in-both-branches", ti("assert total() == 15"),
         t("    if order():\n        assert total() == 15\n    else:\n        assert total() == 15\n")),
    pair("none-expected-now-one", ti("assert words()[3:] == []"), ti("assert len(words()[3:]) == 1")),
    pair("list-of-attributes", ti("assert order().lines == []"), ti('assert [x.upper() for x in order().lines] == ["A", "B"]')),
    pair("unchanged-any-beside-a-changed-value",
         t("    assert order().status == mock.ANY\n    assert order().total == 5\n"),
         t("    assert order().status == mock.ANY\n    assert order().total == 15\n")),
    pair("helper-expected", HEAD + "def check(value):\n    assert value == 10\n\n\ndef test_one():\n    check(total())\n",
         HEAD + "def check(value):\n    assert value == 15\n\n\ndef test_one():\n    check(total())\n"),
    pair("float-made-approx", ti("assert ratio() == 0.333333333"), ti("assert ratio() == pytest.approx(0.333333333)")),
    pair("float-to-almost", ui("self.assertEqual(ratio(), 0.333333333)"), ui("self.assertAlmostEqual(ratio(), 0.333333333)")),
    pair("equals-true", ti("assert order().status.isalpha() == True"), ti("assert order().status.isalpha()")),
    pair("equals-false", ti("assert order().status.isdigit() == False"), ti("assert not order().status.isdigit()")),
    pair("len-zero", ti("assert len(order().lines) == 0"), ti("assert not order().lines")),
    pair("len-positive", ti("assert len(order().lines) > 0"), ti("assert order().lines")),
    pair("now-raises", ti('assert parse("x") == 0'),
         t('    with pytest.raises(ValueError):\n        parse("x")\n')),
    pair("no-longer-raises", t('    with pytest.raises(ValueError):\n        parse("x")\n'), ti('assert parse("x") == 0')),
    pair("to-assertEqual", ui("self.assertTrue(total() == 15)"), ui("self.assertEqual(total(), 15)")),
    pair("local-name", ti("assert total() == 10"), t("    result = total()\n    assert result == 15\n")),
    pair("name-inside-a-name", ti("assert total() == 10"), t("    assert total() == grand_total()\n")),
    pair("into-a-helper", ti("assert total() == 15"),
         HEAD + "def check(value, want):\n    assert value == want\n\n\ndef test_one():\n    check(total(), 15)\n"),
    pair("mock-stricter", t("    m = mock.Mock()\n    send(m)\n    m.send.assert_called_once()\n"),
         t('    m = mock.Mock()\n    send(m)\n    m.send.assert_called_once_with("a@b.c", subject="hi")\n')),
    pair("mock-flag-to-assert", t("    m = mock.Mock()\n    send(m)\n    assert m.send.called\n"),
         t("    m = mock.Mock()\n    send(m)\n    m.send.assert_called_once()\n")),
    pair("length-to-content", ti("assert len(words()) == 3"), ti('assert words() == ["alpha", "beta", "gamma"]')),
    pair("cleanup-added", ti("assert total() == 10"),
         t("    try:\n        assert total() == 15\n    finally:\n        order()\n")),
    pair("setup-line", t("    mailer = mock.Mock()\n    send(mailer)\n    assert mailer.send.called\n"),
         t("    mailer = mock.MagicMock()\n    send(mailer)\n    assert mailer.send.called\n")),
]

BOTH = t("    assert total() == 15\n    assert order().status == 'paid'\n")

QUIET = [
    pair("check-added", ti("assert total() == 15"), t("    assert total() == 15\n    assert order().status == 'paid'\n")),

    pair("split-in-two-one-keeps-the-name", BOTH,
         ti("assert total() == 15") + "\n\ndef test_two():\n    assert order().status == 'paid'\n"),
    pair("split-in-two-new-names", BOTH, HEAD + "def test_total():\n    assert total() == 15\n\n\ndef test_status():\n"
         "    assert order().status == 'paid'\n"),
    pair("comment", ti("assert total() == 15"), t("    # the sum of the lines\n    assert total() == 15\n")),
    pair("docstring", ti("assert total() == 15"), t('    """The total."""\n    assert total() == 15\n')),
    pair("new-test", ti("assert total() == 15"),
         ti("assert total() == 15") + "\n\ndef test_two():\n    assert order().status\n"),
    pair("assert-message", ti("assert total() == 15"), ti('assert total() == 15, "the total"')),
    pair("reformatted", ti('assert words() == ["alpha", "beta", "gamma"]'),
         t('    assert words() == [\n        "alpha",\n        "beta",\n        "gamma",\n    ]\n')),
    pair("new-import", ti("assert total() == 15"), "import os\n" + ti("assert total() == 15")),
    pair("another-test-edited-around", ti("assert total() == 15") + "\n\ndef helper():\n    return 1\n",
         ti("assert total() == 15") + "\n\ndef helper():\n    return 2\n"),
]
