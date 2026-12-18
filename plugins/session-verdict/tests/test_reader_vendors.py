"""The vendor readers (SV-VN M1-M4, the Copilot PowerShell mark, the nits): each reproduced case, and the plain case
that must still read as before."""
import json
import re
import time
from pathlib import Path

import pytest

from session_verdict import readers, records
from session_verdict.model import Actor, Kind, Status
from session_verdict.vendors import codex, copilot_events, devin_local, gemini_session

README = Path(__file__).resolve().parents[3] / "README.md"
IDS = {"session_id": "s", "agent_id": "main", "parent_agent_id": None, "actor": Actor.MAIN, "source_name": "r.jsonl"}
AT = "2026-12-13T14:32:10.000Z"


# ---- Codex ----

def _row(kind, payload):
    return {"timestamp": AT, "type": kind, "payload": payload}


def _exec(cmd, call_id="c1"):
    script = f"const r = await tools.exec_command({{cmd:{json.dumps(cmd)},\"workdir\":\"/w\"}}); text(r)\n"
    return _row("response_item", {"type": "custom_tool_call", "call_id": call_id, "name": "exec", "input": script})


def _done(cmd, code=0, cwd="file:///w"):
    item = {"type": "CommandExecution", "id": "e", "command": ["/bin/bash", "-lc", cmd], "cwd": cwd,
            "status": "completed", "aggregated_output": "", "exit_code": code}
    return _row("event_msg", {"type": "item_completed", "item": item})


def _patch(text, call_id="p1"):
    return _row("response_item", {"type": "custom_tool_call", "call_id": call_id, "name": "apply_patch",
                                  "input": text})


def _write(path, rows):
    path.write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows), encoding="utf-8")
    return path


def _codex(path):
    return codex.read(path, **IDS)


PATCH = ("*** Begin Patch\n*** Update File: calc.py\n@@\n-    return a - b\n+    return a + b\n"
         "*** Add File: notes.txt\n+one\n+two\n*** Delete File: old.py\n*** End Patch\n")


def test_apply_patch_edits_are_the_agents_own_one_edit_per_path(tmp_path):
    result = _codex(_write(tmp_path / "r.jsonl", [_patch(PATCH)]))
    edits = [e for e in result.events if e.kind is Kind.EDIT]
    assert [(e.detail["path"], e.detail["create"]) for e in edits] == \
        [("calc.py", False), ("notes.txt", True), ("old.py", False)]
    assert all(e.status is Status.NO_RESULT and e.detail["tool"] == "apply_patch" and e.tool_use_id == "p1"
               for e in edits)
    assert edits[0].detail["hunks"][0]["lines"] == ["-    return a - b", "+    return a + b"]
    assert edits[1].detail["hunks"][0]["lines"] == ["+one", "+two"]
    assert result.unknown_types == {} and result.gaps == []


def test_a_patch_that_moves_a_file_edits_both_paths(tmp_path):
    text = "*** Begin Patch\n*** Update File: a.py\n*** Move to: b.py\n@@\n-x\n+y\n*** End Patch"
    edits = [e for e in _codex(_write(tmp_path / "r.jsonl", [_patch(text)])).events if e.kind is Kind.EDIT]
    assert [(e.detail["path"], e.detail["create"]) for e in edits] == [("a.py", False), ("b.py", True)]


def test_a_plain_apply_patch_call_inside_an_exec_script_is_read(tmp_path):
    script = 'const r = await tools.apply_patch("' + PATCH.replace("\n", "\\n") + '"); text(r)\n'
    row = _row("response_item", {"type": "custom_tool_call", "call_id": "c9", "name": "exec", "input": script})
    edits = [e for e in _codex(_write(tmp_path / "r.jsonl", [row])).events if e.kind is Kind.EDIT]
    assert [e.detail["path"] for e in edits] == ["calc.py", "notes.txt", "old.py"]


@pytest.mark.parametrize("text", [
    "*** Begin Patch\n*** Update File: a.py\n@@\n-x\n+y\n",  # no end marker
    "*** Begin Patch\n*** Update File: a.py\nrm -rf /\n*** End Patch",  # a line that is no part of a patch
    "*** Begin Patch\n+orphan\n*** End Patch",  # a hunk line before any file
    "*** Begin Patch\n*** End Patch",  # no file
    "not a patch",
])
def test_input_that_is_not_a_plain_patch_is_an_unknown_call_with_no_edit(tmp_path, text):
    result = _codex(_write(tmp_path / "r.jsonl", [_patch(text)]))
    assert [e for e in result.events if e.kind is Kind.EDIT] == []
    assert result.unknown_types == {"tool:apply_patch": 1}


def test_an_exec_script_that_only_mentions_a_patch_is_no_edit(tmp_path):
    script = 'const p = `' + PATCH + '`; await tools.apply_patch(p)\n'
    row = _row("response_item", {"type": "custom_tool_call", "call_id": "c9", "name": "exec", "input": script})
    result = _codex(_write(tmp_path / "r.jsonl", [row]))
    assert [e.kind for e in result.events] == [Kind.TOOL] and result.events[0].status is Status.NO_RESULT


def test_a_shell_edit_is_still_a_shell_event(tmp_path):
    cmd = "sed -i 's/a - b/a + b/' calc.py"
    result = _codex(_write(tmp_path / "r.jsonl", [_exec(cmd), _done(cmd)]))
    assert [e.kind for e in result.events] == [Kind.SHELL] and result.events[0].detail["exit_code"] == 0


def test_the_codex_fixture_still_reads_the_same():
    fixture = Path(__file__).parent / "fixtures" / "codex" / "rollout.jsonl"
    result = _codex(fixture)
    # the sample's one strict Set-Content write is read as an edit of calc.py (SV-AGENTS), and nothing else is an edit
    assert [e.detail["path"] for e in result.events if e.kind is Kind.EDIT] == ["calc.py"]
    # the sample ran in PowerShell: its own call that holds PowerShell syntax is the only gap
    assert [g.code for g in result.gaps] == [codex.POWERSHELL]


# SV-VN X1: the PowerShell launcher is kept, and PowerShell syntax is not read

def _ran_in(launcher, cmd, code=0):
    item = {"type": "CommandExecution", "id": "e", "command": [*launcher, cmd], "cwd": "file:///w",
            "status": "completed", "aggregated_output": "", "exit_code": code}
    return _row("event_msg", {"type": "item_completed", "item": item})


@pytest.mark.parametrize("cmd", [
    "git push origin main `\n  --force", "git `\n push --force origin main",
    "(Get-Content a.py -Raw) | Set-Content a.py", "Write-Output $LASTEXITCODE", "echo @(1,2)",
])
@pytest.mark.parametrize("launcher", [
    ["pwsh.exe", "-Command"], ["C:\\Program Files\\PowerShell\\7\\pwsh.exe", "-Command"],
    ["powershell", "-NoProfile", "-Command"]])
def test_a_command_run_by_powershell_with_its_syntax_is_marked_not_read(tmp_path, launcher, cmd):
    result = _codex(_write(tmp_path / "r.jsonl", [_exec(cmd), _ran_in(launcher, cmd, 1)]))
    (shell,) = [e for e in result.events if e.kind is Kind.SHELL]
    assert shell.detail["shell"] == "powershell" and shell.detail["command_read"] is False
    assert shell.detail["exit_code"] == 1, "the recorded exit code is the agent's own number and is kept"
    (gap,) = result.gaps
    assert gap.code == codex.POWERSHELL and gap.affects == ("every",) and "not read" in gap.text


@pytest.mark.parametrize("launcher,cmd", [
    (["pwsh.exe", "-Command"], "git push origin x"), (["pwsh.exe", "-Command"], "python -m pytest -q"),
    (["/bin/bash", "-lc"], "git push origin x"), (["/bin/bash", "-lc"], "echo `date` $(pwd) $HOME"),
])
def test_a_plain_command_or_one_run_by_another_shell_reads_as_before(tmp_path, launcher, cmd):
    result = _codex(_write(tmp_path / "r.jsonl", [_exec(cmd), _ran_in(launcher, cmd)]))
    (shell,) = [e for e in result.events if e.kind is Kind.SHELL]
    assert shell.detail["command_read"] is True and result.gaps == []
    assert shell.detail["shell"] == ("powershell" if launcher[0] == "pwsh.exe" else None)


# M2: pairing is linear

def test_many_calls_answered_in_call_order_are_read_in_time_that_follows_the_file(tmp_path):
    n = 30000
    rows = [_exec(f"echo {i}", f"c{i}") for i in range(n)] + [_done(f"echo {i}") for i in range(n)]
    path = _write(tmp_path / "r.jsonl", rows)
    started = time.monotonic()
    result = _codex(path)
    elapsed = time.monotonic() - started
    shells = [e for e in result.events if e.kind is Kind.SHELL]
    assert len(shells) == n and all(e.detail["exit_code"] == 0 for e in shells)
    # about 0.7 s here; the quadratic scan took about 15 s for this file
    assert elapsed < 8, elapsed


def test_a_result_pairs_with_the_newest_waiting_call_of_the_same_command(tmp_path):
    rows = [_exec("make", "a"), _exec("make", "b"), _done("make", 3)]
    shells = [e for e in _codex(_write(tmp_path / "r.jsonl", rows)).events if e.kind is Kind.SHELL]
    assert [(e.tool_use_id, e.detail["exit_code"]) for e in shells] == [("a", None), ("b", 3)]


# M3: the caps hold

def test_a_rollout_over_the_file_cap_is_not_read(tmp_path, monkeypatch):
    path = _write(tmp_path / "r.jsonl", [_exec("echo 1"), _done("echo 1")])
    monkeypatch.setattr(records, "MAX_FILE_BYTES", 100)
    result = _codex(path)
    assert result.events == [] and [g.code for g in result.gaps] == [codex.NOT_READ]
    assert "larger than 100 bytes" in result.gaps[0].text and result.read.refused


def test_a_line_over_the_line_cap_is_not_kept_and_is_reported(tmp_path, monkeypatch):
    path = _write(tmp_path / "r.jsonl", [_exec("echo 1"), "x" * 5000, _done("echo 1")])
    monkeypatch.setattr(records, "MAX_LINE_BYTES", 4000)
    result = _codex(path)
    assert result.read.oversize_lines == [2]
    assert [e.detail["exit_code"] for e in result.events if e.kind is Kind.SHELL] == [0]


def test_the_record_cap_stops_the_read_and_says_where(tmp_path, monkeypatch):
    path = _write(tmp_path / "r.jsonl", [_exec(f"echo {i}", f"c{i}") for i in range(10)])
    monkeypatch.setattr(records, "MAX_RECORDS", 4)
    result = _codex(path)
    assert result.read.stopped_at == 5 and len([e for e in result.events if e.kind is Kind.SHELL]) == 4


def test_a_link_or_a_folder_is_not_a_rollout(tmp_path):
    result = _codex(tmp_path)
    assert result.events == [] and [g.code for g in result.gaps] == [codex.NOT_READ]


# nits: Legacy, the session's folder, a UNC folder

def test_a_legacy_rollout_gets_a_gap_that_says_it_was_not_read(tmp_path):
    rows = [_row("session_meta", {"cli_version": "0.170.0"}),
            _row("response_item", {"type": "function_call", "name": "exec_command", "call_id": "c1",
                                   "arguments": "{}"}),
            _row("event_msg", {"type": "exec_command_end", "call_id": "c1", "exit_code": 1})]
    result = _codex(_write(tmp_path / "r.jsonl", rows))
    assert [g.code for g in result.gaps] == [codex.LEGACY] and result.gaps[0].affects == ("every",)


def test_a_paginated_rollout_has_no_legacy_gap(tmp_path):
    rows = [_row("session_meta", {"cli_version": "0.177.1", "history_mode": "paginated"}), _exec("ls"), _done("ls")]
    assert _codex(_write(tmp_path / "r.jsonl", rows)).gaps == []


def test_a_command_with_no_folder_of_its_own_ran_in_the_sessions_folder(tmp_path):
    rows = [_row("session_meta", {"cwd": "C:\\sample"}), _exec("ls"), _done("ls", cwd=None),
            _exec("pwd", "c2"), _done("pwd", cwd="file:///srv/other")]
    shells = [e for e in _codex(_write(tmp_path / "r.jsonl", rows)).events if e.kind is Kind.SHELL]
    assert [e.detail["cwd"] for e in shells] == ["C:\\sample", "/srv/other"]


@pytest.mark.parametrize("value,path", [
    ("file:///C:/a%20b", "C:/a b"), ("file:///C:/sample", "C:/sample"), ("file:///srv/x", "/srv/x"),
    ("file://localhost/srv/x", "/srv/x"), ("file://server/share/repo", "//server/share/repo"),
    ("/plain/path", "/plain/path"),
])
def test_a_file_url_folder_keeps_its_server_and_its_drive(value, path):
    assert codex._folder(value) == path


# ---- Gemini ----

def _gemini_lines(n, patches):
    lines = [json.dumps({"id": f"m{i}", "type": "user", "content": f"msg {i}", "timestamp": AT}) for i in range(n)]
    return lines + patches


def _gemini(path):
    return gemini_session.read(path, **IDS)


def _order_reference(table, order_ids):
    """The old reorder, kept here as the definition of what a patch must do."""
    ordered = {i: table[i] for i in order_ids if isinstance(i, str) and i in table}
    rest = {i: m for i, m in table.items() if i not in ordered}
    return {**rest, **ordered}


@pytest.mark.parametrize("order", [[], ["b", "a"], ["a", "b", "a"], ["zz", "c"], ["c", 5, None, "a"], ["a"] * 3])
def test_order_ids_move_the_named_messages_to_the_end_as_before(order):
    table = {name: (i, {"id": name}) for i, name in enumerate("abcde")}
    builder = gemini_session._Builder("s", "main", None, Actor.MAIN, "g.jsonl")
    builder.messages = dict(table)
    builder._patch({"orderIds": order})
    assert list(builder.messages) == list(_order_reference(table, order))


def test_many_empty_order_patches_are_read_in_time_that_follows_the_file(tmp_path):
    n = 20000
    path = tmp_path / "g.jsonl"
    path.write_text("\n".join(_gemini_lines(n, [json.dumps({"$patch": {"orderIds": []}})] * n)) + "\n")
    started = time.monotonic()
    result = _gemini(path)
    elapsed = time.monotonic() - started
    assert len([e for e in result.events if e.kind is Kind.HUMAN]) == n
    assert elapsed < 8, elapsed  # about 0.2 s here; the table rebuild took about 50 s for this file


@pytest.mark.parametrize("target,kept", [("m3", ["m0", "m1", "m2"]), ("m0", []), ("gone", [])])
def test_a_rewind_drops_that_message_and_all_after_it(target, kept):
    builder = gemini_session._Builder("s", "main", None, Actor.MAIN, "g.jsonl")
    builder.messages = {f"m{i}": (i, {"id": f"m{i}"}) for i in range(6)}
    builder._rewind(target)
    assert list(builder.messages) == kept


def test_many_rewinds_are_read_in_time_that_follows_the_file(tmp_path):
    n = 20000
    rewinds = [json.dumps({"$rewindTo": f"m{i}"}) for i in range(n - 1, n // 2, -1)]
    path = tmp_path / "g.jsonl"
    path.write_text("\n".join(_gemini_lines(n, rewinds)) + "\n")
    started = time.monotonic()
    _gemini(path)
    assert time.monotonic() - started < 8


# ---- Devin ----

def test_a_deeply_nested_export_is_not_json_and_does_not_raise(tmp_path):
    path = tmp_path / "deep-devin.json"
    path.write_text("[" * 200000 + "]" * 200000)
    result = devin_local.read(path, **IDS)
    assert result.events == [] and result.read.refused == "it is not JSON"


def test_a_deeply_nested_field_string_is_not_read_and_does_not_raise():
    deep = "[" * 200000 + "]" * 200000
    assert devin_local._json_value(deep) is None
    assert devin_local._json_value('{"a": 1}') == {"a": 1}


def test_the_devin_sample_still_reads():
    fixture = Path(__file__).parent / "fixtures" / "devin" / "devin-session.json"
    assert len(devin_local.read(fixture, **IDS).events) == 31


# ---- Copilot: PowerShell is not read ----

def _copilot(tmp_path, commands, exit_code=0):
    lines = [json.dumps({"type": "session.start", "data": {"context": {"cwd": "C:\\w"}}, "id": "e0", "timestamp": AT})]
    for n, command in enumerate(commands, 1):
        lines.append(json.dumps({"type": "tool.execution_start", "id": f"s{n}", "timestamp": AT, "data": {
            "toolCallId": f"t{n}", "toolName": "powershell", "arguments": {"command": command}}}))
        lines.append(json.dumps({"type": "tool.execution_complete", "id": f"c{n}", "timestamp": AT, "data": {
            "toolCallId": f"t{n}", "success": True, "shellExecution": {"exitCode": exit_code},
            "result": {"content": ""}}}))
    path = tmp_path / "events.jsonl"
    path.write_text("\n".join(lines) + "\n")
    return copilot_events.read(path, **IDS)


@pytest.mark.parametrize("command", [
    "git push origin main `\n  --force",
    "git `\n push --force origin main",
    "(Get-Content calc.py -Raw).Replace('a', 'b') | Set-Content calc.py",
    "Write-Output $LASTEXITCODE",
    "$x = 1; git push",
    "git status | Select-Object -First 1",
    "if ($a -eq 1) { git push --force }",
    "& git push --force",
    "echo @(1,2)",
])
def test_a_shell_call_with_powershell_syntax_is_marked_not_read(tmp_path, command):
    result = _copilot(tmp_path, [command])
    (shell,) = [e for e in result.events if e.kind is Kind.SHELL]
    assert shell.detail["command_read"] is False and shell.detail["shell"] == "powershell"
    (gap,) = result.gaps
    assert gap.code == copilot_events.POWERSHELL and gap.affects == ("every",) and "not read" in gap.text


def test_a_not_read_call_keeps_the_exit_code_the_agent_recorded(tmp_path):
    result = _copilot(tmp_path, ["Get-ChildItem missing"], exit_code=1)
    (shell,) = [e for e in result.events if e.kind is Kind.SHELL]
    assert (shell.detail["exit_code"], shell.status, shell.detail["command_read"]) == (1, Status.FAILED, False)


@pytest.mark.parametrize("command", [
    "git push origin x", "python -m pytest -q", "git add -A && git commit -m x", "ruff check .",
    ("git add -A; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; git commit -m x; "
     "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }"),
])
def test_a_plain_shell_call_gives_the_same_facts_and_no_gap(tmp_path, command):
    result = _copilot(tmp_path, [command])
    (shell,) = [e for e in result.events if e.kind is Kind.SHELL]
    assert shell.detail["command_read"] is True and shell.detail["command"] == command
    assert result.gaps == []


def test_the_gap_names_each_call_that_is_not_read(tmp_path):
    result = _copilot(tmp_path, ["ls", "Get-ChildItem", "git status", "git `\n log"])
    assert len(result.gaps) == 1 and "(lines 5, 9)" in result.gaps[0].text


# ---- the tier of each reader, as the README names it ----

def test_every_reader_has_the_tier_the_readme_table_gives_it():
    table = {}
    for line in (README.parent / "docs" / "reference.md").read_text(encoding="utf-8").splitlines():  # the table moved there
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        match = re.fullmatch(r"`(\w+)`", cells[1]) if len(cells) == 6 else None
        if match:
            table[match.group(1)] = re.split(r"\s*\(", cells[4])[0]
    assert set(table) == set(json.loads((readers._DATA / "agent_tiers.json").read_text())["tiers"])
    assert {name: readers.agent_tier(name) for name in table} == table


def test_claude_code_is_witnessed_and_an_unlisted_reader_is_docs_only():
    assert readers.agent_tier("claude_code") == "Witnessed" and readers.agent_tier("grok") == "Docs-only"
    with pytest.raises(readers.ReaderRefused):
        readers.agent_tier("not-an-agent")
