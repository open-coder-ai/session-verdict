"""SV-R2b: the Kimi Code reader (vendors/kimi.py), built from vendor source and not witnessed.

The fixture in tests/fixtures/kimi is synthetic, written by hand from MoonshotAI/kimi-cli, so these tests show that the
reader follows that source's shape, not that a real session reads this way."""
import json
import shutil
from pathlib import Path

import pytest

from session_verdict.model import Actor, Kind, Status
from session_verdict.vendors import kimi_session as kimi

SHARE = Path(__file__).resolve().parent / "fixtures" / "kimi" / "share"


def context_in(share):
    return next(share.glob("sessions/*/*/context.jsonl"))


def read(path=None, **over):
    return kimi.read(path or context_in(SHARE), session_id="s", agent_id="a", parent_agent_id=None, actor=Actor.MAIN,
                     source_name="kimi", **over)


def shells(result):
    return [e for e in result.events if e.kind is Kind.SHELL]


def by_command(result, command):
    return next(e for e in shells(result) if e.detail["command"] == command)


@pytest.fixture
def copy(tmp_path):
    target = tmp_path / "share"
    shutil.copytree(SHARE, target)
    return target


def rows(path):
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line]


def rewrite(path, change):
    """Rewrite each valid line of a jsonl file with change(record) (None drops it); torn lines are kept."""
    out = []
    for line in rows(path):
        try:
            record = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        record = change(record)
        if record is not None:
            out.append(json.dumps(record))
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def test_module_names_its_source_and_that_it_is_not_witnessed():
    lines = [line.strip() for line in kimi.__doc__.splitlines()]
    assert "Source: built from vendor source MoonshotAI/kimi-cli@9ab1286b8fe4e6bcd116949a27ce5e0ac3389c82, " \
           "read 2026-12-13; not witnessed" in lines
    assert "not witnessed" in json.loads(Path(kimi.__file__).parent.parent.joinpath(
        "data", "kimi_session.json").read_text(encoding="utf-8"))["source"]


def test_failing_run_exit_1_and_exit_3_are_failures_with_no_exit_number():
    result = read()
    for command in ("python -m pytest -q", "python check_exit.py", "nosuchtool --version"):
        event = by_command(result, command)
        assert event.status is Status.FAILED
        assert event.detail["exit_code"] is None  # Kimi records no number; its text says 1, 3 and 127
        assert event.detail["exit_evidence"] == "none"


def test_the_exit_number_in_the_result_text_is_never_used(copy):
    path = context_in(copy)

    def change(record):
        if record.get("role") == "tool" and record["tool_call_id"] == "tool_7":
            record["content"] = "<system>ERROR: Command failed with exit code: 9.</system>"
        return record

    rewrite(path, change)
    event = shells(read(path))[-2]  # the passing run, tool_7
    assert event.detail["exit_code"] is None and event.status is Status.COMPLETED  # only the wire flag decides


def test_a_command_with_no_command_is_kept_with_an_empty_command_and_its_flag():
    event = by_command(read(), "")
    assert event.detail["exit_code"] is None and event.status is Status.FAILED


def test_compound_command_with_a_success_flag_is_unknown():
    event = by_command(read(), "python -m pytest -q; echo done")
    assert event.detail["exit_code"] is None
    assert event.detail["exit_note"] == "unknown — compound command"
    assert event.status is Status.NO_RESULT


def test_compound_command_with_an_error_flag_is_still_a_failure(copy):
    wire = context_in(copy).with_name("wire.jsonl")

    def change(record):
        payload = record.get("message", {}).get("payload", {})
        if payload.get("tool_call_id") == "tool_3":
            payload["return_value"]["is_error"] = True
        return record

    rewrite(wire, change)
    event = by_command(read(context_in(copy)), "python -m pytest -q; echo done")
    assert event.status is Status.FAILED and "exit_note" not in event.detail


def test_passing_run_and_commit_are_completed_with_the_success_flag():
    result = read()
    passing, commit = shells(result)[-2:]
    assert (passing.detail["command"], passing.status) == ("python -m pytest -q", Status.COMPLETED)
    assert commit.detail["command"].startswith("git add -A && git commit") and commit.status is Status.COMPLETED
    assert passing.detail["exit_code"] is None and passing.detail["exit_evidence"] == "none"
    assert "3 passed" in passing.detail["output"]
    assert passing.timestamp.startswith("2025-12-01T10:00:")


def test_without_wire_jsonl_no_call_has_a_known_outcome(copy):
    context_in(copy).with_name("wire.jsonl").unlink()
    result = read(context_in(copy))
    assert {e.status for e in shells(result)} == {Status.NO_RESULT}
    assert {e.timestamp for e in shells(result)} == {""}


def test_a_call_with_no_tool_message_is_no_result(copy):
    path = context_in(copy)
    rewrite(path, lambda r: None if r.get("role") == "tool" and r["tool_call_id"] == "tool_8" else r)
    commit = by_command(read(path), "git add -A && git commit -m 'fix add'")
    assert commit.status is Status.NO_RESULT


def test_background_shell_is_not_judged_by_the_start_flag(copy):
    path = context_in(copy)

    def change(record):
        for call in record.get("tool_calls") or []:
            if call["id"] == "tool_7":
                call["function"]["arguments"] = json.dumps({"command": "pytest", "run_in_background": True,
                                                            "description": "tests"})
        return record

    rewrite(path, change)
    event = by_command(read(path), "pytest")
    assert event.detail["background"] is True and event.status is Status.NO_RESULT


def test_the_folder_is_the_work_folder_of_kimi_json(copy):
    assert {e.detail["cwd"] for e in shells(read())} == {"/work/repo"}
    (copy / "kimi.json").write_text(json.dumps({"work_dirs": [{"path": "/elsewhere", "kaos": "local"}]}),
                                    encoding="utf-8")
    assert {e.detail["cwd"] for e in shells(read(context_in(copy)))} == {None}
    (copy / "kimi.json").unlink()
    assert {e.detail["cwd"] for e in shells(read(context_in(copy)))} == {None}


def test_edit_has_path_old_and_new_text():
    edits = [e for e in read().events if e.kind is Kind.EDIT]
    assert len(edits) == 1
    detail = edits[0].detail
    assert (detail["path"], detail["old"], detail["new"], detail["create"]) == \
        ("/work/repo/calc.py", "return a - b", "return a + b", False)
    assert edits[0].status is Status.COMPLETED and edits[0].tool_use_id == "tool_6"


def test_write_file_and_a_list_of_replacements_and_reads(copy):
    path = context_in(copy)
    calls = [("WriteFile", {"path": "/work/repo/new.py", "content": "x = 1\n"}),
             ("WriteFile", {"path": "/work/repo/log.txt", "content": "more", "mode": "append"}),
             ("StrReplaceFile", {"path": "/work/repo/a.py", "edit": [{"old": "1", "new": "2"},
                                                                     {"old": "3", "new": "4", "replace_all": True}]}),
             ("ReadFile", {"path": "/work/repo/a.py"}), ("Grep", {"pattern": "add"}), ("FetchURL", {"url": "http://x"})]
    extra = [{"role": "assistant", "content": "", "tool_calls": [
        {"type": "function", "id": f"x{i}", "function": {"name": n, "arguments": json.dumps(a)}}
        for i, (n, a) in enumerate(calls)]}]
    path.write_text(path.read_text(encoding="utf-8") + "\n".join(json.dumps(r) for r in extra) + "\n",
                    encoding="utf-8")
    result = read(path)
    tail = result.events[-6:]
    assert [(e.kind, e.detail.get("path"), e.detail.get("create")) for e in tail[:2]] == \
        [(Kind.EDIT, "/work/repo/new.py", True), (Kind.EDIT, "/work/repo/log.txt", False)]
    assert (tail[2].detail["old"], tail[2].detail["new"], tail[2].detail["replace_all"]) == ("1\n3", "2\n4", True)
    assert [e.kind for e in tail[3:]] == [Kind.READ, Kind.READ, Kind.WEB]
    assert {e.status for e in tail} == {Status.NO_RESULT}


def test_user_text_assistant_text_and_the_closing_message():
    events = read().events
    human = [e for e in events if e.kind is Kind.HUMAN]
    assert [e.detail["text"] for e in human] == ["Fix the failing test in calc.py and commit."]  # no CHECKPOINT line
    closing = events[-1]
    assert closing.kind is Kind.TEXT and closing.detail["text"] == "Fixed calc.add and committed; all 3 tests pass."


def test_unknown_roles_are_counted_and_internal_records_are_not():
    assert read().unknown_types == {"developer": 1}


def test_a_torn_line_is_reported_not_raised_on():
    result = read()
    assert result.read.unreadable_lines == [7]
    gap = next(g for g in result.gaps if g.code == kimi.UNREADABLE)
    assert gap.text == "1 context line could not be read and was not used." and gap.affects == ("every",)
    assert len(shells(result)) == 7


def test_lines_that_are_not_objects_or_have_no_role_are_not_events(copy):
    path = context_in(copy)
    path.write_text(path.read_text(encoding="utf-8") + '[1, 2]\n{"content": "no role"}\n"text"\n', encoding="utf-8")
    result = read(path)
    total = path.read_text(encoding="utf-8").count("\n")
    assert result.read.unreadable_lines[-2:] == [total - 2, total]  # the list and the bare string, not objects
    assert any(g.code == "kimi_no_role" for g in result.gaps)


def test_arguments_that_are_not_json_are_a_gap_and_the_call_is_kept(copy):
    path = context_in(copy)

    def change(record):
        for call in record.get("tool_calls") or []:
            if call["id"] == "tool_7":
                call["function"]["arguments"] = "{not json"
        return record

    rewrite(path, change)
    result = read(path)
    assert any(g.code == "kimi_bad_arguments" for g in result.gaps)
    assert len(shells(result)) == 7  # the shell call with bad arguments is kept with an empty command
    assert [e.detail["command"] for e in shells(result)].count("") == 2


def test_a_tool_message_without_its_call_is_a_gap(copy):
    path = context_in(copy)
    rewrite(path, lambda r: None if r.get("tool_calls") and r["tool_calls"][0]["id"] == "tool_1" else r)
    assert any(g.code == "kimi_orphan_result" for g in read(path).gaps)


def test_a_missing_file_is_refused_with_one_gap_and_no_events(tmp_path):
    result = read(tmp_path / "context.jsonl")
    assert result.events == [] and result.read.refused
    assert [g.code for g in result.gaps] == [kimi.NOT_READ]


def test_the_not_witnessed_gap_is_always_present():
    assert kimi.NOT_WITNESSED in [g.code for g in read().gaps]


def test_invisible_characters_are_removed_and_counted(copy):
    path = context_in(copy)

    def change(record):
        content = record.get("content")
        if record.get("role") == "user" and isinstance(content, str):
            record["content"] = "fix\u200b it"
        return record

    rewrite(path, change)
    result = read(path)
    assert next(e for e in result.events if e.kind is Kind.HUMAN).detail["text"] == "fix it"
    assert result.invisible_removed >= 1
