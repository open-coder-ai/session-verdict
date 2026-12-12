"""Review R8d: the command-count off-by-one (SV-16), a transcript that grows while drained (SV-11), the timing helper (SV-14)."""
import io

import pytest
import test_review_r4s as r4s

from session_verdict import records
from session_verdict.shell import parse


@pytest.mark.parametrize(("count", "unparsed"), [(49_999, False), (50_000, False), (50_001, True)])
def test_at_most_fifty_thousand_commands_are_parsed(count, unparsed):
    found = parse(";".join(["true"] * count), "/repo")
    assert (len(found) == 1 and found[0].unparsed) is unparsed
    assert unparsed or len(found) == count


class Growing(io.RawIOBase):
    """A file that never ends and holds no newline: what a file growing under a reader looks like."""

    def __init__(self, chunks):
        self.chunks = chunks

    def readline(self, size=-1):
        if self.chunks == 0:
            raise AssertionError("read past every limit")
        self.chunks -= 1
        return b"x" * (size if size > 0 else 10)


def test_a_file_that_grows_while_a_long_line_is_drained_is_stopped_at_the_cap(monkeypatch):
    monkeypatch.setattr(records, "MAX_FILE_BYTES", 10_000)
    monkeypatch.setattr(records, "MAX_LINE_BYTES", 100)
    monkeypatch.setattr(records, "_DRAIN", 1000)
    with pytest.raises(records.Refused):
        records._read(Growing(1_000_000), 10)


def test_the_reader_reports_a_file_that_outgrew_its_cap_as_refused(tmp_path, monkeypatch):
    path = tmp_path / "t.jsonl"
    path.write_bytes(b'{"a": 1}\n' + b"y" * 5000)
    monkeypatch.setattr(records, "MAX_FILE_BYTES", 4000)
    monkeypatch.setattr(records, "MAX_LINE_BYTES", 100)

    real = records.open_regular

    def lying(p, root, cap):
        return real(p, root, 10_000)

    monkeypatch.setattr(records, "open_regular", lying)
    result = records.read_jsonl(path)
    assert result.refused and "grew" in result.refused and result.records == []


def test_a_file_exactly_at_the_cap_is_read_whole(tmp_path, monkeypatch):
    line = b'{"a": 1}\n'
    path = tmp_path / "t.jsonl"
    path.write_bytes(line * 100)
    monkeypatch.setattr(records, "MAX_FILE_BYTES", len(line) * 100)
    result = records.read_jsonl(path)
    assert result.refused is None and len(result.records) == 100


def _exits(pattern, text):  # module level so a spawned child can pickle it (Windows starts children with spawn)
    raise SystemExit(7)


def test_the_timing_helper_does_not_call_a_worker_that_exited_nonzero_a_finish(monkeypatch):
    monkeypatch.setattr(r4s, "_sub", _exits)
    assert r4s._finishes("a", "b", 5.0) is False


def test_the_timing_helper_still_passes_a_worker_that_returns():
    assert r4s._finishes("a", "b", 5.0) is True
