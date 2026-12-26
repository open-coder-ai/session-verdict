"""Known kinds of session-log entries: bookkeeping is passed by silently, a second copy of other entries is noted once,
and a kind that may hold content or name another log stays named as new."""
import json
import pathlib

import pytest
from builders import SessionWriter

from session_verdict import claude_code, lineage
from session_verdict.model import Actor, Kind

DATA = pathlib.Path(claude_code.__file__).with_name("data")
SID = "0a1b2c3d-0000-4000-8000-00000000000b"
CWD = "/work/repo"


def read_main(w):
    path = w.finish()
    return claude_code.read_file(path, session_id=SID, agent_id="main", parent_agent_id=None, actor=Actor.MAIN,
                                 source_name=f"{SID}.jsonl", session_dir=path.with_suffix(""))


BOOKKEEPING = ["agent-name", "custom-title", "mode"]
COPIES = json.loads((DATA / "copy_types.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("kind", BOOKKEEPING)
def test_bookkeeping_kind_is_known_and_silent(tmp_path, kind):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.raw({"type": kind, "sessionId": SID})
    ev = read_main(w)
    assert ev.unknown_types == {} and ev.copies == {} and ev.gaps == []
    assert [e.kind for e in ev.events] == [Kind.HUMAN]


@pytest.mark.parametrize("kind", COPIES)
def test_second_copy_kind_is_known_and_noted_once_per_file(tmp_path, kind):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.raw({"type": kind, "sessionId": SID})
    w.raw({"type": kind, "sessionId": SID})
    ev = read_main(w)
    assert ev.unknown_types == {} and ev.copies == {kind: 2}
    assert [g.code for g in ev.gaps] == ["copies_not_read"]
    assert "new to this check" not in ev.gaps[0].text


@pytest.mark.parametrize("kind", ["frame-link", "call-started", "data-flow-records", "relocated", "bridge-session"])
def test_kind_not_known_stays_named_as_new(tmp_path, kind):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    w.raw({"type": kind, "sessionId": SID})
    ev = read_main(w)
    assert ev.unknown_types == {kind: 1} and ev.copies == {}


def test_copies_are_one_note_for_the_whole_session():
    one = lineage._gap("copies_not_read", "a copy")
    files = [_file_with(one), _file_with(one)]
    summary = lineage._summary("copies_not_read", files)
    assert summary.code == "copies_not_read"
    assert "new to this check" not in summary.text
    assert summary.text.count("copies") == 1 and "2 files" in summary.text


def _file_with(gap):
    return lineage._File("main", None, Actor.MAIN, "x.jsonl", True, True, "", None, None, [gap])
