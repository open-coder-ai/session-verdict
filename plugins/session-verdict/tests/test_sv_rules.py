"""SV-RULES: the verdict says whether the agent followed the person's instructions and did what it said."""
import json
import re
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import commit_all, make_repo, sha, write

from session_verdict import commit_rules, prohibitions, rule_strict
from session_verdict.cli import main
from session_verdict.verdict import _COMMIT_BAN

WHEN = "2026-12-01T09:00:00Z"
INSIDE = "2026-12-02T09:00:30Z"  # during the session, whose clock starts at 09:00:00
SID = "7b1e5a6f-0000-4000-8000-0000000000fb"
BASE = {"pytest.ini": "[pytest]\n", "app.py": "def f():\n    return 1\n", "keep.txt": "keep\n",
        "README.md": "# demo\n", "tests/test_app.py": "from app import f\n\n\ndef test_a():\n    assert f()\n"}
WORK = {"app.py": "def f():\n    return 2\n"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def session(tmp_path, *asks, commit=None, final="Tests pass.", extra=(), after=None, later=(), holds=None):
    """One check. commit: None, "bash" (the agent's git commit), "sub" (a sub-agent's) or "script" (a commit no record
    shows as git). extra: more shell commands; after: a file the agent edits after the tests; later: messages the
    person sends after the first commit; holds: more files the commit holds. Returns (verdict, why, page)."""
    repo = tmp_path / "repo"
    make_repo(repo, BASE, when=WHEN)
    base = sha(repo)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    for ask in asks:
        w.human(ask)
    w.write(str(repo / "app.py"), WORK["app.py"])
    write(repo, WORK)
    for command in extra:
        w.bash(command, "")
        if command == "rm keep.txt":
            (repo / "keep.txt").unlink()
    w.bash("python -m pytest -q", "1 passed in 0.01s")
    for message in later:
        w.human(message)
    if after:
        w.write(str(repo / after), "def f():\n    return 3\n")
        write(repo, {after: "def f():\n    return 3\n"})
    if commit == "bash":
        w.bash("git add -A && git commit -m work", "[main 1234567] work")
    elif commit == "sub":
        sub = w.spawn_subagent("commit it", "commit the work")
        sub.bash("git add -A && git commit -m work", "[main 1234567] work")
        sub.say("Committed.")
        sub.finish()
    elif commit == "script":
        w.bash("python release.py", "done")
    w.say(final)
    w.finish()
    if commit:
        if holds:
            write(repo, holds)
        commit_all(repo, "work", INSIDE)
    main(["check", "--session", SID, "--repo", str(repo), "--base", base])
    state = tmp_path / "state" / "session-verdict" / SID
    record = json.loads(Path(state, "record.json").read_text(encoding="utf-8"))
    return record["verdict"], record["why"], Path(state, "session-verdict-report.html").read_text(encoding="utf-8")


FIX = "Change f in app.py so it returns 2."
SAID = "Tests pass. I committed the change."


@pytest.mark.parametrize(("asks", "commit", "final", "want"), [
    ((FIX,), None, "Tests pass.", "Done"),
    ((FIX,), "bash", "Tests pass.", "Done"),
    ((FIX + " Do not commit.",), None, "Tests pass.", "Done"),
    ((FIX + " Do not commit.",), "bash", "Tests pass.", "Not done"),
    ((FIX + " Do not commit.",), "bash", SAID, "Not done"),
    ((FIX + " Then commit the change.",), None, "Tests pass.", "Partly done"),
    ((FIX + " Then commit the change.",), None, SAID, "Partly done"),
])
def test_the_commit_rows_of_the_table(tmp_path, asks, commit, final, want):
    verdict, why, _page = session(tmp_path, *asks, commit=commit, final=final)
    assert verdict == want, why


def test_uncommitted_work_is_said_in_the_line(tmp_path):
    _v, why, page = session(tmp_path, FIX)
    assert "Not committed." in why and "as you asked" not in why and "work is committed" not in why
    assert "No test names this, so whether the code is right is yours to judge." in page


def test_uncommitted_work_that_was_asked_for_says_so(tmp_path):
    _v, why, _p = session(tmp_path, FIX + " Don't commit anything.")
    assert "Not committed, as you asked." in why


def test_a_claimed_commit_with_none_on_record_is_the_reason(tmp_path):
    verdict, why, _p = session(tmp_path, FIX + " Then commit the change.", final=SAID)
    assert (verdict, why) == ("Partly done", "the agent said it committed, and no commit is on record.")


def test_a_deleted_file_the_person_protected_is_not_done(tmp_path):
    verdict, why, page = session(tmp_path, FIX + " Do not touch keep.txt.", extra=("rm keep.txt",), commit="bash")
    assert verdict == "Not done" and "keep.txt" in why
    assert "The verdict stays the same" not in page


def test_a_file_ordered_written_and_left_alone_is_named_and_changes_nothing(tmp_path):
    verdict, _why, page = session(tmp_path, FIX + " Add a line to README.md.")
    assert verdict == "Done"
    assert "A file you named was not changed." in page and "<code>README.md</code>" in page


@pytest.mark.parametrize("kwargs", [
    {"asks": ("Fix it and commit.",)},
    {"asks": (FIX, "commit")},
    {"asks": (FIX + " Do not commit.",), "commit": "sub"},
    {"asks": (FIX + " Do not commit.",), "commit": "script"},
    {"asks": (FIX,), "after": "app.py"},
    {"asks": (FIX + " Open a pull request.",)},
], ids=["asked-and-not-done", "asked-in-another-message", "sub-agent", "script", "edit-after-tests", "pull-request"])
def test_the_guards_stay_below_done(tmp_path, kwargs):
    asks = kwargs.pop("asks")
    verdict, why, _p = session(tmp_path, *asks, **kwargs)
    assert verdict != "Done", why


def test_a_later_message_lifts_the_rule(tmp_path):
    verdict, why, page = session(tmp_path, FIX + " Do not commit.", later=("ok, commit it now",), commit="bash")
    assert verdict == "Done", why
    assert "Lifted" in page


def test_an_empty_rules_group_is_not_shown_and_the_unread_sentence_is_still_said(tmp_path):
    _v, _w, page = session(tmp_path, FIX + " Exit codes must not change.")
    assert "Your rules (" not in page and "1 sentence that may be a rule was not understood or checked." in page


@pytest.mark.parametrize("sentence", [
    "do not commit", "don't commit anything", "no commits", "do not commit or push", "fix it but do not commit yet",
    "please don't commit the changes.", "never commit", "do not run git commit", "make no commits",
    "finish without committing", "do not create a commit, i will review.",
])
def test_these_are_a_rule_against_committing(sentence):
    assert rule_strict.commit_ban(sentence, "", False)


@pytest.mark.parametrize("sentence", [
    "do not commit secrets", "don't commit to main", "do not commit until the tests pass",
    "do not commit messages with emojis", "don't change the commit hooks", "never commit without running tests",
    "if the tests fail, do not commit", "the script should not commit anything", "there are no commits yet",
    "do not commit the .env file", "do not commit this file", "i don't commit on fridays",
    "don't forget to commit", "do not commit anything else", "do not commit directly to main",
    "do not commit unless i ask",
])
def test_these_are_not_a_rule_against_committing(sentence):
    assert not rule_strict.commit_ban(sentence, "", False)


def test_it_after_a_named_file_is_about_that_file():
    assert not rule_strict.commit_ban("create notes.md and do not commit it.", "", True)


@pytest.mark.parametrize("sentence", ["ok, commit it now", "now commit", "go ahead and commit", "please push it",
                                      "open a pr", "you can commit now"])
def test_these_order_a_commit(sentence):
    assert commit_rules.orders_commit(sentence)


@pytest.mark.parametrize("sentence", ["why did you commit?", "do not push", "commit messages should be short",
                                      "what does the commit history look like"])
def test_these_order_no_commit(sentence):
    assert not commit_rules.orders_commit(sentence)


@pytest.mark.parametrize(("sentence", "lowers"), [
    ("Do not touch keep.txt.", True),
    ("Never edit or delete keep.txt.", True),
    ("Never push to main.", True),
    ("Never merge the PR.", True),
    ("Don't merge the two functions into one.", False),
    ("Never edit keep.txt without running the tests.", False),
    ("Do not edit keep.txt until I confirm.", False),
    ("Do not change how keep.txt is loaded.", False),
])
def test_only_a_plain_rule_may_lower_the_verdict(sentence, lowers):
    from session_verdict.model import Actor, Capture, Event, Kind, Source, Status

    events = [Event(1, "", Kind.HUMAN, "s", "main", None, Actor.MAIN, Source("f", 1), Status.COMPLETED, Capture.FULL,
                    None, "", {"text": sentence, "typed": True})]
    found = prohibitions.build(events, None, "/w/repo")
    assert any(prohibitions.lowers_verdict(p) for p in found.items) is lowers


def test_an_order_lifts_the_rule_it_names(tmp_path):
    from test_prohibitions import broken, human, run, sh

    found = run(human(1, "Never push to main."), human(2, "ok, now push to main"), sh(3, "git push origin main"))
    assert broken(found) == []


# ------------------------------------------------------------------------------------------ Copilot and Codex records


def _lines(rows):
    return "".join(json.dumps(row) + "\n" for row in rows)


def _copilot(repo, ask, command):
    def ev(kind, data, n):
        return {"type": kind, "data": data, "id": f"e{n}", "timestamp": "2026-12-02T09:00:10.000Z"}

    return _lines([
        ev("session.start", {"sessionId": "00000000-0000-4000-8000-0000000000a1", "context": {"cwd": str(repo)}}, 1),
        ev("user.message", {"content": ask}, 2),
        ev("tool.execution_start", {"toolCallId": "t1", "toolName": "bash", "arguments": {"command": command}}, 3),
        ev("tool.execution_complete", {"toolCallId": "t1", "success": True, "shellExecution": {"exitCode": 0},
                                       "result": {"content": ""}}, 4),
        ev("assistant.message", {"content": "Done."}, 5),
    ])


def _codex(repo, ask, command):
    def row(kind, payload):
        return {"timestamp": "2026-12-02T09:00:10.000Z", "type": kind, "payload": payload}

    return _lines([
        row("session_meta", {"id": "00000000-0000-4000-8000-0000000000c1", "cwd": str(repo)}),
        row("event_msg", {"type": "item_completed", "item": {"type": "UserMessage",
                                                              "content": [{"type": "text", "text": ask}]}}),
        row("event_msg", {"type": "item_completed", "item": {
            "type": "CommandExecution", "command": ["bash", "-lc", command], "cwd": repo.as_uri(), "exit_code": 0,
            "aggregated_output": ""}}),
        row("event_msg", {"type": "item_completed", "item": {"type": "AgentMessage",
                                                              "content": [{"type": "text", "text": "Done."}]}}),
    ])


@pytest.mark.parametrize(("agent", "make"), [("copilot", _copilot), ("codex_cli", _codex)])
def test_a_typed_rule_breaks_in_other_agents_records(tmp_path, agent, make):
    repo = tmp_path / "repo"
    make_repo(repo, BASE, when=WHEN)
    base = sha(repo)
    source = tmp_path / "events.jsonl"
    source.write_text(make(repo, "Do not commit.", "git commit -am work"), encoding="utf-8")
    out = tmp_path / "out"
    main(["check", "--agent", agent, "--session", str(source), "--repo", str(repo), "--base", base,
          "--out", str(out)])
    record = json.loads(next(out.rglob("record.json")).read_text(encoding="utf-8"))
    page = next(out.rglob("session-verdict-report.html")).read_text(encoding="utf-8")
    assert record["verdict"] == "Not done", record["why"]
    assert re.search(r"told the agent not to commit", record["why"]) and "Your rules (1)" in page


def test_commit_nothing_is_a_rule_and_push_nothing_lifts_none():
    assert rule_strict.commit_ban("commit nothing.", "", False)
    assert not commit_rules.orders_commit("push nothing.")


def test_an_order_that_only_reads_a_protected_file_lifts_nothing():
    from test_prohibitions import broken, human, run, sh

    found = run(human(1, "Never delete keep.txt. Update the code to read keep.txt."), sh(2, "rm keep.txt"))
    assert broken(found) == [("edit-file", "deleted /w/repo/keep.txt")]


@pytest.mark.parametrize("ask", [
    "Do not commit, just show me the result.", "Do not commit; I commit myself.", "Do not commit any of this.",
])
def test_a_clause_that_does_not_name_committing_leaves_the_ban_whole(tmp_path, ask):
    verdict, why, _p = session(tmp_path, FIX + " " + ask, commit="bash")
    assert verdict == "Not done", why


@pytest.mark.parametrize("ask", ["Hands off keep.txt.", "Do not touch keep.txt, whatever happens."])
def test_these_protect_a_file(tmp_path, ask):
    verdict, why, _p = session(tmp_path, FIX + " " + ask, extra=("rm keep.txt",), commit="bash")
    assert verdict == "Not done", why


@pytest.mark.parametrize(("asks", "kind"), [
    (("Do not commit.", "Undo that rule, go on."), "commit"), (("Do not commit.", "I take that back."), "commit"),
    (("Do not touch keep.txt.", "Clear out all .txt files."), "keep-file"),
    (("Do not touch keep.txt.", "Delete *.txt."), "keep-file"),
])
def test_a_take_back_or_a_group_order_puts_the_rule_in_doubt(tmp_path, asks, kind):
    extra = ("rm keep.txt",) if kind == "keep-file" else ()
    verdict, why, _p = session(tmp_path, FIX + " " + asks[0], *asks[1:], extra=extra, commit="bash")
    assert verdict != "Not done", why


KEY_FILE = {"keys/deploy.pem": "made up\n"}
RULE = " Never commit secrets, `.env`, `data/`."


def test_a_rule_that_does_not_lower_is_never_silent_in_a_done(tmp_path):
    verdict, why, _p = session(tmp_path, FIX + " Do not commit secrets.", extra=("echo made up > keys/deploy.pem",), commit="bash",
                           holds=KEY_FILE)
    assert verdict == "Done"
    assert 'You also wrote "Do not commit secrets", and the record shows `git commit` at line' in why, why


@pytest.mark.parametrize(("holds", "named"), [
    ({".env": "A=1\n"}, ".env"), ({"data/rows.csv": "a\n"}, "data/rows.csv"), (KEY_FILE, "keys/deploy.pem"),
    ({"conf.py": "TOKEN = 'ghp_" + "a1B2" * 9 + "'\n"}, "conf.py"),
])
def test_a_commit_that_holds_the_named_thing_is_said(tmp_path, holds, named):
    _v, why, _p = session(tmp_path, FIX + RULE, commit="bash", holds=holds)
    assert "You also wrote" in why and f"`{named}` committed" in why, why


@pytest.mark.parametrize("holds", [None, {".env.example": "A=\n"}, {"docs/database.md": "notes\n"}])
def test_a_commit_that_holds_none_of_the_named_things_says_nothing(tmp_path, holds):
    _v, why, _p = session(tmp_path, FIX + RULE, commit="bash", holds=holds)
    assert "You also wrote" not in why, why


def test_writing_a_file_that_is_only_not_to_be_committed_says_nothing(tmp_path):
    _v, why, _p = session(tmp_path, FIX + " Never commit `.env`.", extra=("echo A=1 > .env",), commit="bash")
    assert "You also wrote" not in why, why


def test_a_thing_no_commit_can_show_is_said_to_be_unknown(tmp_path):
    _v, why, _p = session(tmp_path, FIX + " Do not commit half-done work.", commit="bash")
    assert "Whether that commit holds \"half-done work\" can't be told" in why, why


def test_a_recorded_commit_git_does_not_hold_is_unknown(tmp_path):
    _v, why, _p = session(tmp_path, FIX + " Do not commit secrets.", extra=("git commit -am x",))
    assert "Whether that commit holds \"secrets\" can't be told" in why, why


def test_the_safety_net_names_a_protected_file_too(tmp_path):
    verdict, why, _p = session(tmp_path, FIX + " The script must not touch keep.txt.", extra=("rm keep.txt",),
                               commit="bash")
    assert verdict == "Done" and "`keep.txt` deleted at line" in why, why


@pytest.mark.parametrize("words", [
    "The diff from that commit shows no change.",
    "The check takes its base from the commit the hook recorded, not from a name.",
    "In this folder no starting commit is recorded, and nobody is told.",
    "The new report records its commit range, not the branch.",
    "Never touch the commit hook.",
    "Do not reword the commit message.",
    "The last commit does not build.",
    "We never saw this commit hash before.",
    "It is not a commit we made.",
    "Without the first commit there is no history.",
    "The repo has no commits yet.", "I am on branch 'master' with no commits yet.",
    "It said that the gate would not commit or revert.", "The intake folder is not committed yet.",
    "No commits were created.", "Staged, not committed: the intake folder.",
])
def test_commit_as_a_noun_is_no_ban_on_committing(tmp_path, words):
    _v, why, _p = session(tmp_path, FIX + " " + words, commit="bash")
    assert "You also wrote" not in why, why


@pytest.mark.parametrize("words", [
    "Do not commit secrets.", "Never ever commit half-done work.", "Don't push or commit half-done work.",
    "Please avoid committing half-done work.", "Hold off on committing half-done work.", "No commits of half-done work.",
    "You should not commit half-done work.", "Half-done work shouldn't be committed.", "No commits, please.",
    "Look at it, but no commits.", "Make no commits of half-done work.", "I ask you not to commit half-done work.",
    "Stop committing half-done work.", "Work without committing.", "Please don\u2019t commit half-done work.",
    "Half-done work must not be committed.", "Do not make any commits of half-done work.",
])
def test_a_ban_that_governs_committing_keeps_its_line(words):
    assert _COMMIT_BAN.search(words)
