"""Tests for reading JSONL transcripts safely."""

import hashlib
import json

from builders import SessionWriter

from session_verdict.records import read_jsonl


def test_half_written_last_line_is_held(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\n{"b": ')
    r = read_jsonl(p)
    assert [x.data for x in r.records] == [{"a": 1}] and r.held_last_line and r.unreadable_lines == []


def test_bad_middle_line_and_non_utf8_are_counted(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'\xef\xbb\xbf{"a": 1}\nnot json\n{"c": "\xff"}\n')
    r = read_jsonl(p)
    assert len(r.records) == 2 and r.unreadable_lines == [2]


def test_bom_stripped_and_bad_bytes_replaced(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'\xef\xbb\xbf{"a": 1}\n{"c": "\xff"}\n')
    r = read_jsonl(p)
    assert [x.data for x in r.records] == [{"a": 1}, {"c": "\ufffd"}]
    assert [x.line for x in r.records] == [1, 2] and not r.held_last_line


def test_sha256_is_over_the_bytes_read(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\n{"b": ')
    assert read_jsonl(p).sha256 == hashlib.sha256(b'{"a": 1}\n{"b": ').hexdigest()


def test_complete_last_line_without_newline_is_kept(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\n{"b": 2}')
    r = read_jsonl(p)
    assert [x.data for x in r.records] == [{"a": 1}, {"b": 2}] and not r.held_last_line


def test_blank_lines_skipped_and_non_objects_counted(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\n\n[1, 2]\n"text"\n{"b": 2}\n')
    r = read_jsonl(p)
    assert [x.line for x in r.records] == [1, 5] and r.unreadable_lines == [3, 4]


def test_line_separator_inside_a_string_does_not_split(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes('{"a": "x\u2028y\u0085z"}\n'.encode("utf-8"))
    r = read_jsonl(p)
    assert len(r.records) == 1 and r.unreadable_lines == []


def test_builder_files_are_all_readable(tmp_path):
    w = SessionWriter(tmp_path / "cfg", "/work/repo", "0a1b2c3d-0000-4000-8000-000000000001")
    w.human("make the tests pass")
    w.bash("python3 -m pytest -q", "3 passed")
    w.bash("python3 -m pytest -q", "1 failed", exit_code=1)
    w.bash("python3 -m pytest -q", "".join(f"{i}\n" for i in range(9000)), persisted=True)
    started = w.bash("sleep 1; make test", "", background=True)
    w.background_done(started)
    w.edit("/work/repo/a.py", "x = 1\n", "x = 2\n")
    w.write("/work/repo/b.py", "y = 1\n")
    sub = w.spawn_subagent("Run the suite", "run the tests and report")
    sub.bash("python3 -m pytest -q", "3 passed")
    sub.handback("all 3 tests pass")
    sub.finish()
    w.child_session("fix the docs", "session_child0001")
    w.child_report("session_child0001", "docs fixed")
    w.compact("the user asked for passing tests")
    w.say("Done: all tests pass.")
    main = w.finish()
    files = [main, *sorted((main.parent / main.stem / "subagents").glob("agent-*.jsonl"))]
    assert len(files) == 2
    for f in files:
        r = read_jsonl(f)
        assert r.records and r.unreadable_lines == [] and not r.held_last_line
    data = [x.data for x in read_jsonl(main).records]
    assert {d["version"] for d in data if "version" in d} == {"2.1.337"}
    assert data[0]["timestamp"].startswith("2026-12-02T09:00:00")
    uuids = [d["uuid"] for d in data if "uuid" in d]
    assert len(uuids) == len(set(uuids))


def test_builder_is_deterministic(tmp_path):
    def build(root):
        w = SessionWriter(root, "/work/repo", "0a1b2c3d-0000-4000-8000-000000000002")
        w.human("go")
        sub = w.spawn_subagent("d", "p")
        sub.say("ok")
        sub.finish()
        return w.finish().read_bytes()

    assert build(tmp_path / "one") == build(tmp_path / "two")


def test_builder_half_written_tail_is_held(tmp_path):
    w = SessionWriter(tmp_path / "cfg", "/work/repo", "0a1b2c3d-0000-4000-8000-000000000003")
    w.human("go")
    w.say("working")
    r = read_jsonl(w.finish(half_written_tail='{"type":"assistant","mess'))
    assert len(r.records) == 2 and r.held_last_line and r.unreadable_lines == []


def test_builder_bash_shapes(tmp_path):
    w = SessionWriter(tmp_path / "cfg", "/work/repo", "0a1b2c3d-0000-4000-8000-000000000004")
    ok = w.bash("true", "fine")
    bad = w.bash("false", "boom", exit_code=3)
    data = [x.data for x in read_jsonl(w.finish()).records]
    results = {
        b["tool_use_id"]: (b, d.get("toolUseResult"))
        for d in data if d["type"] == "user"
        for b in d["message"]["content"] if b["type"] == "tool_result"
    }
    assert results[ok][0]["is_error"] is False and results[ok][0]["content"] == "fine"
    assert results[ok][1]["stdout"] == "fine"
    assert results[bad][0]["is_error"] is True and results[bad][0]["content"] == "Exit code 3\nboom"
    assert results[bad][1] == "Error: Exit code 3\nboom"
    calls = [d for d in data if d["type"] == "assistant"]
    assert all(len(d["message"]["content"]) == 1 for d in calls)
    assert json.dumps(data).count('"parentUuid": null') == 1


def _notices(data):
    """Notification and peer-report records: (record type, origin, turnOrigin, text)."""
    found = []
    for d in data:
        if d["type"] == "attachment" and d["attachment"]["type"] == "queued_command":
            found.append(("attachment", d["attachment"]["origin"], None, d["attachment"]["prompt"]))
        elif d["type"] == "user" and d.get("origin", {}).get("kind") in ("task-notification", "peer"):
            found.append(("user", d["origin"], d["turnOrigin"], d["message"]["content"]))
    return found


def test_builder_notification_and_peer_forms_round_trip(tmp_path):
    w = SessionWriter(tmp_path / "cfg", "/work/repo", "0a1b2c3d-0000-4000-8000-000000000005")
    run_a = w.bash("make test", "", background=True)
    run_b = w.bash("make lint", "", exit_code=2, background=True)
    w.background_done(run_a)
    w.background_done(run_b, as_user_record=True)
    for user_form in (False, True):
        sub = w.spawn_subagent("Run", "run the tests")
        sub.handback(f"report {user_form}", as_user_record=user_form)
        sub.finish()
        bg = w.spawn_subagent("Look", "read the docs", background=True)
        bg.say(f"bg report {user_form}")
        bg.finish(as_user_record=user_form)
    found = _notices([x.data for x in read_jsonl(w.finish()).records])
    kinds = [(form, origin["kind"], turn) for form, origin, turn, _ in found]
    assert kinds == [
        ("attachment", "task-notification", None),
        ("user", "task-notification", "task_notification"),
        ("attachment", "peer", None),
        ("attachment", "task-notification", None),
        ("user", "peer", "peer"),
        ("user", "task-notification", "task_notification"),
    ]
    texts = [text for *_, text in found]
    assert f"<tool-use-id>{run_a}</tool-use-id>" in texts[0] and "(exit code 0)" in texts[0]
    assert f"<tool-use-id>{run_b}</tool-use-id>" in texts[1] and "(exit code 2)" in texts[1]
    assert texts[1].startswith("<task-notification>") and texts[5].startswith("<task-notification>")
    assert "<result>bg report False</result>" in texts[3] and "<result>bg report True</result>" in texts[5]
    assert "report False" in texts[2] and "report True" in texts[4]
    assert texts[4].startswith("Another Claude session sent a message:\n<agent-message from=")
    peer = found[4][1]
    assert peer["handback"] is True and peer["handbackReportText"] == "report True" and peer["from"]
