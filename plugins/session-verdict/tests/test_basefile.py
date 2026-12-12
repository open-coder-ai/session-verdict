"""SV-D13a: the recorder that a SessionStart hook runs. It writes base.json once, appends later firings to
base-events.jsonl, prints nothing and exits 0 on every path. The input fixtures are from the docs, not witnessed."""
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from gitfix import commit_all, make_repo, run, sha

from session_verdict import basefile
from session_verdict.cli import check, main
from session_verdict.model import Verdict

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "hook_input"
BIN = Path(__file__).resolve().parent.parent / "bin" / "session-verdict"
SID = "7b1e5a6f-0000-4000-8000-0000000000d1"
WHEN = "2026-12-01T09:00:00Z"
AT = "2026-12-11T10:00:00Z"
SOURCES = ("startup", "resume", "clear", "compact", "fork")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """HOME and the state folder in tmp paths; the clock fixed."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(basefile, "_now", lambda: AT)
    return home


def make(tmp_path, name="repo") -> Path:
    """A repo on main with one commit."""
    repo = tmp_path / name
    make_repo(repo, {"app.py": "x = 1\n"}, when=WHEN)
    return repo


def hook_input(source: str, cwd: Path | str) -> dict:
    """The fixture for a source, with @CWD@ replaced; the `_provenance` key stays (the hook never sends it)."""
    text = (FIXTURES / f"session_start_{source}.json").read_text(encoding="utf-8").replace("@CWD@", json.dumps(str(cwd))[1:-1])
    return json.loads(text)


def feed(monkeypatch, payload) -> None:
    """Make stdin hold payload (bytes, or a dict as JSON)."""
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))


def record(monkeypatch, capsys, payload, argv=("record-base",)) -> int:
    """Run the command in this process and assert it printed nothing; return its exit code."""
    feed(monkeypatch, payload)
    code = main(list(argv))
    out = capsys.readouterr()
    assert (out.out, out.err) == ("", "")
    return code


def state_dir(tmp_path, sid=SID) -> Path:
    """The session's state folder."""
    return tmp_path / "state" / "session-verdict" / sid


def spawn(tmp_path, payload, extra_env=None, args=("record-base",), bin_path=BIN, timeout=120):
    # type: (...) -> subprocess.CompletedProcess
    """Run bin/session-verdict as the hook would, in its own process, with the test's HOME and state folder."""
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_SESSION_ID"}
    env.update({"HOME": str(tmp_path / "home"), "USERPROFILE": str(tmp_path / "home"),
                "XDG_STATE_HOME": str(tmp_path / "state"),
                "SESSION_VERDICT_TEST_WINDOWS": "1",  # test-only: the entry script refuses Windows until SV-W8
                **(extra_env or {})})
    env = {k: v for k, v in env.items() if v is not None}  # a None in extra_env removes the variable
    return subprocess.run([sys.executable, "-I", str(bin_path), *args], input=data, capture_output=True, env=env,
                          cwd=tmp_path, timeout=timeout, check=False)


def silent(done: subprocess.CompletedProcess) -> None:
    """The hook's contract: exit 0, nothing on stdout (it would enter the model's context), nothing on stderr."""
    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


def expected(repo: Path, source: str, **more) -> bytes:
    """The bytes base.json must hold for a repo made by make() and the fixture for source."""
    top = os.path.realpath(repo)
    entry = {"top": top, "git_common_dir": os.path.join(top, ".git"), "head": sha(repo), "branch": "main",
             "reflog_count": int(run(repo, "rev-list", "-g", "--count", "HEAD").strip()), "dirty": False}
    body = {"schema": 1, "session_id": SID, "source": source, "at": AT, "repos": [entry], "cwd": str(repo),
            "transcript_path": hook_input(source, repo)["transcript_path"], **more}
    return (json.dumps(body, separators=(",", ":")) + "\n").encode("ascii")


# the file: written once, exactly

def test_a_startup_input_writes_the_exact_file(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    assert record(monkeypatch, capsys, hook_input("startup", repo)) == 0
    target = state_dir(tmp_path) / "base.json"
    assert target.read_bytes() == expected(repo, "startup")
    if os.name != "nt":  # mode bits mean nothing on Windows: the file inherits the folder's access list
        assert oct(target.stat().st_mode & 0o777) == "0o600"
    assert not (state_dir(tmp_path) / "base-events.jsonl").exists()


def test_the_base_is_a_commit_id_never_a_ref_name(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input("startup", repo))
    entry = json.loads((state_dir(tmp_path) / "base.json").read_text())["repos"][0]
    assert entry["head"] == sha(repo) and len(entry["head"]) == 40 and entry["branch"] == "main"


def test_a_dirty_tree_is_recorded_as_dirty(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    (repo / "new.txt").write_text("untracked\n")
    record(monkeypatch, capsys, hook_input("startup", repo))
    assert json.loads((state_dir(tmp_path) / "base.json").read_text())["repos"][0]["dirty"] is True


def test_a_detached_head_records_a_null_branch(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    run(repo, "checkout", "-q", "--detach")
    record(monkeypatch, capsys, hook_input("startup", repo))
    entry = json.loads((state_dir(tmp_path) / "base.json").read_text())["repos"][0]
    assert entry["branch"] is None and entry["head"] == sha(repo)


def test_a_subfolder_cwd_records_the_top_of_the_repo(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    (repo / "sub").mkdir()
    record(monkeypatch, capsys, hook_input("startup", repo / "sub"))
    body = json.loads((state_dir(tmp_path) / "base.json").read_text())
    assert body["repos"][0]["top"] == os.path.realpath(repo) and body["cwd"] == str(repo / "sub")


# a later firing never replaces it

@pytest.mark.parametrize("source", SOURCES)
def test_a_second_input_of_any_source_leaves_the_file_and_appends_one_event(tmp_path, monkeypatch, capsys, source):
    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input("startup", repo))
    target = state_dir(tmp_path) / "base.json"
    before = target.read_bytes()
    before_stat = target.stat()
    commit_all(repo, "agent work", "2026-12-02T09:00:00Z")
    record(monkeypatch, capsys, hook_input(source, repo))
    assert target.read_bytes() == before
    assert (target.stat().st_ino, target.stat().st_mtime_ns) == (before_stat.st_ino, before_stat.st_mtime_ns)
    lines = (state_dir(tmp_path) / "base-events.jsonl").read_text().splitlines()
    assert [json.loads(x) for x in lines] == [
        {"schema": 1, "session_id": SID, "source": source, "at": AT, "head": sha(repo)}]


def test_each_later_firing_adds_one_line(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    for source in ("startup", "resume", "compact", "clear"):
        record(monkeypatch, capsys, hook_input(source, repo))
    lines = (state_dir(tmp_path) / "base-events.jsonl").read_text().splitlines()
    assert [json.loads(x)["source"] for x in lines] == ["resume", "compact", "clear"]


@pytest.mark.parametrize("source", ("resume", "clear", "compact", "fork"))
def test_a_first_input_that_is_not_startup_is_written_with_its_own_source(tmp_path, monkeypatch, capsys, source):
    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input(source, repo))
    assert (state_dir(tmp_path) / "base.json").read_bytes() == expected(repo, source)


def test_a_link_at_base_json_is_not_followed_and_not_replaced(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    target = tmp_path / "elsewhere.txt"
    target.write_text("untouched\n")
    state_dir(tmp_path).mkdir(parents=True)
    os.symlink(target, state_dir(tmp_path) / "base.json")
    record(monkeypatch, capsys, hook_input("startup", repo))
    assert target.read_text() == "untouched\n" and os.path.islink(state_dir(tmp_path) / "base.json")


def test_a_dangling_link_at_base_json_is_not_created_through(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    away = tmp_path / "not-there.txt"
    state_dir(tmp_path).mkdir(parents=True)
    os.symlink(away, state_dir(tmp_path) / "base.json")
    record(monkeypatch, capsys, hook_input("startup", repo))
    assert not away.exists()


def test_a_link_at_the_events_file_is_not_followed(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input("startup", repo))
    away = tmp_path / "events-target.txt"
    away.write_text("untouched\n")
    os.symlink(away, state_dir(tmp_path) / "base-events.jsonl")
    record(monkeypatch, capsys, hook_input("resume", repo))
    assert away.read_text() == "untouched\n"


def test_the_events_file_stops_growing_at_its_cap(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input("startup", repo))
    events = state_dir(tmp_path) / "base-events.jsonl"
    events.write_bytes(b"x" * basefile.MAX_EVENTS)
    record(monkeypatch, capsys, hook_input("resume", repo))
    assert events.stat().st_size == basefile.MAX_EVENTS


# the state folder is vetted by the check's rules

def test_a_link_as_the_state_root_writes_nothing_and_exits_zero(tmp_path, monkeypatch):
    repo = make(tmp_path)
    away = tmp_path / "away"
    away.mkdir()
    os.symlink(away, tmp_path / "state")
    silent(spawn(tmp_path, hook_input("startup", repo)))
    assert list(away.iterdir()) == []


def test_a_link_as_the_session_verdict_folder_writes_nothing_and_exits_zero(tmp_path):
    repo = make(tmp_path)
    away = tmp_path / "away"
    away.mkdir()
    (tmp_path / "state").mkdir()
    os.symlink(away, tmp_path / "state" / "session-verdict")
    silent(spawn(tmp_path, hook_input("startup", repo)))
    assert list(away.iterdir()) == []


def test_a_link_as_the_session_folder_writes_nothing_and_exits_zero(tmp_path):
    repo = make(tmp_path)
    away = tmp_path / "away"
    away.mkdir()
    (tmp_path / "state" / "session-verdict").mkdir(parents=True)
    os.symlink(away, state_dir(tmp_path))
    silent(spawn(tmp_path, hook_input("startup", repo)))
    assert list(away.iterdir()) == []


def test_a_link_in_an_ancestor_of_the_state_root_is_fine_as_the_check_allows_it(tmp_path):
    repo = make(tmp_path)
    real = tmp_path / "real-home"
    (real / ".local").mkdir(parents=True)
    os.symlink(real, tmp_path / "linked-home")
    done = spawn(tmp_path, hook_input("startup", repo), {"XDG_STATE_HOME": str(tmp_path / "linked-home" / ".local")})
    silent(done)
    assert (real / ".local" / "session-verdict" / SID / "base.json").is_file()


@pytest.mark.skipif(os.name == "nt", reason="stubs os.getuid, which has no meaning on Windows; the owner SID check "
                    "is tested with a stub token in test_winfs.py")
def test_a_folder_owned_by_another_user_writes_nothing_and_exits_zero(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    state_dir(tmp_path).mkdir(parents=True)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(tmp_path).st_uid + 1)
    assert record(monkeypatch, capsys, hook_input("startup", repo)) == 0
    assert list(state_dir(tmp_path).iterdir()) == []


def test_a_state_root_inside_the_repo_writes_nothing_and_exits_zero(tmp_path):
    repo = make(tmp_path)
    inside = repo / "state"
    done = spawn(tmp_path, hook_input("startup", repo), {"XDG_STATE_HOME": str(inside)})
    silent(done)
    assert not inside.exists() or list(inside.rglob("*")) == []
    assert run(repo, "status", "--porcelain").strip() == ""


@pytest.mark.skipif(os.name == "nt", reason="the access-list check of 'writable by others' is SV-W4; mode bits mean "
                    "nothing on Windows")
def test_a_session_folder_that_others_can_write_is_refused(tmp_path):
    repo = make(tmp_path)
    root = tmp_path / "state" / "session-verdict"
    root.mkdir(parents=True)
    os.chmod(tmp_path / "state", 0o777)
    silent(spawn(tmp_path, hook_input("startup", repo)))
    assert not (root / SID).exists()


# inputs that are not usable

def test_a_missing_cwd_writes_nothing_and_exits_zero(tmp_path):
    payload = hook_input("startup", tmp_path / "nowhere")
    silent(spawn(tmp_path, payload))
    assert not (tmp_path / "state").exists()
    del payload["cwd"]
    silent(spawn(tmp_path, payload))
    assert not (tmp_path / "state").exists()


def test_a_relative_cwd_writes_nothing_and_exits_zero(tmp_path):
    silent(spawn(tmp_path, hook_input("startup", "repo")))
    assert not (tmp_path / "state").exists()


def test_a_non_repo_cwd_records_that_the_hook_ran_and_found_no_repo(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    silent(spawn(tmp_path, hook_input("startup", plain)))
    body = json.loads((state_dir(tmp_path) / "base.json").read_text())
    assert body["repos"] == [] and body["note"] == basefile.NOTE_NOT_REPO and body["cwd"] == str(plain)


def test_a_repo_with_no_commits_records_no_repo_and_a_note(tmp_path):
    repo = tmp_path / "empty"
    repo.mkdir()
    run(repo, "init", "-q", "-b", "main")
    silent(spawn(tmp_path, hook_input("startup", repo)))
    body = json.loads((state_dir(tmp_path) / "base.json").read_text())
    assert body["repos"] == [] and body["note"] == basefile.NOTE_NO_COMMITS


@pytest.mark.parametrize("data", [
    b"", b"not json", b"[]", b"null", b"\xff\xfe", b"{", b'{"session_id": 1}', b"[" * 100000,
    b"x" * (basefile.MAX_INPUT + 10),
], ids=["empty", "text", "list", "null", "bad-utf8", "open-brace", "id-int", "deep-nesting", "oversize"])
def test_a_malformed_stdin_writes_nothing_and_exits_zero(tmp_path, data):
    silent(spawn(tmp_path, data))
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("change", [
    {"session_id": "../escape"}, {"session_id": "a/b/c/d/e/f/g"}, {"session_id": ""}, {"session_id": "short"},
    {"session_id": 7}, {"hook_event_name": "PreToolUse"}, {"hook_event_name": None}, {"source": "Startup"},
    {"source": ""}, {"source": 3}, {"cwd": ""}, {"cwd": "/x\u0000y"}, {"cwd": 5},
])
def test_an_input_with_an_unusable_field_writes_nothing_and_exits_zero(tmp_path, change):
    repo = make(tmp_path)
    silent(spawn(tmp_path, {**hook_input("startup", repo), **change}))
    assert not (tmp_path / "state").exists()


def test_a_transcript_path_that_is_not_text_is_recorded_as_null(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    record(monkeypatch, capsys, {**hook_input("startup", repo), "transcript_path": 5})
    assert json.loads((state_dir(tmp_path) / "base.json").read_text())["transcript_path"] is None


def test_extra_arguments_do_not_make_the_hook_fail(tmp_path):
    repo = make(tmp_path)
    silent(spawn(tmp_path, hook_input("startup", repo), args=("record-base", "--bogus", "x")))
    assert (state_dir(tmp_path) / "base.json").is_file()


def test_the_command_prints_nothing_and_returns_zero_when_it_raises(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)

    def boom(*_args, **_kwargs):
        raise RuntimeError("internal failure")

    monkeypatch.setattr(basefile, "_repo_entry", boom)
    assert record(monkeypatch, capsys, hook_input("startup", repo)) == 0
    assert not (tmp_path / "state").exists()


def test_the_record_base_command_is_listed_in_help(capsys):
    main([])  # no command prints the usage line, which lists the commands
    assert "record-base" in capsys.readouterr().err
    assert main(["--help"]) == 0
    assert "record-base" in capsys.readouterr().out


# nothing from the repo runs

def test_a_repo_whose_config_sets_fsmonitor_and_hooks_path_runs_neither(tmp_path):
    repo = make(tmp_path)
    marker = tmp_path / "marker"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\necho ran >> {marker}\n")
    script.chmod(0o755)
    hooks = tmp_path / "evil-hooks"
    hooks.mkdir()
    for name in ("post-checkout", "post-index-change", "pre-commit", "reference-transaction"):
        (hooks / name).write_text(f"#!/bin/sh\necho ran >> {marker}\n")
        (hooks / name).chmod(0o755)
    run(repo, "config", "core.fsmonitor", str(script))
    run(repo, "config", "core.hooksPath", str(hooks))
    silent(spawn(tmp_path, hook_input("startup", repo)))
    assert not marker.exists()
    body = json.loads((state_dir(tmp_path) / "base.json").read_text())
    assert body["repos"] == [] and body["note"].startswith(basefile.NOTE_UNSAFE)


def test_each_unsafe_key_alone_is_refused_without_running_it(tmp_path):
    for key in ("core.fsmonitor", "core.hooksPath"):
        repo = make(tmp_path, name=f"repo-{key}")
        marker = tmp_path / f"marker-{key}"
        script = tmp_path / f"{key}.sh"
        script.write_text(f"#!/bin/sh\necho ran >> {marker}\n")
        script.chmod(0o755)
        run(repo, "config", key, str(script) if key == "core.fsmonitor" else str(tmp_path))
        silent(spawn(tmp_path, {**hook_input("startup", repo), "session_id": f"sess-{key.replace('.', '-')}-00"}))
        assert not marker.exists()


def test_the_hook_does_not_write_into_the_repo(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    before = run(repo, "status", "--porcelain=v1", "--ignored").strip()
    record(monkeypatch, capsys, hook_input("startup", repo))
    assert run(repo, "status", "--porcelain=v1", "--ignored").strip() == before
    assert sha(repo) == json.loads((state_dir(tmp_path) / "base.json").read_text())["repos"][0]["head"]


# check leaves the recorder's files alone

def test_check_leaves_base_json_and_the_events_file_untouched(tmp_path, monkeypatch, capsys):
    from builders import SessionWriter

    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input("startup", repo))
    record(monkeypatch, capsys, hook_input("resume", repo))
    folder = state_dir(tmp_path)
    names = ("base.json", "base-events.jsonl")
    before = {n: ((folder / n).read_bytes(), (folder / n).stat().st_ino, (folder / n).stat().st_mtime_ns)
              for n in names}
    writer = SessionWriter(tmp_path / "config", str(repo), SID)
    writer.human("fix the app")
    writer.say("Done.")
    writer.finish()
    for _ in range(2):  # a second run removes and rewrites the check's own names again
        result = check(session_id=SID, repo=repo, base=None, children={}, out_dir=None, config=tmp_path / "config",
                       in_session=True)
        assert result.verdict in set(Verdict)
        after = {n: ((folder / n).read_bytes(), (folder / n).stat().st_ino, (folder / n).stat().st_mtime_ns)
                 for n in names}
        assert after == before
    assert (folder / "report.html").is_file() and (folder / "record.json").is_file()


# round 1 review: a FIFO, a hard link or another owner at base-events.jsonl; the deadline; the caps; $HOME as cwd

def started(tmp_path, repo):
    """base.json written by a startup input, so the next input appends an event."""
    silent(spawn(tmp_path, hook_input("startup", repo)))
    return state_dir(tmp_path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Windows has no FIFO: a pipe has no file-system name")
def test_a_fifo_at_the_events_file_does_not_block_the_hook(tmp_path):
    repo = make(tmp_path)
    folder = started(tmp_path, repo)
    os.mkfifo(folder / "base-events.jsonl")
    began = time.monotonic()
    silent(spawn(tmp_path, hook_input("resume", repo), timeout=30))
    assert time.monotonic() - began < 20 and stat_is_fifo(folder / "base-events.jsonl")


def stat_is_fifo(path) -> bool:
    """Whether path is still a FIFO."""
    import stat
    return stat.S_ISFIFO(os.lstat(path).st_mode)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Windows has no FIFO: a pipe has no file-system name")
def test_a_fifo_with_a_reader_at_the_events_file_is_not_written_to(tmp_path):
    repo = make(tmp_path)
    folder = started(tmp_path, repo)
    fifo = folder / "base-events.jsonl"
    os.mkfifo(fifo)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        silent(spawn(tmp_path, hook_input("resume", repo), timeout=30))
        assert os.read(reader, 100) == b""  # the hook opened it, saw a FIFO, wrote nothing and closed
    finally:
        os.close(reader)


def test_a_hard_link_at_the_events_file_is_not_appended_to(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input("startup", repo))
    other = tmp_path / "other-name.txt"
    other.write_text("untouched\n")
    os.link(other, state_dir(tmp_path) / "base-events.jsonl")
    record(monkeypatch, capsys, hook_input("resume", repo))
    assert other.read_text() == "untouched\n"


def test_an_events_file_that_is_not_the_users_is_not_appended_to(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input("startup", repo))
    monkeypatch.setattr(basefile, "_mine", lambda info: False)  # the ownership seam: the file reads as someone else's
    record(monkeypatch, capsys, hook_input("resume", repo))
    assert not (state_dir(tmp_path) / "base-events.jsonl").read_text()


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="chown to another user needs root")
def test_an_events_file_owned_by_another_user_is_not_appended_to(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input("startup", repo))
    events = state_dir(tmp_path) / "base-events.jsonl"
    events.write_text("")
    os.chown(events, 12345, 12345)
    record(monkeypatch, capsys, hook_input("resume", repo))
    assert events.read_text() == ""


def test_an_empty_base_json_is_left_as_it_is_and_the_firing_is_an_event(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    state_dir(tmp_path).mkdir(parents=True)
    (state_dir(tmp_path) / "base.json").write_bytes(b"")
    record(monkeypatch, capsys, hook_input("startup", repo))
    assert (state_dir(tmp_path) / "base.json").read_bytes() == b""
    assert len((state_dir(tmp_path) / "base-events.jsonl").read_text().splitlines()) == 1


def test_a_crash_while_writing_leaves_no_base_json_and_no_temporary_file(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)

    def boom(_fd):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", boom)
    assert record(monkeypatch, capsys, hook_input("startup", repo)) == 0
    assert list(state_dir(tmp_path).iterdir()) == []


def test_base_json_is_one_file_with_one_link_and_no_temporary_name_left(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input("startup", repo))
    assert [p.name for p in state_dir(tmp_path).iterdir()] == ["base.json"]
    assert (state_dir(tmp_path) / "base.json").stat().st_nlink == 1


# the deadline

@pytest.mark.skipif(os.name == "nt", reason="runs bin/session-verdict, which refuses Windows until SV-W8; the "
                    "deadline is tested through basefile.run in test_winfs.py")
def test_a_stdin_that_never_closes_ends_at_the_deadline_with_nothing_written(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path / "home"), "XDG_STATE_HOME": str(tmp_path / "state")}
    began = time.monotonic()
    proc = subprocess.Popen([sys.executable, "-I", str(BIN), "record-base"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    try:
        proc.stdin.write(b'{"session_id": ')  # a start, and then nothing more, with the pipe left open
        proc.stdin.flush()
        proc.wait(timeout=30)  # not communicate(): it would close stdin, which is the very thing being withheld
        took = time.monotonic() - began
        out, err = proc.stdout.read(), proc.stderr.read()
    finally:
        proc.kill()
        proc.wait()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()
    assert (proc.returncode, out, err) == (0, b"", b"")
    assert basefile.SECONDS - 0.5 < took < basefile.SECONDS + 10
    assert not (tmp_path / "state").exists()


@pytest.mark.skipif(os.name == "nt", reason="the fake git is a #!/bin/sh script, which CreateProcess cannot start; the "
                    "deadline itself is tested through basefile.run in test_winfs.py")
def test_a_git_that_sleeps_ends_at_the_deadline_and_the_file_says_so(tmp_path):
    repo = make(tmp_path)
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "git").write_text("#!/bin/sh\nsleep 60\n")
    (fake / "git").chmod(0o755)
    began = time.monotonic()
    silent(spawn(tmp_path, hook_input("startup", repo), {"PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"},
                 timeout=40))
    assert time.monotonic() - began < basefile.SECONDS + 15
    body = json.loads((state_dir(tmp_path) / "base.json").read_text())
    assert body["repos"] == [] and body["note"] == basefile.NOTE_TIMEOUT


# a broken or short limits file

def plugin_copy(tmp_path) -> Path:
    """A copy of bin/ and src/ the test may damage."""
    root = tmp_path / "plugin-copy"
    here = BIN.parent.parent
    for part in ("bin", "src"):
        shutil.copytree(here / part, root / part, ignore=shutil.ignore_patterns("__pycache__"))
    return root


@pytest.mark.parametrize("text", ["", "{", "[]", '{"max_base_repos": "x"}', "\u0000"],
                         ids=["empty", "open-brace", "list", "bad-value", "nul"])
def test_a_broken_limits_file_is_silent_and_exits_zero(tmp_path, text):
    root = plugin_copy(tmp_path)
    (root / "src" / "session_verdict" / "data" / "limits.json").write_text(text)
    repo = make(tmp_path)
    silent(spawn(tmp_path, hook_input("startup", repo), bin_path=root / "bin" / "session-verdict"))


def test_a_limits_file_without_the_recorders_keys_uses_the_defaults(tmp_path):
    root = plugin_copy(tmp_path)
    path = root / "src" / "session_verdict" / "data" / "limits.json"
    limits = json.loads(path.read_text())
    for key in [k for k in limits if k.startswith(("max_base", "max_hook", "base_"))]:
        del limits[key]
    path.write_text(json.dumps(limits))
    repo = make(tmp_path)
    silent(spawn(tmp_path, hook_input("startup", repo), bin_path=root / "bin" / "session-verdict"))
    body = json.loads((state_dir(tmp_path) / "base.json").read_bytes())
    assert {**body, "at": AT} == json.loads(expected(repo, "startup"))  # the clock cannot be fixed in a subprocess


def test_a_package_that_cannot_be_imported_is_silent_and_exits_zero(tmp_path):
    root = plugin_copy(tmp_path)
    (root / "src" / "session_verdict" / "basefile.py").write_text("raise RuntimeError('broken')\n")
    silent(spawn(tmp_path, hook_input("startup", make(tmp_path)), bin_path=root / "bin" / "session-verdict"))


def test_main_is_silent_and_returns_zero_when_basefile_cannot_be_imported(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "session_verdict.basefile", None)  # an import of it now raises ImportError
    assert main(["record-base"]) == 0
    out = capsys.readouterr()
    assert (out.out, out.err) == ("", "")


# a record over the cap still gets a file

def test_a_record_over_the_cap_is_still_written_with_a_note_and_the_head(tmp_path):
    root = plugin_copy(tmp_path)  # a copy whose cap is low, so a long transcript path takes it over (any OS path limit)
    path = root / "src" / "session_verdict" / "data" / "limits.json"
    limits = json.loads(path.read_text())
    limits["max_base_file_bytes"] = 3000
    path.write_text(json.dumps(limits))
    repo = make(tmp_path)
    payload = {**hook_input("startup", repo), "transcript_path": "/" + chr(0x1F600) * 300}  # 3,600 escaped bytes
    silent(spawn(tmp_path, payload, bin_path=root / "bin" / "session-verdict"))
    data = (state_dir(tmp_path) / "base.json").read_bytes()
    body = json.loads(data)
    assert len(data) <= 3000
    assert body["transcript_path"] is None and body["note"] == f"{basefile.NOTE_CUT}: transcript_path"
    assert body["repos"][0]["head"] == sha(repo) and body["cwd"] == str(repo)


def test_a_record_still_over_the_cap_loses_more_fields_in_a_fixed_order(monkeypatch):
    hook = {"session_id": SID, "source": "startup", "cwd": "/" + "d" * 4000, "transcript_path": "/" + "t" * 4000}
    entry = {"top": "/" + "a" * 4000, "git_common_dir": "/" + "b" * 4000, "head": "0" * 40, "branch": "main",
             "reflog_count": 1, "dirty": False}
    sizes = {}
    for cap in (14000, 10000, 6000, 3000):
        monkeypatch.setattr(basefile, "MAX_FILE", cap)
        data = basefile._base_bytes(hook, [dict(entry)], None, AT)
        body = json.loads(data)
        sizes[cap] = (len(data), body.get("note"))
        assert len(data) <= cap and body["session_id"] == SID
    assert sizes[14000][1] == f"{basefile.NOTE_CUT}: transcript_path"
    assert sizes[10000][1] == f"{basefile.NOTE_CUT}: transcript_path, cwd"
    assert sizes[6000][1] == f"{basefile.NOTE_CUT}: transcript_path, cwd, git_common_dir"
    assert sizes[3000][1] == f"{basefile.NOTE_CUT}: transcript_path, cwd, git_common_dir, repos"


def test_a_record_inside_the_cap_has_no_note(tmp_path, monkeypatch, capsys):
    repo = make(tmp_path)
    record(monkeypatch, capsys, hook_input("startup", repo))
    assert "note" not in json.loads((state_dir(tmp_path) / "base.json").read_text())


# a cwd that is a home folder, not a repo

def test_a_non_repo_cwd_that_is_home_still_gets_a_file_under_the_default_state_folder(tmp_path):
    home = tmp_path / "home"
    root = home / "AppData" / "Local" if os.name == "nt" else home / ".local" / "state"  # %LOCALAPPDATA% on Windows
    state = root / "session-verdict" / SID / "base.json"
    silent(spawn(tmp_path, hook_input("startup", home), {"XDG_STATE_HOME": None, "LOCALAPPDATA": None,
                                                           "HOME": str(home)}))
    body = json.loads(state.read_text())
    assert body["repos"] == [] and body["note"] == basefile.NOTE_NOT_REPO and body["cwd"] == str(home)


def test_a_home_that_is_a_repo_still_refuses_a_state_folder_inside_it(tmp_path):
    home = tmp_path / "home"
    make_repo(home, {"app.py": "x = 1\n"}, when=WHEN)
    silent(spawn(tmp_path, hook_input("startup", home), {"XDG_STATE_HOME": None, "HOME": str(home)}))
    assert not (home / ".local").exists()
    assert run(home, "status", "--porcelain").strip() == ""


def test_a_repo_whose_config_cannot_be_read_safely_still_refuses_a_state_folder_inside_it(tmp_path):
    home = tmp_path / "home"
    make_repo(home, {"app.py": "x = 1\n"}, when=WHEN)
    run(home, "config", "core.fsmonitor", "true")
    silent(spawn(tmp_path, hook_input("startup", home), {"XDG_STATE_HOME": None, "HOME": str(home)}))
    assert not (home / ".local").exists()


def test_the_recorder_leaves_the_git_timeout_as_it_found_it(tmp_path, monkeypatch, capsys):
    from session_verdict import gitrepo

    before = gitrepo._TIMEOUT
    record(monkeypatch, capsys, hook_input("startup", make(tmp_path)))
    assert gitrepo._TIMEOUT == before
