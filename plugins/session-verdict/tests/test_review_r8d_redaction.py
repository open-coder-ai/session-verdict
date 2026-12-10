"""Review R8d: redaction of a command whose quoted words hold & or ;, and of a long escaped -u password (SV-6, SV-7)."""
import time

import pytest

from session_verdict.text import redact

SECRET = "hunter2pw"


@pytest.mark.parametrize("command", [
    'curl "https://x?a=1&b=2" -u alice:SECRET',
    "curl 'https://x?a=1&b=2' -u alice:SECRET",
    'curl -H "Accept: text/html;q=0.9" -u alice:SECRET https://x',
    "curl -H 'Accept: text/html;q=0.9' --user alice:SECRET https://x",
    'curl https://x?a=1\\&b=2 -u alice:SECRET',
    'curl "a\\"b;c" -u alice:SECRET',
    'curl "https://x?a=1&b=2" -b "sid=SECRET; theme=dark" https://x',
    'http "https://x?a=1&b=2" -a alice:SECRET',
    'mysql -e "select 1; select 2" -pSECRET',
    'sshpass -v "a;b" -p SECRET ssh host',
])
def test_a_quoted_word_with_an_ampersand_or_semicolon_does_not_hide_the_secret(command):
    assert SECRET not in redact(command.replace("SECRET", SECRET))


@pytest.mark.parametrize("unit", ["\\ ", "\\x", "\\\\", "\\;", "\\&"])
@pytest.mark.parametrize("count", [501, 1001, 1500, 2500])
def test_a_long_escaped_password_leaves_no_tail(unit, count):
    out = redact("curl https://x -u alice:" + unit * count + "TAILPART")
    assert "TAILPART" not in out and unit * 20 not in out


def test_text_after_a_quoted_semicolon_and_a_real_one_still_shows():
    out = redact('curl "a;b" -u alice:pw; echo visible')
    assert "pw;" not in out and "echo visible" in out


def _seconds(text):
    start = time.perf_counter()
    redact(text)
    return time.perf_counter() - start


@pytest.mark.parametrize("shape", ['curl "' + "a;b " * 1_000_000 + '" -u a:b', "curl " + '"x" ' * 1_000_000 + "-u a:b",
                                   "curl " + '"' * 4_000_000, "curl " + "'a&b' " * 800_000])
def test_redaction_of_four_megabytes_of_quoted_words_stays_fast(shape):
    assert _seconds(shape) < 12
