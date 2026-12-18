"""SV-D13d: `check` reads the base the SessionStart hook recorded, labelled, and refuses what it can detect."""
import json
import os
import re

import pytest
from gitfix import commit_all, run, sha, write
from htmltext import report_text
from test_cli import PASS, PY, SETTING, SID, SID2, WHEN, done_session, isolated, repo_with, state  # noqa: F401

from session_verdict.cli import main
from session_verdict.gitrepo import epoch
from session_verdict.model import Verdict

T_AGENT = "2026-12-01T09:10:00Z"
AT = "2026-12-01T09:30:00Z"  # when the hook wrote the record
WEAK = {"schema": 1, "commands": {"test": [PY, "-c", f"print({PASS!r})"]}}
STRONG_FAIL = {"schema": 1, "commands": {"test": [PY, "-c", "import sys; print('1 failed in 0.1s'); sys.exit(1)"]}}


def work(tmp_path, setting=SETTING, name="repo"):
    """A repo whose main holds the setting, then one agent commit; return (repo, base commit, head commit)."""
    repo = repo_with(tmp_path, setting=setting, name=name)
    base = sha(repo)
    write(repo, {"app.py": "x = 2\n"})
    return repo, base, commit_all(repo, "agent work", T_AGENT)


def body(repo, head, *, sid=SID, source="startup", at=AT, top=None, count=None, **extra):
    """The record the hook writes (basefile.py), as a dict."""
    real = os.path.realpath(repo)
    entry = {"top": top or real, "git_common_dir": os.path.join(real, ".git"), "head": head, "branch": "main",
             "reflog_count": count if count is not None else int(run(repo, "rev-list", "-g", "--count", "HEAD")),
             "dirty": False}
    return {"schema": 1, "session_id": sid, "source": source, "at": at, "repos": [entry], "cwd": str(repo),
            "transcript_path": None, **extra}


def put(tmp_path, content, sid=SID):
    """Write base.json for the session as the hook would: mode 0600 in the session's state folder."""
    folder = state(tmp_path, sid)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / "base.json"
    data = content if isinstance(content, bytes) else (json.dumps(content) + "\n").encode()
    path.write_bytes(data)
    os.chmod(path, 0o600)
    stamp = epoch(AT)  # the file looks as old as the record says, so the mtime hint stays quiet unless a test sets it
    os.utime(path, (stamp, stamp))
    return path


def checked(tmp_path, repo, *extra, sid=SID):
    """Run `check` for the session and return (record.json as a dict, the report's text on one line)."""
    done_session(tmp_path, repo, sid)
    assert main(["check", "--session", sid, "--repo", str(repo), *extra]) == 0
    record = json.loads(state(tmp_path, sid).joinpath("record.json").read_text(encoding="utf-8"))
    return record, " ".join(report_text(state(tmp_path, sid).joinpath("report.html")).split())


def no_recovery(monkeypatch):
    """Make a base from git history unavailable, so a test can pin what happens with no base at all."""
    from session_verdict import recover

    monkeypatch.setattr(recover, "recover", lambda top, timeline, started=None: recover.Recovered(None, None, "off"))


def codes(record):
    """The gap codes of a record."""
    return [g["code"] for g in record["gaps"]]


def never_independent(text):
    """Every word `independent` in the text is the phrase `not independent`."""
    return all(text[max(0, m.start() - 4):m.start()] == "not " for m in re.finditer(r"\bindependent\b", text))


# done-when 1: a recorded base re-runs and the footer says what it is

def test_a_recorded_base_re_runs_and_is_labelled(tmp_path):
    repo, base, _ = work(tmp_path)
    put(tmp_path, body(repo, base))
    record, text = checked(tmp_path, repo)
    assert [r["name"] for r in record["reruns"]] == ["setup", "test"] and record["verdict"] == Verdict.DONE.value
    assert re.search(rf"\| base {base[:7]} \(recorded by the hook at {AT}, not independent\) \| run outside the session ", text)
    assert "late" not in text.split("| base ")[1].split(" | run ")[0]
    assert never_independent(text) and "base_not_recorded" not in codes(record)
    assert not any(c.startswith("base_") for c in codes(record))


def test_a_linked_session_folder_is_refused_by_the_reader(tmp_path):
    from session_verdict.basefile import read_record

    repo, base, _ = work(tmp_path)
    _linked_folder(tmp_path, repo, base, None)
    got = read_record(SID, repo, repo)
    assert got.state == "refused" and "is a link or cannot be opened" in got.reason


def test_a_recorded_base_read_for_the_in_session_run(tmp_path, monkeypatch, capsys):
    repo, base, _ = work(tmp_path)
    put(tmp_path, body(repo, base))
    done_session(tmp_path, repo)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.chdir(repo)
    assert main(["check", "--in-session"]) == 0
    assert capsys.readouterr().out.startswith("Session verdict: Done")
    record = json.loads(state(tmp_path).joinpath("record.json").read_text(encoding="utf-8"))
    assert len(record["reruns"]) == 2
    assert re.search(r"\(recorded by the hook at .*, not independent\) \| run in-session ",
                     " ".join(report_text(state(tmp_path).joinpath("report.html")).split()))


def test_the_setting_is_read_from_the_recorded_commit_not_from_head(tmp_path):
    repo, base, _ = work(tmp_path)
    write(repo, {".session-verdict.json": json.dumps(STRONG_FAIL)})
    commit_all(repo, "agent weakens nothing, strengthens the file", T_AGENT)
    put(tmp_path, body(repo, base))
    record, _ = checked(tmp_path, repo)
    assert record["verdict"] == Verdict.DONE.value and all(r["outcome"] != "failed" for r in record["reruns"])


def test_a_record_written_by_the_real_hook_command_is_read(tmp_path, monkeypatch):
    from session_verdict import basefile

    repo, base, _ = work(tmp_path)
    hook = {"hook_event_name": "SessionStart", "session_id": SID, "source": "startup", "cwd": str(repo),
            "transcript_path": str(tmp_path / "t.jsonl")}
    import io

    basefile.run(io.BytesIO(json.dumps(hook).encode()))
    written = json.loads(state(tmp_path).joinpath("base.json").read_text(encoding="utf-8"))
    assert written["repos"][0]["head"] != base  # the hook ran after the agent's commit: HEAD
    put_back = body(repo, base)
    state(tmp_path).joinpath("base.json").unlink()
    put(tmp_path, put_back)
    record, text = checked(tmp_path, repo)
    assert len(record["reruns"]) == 2 and "recorded by the hook" in text


# done-when 2: each detectable tamper is refused, with the reason, and nothing is re-run

def _absent(tmp_path, repo, base, head):
    return None


def _malformed(tmp_path, repo, base, head):
    put(tmp_path, b'{"schema": 1, "session_id": ')


def _not_json_object(tmp_path, repo, base, head):
    put(tmp_path, b"[1, 2]\n")


def _empty(tmp_path, repo, base, head):
    put(tmp_path, b"")


def _wrong_schema(tmp_path, repo, base, head):
    put(tmp_path, {**body(repo, base), "schema": 2})


def _extra_key(tmp_path, repo, base, head):
    put(tmp_path, {**body(repo, base), "run": "rm -rf ~"})


def _duplicate_key(tmp_path, repo, base, head):
    text = json.dumps(body(repo, base))
    put(tmp_path, (text[:-1] + ', "schema": 1}').encode())


def _wrong_session(tmp_path, repo, base, head):
    put(tmp_path, body(repo, base, sid=SID2))


def _wrong_top(tmp_path, repo, base, head):
    put(tmp_path, body(repo, base, top=str(tmp_path / "elsewhere")))


def _no_repo_recorded(tmp_path, repo, base, head):
    put(tmp_path, {**body(repo, base), "repos": [], "note": "cwd is not inside a git work tree"})


def _not_a_commit(tmp_path, repo, base, head):
    put(tmp_path, body(repo, "0" * 40))


def _a_tree(tmp_path, repo, base, head):
    put(tmp_path, body(repo, run(repo, "rev-parse", "main^{tree}").strip()))


def _not_hex(tmp_path, repo, base, head):
    put(tmp_path, body(repo, "main"))


def _not_an_ancestor(tmp_path, repo, base, head):
    run(repo, "checkout", "-q", "-b", "side", base)
    write(repo, {"side.txt": "s\n"})
    side = commit_all(repo, "side", T_AGENT)
    run(repo, "checkout", "-q", "main")
    put(tmp_path, body(repo, side))


def _symlink(tmp_path, repo, base, head):
    real = tmp_path / "real-base.json"
    real.write_text(json.dumps(body(repo, base)), encoding="utf-8")
    state(tmp_path).mkdir(parents=True, mode=0o700)
    os.symlink(real, state(tmp_path) / "base.json")


def _linked_folder(tmp_path, repo, base, head):
    other = tmp_path / "other-folder"
    other.mkdir(mode=0o700)
    other.joinpath("base.json").write_text(json.dumps(body(repo, base)), encoding="utf-8")
    state(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    os.symlink(other, state(tmp_path))


def _hard_linked(tmp_path, repo, base, head):
    path = put(tmp_path, body(repo, base))
    os.link(path, tmp_path / "second-name")


def _other_owner(tmp_path, repo, base, head):
    if not hasattr(os, "getuid") or os.getuid() != 0:
        pytest.skip("changing the owner needs root")
    os.chown(put(tmp_path, body(repo, base)), 12345, -1)


def _too_big(tmp_path, repo, base, head):
    put(tmp_path, b" " * 70000)


def _not_a_file(tmp_path, repo, base, head):
    state(tmp_path).mkdir(parents=True, mode=0o700)
    (state(tmp_path) / "base.json").mkdir()


REFUSED = [
    (_malformed, "not valid JSON"),
    (_not_json_object, "fixed keys"),
    (_empty, "is empty"),
    (_wrong_schema, "schema this version does not read"),
    (_extra_key, "fixed keys"),
    (_duplicate_key, "not valid JSON"),
    (_wrong_session, "for another session"),
    (_wrong_top, "no base was recorded for"),
    (_no_repo_recorded, "no base was recorded for"),
    (_not_a_commit, "is not a commit in this repo"),
    (_a_tree, "is not a commit in this repo"),
    (_not_hex, "is not a commit id"),
    (_not_an_ancestor, "is not an ancestor of HEAD"),
    (_symlink, "is a link or cannot be opened"),
    (_hard_linked, "more than one link"),
    (_other_owner, "belongs to another user"),
    (_too_big, "is larger than"),
    (_not_a_file, "is not a plain file"),
]


@pytest.mark.parametrize("tamper, reason", REFUSED, ids=[t.__name__.strip("_") for t, _ in REFUSED])
def test_a_detectable_tamper_is_refused_with_its_reason_and_nothing_is_re_run(tmp_path, tamper, reason):
    repo, base, head = work(tmp_path)
    tamper(tmp_path, repo, base, head)
    record, text = checked(tmp_path, repo)
    assert record["reruns"] == []
    assert "base_record_refused" in codes(record) and "base_not_recorded" not in codes(record)
    line = next(g["text"] for g in record["gaps"] if g["code"] == "base_record_refused")
    assert reason in line and "nothing was re-run from it" in line
    assert "recorded by the hook" not in text.split("Session ")[-1] and never_independent(text)


def test_an_absent_record_prints_the_reason_and_today_s_rules_apply(tmp_path, monkeypatch):
    no_recovery(monkeypatch)  # the rules with no base at all; the recovered one is tested in test_recover_base.py
    repo, _, _ = work(tmp_path)
    record, text = checked(tmp_path, repo)
    assert record["reruns"] == [] and "base_not_recorded" in codes(record)
    line = next(g for g in record["gaps"] if g["code"] == "base_not_recorded")
    assert line["text"].startswith("No base was recorded for this session") and line["affects"] == ["reruns"]
    assert "the check cannot tell which" in line["text"] and "plugin installed" in line["next_step"]
    assert "did not run" not in line["text"].replace("(it did not run", "")
    assert never_independent(text)  # and the verdict is what no record gives: the next test compares it


@pytest.mark.parametrize("tamper", [t for t, _ in REFUSED] + [_absent], ids=lambda t: t.__name__.strip("_"))
def test_a_refused_or_absent_record_leaves_the_verdict_as_no_record_gives_it(tmp_path, tamper, monkeypatch):
    no_recovery(monkeypatch)  # an absent record is now followed by a recovered base (SV-ANY-SESSION); not here
    repo, base, head = work(tmp_path)
    tamper(tmp_path, repo, base, head)
    record, _ = checked(tmp_path, repo)
    repo2, _, _ = work(tmp_path, name="plain")
    record2, _ = checked(tmp_path, repo2, sid=SID2)
    key = re.compile(r"repos[/\\][0-9a-f]{32}\.json")  # each repo has its own per-repo file name
    assert (record["verdict"], key.sub("KEY", record["why"])) == (record2["verdict"], key.sub("KEY", record2["why"]))


# done-when 3: what cannot be detected is accepted, and labelled, never "independent"

def test_an_older_ancestor_is_accepted_and_labelled(tmp_path):
    repo, _, _ = work(tmp_path)
    older = commit_all(repo, "second", T_AGENT)  # an ancestor of HEAD that is not the session's real start
    write(repo, {"app.py": "x = 3\n"})
    commit_all(repo, "third", T_AGENT)
    put(tmp_path, body(repo, older))
    record, text = checked(tmp_path, repo)
    assert len(record["reruns"]) == 2
    assert re.search(rf"base {older[:7]} \(recorded by the hook at {AT}, not independent\)", text)
    assert never_independent(text) and not any(c.startswith("base_") for c in codes(record))


def test_a_commit_made_in_the_session_is_accepted_and_labelled(tmp_path):
    repo, _, _ = work(tmp_path)
    write(repo, {".session-verdict.json": json.dumps(WEAK)})
    forged = commit_all(repo, "agent writes its own setting", "2026-12-01T09:05:00Z")
    put(tmp_path, body(repo, forged))
    record, text = checked(tmp_path, repo)
    assert len(record["reruns"]) == 1 and re.search(r"\(recorded by the hook at .*, not independent\)", text)
    assert never_independent(text)


# D7: a record whose source is not startup is late, still re-runs, and says so

@pytest.mark.parametrize("source", ["resume", "clear", "compact", "fork"])
def test_a_late_record_re_runs_and_says_it_is_late(tmp_path, source):
    repo, base, _ = work(tmp_path)
    put(tmp_path, body(repo, base, source=source))
    record, text = checked(tmp_path, repo)
    assert len(record["reruns"]) == 2
    assert f"(recorded by the hook at {AT}, late: written after {source}, so earlier work is not covered, not " \
           "independent)" in text
    late = next(g for g in record["gaps"] if g["code"] == "base_recorded_late")
    assert f"`{source}`" in late["text"] and "earlier work" in late["text"] and late["affects"] == []
    assert never_independent(text)


def test_a_startup_record_is_not_late(tmp_path):
    repo, base, _ = work(tmp_path)
    put(tmp_path, body(repo, base, source="startup"))
    record, text = checked(tmp_path, repo)
    assert "base_recorded_late" not in codes(record) and "late" not in text.split("| base ")[1].split(" | run ")[0]


# hints print and never change a verdict

def test_hints_are_printed_and_change_nothing(tmp_path):
    clean_repo, base, _ = work(tmp_path)
    put(tmp_path, body(clean_repo, base))
    clean, _ = checked(tmp_path, clean_repo)
    repo, base, _ = work(tmp_path, name="hinted")
    path = put(tmp_path, body(repo, base, at="2026-12-01T08:00:00Z", count=10 ** 6, sid=SID2), SID2)
    os.utime(path, (1_900_000_000, 1_900_000_000))  # earlier than the agent's commit, a far mtime, a long reflog
    record, text = checked(tmp_path, repo, sid=SID2)
    hints = [g for g in record["gaps"] if g["code"] == "base_hint"]
    assert len(hints) == 3 and all(g["affects"] == [] and "a hint only" in g["text"] for g in hints)
    assert (record["verdict"], record["why"], record["reruns"]) == (clean["verdict"], clean["why"], clean["reruns"])
    assert "recorded by the hook" in text and never_independent(text)


# done-when 4: a typed --base still wins and is still independent

def test_a_typed_base_wins_over_a_record_and_is_independent(tmp_path):
    repo, base, _ = work(tmp_path)
    write(repo, {".session-verdict.json": json.dumps(WEAK)})
    forged = commit_all(repo, "agent writes its own setting", "2026-12-01T09:05:00Z")
    put(tmp_path, body(repo, forged))
    record, text = checked(tmp_path, repo, "--base", base)
    assert re.search(rf"\| base {base[:7]} \(from `--base`\) \|", text)
    assert "recorded by the hook" not in text and not any(c.startswith("base_") for c in codes(record))
    assert [r["name"] for r in record["reruns"]] == ["setup", "test"]


def test_a_typed_base_never_reads_the_record(tmp_path):
    repo, base, _ = work(tmp_path)
    put(tmp_path, b"not json at all")
    record, text = checked(tmp_path, repo, "--base", base)
    assert not any(c.startswith("base_") for c in codes(record)) and "(from `--base`)" in text


def test_a_ref_given_as_base_is_still_not_independent_and_the_record_is_not_used(tmp_path):
    repo, base, _ = work(tmp_path)
    put(tmp_path, body(repo, base))
    record, text = checked(tmp_path, repo, "--base", "main")
    assert "a ref the agent could change, not independent" in text and "recorded by the hook" not in text
    assert record["reruns"] == []


# the reader makes nothing and runs nothing

def test_reading_a_record_makes_no_folder_and_leaves_the_file_alone(tmp_path):
    from session_verdict.basefile import read_record

    repo, base, _ = work(tmp_path)
    assert read_record(SID, repo, repo).state == "absent"
    assert not (tmp_path / "state").exists()
    path = put(tmp_path, body(repo, base))
    before = (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino)
    got = read_record(SID, repo, repo)
    assert (got.state, got.head, got.source, got.at) == ("found", base, "startup", AT)
    assert before == (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino)


def test_the_record_s_text_is_data_and_is_scrubbed_in_the_reason(tmp_path):
    repo, base, _ = work(tmp_path)
    marker = tmp_path / "ran"
    evil = f"$(touch {marker})\u202e;`touch {marker}`"
    put(tmp_path, body(repo, base, top=evil))
    record, _ = checked(tmp_path, repo)
    assert not marker.exists() and record["reruns"] == []
    line = next(g["text"] for g in record["gaps"] if g["code"] == "base_record_refused")
    assert "\u202e" not in line
