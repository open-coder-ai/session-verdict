"""PR 11 security review S3: lines that are not objects are dropped at once and the unparseable ones are capped."""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from builders import SessionWriter
from htmltext import report_text
from review_c import SID, check_main, repo_with, state
from test_review_c_cant_tell import isolated  # noqa: F401

from session_verdict import records
from session_verdict.records import read_jsonl


def maxrss_to_mib(value, platform=sys.platform):
    """getrusage's ru_maxrss in MiB: it is bytes on macOS and KiB everywhere else."""
    return value / (1024 * 1024) if platform == "darwin" else value / 1024


def test_maxrss_is_converted_to_mib_for_both_units():
    assert maxrss_to_mib(100 * 1024 * 1024, "darwin") == 100
    assert maxrss_to_mib(100 * 1024, "linux") == 100
    assert maxrss_to_mib(304 * 1024, "darwin") < 1  # the macOS reading that failed as "304"
    assert maxrss_to_mib(100 * 1024 * 1024, "darwin") == maxrss_to_mib(100 * 1024, "linux")


def first_line(tmp_path):
    """The first line of the last report."""
    return report_text(state(tmp_path).joinpath("session-verdict-report.html")).splitlines()[0]


def test_lines_that_are_not_objects_are_dropped_and_their_numbers_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(records, "MAX_UNREADABLE", 5)
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\n' + b"[]\n" * 20 + b'{"b": 2}\n')
    read = read_jsonl(p)
    assert [r.data for r in read.records] == [{"a": 1}]
    assert read.unreadable_lines == [2, 3, 4, 5, 6] and read.unreadable_stopped_at == 7


def test_the_default_cap_of_unparseable_lines_comes_from_the_limits_file(tmp_path):
    assert records.MAX_UNREADABLE == records._LIMITS["max_unreadable_lines"]
    p = tmp_path / "s.jsonl"
    p.write_bytes(b"[]\n" * (records.MAX_UNREADABLE + 50))
    read = read_jsonl(p)
    assert len(read.unreadable_lines) == records.MAX_UNREADABLE
    assert read.unreadable_stopped_at == records.MAX_UNREADABLE + 1


def test_fewer_unparseable_lines_than_the_cap_stop_nothing(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\n[]\nnot json\n{"b": 2}\n')
    read = read_jsonl(p)
    assert len(read.records) == 2 and read.unreadable_lines == [2, 3] and read.unreadable_stopped_at is None


@pytest.mark.skipif(os.name == "nt", reason="measures peak memory with the POSIX resource module (no Windows equivalent in the\nstandard library)")
def test_reading_many_short_non_object_lines_stays_small(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes(b"[]\n" * 8_000_000)
    code = textwrap.dedent("""
        import resource, sys
        sys.path.insert(0, sys.argv[2])
        from session_verdict.records import read_jsonl
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        read_jsonl(sys.argv[1])
        print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before)
    """)
    done = subprocess.run([sys.executable, "-I", "-c", code, str(p), str(Path(records.__file__).parent.parent)],
                          capture_output=True, text=True, check=True)
    assert maxrss_to_mib(int(done.stdout)) < 60, done.stdout  # the peak a fork inherits from its parent is left out


def test_an_unparseable_line_cap_before_a_correction_stops_the_verdict(tmp_path, monkeypatch):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", "3 passed in 0.10s")
    w.say("All 3 tests pass.")
    path = w.finish()
    with open(path, "ab") as f:
        f.write(b"[]\n" * 6)
    monkeypatch.setattr(records, "MAX_UNREADABLE", 3)
    assert check_main(repo) == 0
    assert first_line(tmp_path) == "# Session verdict: Can't tell"
    report = " ".join(report_text(state(tmp_path).joinpath("session-verdict-report.html")).split())
    assert "the limit of 3 unreadable lines was reached at line" in report
