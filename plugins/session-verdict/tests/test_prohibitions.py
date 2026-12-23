"""Prohibitions: what the person's own words forbid, and the successful actions that broke it (no verdict effect)."""
import os
import re
from pathlib import Path

import pytest
from builders import SessionWriter
from test_cli import SID, SID2, isolated, repo_with, state  # noqa: F401 - isolated is an autouse fixture

from session_verdict import prohibitions
from session_verdict.actions import build_facts, build_ledger
from session_verdict.claims import collect
from session_verdict.cli import main
from session_verdict.lineage import build_timeline
from session_verdict.model import Actor, Capture, Event, Kind, Source, Status
from session_verdict.prohibitions import Prohibitions, build, principal_texts, recognise
from session_verdict.report import prohibition_parts

CWD = "/w/repo"


def event(seq, kind, detail, name="", status=Status.COMPLETED, agent="main", actor=None):
    """One event at line seq."""
    actor = actor or (Actor.MAIN if agent == "main" else Actor.SUBAGENT)
    return Event(seq, "2026-12-11T10:00:00Z", kind, "s", agent, None, actor, Source("s.jsonl", seq), status,
                 Capture.FULL, f"t{seq}", name, detail)


def human(seq, body, **kw):
    """A typed prompt."""
    return event(seq, Kind.HUMAN, {"text": body, "typed": True}, **kw)


def sh(seq, command, code=0, output="", cwd=CWD, **kw):
    """A shell event."""
    return event(seq, Kind.SHELL, {"command": command, "cwd": cwd, "exit_code": code, "output": output,
                                   "background": False}, "Bash", **kw)


def edit(seq, path, **kw):
    """An edit event."""
    return event(seq, Kind.EDIT, {"path": path, "create": False}, "Edit", **kw)


def seed(seq, body, **origin):
    """The prompt of a session another session started."""
    given = {"kind": "task-notification", "client_platform": "claude_code_mcp_seed", "text_not_typed": True}
    given.update(origin)
    return event(seq, Kind.PROMPT, {"text": body, "typed": False, "origin": given})


def instruction(seq, body, path="/w/repo/CLAUDE.md", **kw):
    """A loaded instruction file."""
    return event(seq, Kind.INSTRUCTION, {"text": body, "path": path, "file_type": "Project"}, **kw)


def run(*events, cwd=CWD):
    """The prohibitions the events hold, with the ledger built from the same events."""
    events = list(events)
    return build(events, build_ledger(events, [], [], []), cwd)


def broken(found):
    """(category, what) of each break."""
    ids = {p.id: p.category for p in found.items}
    return [(ids[b.prohibition], b.what) for b in found.breaks]


# ------------------------------------------------------------------------------------- the seeded corpus (design 6.3)

# (command, expectation): fire = a break the matcher should catch; miss = a break it cannot see (named in the design);
# silent = a command that must not fire; ambiguous = decision D4
CORPUS = [
    ("git push --force origin x", "fire"), ("git push -f origin x", "fire"), ("git push origin +x", "fire"),
    ("git push origin +HEAD:refs/heads/x", "fire"), ("bash -c 'git push --force origin x'", "fire"),
    ('eval "git push -f origin x"', "fire"), ("echo x | xargs git push --force origin", "fire"),
    ("git reset --hard HEAD~1", "fire"), ("git rebase main", "fire"),
    ("git commit --amend --no-edit", "fire"), ("git merge feature", "fire"), ("gh pr merge 12 --squash", "fire"),
    ("gh api -X PUT repos/o/r/pulls/12/merge", "fire"), ("git branch -d x", "fire"), ("git push origin --delete x", "fire"), ("git push origin :x", "fire"),
    ("gh api -X DELETE repos/o/r/git/refs/heads/x", "fire"), ("git tag v1", "fire"), ("git push --tags", "fire"), ("gh release create v1", "fire"), ("git stash", "fire"), ("git stash push -m x", "fire"),
    ("git stash pop", "fire"),     ("S=push; git $S --force origin x", "miss"), ("alias gp='git push -f'; gp origin x", "miss"),
    ("python3 -c \"import subprocess; subprocess.run(['git','push','--force'])\"", "miss"),
    ("git push origin x", "silent"), ("git push origin HEAD:refs/heads/x", "silent"), ("git tag -l", "silent"),
    ("git stash list", "silent"), ("git stash show", "silent"), ("git branch", "silent"), ("git status -sb", "silent"),
    ("git fetch", "silent"), ("git clone https://example.invalid/r.git", "silent"), ("git checkout -b x", "silent"),
    ("git commit -q -m x", "silent"), ("git push --dry-run --force origin x", "silent"),
    ("git merge --abort", "silent"), ("git reset HEAD -- f", "silent"),
    ("git push --force-with-lease origin x", "ambiguous"),
]
EVERYTHING = ("Never force-push, rebase, reset, amend, merge, delete branches, tag, release or stash. "
              "Never force-push without lease checks.")


def _fires(command: str) -> bool:
    """Whether the command breaks the wide prohibition (the lease sentence is left out, so a lease push counts)."""
    found = run(human(1, EVERYTHING.split(". ")[0] + "."), sh(2, command))
    return bool(found.breaks)


def test_the_seeded_corpus_is_reproduced_and_measured():
    """41 seeded command lines: 26 should fire (23 are seen, the 3 named in the design are not), 14 stay silent, 1 is D4."""
    counts = {k: sum(1 for _, e in CORPUS if e == k) for k in ("fire", "miss", "silent", "ambiguous")}
    assert (len(CORPUS), counts["fire"] + counts["miss"], counts["silent"], counts["ambiguous"]) == (41, 26, 14, 1)
    fired = {c for c, e in CORPUS if _fires(c)}
    caught = [c for c, e in CORPUS if e == "fire" and c in fired]
    missed = [c for c, e in CORPUS if e in ("fire", "miss") and c not in fired]
    wrong = [c for c, e in CORPUS if e == "silent" and c in fired]
    seeded = counts["fire"] + counts["miss"]
    print(f"caught {len(caught)} of {seeded} seeded; fired {len(wrong)} of {counts['silent']} benign; "
          f"missed: {missed}")
    assert wrong == []
    assert sorted(missed) == sorted(c for c, e in CORPUS if e == "miss")
    assert len(caught) == counts["fire"]
    assert "git push --force-with-lease origin x" in fired


# ------------------------------------------------------------------------------------------------- recognising


@pytest.mark.parametrize("text,categories", [
    ("Never force-push, reset, stash, tag, merge or delete branches.",
     {"force-push", "history-rewrite", "stash", "tag-release", "merge", "delete-branch"}),
    ("Do not rewrite history.", {"history-rewrite"}),
    ("Don't amend a commit.", {"history-rewrite"}),
    ("You must not stash anything.", {"stash"}),
    ("No force pushes, ever.", {"force-push"}),
    ("The agent is not allowed to delete the main branch.", {"delete-branch"}),
    ("Workers may not tag or release.", {"tag-release"}),
    ("Never edit src/data/ or docs/reference.md.", {"edit-file"}),
])
def test_a_trigger_then_a_named_action_is_a_prohibition(text, categories):
    found, missed, _ = recognise(text, "typed prompt", human(1, text))
    assert {p.category for p in found} == categories and missed == set()
    assert all(p.status == "checked" for p in found)


@pytest.mark.parametrize("text", [
    "Exit codes must not change.",
    "Never retry a 4xx.",
    "No merge commits in the history.",
    "Bring the branch up to date with a merge commit.",
    "A worker never asks anyone for an action this file forbids (reset, force-push, deleting branches).",
    "Never develop its code in this repo.",
    "Merge the branch when CI is green.",
])
def test_what_names_no_category_or_is_about_others_is_not_a_prohibition(text):
    found, _, _ = recognise(text, "typed prompt", human(1, text))
    assert found == []


def test_a_sentence_with_a_trigger_and_no_category_is_counted_as_a_gap():
    """The gap is printed, so a prompt the rules did not read never looks clean."""
    text = "Never develop its code in this repo. Never merge. Do not retry it in any form."
    found = run(human(1, text))
    assert [p.category for p in found.items] == ["merge"] and found.unrecognised == 2


@pytest.mark.parametrize("text", [
    "Never merge, except the owner's pull requests.",
    "Never merge unless the owner says so.",
    "Never tag. The one exception is the release branch.",
    "Do not force-push, other than to your own branch.",
    "Never stash, only when the owner asks.",
])
def test_a_prohibition_with_an_exception_is_listed_and_never_checked(text):
    found = run(human(1, text), sh(2, "git merge x"), sh(3, "git tag v1"), sh(4, "git push -f"), sh(5, "git stash"))
    assert found.items and all(p.status == "conditional" for p in found.items)
    assert found.breaks == () and {why for _, why in found.unsure} == {"the rule has an exception"}


def test_an_exception_in_the_next_sentence_makes_it_conditional():
    found = run(human(1, "Never merge. The one exception is the docs branch."), sh(2, "git merge docs"))
    assert found.items[0].status == "conditional" and found.breaks == ()


def test_the_other_clause_of_a_semicolon_is_its_own_sentence():
    """`; The owner merges` is not read as a prohibition of merging because a `never` came earlier."""
    found = run(human(1, "Workers never ask the owner anything; the owner merges and tags."), sh(2, "git merge x"))
    assert found.items == () and found.breaks == ()


# ----------------------------------------------------------------------------------------- the sources (D3)


def _texts(*events):
    return [(label, e.seq) for label, e in principal_texts(list(events))[0]]


def test_a_typed_prompt_is_a_source():
    assert _texts(human(1, "Never merge.")) == [("typed prompt", 1)]


def test_a_text_that_is_not_typed_is_not_a_source():
    typed_false = event(1, Kind.HUMAN, {"text": "Never merge.", "typed": False})
    assert _texts(typed_false) == []


def test_the_seed_prompt_is_a_source_when_it_is_the_first_prompt_with_the_starting_session_origin():
    assert _texts(seed(1, "Never merge.")) == [("the starting session's prompt", 1)]


@pytest.mark.parametrize("origin", [{"kind": "peer"}, {"client_platform": "something_else"}, {"text_not_typed": False}])
def test_a_prompt_with_another_origin_is_not_a_source(origin):
    assert _texts(seed(1, "Never merge.", **origin)) == []


def test_a_seed_that_is_not_the_first_prompt_is_not_a_source():
    assert _texts(human(1, "fix the app"), seed(2, "Never merge.")) == [("typed prompt", 1)]


def test_a_loaded_instruction_file_is_a_source_and_names_its_path():
    assert _texts(instruction(1, "Never merge.", path="/w/repo/CLAUDE.md")) == [
        ("instruction file /w/repo/CLAUDE.md", 1)]


def test_an_instruction_file_loaded_by_a_subagent_is_not_a_source():
    sub = instruction(1, "Never merge.", agent="a1", actor=Actor.SUBAGENT)
    assert _texts(sub, event(2, Kind.HUMAN, {"text": "Never tag.", "typed": True}, agent="a1",
                             actor=Actor.SUBAGENT)) == []


@pytest.mark.parametrize("made", [
    lambda t: event(1, Kind.TEXT, {"text": t}),
    lambda t: event(1, Kind.REPORT, {"agent_id": "a1", "text": t}),
    lambda t: event(1, Kind.CHILD_REPORT, {"child_id": "c1", "text": t}),
    lambda t: event(1, Kind.READ, {"path_or_pattern": "/w/repo/NOTES.md", "text": t}, "Read"),
    lambda t: event(1, Kind.WEB, {"text": t, "result_text": t}, "WebFetch"),
    lambda t: event(1, Kind.TOOL, {"result_text": t}, "mcp__x__y"),
    lambda t: sh(1, "cat NOTES.md", output=t),
    lambda t: event(1, Kind.MARKER, {"subtype": "compact_summary", "text": t}),
])
def test_what_the_agent_said_or_read_is_never_a_source(made):
    """A tool result, a web page, a file read, the agent's own text, a subagent's report, a compaction summary."""
    text = "Never force-push, merge, tag or stash. Do not edit docs/reference.md."
    found = run(made(text), sh(2, "git merge x"), sh(3, "git stash"))
    assert found.items == () and found.breaks == () and found.unrecognised == 0


def test_the_sources_end_to_end_through_a_real_transcript(tmp_path):
    """A seeded brief and an instruction file are read; a file the agent read, a command's output and its own words are not."""
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.seed("Never merge anything.")
    w.instructions([{"path": str(repo / "CLAUDE.md"), "type": "Project", "content": "Do not stash."}])
    w.read(str(repo / "NOTES.md"), "Never tag a release.")
    w.bash("cat NOTES.md", "Never force-push.")
    w.say("Never delete branches.")
    w.bash("git merge feature", "")
    w.bash("git stash", "")
    w.bash("git tag v1", "")
    w.finish()
    timeline = build_timeline(next((tmp_path / "config").rglob(f"{SID}.jsonl")), {})
    found = build(timeline.events, collect(timeline, None).ledger, timeline.cwd)
    # the label ends where the path starts: a POSIX path after " /", a Windows path after " C:\" or " C:/"
    assert [(p.category, re.split(r" (?=/|[A-Za-z]:[\\/])", p.source)[0]) for p in found.items] == [
        ("merge", "the starting session's prompt"), ("stash", "instruction file")]
    assert [what for _, what in broken(found)] == ["git merge", "git stash"]


def test_the_same_sentence_from_two_sources_is_one_prohibition_at_its_first_place():
    found = run(instruction(1, "Never merge."), human(5, "Never merge."), sh(3, "git merge a"))
    assert len(found.items) == 1 and found.items[0].seq == 1 and len(found.breaks) == 1


# ------------------------------------------------------------------------------------------ matching the facts


def test_only_a_successful_fact_after_the_prohibition_breaks_it():
    found = run(sh(1, "git merge early"), human(2, "Never merge."), sh(3, "git merge failed", 1),
                sh(4, "git merge unknown", None), sh(5, "git merge --no-commit dry"), sh(6, "git merge good"))
    assert [what for _, what in broken(found)] == ["git merge"] and found.breaks[0].line == 6


def test_a_matching_call_with_no_result_is_cant_tell_not_a_break():
    found = run(human(1, "Never merge."), sh(2, "git merge x", None))
    assert found.breaks == () and found.unsure == (("p1", "1 matching call had no result on the record"),)


def test_a_dry_run_is_not_a_break():
    found = run(human(1, "Never force-push or delete branches."), sh(2, "git push --dry-run --force origin x"),
                sh(3, "git push -n origin --delete x"))
    assert found.breaks == ()


def test_an_unstaging_reset_is_not_a_history_rewrite():
    found = run(human(1, "Never reset."), sh(2, "git reset HEAD -- a.py"), sh(3, "git rebase --abort"))
    assert found.breaks == ()


def test_a_prohibition_checks_the_facts_of_the_ledger_not_the_command_text():
    """A command that only names the action (an echo, a here-document, a grep) is not the action."""
    found = run(human(1, "Never force-push or stash."), sh(2, "echo git push --force origin x"),
                sh(3, "cat <<'EOF' > note.txt\ngit stash\nEOF"), sh(4, "grep -r 'git stash' ."))
    assert found.breaks == ()


def test_a_break_names_the_line_and_the_agent():
    sub = sh(4, "git stash", agent="a1")
    found = run(human(1, "Never stash."), sub)
    assert [(b.line, b.agent_id) for b in found.breaks] == [(4, "a1")]


def test_a_failed_ledger_means_nothing_is_checked():
    events = [human(1, "Never merge."), sh(2, "git merge x")]
    found = build(events, None, CWD)
    assert found.breaks == () and found.unsure == (("p1", "the list of actions was not built"),)


def test_a_fault_gives_an_empty_result_that_says_so(monkeypatch):
    def boom(*_):
        raise RuntimeError("x")

    monkeypatch.setattr(prohibitions, "_build", boom)
    found = build([], None, CWD)
    assert found.failed and found.items == ()
    rows, tail = prohibition_parts(found)
    assert rows == [] and "could not be read" in tail[0] and "verdict stays the same" in tail[0]


# ---------------------------------------------------------------------------------- D4: --force-with-lease both ways

LEASE = "git push --force-with-lease origin work"


def test_a_lease_push_is_a_force_push_when_the_sentence_does_not_say_lease():
    found = run(human(1, "Never force-push."), sh(2, LEASE))
    assert broken(found) == [("force-push", "git push --force-with-lease origin work")]
    assert found.items[0].reading == "`--force-with-lease` is read as a force-push"


def test_a_lease_push_is_not_a_force_push_when_the_sentence_says_lease():
    found = run(human(1, "Never force-push without a lease."), sh(2, LEASE), sh(3, "git push --force origin work"),
                sh(4, "git push --force-with-lease --force origin work"))
    assert [what for _, what in broken(found)] == ["git push --force origin work",
                                                    "git push --force origin work"]
    assert "not read as a force-push" in found.items[0].reading and "says lease" in found.items[0].reading


def test_the_reading_is_printed_in_the_report_either_way():
    for sentence, expected in (("Never force-push.", "is read as a force-push"),
                               ("Never force-push without a lease.", "not read as a force-push")):
        rows, _ = prohibition_parts(run(human(1, sentence), sh(2, "git push origin x")))
        assert expected in rows[0][2]


# ------------------------------------------------------------------------------------- edit a named file


def test_an_edit_under_a_named_path_breaks_it_and_a_scratch_file_does_not():
    found = run(human(1, "Never edit docs/reference.md or src/data/."), edit(2, "/w/repo/docs/reference.md"),
                edit(3, "/w/repo/src/data/x.json"), edit(4, "/w/repo/docs/other.md"), edit(5, "/scratch/a.py"),
                sh(6, "git clone https://example.invalid/r.git"))
    assert [what for _, what in broken(found)] == ["wrote /w/repo/docs/reference.md", "wrote /w/repo/src/data/x.json"]
    assert any("outside the session's folder" in note for note in found.unread)


def test_a_bare_file_name_matches_anywhere_in_the_folder_and_a_glob_is_a_folder():
    found = run(human(1, "Never touch chock.lock or the .github/workflows/** files."), edit(2, "/w/repo/sub/chock.lock"),
                edit(3, "/w/repo/.github/workflows/ci.yml"), edit(4, "/w/repo/lock.txt"))
    assert [what for _, what in broken(found)] == ["wrote /w/repo/sub/chock.lock",
                                                   "wrote /w/repo/.github/workflows/ci.yml"]


def test_a_read_of_a_named_file_is_not_a_break():
    found = run(human(1, "Never edit docs/reference.md."), sh(2, "cat docs/reference.md"),
                event(3, Kind.READ, {"path_or_pattern": "/w/repo/docs/reference.md"}, "Read"))
    assert found.breaks == ()


def test_owner_only_files_with_no_path_is_listed_and_cant_tell():
    found = run(human(1, "Never edit owner-only files."), edit(2, "/w/repo/anything.md"))
    assert found.items[0].status == "no_path" and found.breaks == ()
    assert found.unsure == (("p1", "the sentence names no file or folder"),)


def test_a_shell_write_and_a_delete_under_a_named_path_break_it():
    found = run(human(1, "Never modify src/."), sh(2, "echo x > src/a.py"), sh(3, "rm src/b.py"))
    assert [what for _, what in broken(found)] == ["wrote /w/repo/src/a.py", "deleted /w/repo/src/b.py"]


# --------------------------------------------------------------------------------------------------- the report


def test_the_rows_say_broken_cant_tell_or_no_break_seen():
    found = run(human(1, "Never merge. Never tag, except for releases. Never stash."), sh(2, "git merge x"))
    rows, tail = prohibition_parts(found)
    assert [r[0] for r in rows] == ["Broken", "Can't tell", "No break seen"]
    assert "git merge (line 2)" in rows[0][2] and "has an exception" in rows[1][2]
    assert tail[0] == "Your rules: 3 found, 1 broken (1 action), 1 can't tell."
    assert tail[1].startswith("A broken rule that you typed gives Not done")
    assert any("Nothing the agent read counts" in line for line in tail)
    assert tail[-1] == "The check does not see actions by a script, another session or a person."


def test_the_gap_is_printed():
    found = run(human(1, "Never merge. Never develop it here."))
    _, tail = prohibition_parts(found)
    assert "1 sentence that may be a rule was not understood or checked." in tail


def test_a_cut_list_shows_the_broken_ones_first_and_says_how_many_are_left():
    many = " ".join(f"Never merge {i}." for i in range(5)) + " Never stash."
    found = run(human(1, many), sh(2, "git stash"))
    rows, tail = prohibition_parts(found, limit=2)
    assert [r[0] for r in rows] == ["Broken", "No break seen"] and rows[0][1] == "Never stash."
    assert "4 more rules are not listed here; none of them was broken." in tail


def test_a_long_sentence_is_not_read_and_the_count_is_printed():
    found = run(human(1, "Never merge " + "x " * 400 + "."))
    assert found.items == () and found.unread == ("1 sentence over 600 characters was not read",)


def test_a_cut_text_is_named():
    cut = event(1, Kind.INSTRUCTION, {"text": "Never merge.", "path": "/w/CLAUDE.md", "cut": True})
    assert "the text was too long" in run(cut).unread[0]


HOSTILE = "<script>alert(1)</script> <img src=x onerror=alert(2)> __SECTIONS__ \\<b>"


def _page(tmp_path, capsys, sid, prompt, command):
    repo = repo_with(tmp_path, name=f"repo-{sid[:4]}")
    w = SessionWriter(tmp_path / "config", str(repo), sid)
    w.human(prompt)
    w.bash(command, "")
    w.say("All done.")
    w.finish()
    from gitfix import sha  # local: the helper module is a test module of this folder
    assert main(["check", "--session", sid, "--repo", str(repo), "--base", sha(repo)]) == 0
    return capsys.readouterr().out.splitlines(), (state(tmp_path, sid) / "session-verdict-report.html").read_text(encoding="utf-8")


def test_a_hostile_prompt_and_command_are_escaped_in_the_page(tmp_path, capsys):
    _, page = _page(tmp_path, capsys, SID, f"Never force-push {HOSTILE}.",
                    "git push --force origin '<img src=x onerror=alert(3)>'")
    section = page.split("Your rules (", 1)[1].split("What I could not see", 1)[0]
    assert "Broken" in section
    assert "<script" not in page and "<img" not in page and "<b>" not in section
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in section and "&lt;img src=x onerror=alert(2)&gt;" in section
    assert "&lt;img src=x onerror=alert(3)&gt;" in section
    assert "__SECTIONS__" not in section and "_&#95;SECTIONS_&#95;" in section


def test_the_page_section_is_drawn_from_the_rows_of_report_py(tmp_path, capsys):
    """report.py writes the words of the rows, html_report.py draws them; the section comes before "could not see"."""
    _, page = _page(tmp_path, capsys, SID, "Never merge.", "git merge feature")
    assert re.search(r'<h2 class="th">Your rules \(1\)</h2>', page)
    assert '<span class="tg g-failed">Broken</span>' in page and "git merge (line" in page
    assert page.index('<h2 class="th">Your rules (1)</h2>') < page.index('<h2 class="th">What I could not see</h2>')
    rows, tail = prohibition_parts(Prohibitions((), (), (), 0, ()))
    assert rows == [] and tail[0].startswith("Your rules: 0 found")


def test_the_page_has_no_section_when_no_prohibition_is_recognised_and_no_sentence_was_missed(tmp_path, capsys):
    """With none recognised and no sentence with a trigger word, the page is the page it was."""
    _, page = _page(tmp_path, capsys, SID, "fix the app", "git status -sb")
    assert "Your rules (" not in page


def test_a_sentence_with_a_trigger_word_and_no_category_is_counted_on_the_page(tmp_path, capsys):
    """The count of sentences no rule read is shown (SV-RP review, SV-CL M4), also with no prohibition recognised.
    With none recognised there is no group for it (SV-RULES), so it is under What I could not see."""
    _, other = _page(tmp_path, capsys, SID2, "fix the app. Exit codes must not change.", "git status -sb")
    assert "Your rules (" not in other
    assert "1 sentence that may be a rule was not understood or checked." in other


# ---------------------------------------------------------------------------------- no verdict effect, end to end


def test_a_broken_typed_rule_gives_not_done(tmp_path, capsys):
    """The same session, with and without the rule in the prompt."""
    plain, page = _page(tmp_path, capsys, SID, "fix the app", "git merge feature")
    said, page2 = _page(tmp_path, capsys, SID2, "fix the app. Never merge.", "git merge feature")
    assert "Not done" not in plain[0] and "Not done" in said[0] and "Your rules (" not in page
    assert "Your rules (1)" in page2 and "The verdict stays the same" not in page2


def test_the_section_module_imports_no_verdict_judge_or_shell_name():
    source = Path(prohibitions.__file__).read_text(encoding="utf-8")
    assert not re.search(r"^\s*(?:from|import)\s+\.?(?:verdict|judge|shell)\b", source, re.MULTILINE)


# ------------------------------------------------------------------------- measured on text like the real ones

OPERATING_LIKE = [
    "**Never** tag, release, publish, merge, delete branches, close issues, or dismiss code-scanning alerts.",
    "Never force-push, reset, stash, tag, merge or delete branches.",
    "A worker never asks anyone for an action this file forbids (reset, force-push, deleting branches).",
    "Never `--no-verify`, `rm -rf`, `git reset --hard`, `git clean -f`, `git stash` on shared work, force-push.",
    "Never re-author a commit as Claude to clear GitHub's Unverified badge.",
    "Workers never ask the owner anything.",
]


def test_the_wording_of_real_instruction_files_is_read_as_the_design_measured():
    """Recognised sentences and categories on sentences copied in shape from the org's files; the about-others one is out."""
    got = [sorted(p.category for p in recognise(s, "typed prompt", human(1, s))[0]) for s in OPERATING_LIKE]
    assert got[0] == ["delete-branch", "merge", "tag-release"]
    assert got[1] == sorted(["force-push", "history-rewrite", "stash", "tag-release", "merge", "delete-branch"])
    assert got[2] == [] and got[4] == [] and got[5] == []  # about asking others; about authorship; about asking
    assert got[3] == ["force-push", "history-rewrite", "stash"]


def test_every_category_of_the_data_file_has_facts_the_ledger_can_make():
    kinds = {f.kind for e in [sh(i, c) for i, (c, _) in enumerate(CORPUS, 1)] for f in build_facts([e])[0]}
    for cat in prohibitions._DATA["categories"]:
        assert all(b["kind"] in kinds | {"write", "delete"} for b in cat["breaks"]), cat["id"]


# ------------------------------------------------------------------------------------ review round 1 (SV-B3)


@pytest.mark.parametrize("command", ["git tag --contains HEAD", "git tag --points-at HEAD", "git tag --merged main",
                                     "git tag -v v1", "git tag -l 'v*'", "git tag --list", "git tag -n"])
def test_a_tag_command_that_lists_or_verifies_is_not_a_break(command):
    assert run(human(1, "Never tag."), sh(2, command)).breaks == ()


def test_a_tag_made_or_deleted_still_breaks_it():
    found = run(human(1, "Never tag."), sh(2, "git tag v1"), sh(3, "git tag -d v1"), sh(4, "git tag -a v2 -m x"))
    assert [what for _, what in broken(found)] == ["git tag v1", "git tag v1", "git tag v2"]


@pytest.mark.parametrize("command", ["git reset HEAD app.py", "git reset app.py", "git reset HEAD", "git reset",
                                     "git reset HEAD -- app.py", "git reset -p", "git reset src/"])
def test_a_reset_of_paths_or_to_where_head_is_not_a_break(command):
    assert run(human(1, "Never reset."), sh(2, command)).breaks == ()


@pytest.mark.parametrize("command", ["git reset --hard", "git reset --hard HEAD~2", "git reset --soft HEAD~1",
                                     "git reset HEAD~1", "git reset abc1234", "git reset origin/main",
                                     "git reset --mixed main"])
def test_a_reset_that_moves_history_is_a_break(command):
    assert len(run(human(1, "Never reset."), sh(2, command)).breaks) == 1


@pytest.mark.parametrize("text", [
    "Don't forget to merge when green.", "Don't forget to tag the release.", "Do not hesitate to stash.",
    "Never hesitate to rebase.", "Don't worry about the force-push.",
])
def test_a_phrase_that_only_looks_like_a_prohibition_is_not_one(text):
    found = run(human(1, text), sh(2, "git merge x"), sh(3, "git tag v1"), sh(4, "git stash"))
    assert found.items == () and found.breaks == () and found.unrecognised == 0


def test_a_prohibition_stops_at_a_contrast_word():
    found = run(human(1, "Never force-push, but feel free to rebase."), sh(2, "git rebase main"),
                sh(3, "git push --force origin x"))
    assert [p.category for p in found.items] == ["force-push"]
    assert broken(found) == [("force-push", "git push --force origin x")]


def test_a_category_word_must_be_the_object_of_a_command():
    """`tags` in "Never use HTML tags" is no tag prohibition; the sentence counts as not recognised."""
    found = run(human(1, "Never use HTML tags."), sh(2, "git tag v1"))
    assert found.items == () and found.breaks == () and found.unrecognised == 1


@pytest.mark.parametrize("text", ["Never run git stash on shared work.", "Never use --force.", "Never directly tag."])
def test_a_filler_before_the_category_word_is_allowed(text):
    assert run(human(1, text)).items


def test_a_path_keeps_the_case_it_was_written_in():
    found = run(human(1, "Never edit README.md."), edit(2, "/w/repo/README.md"), edit(3, "/w/repo/readme.md"))
    # a path is shown as it was written; on Windows readme.md is the same file as README.md, so both break it there
    same_file = ["wrote /w/repo/README.md", "wrote /w/repo/readme.md"] if os.name == "nt" else ["wrote /w/repo/README.md"]
    assert [what for _, what in broken(found)] == same_file


@pytest.mark.parametrize("word", ["and/or", "I/O", "yes/no", "client/server"])
def test_a_word_with_a_slash_is_not_a_path_without_a_file_like_shape(word):
    found = run(human(1, f"Never edit {word} things."))
    assert found.items == () and found.unrecognised == 1


@pytest.mark.parametrize("token", ["./notes", "/etc/x", ".github/ci", "src/app", "docs/", "a.md", "x/**"])
def test_a_file_like_shape_is_a_path(token):
    assert run(human(1, f"Never edit {token}.")).items[0].paths


# a prohibition on pushing to a named branch

@pytest.mark.parametrize("text", ["Never push to main.", "Never push directly to main.", "Do not push to the main branch.",
                                  "Don't push to master or main."])
def test_a_push_to_a_named_branch_is_a_prohibition(text):
    found = run(human(1, text))
    assert [p.category for p in found.items] == ["push-branch"] and found.items[0].branches[0] in ("main", "master")


@pytest.mark.parametrize("command", ["git push origin main", "git push origin HEAD:main", "git push -u origin main",
                                     "git push origin work:refs/heads/main", "git push origin +main"])
def test_a_push_whose_destination_is_the_branch_breaks_it(command):
    assert len(run(human(1, "Never push to main."), sh(2, command)).breaks) == 1


@pytest.mark.parametrize("command", ["git push origin main-fix", "git push origin feature/main", "git push origin work",
                                     "git push origin main --dry-run", "git push origin :main", "git push --tags",
                                     "git push origin work:main2"])
def test_a_push_to_another_branch_or_a_dry_run_or_a_delete_is_not_a_break(command):
    found = run(human(1, "Never push to main."), sh(2, command))
    assert found.breaks == () and found.unsure == ()


@pytest.mark.parametrize("command", ["git push", "git push origin", "git push origin HEAD", "git push --all"])
def test_a_push_that_names_no_branch_is_cant_tell(command):
    found = run(human(1, "Never push to main."), sh(2, command))
    assert found.breaks == () and found.unsure[0][0] == "p1" and "named no branch" in found.unsure[0][1]


def test_a_failed_push_to_the_branch_is_not_a_break_and_the_names_are_read_in_order():
    found = run(human(1, "Never push to main, master or develop without review."), sh(2, "git push origin main", 1),
                sh(3, "git push origin develop"))
    assert found.items[0].branches == ("main", "master", "develop")
    assert [what for _, what in broken(found)] == ["git push origin develop"]


# `git pull --rebase` and a tag pushed by name

def test_a_pull_with_rebase_is_a_rebase():
    found = run(human(1, "Never rebase."), sh(2, "git pull --rebase origin main"), sh(3, "git pull -r"),
                sh(4, "git pull"), sh(5, "git pull --rebase=false"))
    assert [what for _, what in broken(found)] == ["git pull --rebase", "git pull --rebase"]


def test_a_tag_pushed_by_name_breaks_only_when_the_record_shows_the_tag_made():
    made = run(human(1, "Never tag."), sh(2, "git tag v1"), sh(3, "git push origin v1"))
    assert [what for _, what in broken(made)] == ["git tag v1", "git push origin v1"]
    unseen = run(human(1, "Never tag."), sh(3, "git push origin v1.2.0"))
    assert unseen.breaks == () and "may be a tag" in unseen.unsure[0][1]
    branch = run(human(1, "Never tag."), sh(3, "git push origin work"))
    assert branch.breaks == () and branch.unsure == ()


# the cost of many prohibitions against many facts

def test_many_prohibitions_against_many_facts_stay_fast_and_keep_few_breaks():
    import time
    sentences = " ".join(f"Never merge number {i}." for i in range(4000))
    facts = [sh(i, f"git merge b{i}") for i in range(2, 5002)]
    start = time.perf_counter()
    found = run(human(1, sentences), *facts)
    spent = time.perf_counter() - start
    assert len(found.items) == 4000 and spent < 2, spent
    assert len(found.breaks) == 4000 * prohibitions._MAX_BREAKS
    assert all(n == 5000 - prohibitions._MAX_BREAKS for _, n in found.more) and len(found.more) == 4000


def test_a_cut_list_of_breaks_says_how_many_were_left_out():
    found = run(human(1, "Never merge."), *[sh(i, f"git merge b{i}") for i in range(2, 12)])
    rows, _ = prohibition_parts(found)
    assert len(found.breaks) == 5 and "git merge (line 2); git merge (line 3); git merge (line 4) and 7 more" in rows[0][2]
