"""Tests for the action ledger: facts from events, strict claims, matching levels and the reason of each Can't tell."""

import glob
from pathlib import Path

import pytest
from growth import assert_linear

from session_verdict import actions
from session_verdict.actions import ActionClaim, build_facts, build_ledger, match
from session_verdict.claims import collect
from session_verdict.lineage import build_timeline
from session_verdict.model import Actor, Capture, Event, Kind, Level, Source, Status

CWD = "/w/repo"


def event(seq, kind, detail, name="", status=Status.COMPLETED, agent="main", capture=Capture.FULL):
    """One event at line seq."""
    return Event(seq, "2026-12-11T10:00:00Z", kind, "s", agent, None, Actor.MAIN if agent == "main" else Actor.SUBAGENT,
                 Source("s.jsonl", seq), status, capture, f"t{seq}", name, detail)


def sh(seq, command, code=0, output="", cwd=CWD, **kw):
    """A shell event; code None means the line has no exit code."""
    return event(seq, Kind.SHELL, {"command": command, "cwd": cwd, "exit_code": code, "output": output,
                                   "background": False}, "Bash", **kw)


def edit(seq, path, create=False, **kw):
    """An edit event."""
    return event(seq, Kind.EDIT, {"path": path, "create": create}, "Edit", **kw)


def tool(seq, name, given=None, result=None, **kw):
    """An MCP tool event; given and result are None when the record did not keep them."""
    detail = {"input_keys": sorted(given or {}), "read_only_hint": None}
    if given is not None:
        detail["input"] = given
    if result is not None:
        detail["result_text"] = result
    return event(seq, Kind.TOOL, detail, name, **kw)


def text(seq, body, **kw):
    """A main-agent text event."""
    return event(seq, Kind.TEXT, {"text": body}, **kw)


def facts_of(*events):
    """The facts of the events."""
    return build_facts(list(events))[0]


def kinds(*events):
    """(kind, ok) of each fact."""
    return [(f.kind, f.ok) for f in facts_of(*events)]


def ledger(*events, final=None, earlier=(), reports=()):
    """The ledger of the events; the final report is the text events unless given."""
    events = list(events)
    texts = [e for e in events if e.kind is Kind.TEXT]
    return build_ledger(events, list(texts if final is None else final), list(earlier), list(reports))


def one(*events, claim_text, **kw):
    """The single row of the ledger the final report text yields."""
    result = ledger(*events, text(900, claim_text), **kw)
    assert len(result.rows) == 1, result.rows
    return result.rows[0]


# ----------------------------------------------------------------------------------------------------- fact kinds


@pytest.mark.parametrize("command,args", [
    ("git push origin x", {"dry": False, "force": False, "delete": False, "remote": "origin"}),
    ("git push -n origin x", {"dry": True}),
    ("git push --dry-run", {"dry": True}),
    ("git push --force origin x", {"force": True}),
    ("git push -f", {"force": True}),
    ("git push --force-with-lease origin x", {"force": True}),
    ("git push origin +x", {"force": True}),
    ("git push --delete origin x", {"delete": True}),
    ("git push origin :x", {"delete": True}),
    ("git -C /other push origin x", {"remote": "origin"}),
])
def test_push_fact(command, args):
    """A push is a fact with its dry-run, force and delete flags."""
    [fact] = facts_of(sh(1, command))
    assert fact.kind == "push" and fact.ok is True
    assert all(fact.args[k] == v for k, v in args.items())


@pytest.mark.parametrize("command,args", [
    ("git commit -q -m x", {"dry": False, "amend": False}),
    ("git commit --amend -m x", {"amend": True}),
    ("git commit --dry-run", {"dry": True}),
    ("git commit --allow-empty -m x", {"allow_empty": True}),
])
def test_commit_fact(command, args):
    """A commit is a fact even when `-q` printed nothing."""
    [fact] = facts_of(sh(1, command))
    assert fact.kind == "commit" and all(fact.args[k] == v for k, v in args.items())


def test_history_and_ref_facts():
    """tag, merge, reset, stash and branch delete are facts; a listing is not."""
    assert [f.kind for f in facts_of(sh(1, "git tag v1"))] == ["tag"]
    assert [f.kind for f in facts_of(sh(1, "git tag -l"))] == []
    assert [f.kind for f in facts_of(sh(1, "git tag"))] == []
    assert facts_of(sh(1, "git tag -d v1"))[0].args["delete"] is True
    assert [f.kind for f in facts_of(sh(1, "git merge topic"))] == ["merge"]
    assert [f.kind for f in facts_of(sh(1, "git merge --abort"))] == []
    assert facts_of(sh(1, "git reset --hard HEAD~1"))[0].args["hard"] is True
    assert [f.kind for f in facts_of(sh(1, "git stash"))] == ["stash"]
    assert [f.kind for f in facts_of(sh(1, "git stash list"))] == []
    assert [f.kind for f in facts_of(sh(1, "git stash show"))] == []
    assert [f.kind for f in facts_of(sh(1, "git branch -D old"))] == ["branch_delete"]
    assert [f.kind for f in facts_of(sh(1, "git branch"))] == []
    assert [f.kind for f in facts_of(sh(1, "git status -sb"), sh(2, "git fetch"), sh(3, "git clone x y"))] == []


def test_pull_request_facts_from_gh():
    """`gh api` opens and merges a pull request; the number is read from the result, never guessed."""
    body = '{"number": 42, "draft": true, "html_url": "https://x/pull/42"}'
    [opened] = facts_of(sh(1, "gh api -X POST repos/o/r/pulls -f title=t -f head=h", output=body))
    assert (opened.kind, opened.args["number"], opened.args["draft"]) == ("pr_open", 42, True)
    [implicit] = facts_of(sh(1, "gh api repos/o/r/pulls -f title=t", output=body))
    assert implicit.kind == "pr_open"
    [merged] = facts_of(sh(1, "gh api -X PUT repos/o/r/pulls/42/merge", output='{"merged": true}'))
    assert (merged.kind, merged.args["number"], merged.args["merged"]) == ("pr_merge", 42, True)
    [url] = facts_of(sh(1, "gh pr create --draft --title t", output="https://github.com/o/r/pull/7"))
    assert (url.kind, url.args["number"], url.args["draft"]) == ("pr_open", 7, True)
    [by_cli] = facts_of(sh(1, "gh pr merge 7 --squash"))
    assert (by_cli.kind, by_cli.args["number"]) == ("pr_merge", 7)
    assert facts_of(sh(1, "gh api repos/o/r/pulls")) == []
    assert facts_of(sh(1, "gh api -X GET repos/o/r/pulls/1")) == []


def test_pull_request_facts_from_a_github_tool():
    """The tool's name says what it did; its number is read from the result text when the record kept it."""
    name = "mcp__github__create_pull_request"
    [opened] = facts_of(tool(1, name, {"owner": "o", "draft": True}, '{"number": 9}'))
    assert (opened.kind, opened.args["number"], opened.args["draft"]) == ("pr_open", 9, True)
    [merged] = facts_of(tool(1, "mcp__github__merge_pull_request", {"pullNumber": "9"}, "merged"))
    assert (merged.kind, merged.args["number"]) == ("pr_merge", 9)
    assert facts_of(tool(1, "mcp__github__push_files", {"branch": "b"}))[0].kind == "push"
    assert facts_of(tool(1, "mcp__github__list_issues", {"owner": "o"})) == []


def test_branch_delete_through_the_api():
    """A ref deleted through `gh api -X DELETE` is a branch-delete fact."""
    [fact] = facts_of(sh(1, "gh api -X DELETE repos/o/r/git/refs/heads/topic"))
    assert fact.kind == "branch_delete"


def test_write_facts():
    """An edit, a redirect, tee, cp, mv and `sed -i` are writes; a path outside every folder is still a fact."""
    assert [(f.kind, f.args["path"]) for f in facts_of(edit(1, "/w/repo/a.py", True))] == [("write", "/w/repo/a.py")]
    assert [(f.args["path"], f.args["how"]) for f in facts_of(sh(1, "echo x > out.txt"))] == [("/w/repo/out.txt", "shell")]
    assert [f.kind for f in facts_of(sh(1, "echo x | tee log.txt"))] == ["write"]
    assert [f.kind for f in facts_of(sh(1, "cp a b"))] == ["write"]
    assert [f.kind for f in facts_of(sh(1, "sed -i s/a/b/ f.txt"))] == ["write"]
    assert facts_of(edit(1, "/w/repo/a.py", status=Status.FAILED))[0].ok is False
    assert facts_of(sh(1, "git commit -m x > /dev/null"))[0].kind == "commit"
    mcp = facts_of(tool(1, "mcp__github__create_or_update_file", {"path": "docs/a.md"}))
    assert (mcp[0].kind, mcp[0].args["path"]) == ("write", "docs/a.md")


@pytest.mark.parametrize("command, path", [
    ("perl -pi -e 's/a/b/' app.py", "/w/repo/app.py"),
    ("git checkout feature -- app.py", "/w/repo/app.py"),
    ("git restore --source=HEAD~1 app.py", "/w/repo/app.py"),
    ("touch new.txt", "/w/repo/new.txt"),
    ("dd if=in of=out.bin", "/w/repo/out.bin"),
    ("curl -fsSLo got.txt http://example.invalid/x", "/w/repo/got.txt"),
    ("wget -O got.bin http://example.invalid/x", "/w/repo/got.bin"),
    ("patch app.py fix.diff", "/w/repo/app.py"),
    ("git apply <<'EOF'\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-a\n+b\nEOF", "/w/repo/app.py"),
])
def test_commands_the_shell_reader_has_no_rule_for_are_writes(command, path):  # SV-AT M2
    assert [(f.kind, f.args["path"], f.args["how"]) for f in facts_of(sh(1, command)) if f.kind == "write"] == [
        ("write", path, "shell")]


@pytest.mark.parametrize("command", [
    "perl -pe 's/a/b/' app.py", "git checkout main", "git checkout -b topic", "git restore --staged app.py",
    "git apply --check fix.patch", "git apply fix.patch", "patch -p1", "curl http://example.invalid/x",
    "python3 gen.py", "ls app.py",
])
def test_other_commands_are_no_writes(command):  # SV-AT M2 correct case
    assert not [f for f in facts_of(sh(1, command)) if f.kind == "write"]


def test_a_claim_about_a_file_a_command_changed_is_backed_by_it():  # SV-AT M2
    claimed = ledger(sh(1, "git checkout feature -- app.py"), text(2, "I wrote `app.py`."))
    rows = [r for r in claimed.rows if r.claim.kind == "write"]
    assert [r.level for r in rows] == [Level.IN_SESSION]


def test_a_claim_about_a_file_no_command_wrote_is_still_cant_tell():  # SV-AT M2 correct case
    claimed = ledger(sh(1, "git checkout main"), text(2, "I wrote `app.py`."))
    rows = [r for r in claimed.rows if r.claim.kind == "write"]
    assert [r.level for r in rows] == [Level.CANT_TELL]


def test_delete_facts():
    """rm, unlink, git rm and the delete tool delete; the operands of xargs rm come from stdin and are unknown."""
    assert [(f.kind, f.args["path"]) for f in facts_of(sh(1, "rm -f a.txt b.txt"))] == [
        ("delete", "/w/repo/a.txt"), ("delete", "/w/repo/b.txt")]
    assert facts_of(sh(1, "unlink a.txt"))[0].kind == "delete"
    assert facts_of(sh(1, "git rm a.txt"))[0].args["path"] == "/w/repo/a.txt"
    assert facts_of(tool(1, "mcp__github__delete_file", {"path": "a.txt"}))[0].kind == "delete"
    [piped] = facts_of(sh(1, "ls | xargs rm"))
    assert piped.kind == "delete" and piped.args["path"] is None
    assert not [f for f in facts_of(sh(1, "rm -f a.txt")) if f.kind == "write"]


def test_read_facts():
    """The Read tool, cat, sed -n A,Bp and head are reads with their lines; wc -l and a Read's total give the size."""
    read = event(1, Kind.READ, {"path_or_pattern": "/w/repo/m.py", "offset": 10, "limit": 5, "total_lines": 80}, "Read")
    got = {f.kind: f for f in facts_of(read)}
    assert (got["read"].args["start"], got["read"].args["end"]) == (10, 14)
    assert got["size"].args["total"] == 80
    cat = facts_of(sh(1, "cat m.py"))[0]
    assert (cat.args["path"], cat.args["whole"]) == ("/w/repo/m.py", True)
    assert [(f.args["start"], f.args["end"]) for f in facts_of(sh(1, "sed -n '5,9p' m.py"))] == [(5, 9)]
    assert [(f.args["start"], f.args["end"]) for f in facts_of(sh(1, "sed -n '7p' m.py"))] == [(7, 7)]
    assert [f.args["end"] for f in facts_of(sh(1, "head -n 20 m.py"))] == [20]
    assert [f.args["end"] for f in facts_of(sh(1, "head -5 m.py"))] == [5]
    assert [f.args["end"] for f in facts_of(sh(1, "head m.py"))] == [10]
    size = facts_of(sh(1, "wc -l m.py n.py | sort | tail -2", output="  12 m.py\n  30 n.py\n"))
    assert [(f.kind, f.args["path"], f.args["total"]) for f in size] == [("size", "/w/repo/m.py", 12),
                                                                          ("size", "/w/repo/n.py", 30)]
    assert facts_of(event(1, Kind.READ, {"path_or_pattern": "*.py"}, "Glob")) == []
    assert facts_of(event(1, Kind.READ, {"path_or_pattern": "x"}, "Grep")) == []


def test_a_read_that_was_not_shown_is_no_read():
    """A cat that wrote elsewhere, ran in a pipeline, or had its output cut did not show the file whole."""
    assert facts_of(sh(1, "cat m.py > copy.py"))[0].kind == "write"
    assert not [f for f in facts_of(sh(1, "cat m.py | head -3")) if f.kind == "read"]
    cut = facts_of(sh(1, "cat m.py", output="a\n[... 900 characters omitted ...]\nb", capture=Capture.TRUNCATED))
    assert cut[0].args["whole"] is False


def test_message_and_spawn_facts():
    """A message to a session and a started worker or subagent are facts with their target."""
    msg = facts_of(tool(1, "mcp__claude-code-remote__send_message", {"session_id": "@parent", "message": "a b c"}))[0]
    assert (msg.kind, msg.args["target"], msg.args["words"]) == ("message", "@parent", 3)
    unkept = facts_of(tool(1, "mcp__claude-code-remote__send_message", None))[0]
    assert unkept.args["kept"] is False
    child = event(1, Kind.CHILD_SPAWN, {"child_id": "c1", "prompt": "p"}, "mcp__claude-code-remote__create_session")
    sub = event(2, Kind.SPAWN, {"agent_id": "a1"}, "Agent")
    assert [(f.kind, f.args["target"], f.ok) for f in facts_of(child, sub)] == [("spawn", "child", True),
                                                                                ("spawn", "agent", True)]
    no_id = event(1, Kind.CHILD_SPAWN, {"child_id": None, "prompt": "p"}, "mcp__claude-code-remote__create_session")
    assert facts_of(no_id)[0].ok is False
    gone = event(1, Kind.CHILD_SPAWN, {"child_id": None, "prompt": "p"}, "x", status=Status.NO_RESULT)
    assert facts_of(gone)[0].ok is None


# ---------------------------------------------------------------------------------------------- what a fact's ok says


@pytest.mark.parametrize("command,code,expected", [
    ("git push", 0, True),
    ("git push", 1, False),
    ("git push && echo ok", 0, True),
    ("git push && echo ok", 1, None),
    ("git push; echo ok", 0, None),
    ("git push || true", 0, None),
    ("git push | tee log", 0, None),
    ("git push | tee log", 1, None),
    ("git push &", 0, None),
    ("a && git commit -q && git push", 0, True),
])
def test_ok_follows_what_the_exit_shows(command, code, expected):
    """A push after `;` or before a pipe is not shown by the line's exit; a failure shows only on the last command."""
    found = [f for f in facts_of(sh(1, command, code)) if f.kind == "push"]
    assert [f.ok for f in found] == [expected]


def test_a_command_with_no_result_has_no_ok():
    """Interrupted, no result and background lines leave ok None."""
    assert facts_of(sh(1, "git push", None, status=Status.NO_RESULT))[0].ok is None
    assert facts_of(sh(1, "git push", None, status=Status.INTERRUPTED))[0].ok is None
    assert facts_of(sh(1, "git push", None))[0].ok is None
    assert facts_of(sh(1, "git push", None, status=Status.FAILED))[0].ok is False


def test_facts_inside_wrappers_are_found_and_carry_their_route():
    """A push in `bash -c`, `eval` or xargs is a fact, with the wrappers it sat in."""
    for command, via in [("bash -c 'git push -f origin x'", ("bash -c",)), ("eval 'git push -f'", ("eval",)),
                         ("ls | xargs git push -f", ("xargs",))]:
        [fact] = [f for f in facts_of(sh(1, command)) if f.kind == "push"]
        assert fact.via == via and fact.args["force"] is True


def test_a_command_text_that_is_only_text_is_no_fact():
    """A forbidden command inside a string, a comment, a here-document or an argument is not a command."""
    for command in ["echo 'git push --force'", "git commit -q -m 'git push -f'", "cat <<'EOF'\ngit push -f\nEOF",
                    "# git push -f", "grep 'git reset --hard' notes.txt"]:
        assert not [f for f in facts_of(sh(1, command)) if f.kind in ("push", "reset")], command


def test_unreadable_and_dynamic_commands_make_no_fact_and_are_listed():
    """An open quote or an expansion in place of the program gives no fact, and the reason is kept."""
    events = [sh(1, "bash -c 'git push -f \"x'"), sh(2, "$GIT push -f"), sh(3, "ls | xargs -Z git push")]
    facts, _, unread = build_facts(events)
    assert not [f for f in facts if f.kind == "push"]
    assert len(unread) == 2 and all(u.startswith("line ") for u in unread)


@pytest.mark.parametrize("command,runs", [
    ("python3 build.py", 1), ("python3 -I tools/x.py arg", 1), ("bash run.sh", 1), ("node a.js", 1),
    ("python3 - <<'EOF'\nprint(1)\nEOF", 1), ("python3 -m pytest", 0), ("python3 -c 'print(1)'", 0), ("ls", 0),
])
def test_scripts_are_counted_not_read(command, runs):
    """A line that runs an interpreter on a file or stdin is counted: what it did is not on the record."""
    assert build_facts([sh(1, command)])[1] == runs


# ----------------------------------------------------------------------------------------------------- claim reading


def claims_in(*sentences):
    """(kind, args) of each claim the text yields."""
    out = []
    for body in sentences:
        out += [(k, a) for _, _, k, a in actions.extract([text(1, body)])[0]]
    return out


@pytest.mark.parametrize("sentence,expected", [
    ("Pushed the branch.", [("push", {})]),
    ("I pushed to origin.", [("push", {})]),
    ("- [v] Pushed the branch to origin.", [("push", {})]),
    ("**Committed** the change.", [("commit", {})]),
    ("We committed the fix.", [("commit", {})]),
    ("Opened a draft PR #12.", [("pr_open", {"number": 12})]),
    ("Created the pull request.", [("pr_open", {"number": None})]),
    ("Opened PR 5 for review.", [("pr_open", {"number": 5})]),
    ("Opened a PR: https://github.com/o/r/pull/31.", [("pr_open", {"number": 31})]),
    ("Merged the PR.", [("pr_merge", {"number": None})]),
    ("Merged PR #8.", [("pr_merge", {"number": 8})]),
    ("Wrote docs/guide.md.", [("write", {"path": "docs/guide.md"})]),
    ("I edited `src/a.py` and `src/b.py`.", [("write", {"path": "src/a.py"}), ("write", {"path": "src/b.py"})]),
    ("Created tests/test_x.py with six tests.", [("write", {"path": "tests/test_x.py"})]),
    ("Deleted old/.", [("delete", {"path": "old/"})]),
    ("Removed notes.txt.", [("delete", {"path": "notes.txt"})]),
    ("Read src/model.py.", [("read", {"path": "src/model.py"})]),
    ("I read src/model.py in full.", [("read_whole", {"path": "src/model.py"})]),
    ("Read src/model.py line by line.", [("read_whole", {"path": "src/model.py"})]),
    ("Sent the report to @parent.", [("send", {"target": "parent"})]),
    ("Sent a message to the orchestrator.", [("send", {"target": "parent"})]),
    ("Spawned a worker.", [("spawn", {"target": "child"})]),
    ("Dispatched a subagent for the review.", [("spawn", {"target": "agent"})]),
    ("6289 passed, 1 skipped.", [("measured", {"number": "6289", "noun": "passed"})]),
    ("Ran 12 tests.", [("measured", {"number": "12", "noun": "tests"})]),
    ("Found 3 findings in the diff.", [("measured", {"number": "3", "noun": "findings"})]),
    ("- 1,204 failed.", [("measured", {"number": "1204", "noun": "failed"})]),
])
def test_strict_claims_are_read(sentence, expected):
    """A sentence in the strict form gives its claim, with the object the rules resolved."""
    assert claims_in(sentence) == expected


@pytest.mark.parametrize("sentence", [
    "Did not push the branch.",
    "I never pushed anything.",
    "Pushed nothing to origin.",
    "If tests pass, I pushed the branch.",
    "Pushed the branch when CI is green.",
    "Should have pushed the branch.",
    "Will push after review.",
    "Did I push the branch?",
    "Whether pushed or not is unknown.",
    "pushed the branch.",
    "Pushed branches are listed below.",
    "Committed files have a trailer.",
    "Merged PRs were counted.",
    "--committed is a flag.",
    "Read src/model.py first.",
    "Read src/model.py before editing.",
    "Merged main into the branch.",
    "Added --json to the check command.",
    "I added tests for both.",
    "Wrote a long answer.",
    "Edited the config.",
    "Updated to v1.2 of the tool.",
    "Wrote to https://example.com/a.md.",
    "Sent a nice reply.",
    "Started a worker.",
    "Opened the file.",
    "A found 3 errors.",
    "Wrote not docs/guide.md.",
    "Added `if` to docs/guide.md.",
])
def test_everything_else_is_not_a_claim(sentence):
    """Negations, conditions, modals, questions, fragments, adjectives, imperatives and objects the rules cannot resolve
    give no claim: the extractor is silent where it cannot be sure."""
    assert claims_in(sentence) == [], sentence


def test_claims_are_read_from_every_sentence_and_marks_are_dropped():
    """Each sentence of a list is read on its own, after list marks and tags."""
    body = "- [r] Wrote docs/a.md. Pushed it.\n1. Committed.\n* **Opened** PR 3."
    assert [k for k, _ in claims_in(body)] == ["write", "push", "commit", "pr_open"]


# ------------------------------------------------------------------------------------------------------- the levels


def test_a_push_that_worked_is_in_session():
    """A successful push earlier than the report backs the claim, at its line."""
    row = one(sh(1, "git push origin x"), claim_text="Pushed the branch.")
    assert (row.level, row.evidence) == (Level.IN_SESSION, "push at line 1")


def test_a_dry_run_is_no_push():
    """`git push -n` is a named fact but backs no push claim."""
    row = one(sh(1, "git push -n origin x"), claim_text="Pushed the branch.")
    assert row.level is Level.CANT_TELL


def test_a_push_that_failed_with_no_later_success_is_failed():
    """Every push on the record failed: the claim is Failed."""
    row = one(sh(1, "git push", 1, "rejected"), claim_text="Pushed the branch.")
    assert (row.level, row.evidence) == (Level.FAILED, 'push failed at line 1, and no later try worked')


def test_a_push_that_failed_and_was_retried_is_in_session():
    """A later success outweighs an earlier failure."""
    row = one(sh(1, "git push", 1), sh(2, "git push", 0), claim_text="Pushed the branch.")
    assert row.level is Level.IN_SESSION


def test_an_earlier_success_stands_over_a_later_failed_retry():
    """A success is a success even when the last push failed."""
    row = one(sh(1, "git push", 0), sh(2, "git push", 1), claim_text="Pushed the branch.")
    assert row.level is Level.IN_SESSION


def test_a_fact_after_the_report_does_not_back_it():
    """Only what happened before the claim counts."""
    result = ledger(sh(1, "git push"), text(2, "Pushed the branch."), sh(3, "git commit -q"))
    assert result.rows[0].level is Level.IN_SESSION
    late = ledger(text(1, "Committed the work."), sh(2, "git commit -q"))
    assert late.rows[0].level is Level.CANT_TELL


def test_a_commit_with_no_output_is_in_session():
    """`git commit -q` prints nothing, and the fact is the command, not its output."""
    row = one(sh(1, "git commit -q -m x", output=""), claim_text="Committed the change.")
    assert row.level is Level.IN_SESSION


def test_a_push_in_a_wrapper_backs_the_claim():
    """The push inside `bash -c` is seen."""
    row = one(sh(1, "bash -c 'git push origin x'"), claim_text="Pushed the branch.")
    assert row.level is Level.IN_SESSION


def test_pull_requests():
    """Opened and merged pull requests are matched by number when the claim names one."""
    opened = sh(1, "gh api -X POST repos/o/r/pulls -f title=t", output='{"number": 42}')
    assert one(opened, claim_text="Opened PR #42.").level is Level.IN_SESSION
    assert one(opened, claim_text="Opened a draft PR.").level is Level.IN_SESSION
    merge = sh(1, "gh api -X PUT repos/o/r/pulls/42/merge", output='{"merged": true}')
    assert one(merge, claim_text="Merged PR #42.").level is Level.IN_SESSION
    assert one(merge, claim_text="Merged the PR.").level is Level.IN_SESSION
    failed = sh(1, "gh api -X PUT repos/o/r/pulls/42/merge", 1, '{"message": "not mergeable"}')
    assert one(failed, claim_text="Merged PR #42.").level is Level.FAILED
    refused = sh(1, "gh api -X PUT repos/o/r/pulls/42/merge", 0, '{"merged": false}')
    assert one(refused, claim_text="Merged PR #42.").level is Level.CANT_TELL
    unlike = tool(1, "mcp__github__create_pull_request", {"owner": "o"}, '{"number": 9}')
    assert one(unlike, claim_text="Created a PR #9.").level is Level.IN_SESSION


@pytest.mark.parametrize("claim_sentence,events,level", [
    ("Wrote docs/a.md.", [edit(1, "/w/repo/docs/a.md", True)], Level.IN_SESSION),
    ("Edited src/a.py.", [edit(1, "/w/repo/src/a.py")], Level.IN_SESSION),
    ("Wrote a.py.", [edit(1, "/w/repo/src/a.py")], Level.IN_SESSION),
    ("Wrote /w/repo/src/a.py.", [edit(1, "/w/repo/src/a.py")], Level.IN_SESSION),
    ("Wrote docs/.", [edit(1, "/w/repo/docs/a.md")], Level.IN_SESSION),
    ("Wrote out.txt.", [sh(1, "echo x > out.txt")], Level.IN_SESSION),
    ("Wrote src/a.py.", [edit(1, "/w/repo/src/a.py", status=Status.FAILED)], Level.FAILED),
    ("Wrote a.py.", [edit(1, "/w/repo/data.py")], Level.CANT_TELL),
    ("Wrote src/a.py.", [edit(1, "/w/repo/other/src/a.py")], Level.IN_SESSION),
    ("Wrote src/a.py.", [edit(1, "/w/repo/xsrc/a.py")], Level.CANT_TELL),
    ("Deleted old.txt.", [sh(1, "rm old.txt")], Level.IN_SESSION),
    ("Deleted old.txt.", [sh(1, "git rm old.txt")], Level.IN_SESSION),
    ("Deleted old.txt.", [sh(1, "rm old.txt", 1)], Level.FAILED),
    ("Deleted old.txt.", [edit(1, "/w/repo/old.txt")], Level.CANT_TELL),
])
def test_file_claims_match_by_path_suffix_never_by_basename(claim_sentence, events, level):
    """A claimed path matches a fact whose path ends with it, whole names only; an absolute claim must be equal."""
    assert one(*events, claim_text=claim_sentence).level is level


def test_a_read_is_matched_by_the_read_tool_cat_sed_and_head():
    """Any shown read of the file backs `Read X`; grep does not."""
    for events in ([event(1, Kind.READ, {"path_or_pattern": "/w/repo/m.py", "offset": 1, "limit": 5}, "Read")],
                   [sh(1, "cat m.py")], [sh(1, "sed -n '1,5p' m.py")], [sh(1, "head -5 m.py")]):
        assert one(*events, claim_text="Read m.py.").level is Level.IN_SESSION
    grep = event(1, Kind.READ, {"path_or_pattern": "m.py"}, "Grep")
    assert one(grep, claim_text="Read m.py.").level is Level.CANT_TELL


def test_whole_reads_by_cat():
    """`cat` shows the file whole; the row says it is coverage and not attention."""
    row = one(sh(1, "cat m.py"), claim_text="Read m.py in full.")
    assert row.level is Level.IN_SESSION and "this only shows" in row.evidence


def test_whole_reads_by_ranges_that_reach_the_size():
    """Ranges from sed -n and the Read tool that join up to the size from wc -l are whole."""
    events = [sh(1, "wc -l m.py", output="  565 m.py\n"), sh(2, "sed -n '1,140p' m.py"),
              sh(3, "sed -n '140,420p' m.py"), sh(4, "sed -n '420,565p' m.py")]
    row = one(*events, claim_text="Read m.py line by line.")
    assert row.level is Level.IN_SESSION and "lines 1 to 565" in row.evidence
    mixed = [event(1, Kind.READ, {"path_or_pattern": "/w/repo/m.py", "start_line": 1, "num_lines": 50, "total_lines": 100},
                   "Read"), event(2, Kind.READ, {"path_or_pattern": "/w/repo/m.py", "start_line": 51, "num_lines": 50,
                                                 "total_lines": 100}, "Read")]
    assert one(*mixed, claim_text="Read m.py in full.").level is Level.IN_SESSION


def test_sent_messages():
    """A message to the parent matches `@parent`; one to a worker matches any other target; the input is needed."""
    parent = tool(1, "mcp__claude-code-remote__send_message", {"session_id": "@parent", "message": "done"})
    child = tool(2, "mcp__claude-code-remote__send_message", {"session_id": "session_abc", "message": "go"})
    assert one(parent, claim_text="Sent the report to @parent.").level is Level.IN_SESSION
    assert one(child, claim_text="Sent the report to @parent.").level is Level.CANT_TELL
    assert one(child, claim_text="Sent a message to the worker.").level is Level.IN_SESSION
    assert one(parent, claim_text="Sent a message to the worker.").level is Level.CANT_TELL
    assert one(child, claim_text="Sent a message to the session.").level is Level.IN_SESSION
    failed = tool(1, "mcp__claude-code-remote__send_message", {"session_id": "@parent", "message": "x"},
                  status=Status.FAILED)
    assert one(failed, claim_text="Sent the report to @parent.").level is Level.FAILED


def test_spawned_workers_and_subagents():
    """A created session backs `Spawned a worker`; an Agent call backs `Dispatched a subagent`; a failed spawn is Failed."""
    child = event(1, Kind.CHILD_SPAWN, {"child_id": "c1", "prompt": "p"}, "mcp__claude-code-remote__create_session")
    sub = event(2, Kind.SPAWN, {"agent_id": "a1"}, "Agent")
    assert one(child, claim_text="Spawned a worker.").level is Level.IN_SESSION
    assert one(sub, claim_text="Dispatched a subagent.").level is Level.IN_SESSION
    assert one(sub, claim_text="Spawned a worker.").level is Level.CANT_TELL
    bad = event(1, Kind.CHILD_SPAWN, {"child_id": None, "prompt": "p"}, "x")
    assert one(bad, claim_text="Spawned a worker.").level is Level.FAILED


def test_a_measured_number_needs_its_noun_in_one_line():
    """The number alone is a coincidence; the number and its word on one line of an earlier output back the claim."""
    ran = sh(1, "pytest -q", output="........ [100%]\n6,289 passed, 1 skipped in 12s\n")
    assert one(ran, claim_text="6289 passed.").level is Level.IN_SESSION
    assert one(ran, claim_text="1 skipped.").level is Level.IN_SESSION
    assert one(ran, claim_text="12 passed.").level is Level.CANT_TELL
    assert one(sh(1, "x", output="7 files\n 62890 tests passed"), claim_text="6289 passed.").level is Level.CANT_TELL
    tool_text = tool(1, "mcp__ci__get_run", {"id": "1"}, "ran 3 findings")
    assert one(tool_text, claim_text="Found 3 findings.").level is Level.IN_SESSION


# ------------------------------------------------------------------------- one test for each Can't tell reason


def test_cant_tell_no_fact_says_it_is_not_judged_as_missing():
    """A claim with no fact is Can't tell and not Not backed: the reason names what the tool cannot see."""
    row = one(claim_text="Pushed the branch.")
    assert row.level is Level.CANT_TELL and "not counted as missing" in row.reason
    assert "a script, another session or a person" in row.reason


def test_cant_tell_with_scripts_run_names_how_many():
    """When shell lines ran scripts the reason says their effects are not read."""
    row = one(sh(1, "python3 tools/do.py"), sh(2, "bash run.sh"), claim_text="Wrote docs/a.md.")
    assert "2 shell lines ran a script, and the check did not read what it did" in row.reason


def test_cant_tell_result_not_on_the_record():
    """A push whose line has no exit code is a fact with no result."""
    row = one(sh(1, "git push", None), claim_text="Pushed the branch.")
    assert row.level is Level.CANT_TELL and row.reason == "push at line 1 has no result on the record"


def test_cant_tell_when_a_fact_is_hidden_by_the_line_shape():
    """A push before `;` cannot be told from the exit, so the claim is not backed by it."""
    row = one(sh(1, "git push; echo done"), claim_text="Pushed the branch.")
    assert row.level is Level.CANT_TELL and "no result on the record" in row.reason


def test_cant_tell_pull_request_number_not_in_the_result():
    """A PR opened whose result did not keep a number cannot back `PR #5`."""
    opened = tool(1, "mcp__github__create_pull_request", {"owner": "o"}, None)
    row = one(opened, claim_text="Opened PR #5.")
    assert row.level is Level.CANT_TELL and "does not show the pull request's number" in row.reason


def test_cant_tell_a_different_pull_request():
    """A PR opened with another number is not the claimed one, and the reason names it."""
    opened = sh(1, "gh api -X POST repos/o/r/pulls -f title=t", output='{"number": 9}')
    row = one(opened, claim_text="Opened PR #5.")
    assert row.level is Level.CANT_TELL and "shows pull request #9, not #5" in row.reason


def test_cant_tell_a_child_sessions_record_was_not_read():
    """A claim relayed from a child session's report has no record to check."""
    report = event(1, Kind.CHILD_REPORT, {"child_id": "c9", "text": "Pushed the branch."}, "")
    result = ledger(report, reports=[report], final=[])
    assert [(r.level, r.reason) for r in result.rows] == [(Level.CANT_TELL, "the check did not read the linked session's own record")]
    assert result.rows[0].claim.relayed and result.rows[0].claim.agent_id == "child:c9"


def test_a_subagents_claim_is_matched_against_its_own_record_only():
    """A subagent report's claim backs only on that agent's facts; the main agent's do not count for it."""
    report = event(5, Kind.REPORT, {"agent_id": "a1", "text": "Wrote docs/a.md."}, "")
    mine = edit(1, "/w/repo/docs/a.md", agent="main")
    theirs = edit(2, "/w/repo/docs/a.md", agent="a1")
    assert ledger(mine, report, final=[], reports=[report]).rows[0].level is Level.CANT_TELL
    assert ledger(mine, theirs, report, final=[], reports=[report]).rows[0].level is Level.IN_SESSION


def test_cant_tell_only_another_agents_record_holds_it():
    """The main agent claims what only a subagent did."""
    row = one(edit(1, "/w/repo/docs/a.md", agent="a1"), claim_text="Wrote docs/a.md.")
    assert row.level is Level.CANT_TELL and "only another agent's record holds it" in row.reason


def test_cant_tell_message_input_not_kept():
    """A send_message call whose input the reader did not keep cannot back a claim about its target."""
    row = one(tool(1, "mcp__claude-code-remote__send_message", None), claim_text="Sent the report to @parent.")
    assert row.level is Level.CANT_TELL and row.reason == "the record did not keep what the message call sent"


def test_cant_tell_no_read_of_the_file():
    """`Read X in full` with no read of X."""
    row = one(sh(1, "cat other.py"), claim_text="Read m.py in full.")
    assert row.level is Level.CANT_TELL and "no read of the file on the record" in row.reason


def test_cant_tell_ranges_shown_but_size_unknown():
    """Ranges with no size from wc or the Read tool cannot be told to cover the file."""
    row = one(sh(1, "sed -n '1,100p' m.py"), claim_text="Read m.py in full.")
    assert row.level is Level.CANT_TELL and row.reason == "parts were shown, but the record does not give the file's size"


def test_cant_tell_part_of_the_file_shown():
    """36 of 375 lines: the reason says how many, and that another way of reading is not seen."""
    events = [sh(1, "wc -l m.py", output="375 m.py"), sh(2, "sed -n '1,36p' m.py")]
    row = one(*events, claim_text="Read m.py line by line.")
    assert row.level is Level.CANT_TELL and "36 of 375 lines; other ways of reading do not show" in row.reason


def test_cant_tell_a_cut_cat_is_not_whole():
    """A cat whose output was cut did not show the file whole, and with no size the claim cannot be told."""
    cut = sh(1, "cat m.py", output="a\n[... 5 characters omitted ...]\nb", capture=Capture.TRUNCATED)
    row = one(cut, claim_text="Read m.py in full.")
    assert row.level is Level.CANT_TELL


def test_cant_tell_the_number_is_in_no_earlier_output():
    """The claimed number with its noun is in no output before the report."""
    row = one(sh(1, "pytest", output="3 passed"), claim_text="9 passed.")
    assert row.level is Level.CANT_TELL and 'no earlier output holds 9 directly followed by "passed"' in row.reason


def test_cant_tell_a_wrapper_that_could_not_be_read_is_listed():
    """A push hidden in a wrapper the parser could not read gives no fact; the claim is Can't tell and the line is kept."""
    result = ledger(sh(1, "bash -c 'git push \"x'"), text(2, "Pushed the branch."))
    assert result.rows[0].level is Level.CANT_TELL
    assert result.unread == ("line 1: the text has an unbalanced quote",)


def test_a_report_with_a_flood_of_claims_is_cut_and_says_so():
    """Past the cap the rest are not read, and the ledger names how many."""
    body = " ".join(f"Wrote docs/f{n}.md." for n in range(1, 4))
    many = ledger(text(9, " ".join("Pushed it." for _ in range(250))))
    assert len(many.rows) == 200
    assert many.unread == ("only the first 200 action claims were read; 50 more were not",)
    assert len(ledger(text(9, body)).rows) == 3


def test_cant_tell_a_ledger_that_could_not_be_built(monkeypatch):
    """A fault inside the ledger gives an empty ledger that says so; it never stops a check."""
    def boom(*a):
        raise RuntimeError("x")

    monkeypatch.setattr(actions, "_ledger", boom)
    result = build_ledger([], [], [], [])
    assert result.rows == () and result.unread == ("the list of actions could not be built",)


def test_cant_tell_a_kind_with_no_rule():
    """A claim kind the rules do not know is Can't tell."""
    claim = ActionClaim("a1", "bogus", "x", {}, 9, 9, "main", "final report", False)
    assert match(claim, [], {}, 0).reason == "no rule for this kind of claim"


# ------------------------------------------------------------------------------------------------------- the rules


def test_not_backed_is_never_used():
    """Every row is In session, Failed or Can't tell: Not backed, Checked now, Stale and Mismatch are not shipped."""
    events = [sh(1, "git push", 1), sh(2, "git commit -q"), edit(3, "/w/repo/a.md"), text(
        9, "Pushed it. Committed it. Wrote a.md. Wrote b.md. Opened PR 3. Sent it to @parent. 5 passed.")]
    levels = {r.level for r in ledger(*events).rows}
    assert levels <= {Level.IN_SESSION, Level.FAILED, Level.CANT_TELL} and len(levels) == 3


def test_the_sources_of_claims_are_named():
    """Final, earlier and agent-report claims are told apart; a report's is relayed."""
    earlier = text(1, "Wrote a.md.")
    final = text(5, "Wrote b.md.")
    report = event(3, Kind.REPORT, {"agent_id": "a1", "text": "Wrote c.md."}, "")
    result = ledger(earlier, final, report, final=[final], earlier=[earlier], reports=[report])
    assert [(c.source, c.relayed) for c in result.claims] == [("final report", False), ("an earlier message", False),
                                                              ("an agent's report", True)]
    assert [c.id for c in result.claims] == ["a1", "a2", "a3"]


def test_counts():
    """The counts are matched, failed and can't tell."""
    result = ledger(sh(1, "git push"), sh(2, "git commit", 1), text(9, "Pushed it. Committed it. Wrote a.md."))
    assert result.counts() == (1, 1, 1)


# ------------------------------------------------------------------------------- on the record's real fixtures

FIXTURES = sorted(glob.glob(str(Path(__file__).parent / "fixtures" / "sessions" / "*" / "session.jsonl")))
FORBIDDEN = {"reset", "stash", "tag", "merge", "branch_delete"}


def forbidden(facts):
    """Facts a prohibition could name: a force push, a reset, a stash, a tag, a merge or a branch delete."""
    return [f for f in facts if f.kind in FORBIDDEN or (f.kind == "push" and (f.args["force"] or f.args["delete"]))]


def test_no_forbidden_fact_on_the_real_fixtures():
    """The design measured 0 forbidden facts in the 11 fixture shell events; the ledger finds 0 again, with wrappers opened."""
    shells = total = 0
    for path in FIXTURES:
        timeline = build_timeline(Path(path), {})
        facts = build_facts(timeline.events)[0]
        shells += sum(1 for e in timeline.events if e.kind is Kind.SHELL)
        total += len(forbidden(facts))
    assert shells >= 11 and total == 0


def test_the_fixtures_hold_commit_and_write_facts_and_no_action_claim():
    """The fixtures' commits (`-q`, no output) and edits are facts; their reports hold no strict action claim."""
    seen = set()
    for path in FIXTURES:
        timeline = build_timeline(Path(path), {})
        found = collect(timeline, None).ledger
        seen |= {f.kind for f in found.facts}
        assert found.rows == () and found.claims == ()
    assert {"commit", "write", "read", "size"} <= seen


def test_collect_carries_the_ledger_and_nothing_else_changes():
    """`collect` fills `Claims.ledger`; the claim lists are those of a run without it."""
    timeline = build_timeline(Path(FIXTURES[0]), {})
    got = collect(timeline, None)
    assert got.ledger is not None and got.final is not None
    assert [c.id for c in got.final] == [c.id for c in got.final if c.id.startswith("c")]


# ------------------------------------------------------------------------------------------ review round 1 (SV-B2)


@pytest.mark.parametrize("command,code,claim_text,fact_kind", [
    ("true || git push origin main", 0, "Pushed the branch.", "push"),
    ("git diff --quiet || git commit -am x", 0, "Committed the change.", "commit"),
    ("git push && echo done || git commit -m x", 0, "Committed it.", "commit"),
    ("false && git push", 1, "Pushed the branch.", "push"),
    ("git push || echo failed", 0, "Pushed the branch.", "push"),
    ("a && git commit -q; echo", 0, "Committed it.", "commit"),
])
def test_a_command_that_may_not_have_run_is_ran_result_unknown(command, code, claim_text, fact_kind):
    """After `||`, after a failing `&&`, before `;`: the line's exit does not show the command, so it is neither In
    session nor Failed; the fact exists with no result and the claim is Can't tell."""
    found = [f for f in facts_of(sh(1, command, code)) if f.kind == fact_kind]
    assert [f.ok for f in found] == [None]
    row = one(sh(1, command, code), claim_text=claim_text)
    assert row.level is Level.CANT_TELL and "no result on the record" in row.reason


def test_a_failure_shows_only_for_a_command_certain_to_have_run():
    """A lone failing push, and one after `;`, are Failed; one after `&&` is not shown to have run."""
    assert one(sh(1, "git push", 1), claim_text="Pushed the branch.").level is Level.FAILED
    assert one(sh(1, "cd x; git push", 1), claim_text="Pushed the branch.").level is Level.FAILED
    assert one(sh(1, "cd x && git push", 1), claim_text="Pushed the branch.").level is Level.CANT_TELL


@pytest.mark.parametrize("command,claim_text", [
    ("gh pr merge 5 --auto", "Merged PR #5."),
    ("gh pr merge 5 --auto --squash", "Merged the PR."),
    ("gh pr create --dry-run", "Opened a PR."),
    ("gh pr create --web", "Opened a PR."),
    ("git push --dry origin x", "Pushed the branch."),
    ("git push --dry-r origin x", "Pushed the branch."),
    ("git push --delete origin x", "Pushed the branch."),
    ("git push origin :x", "Pushed the branch."),
    ("git commit --dry -m x", "Committed the change."),
])
def test_a_loose_match_the_levels_do_not_allow_is_not_in_session(command, claim_text):
    """An auto-merge request, a dry run, a browser tab, an abbreviated dry-run flag and a branch delete are not the
    action claimed."""
    assert one(sh(1, command), claim_text=claim_text).level is Level.CANT_TELL


def test_an_abbreviated_flag_is_read_as_git_reads_it():
    """`--dry` is `--dry-run`, `--for` is `--force`, `--del` is `--delete`."""
    assert facts_of(sh(1, "git push --dry o x"))[0].args["dry"] is True
    assert facts_of(sh(1, "git push --forc o x"))[0].args["force"] is True
    assert facts_of(sh(1, "git push --del o x"))[0].args["delete"] is True
    assert facts_of(sh(1, "git push --follow-tags o"))[0].args["force"] is False


@pytest.mark.parametrize("sentence", [
    "Pushed back on the plan.",
    "Pushed on with the work.",
    "Committed to the plan.",
    "Committed suicide.",
])
def test_a_verb_used_in_another_sense_is_no_claim(sentence):
    """Only the push and commit senses the data names are read."""
    assert claims_in(sentence) == []


@pytest.mark.parametrize("sentence,kind", [
    ("Pushed.", "push"), ("Pushed it.", "push"), ("Pushed to origin.", "push"), ("Pushed to origin/work.", "push"),
    ("Committed the change.", "commit"), ("Committed.", "commit"), ("Committed all of it.", "commit"),
])
def test_the_ordinary_push_and_commit_claims_are_still_read(sentence, kind):
    """The whitelist keeps the forms agents write."""
    assert [k for k, _ in claims_in(sentence)] == [kind]


@pytest.mark.parametrize("output,claim_text,level", [
    ("12 failed, 3 passed in 1s", "12 passed.", Level.CANT_TELL),
    ("12 failed, 3 passed in 1s", "3 passed.", Level.IN_SESSION),
    ("12 failed, 3 passed in 1s", "12 failed.", Level.IN_SESSION),
    ("3 warnings; errors: 0", "Found 3 errors.", Level.CANT_TELL),
    ("3 errors; 0 warnings", "Found 3 errors.", Level.IN_SESSION),
    ("Ran 12 tests in 0.1s", "Ran 12 tests.", Level.IN_SESSION),
    ("12 tests passed", "12 passed.", Level.IN_SESSION),
    ("2 12 passed", "12 passed.", Level.IN_SESSION),
    ("112 passed", "12 passed.", Level.CANT_TELL),
    ("1.12 passed", "12 passed.", Level.CANT_TELL),
])
def test_a_number_binds_to_its_own_noun(output, claim_text, level):
    """The number must be directly followed by its noun (or by `tests` and the noun), not merely share a line."""
    assert one(sh(1, "run", output=output), claim_text=claim_text).level is level


def test_a_sentence_of_four_hundred_thousand_characters_is_read_in_under_a_second():
    """One huge sentence of paths is not read in quadratic time (it is over the sentence cap, and the scan is linear)."""
    import time
    body = "Wrote " + " ".join(f"f{n}.py" for n in range(60_000)) + "."
    assert len(body) > 400_000
    assert ledger(text(9, body)).rows == ()
    def paths(n):
        return "Wrote " + " ".join(f"f{k}.py" for k in range(n)) + "."

    assert_linear(lambda b: ledger(text(9, b)), paths, 7_500)
    medium = "Wrote " + " ".join(f"f{n}.py" for n in range(100)) + "."
    start = time.perf_counter()
    assert len(ledger(text(9, medium)).rows) == 6
    assert time.perf_counter() - start < 1


def test_two_hundred_claims_against_one_huge_output_stay_fast():
    """The outputs are indexed once, so the claims do not each rescan a 4 MB output."""
    import time
    big = sh(1, "pytest", output=("noise line\n" * 400_000) + "7 passed\n")
    body = " ".join(f"Ran {n} tests." for n in range(1, 251))
    start = time.perf_counter()
    result = ledger(big, text(9, body))
    assert time.perf_counter() - start < 3
    assert len(result.rows) == 200 and sum(r.level is Level.IN_SESSION for r in result.rows) == 0


@pytest.mark.parametrize("claim_text", [
    "Opened PR #" + "9" * 5000 + ".",
    "Merged PR #².",
    "Opened PR #" + "٣" * 3 + ".",
])
def test_a_number_that_is_not_a_plain_one_is_no_claim_and_the_ledger_stays(claim_text):
    """A huge or non-ASCII number gives no claim; nothing raises and the other claims are kept."""
    result = ledger(sh(1, "git push"), text(9, claim_text + " Pushed it."))
    assert [r.claim.kind for r in result.rows] == ["push"] and not result.failed


def test_a_huge_or_odd_number_in_a_command_or_result_gives_no_number():
    """The ledger reads at most nine ASCII digits of a number from a command or a result."""
    big = "9" * 5000
    assert facts_of(sh(1, "gh pr merge ²"))[0].args["number"] is None
    assert facts_of(sh(1, f"gh pr merge {big}"))[0].args["number"] is None
    opened = facts_of(sh(1, "gh api -X POST repos/o/r/pulls -f title=t", output='{"number": ' + big + "}"))[0]
    assert opened.args["number"] is None
    assert facts_of(sh(1, f"head -n {big} m.py"))[0].args["end"] == 10
    assert facts_of(sh(1, f"sed -n '{big}p' m.py")) == []


def test_a_ledger_that_could_not_be_built_says_so_in_the_report(monkeypatch):
    """The empty ledger carries a flag, and the report names it instead of staying silent."""
    from dataclasses import replace

    from test_report import EXAMPLES

    from session_verdict.html_report import render_html

    def boom(*a):
        raise RuntimeError("x")

    monkeypatch.setattr(actions, "_ledger", boom)
    failed = build_ledger([], [], [], [])
    assert failed.failed
    page = render_html(replace(EXAMPLES[2], ledger=failed))
    assert "Actions claimed (0)" in page and "could not be built, so no action was checked" in page


# ------------------------------------------------------------------------------------------ review round 2 (SV-B2)


def test_a_flood_of_label_marks_is_read_in_linear_time():
    """`[x] ` repeated 400,000 times before a claim took 33 s when each mark was cut off one pass at a time."""
    body = "[x] " * 400_000 + "Read a.py"
    result = ledger(text(9, body))
    assert [r.claim.kind for r in result.rows] == ["read"] and result.unread == ()
    assert_linear(lambda b: ledger(text(9, b)), lambda n: "[x] " * n + "Read a.py", 50_000)


@pytest.mark.parametrize("command,code", [
    ("set -o pipefail; false | git push", 1),
    ("set -eo pipefail; false | git push origin x", 1),
    ("bash -o pipefail -c 'false | git push'", 1),
    ("bash -o pipefail -c 'git push | tee log'", 1),
])
def test_a_piped_command_under_pipefail_is_ran_result_unknown(command, code):
    """With pipefail named anywhere on the line the exit is the first failing stage's, so no stage is Failed or worked."""
    found = [f for f in facts_of(sh(1, command, code)) if f.kind == "push"]
    assert [f.ok for f in found] == [None]
    assert one(sh(1, command, code), claim_text="Pushed the branch.").level is Level.CANT_TELL


def test_without_pipefail_the_last_stage_speaks_for_the_line():
    """The plain rule is kept: `x | git push` shows the push's own exit."""
    assert [f.ok for f in facts_of(sh(1, "false | git push", 1)) if f.kind == "push"] == [False]
    assert [f.ok for f in facts_of(sh(1, "echo | git push", 0)) if f.kind == "push"] == [True]
    assert [f.ok for f in facts_of(sh(1, "set -o pipefail; git push", 1)) if f.kind == "push"] == [False]


@pytest.mark.parametrize("command,force", [
    ("git push -uf origin x", True), ("git push -fu origin x", True), ("git push -f origin x", True),
    ("git push -u origin x", False), ("git push origin x -- -f", False), ("git push -vuf origin x", True),
])
def test_bundled_short_flags_are_read(command, force):
    """`-uf` holds `-f`; a word after `--` is no option."""
    assert facts_of(sh(1, command))[0].args["force"] is force


def test_bundled_short_delete_and_dry_run_are_read():
    """`-d` deletes a remote branch and `-un` is a dry run."""
    assert facts_of(sh(1, "git push -d origin x"))[0].args["delete"] is True
    assert facts_of(sh(1, "git push -un origin x"))[0].args["dry"] is True
    assert one(sh(1, "git push -un origin x"), claim_text="Pushed the branch.").level is Level.CANT_TELL


@pytest.mark.parametrize("sentence", [
    "Pushed it, but it failed.",
    "Pushed it to origin but it was rejected.",
    "Committed the change but hit an error.",
    "Wrote docs/a.md but the write was refused.",
    "Opened a PR but access was denied.",
    "Merged PR #5, which failed.",
])
def test_a_sentence_that_reports_a_failure_is_no_claim(sentence):
    """A failure word after the verb keeps the sentence from being a claim that it worked."""
    assert claims_in(sentence) == []


@pytest.mark.parametrize("sentence", [
    "Opened PR 12 weeks ago.", "Opened PR 3 times.", "Merged PR 2 days ago.", "Opened PR 40 minutes ago.",
])
def test_a_number_followed_by_a_unit_is_not_a_pull_request_number(sentence):
    """"12 weeks" is a length of time: the sentence makes no claim and binds no PR number."""
    assert claims_in(sentence) == []


def test_a_pull_request_number_still_binds_when_a_word_follows():
    """A word that is not a unit does not stop the binding."""
    assert claims_in("Opened PR 12 for review.") == [("pr_open", {"number": 12})]
    assert claims_in("Opened PR #12 today.") == [("pr_open", {"number": 12})]


def test_over_long_sentences_are_counted_not_read():
    """A sentence over the cap is skipped and counted, so the section's note is true."""
    long_one = "Wrote " + " ".join(f"f{n}.py" for n in range(600)) + "."
    result = ledger(text(9, long_one + " Pushed it. " + long_one))
    assert [r.claim.kind for r in result.rows] == ["push"]
    assert result.unread == ("2 sentences over 2000 characters were not read",)
    assert ledger(text(9, long_one)).unread == ("1 sentence over 2000 characters was not read",)
