"""Review R8i: an open construct fails closed only at a command position; a command word split by a backslash-newline is read."""
import time

import pytest

from session_verdict.text import redact

BODY = "".join(f"ordinary line {i} of notes\n" for i in range(5000))


@pytest.mark.parametrize("head", ["Please don't use curl here, it's slow\n", "the curl command's output\n",
                                  "we use curl and it's `fine\n", "curl is slow and I don't like it's \"output\"\n"])
def test_prose_with_a_command_word_and_a_stray_quote_keeps_its_text(head):
    assert redact(head + BODY) == head + BODY


@pytest.mark.parametrize("head", ["curl 'a b\n", "$ curl \"a b\n", "sudo curl 'a\n", "x; curl 'a\n", "echo $(curl 'a\n",
                                  "env A=1 curl 'a\n", "timeout 5 curl 'a\n", "`curl 'a\n", "> curl 'a\n"])
def test_an_open_quote_after_a_command_position_still_fails_closed(head):
    out = redact(head + BODY)
    assert "ordinary line 4999" not in out and "[REDACTED" in out


@pytest.mark.parametrize("text", ["cu\\\nrl -u u:SECRETPW https://x\n", "c\\\r\nurl -u u:SECRETPW https://x\n",
                                  "curl -u u:SECRETPW https://x\n", "x\ncur\\\nl --user u:SECRETPW https://x\n"])
def test_a_command_word_split_by_a_backslash_newline_is_read_and_kept_as_written(text):
    out = redact(text)
    assert "SECRETPW" not in out and out.replace("[REDACTED]", "u:SECRETPW") == text


def test_split_command_words_leave_no_stray_marks_beside_other_text():
    text = "a cu\\\nrl -u u:S1 x; wge\\\nt -u v:S2 y\n"
    out = redact(text)
    assert "S1" not in out and "S2" not in out
    assert out.replace("[REDACTED]", "?") == "a cu\\\nrl -u ? x; wge\\\nt -u ? y\n"


@pytest.mark.parametrize("shape", ["Don't use curl, it's slow\n", "cu\\\nrl -u u:S https://x\n", "$ curl 'a\n"])
def test_four_megabytes_redact_in_bounded_time(shape):
    text = shape * (4_000_000 // len(shape))
    start = time.perf_counter()
    redact(text)
    print("TIMING", repr(shape), round(time.perf_counter() - start, 2))
    assert time.perf_counter() - start < 30


def test_a_cap_below_the_minimal_record_gets_the_minimal_record(monkeypatch):
    import json

    from session_verdict import export
    record = {"record_schema": 1, "events": [{"seq": i} for i in range(10)], "claims": {"final": [], "earlier": [], "reports": {}},
              "judgements": [], "reruns": [], "mismatches": [], "verdict": "done"}
    monkeypatch.setattr(export, "_record", lambda *a: json.loads(json.dumps(record)))
    text, kept, total = export.bounded_record(None, None, None, 10)
    assert (kept, total) == (0, 10) and set(json.loads(text)) == {"record_schema", "verdict", "truncated"}
    assert len(text.encode()) > 10
