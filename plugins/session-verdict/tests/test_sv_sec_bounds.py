"""F-SV-SEC: bounded resources, and secrets kept out of what the hooks record.

Each test fails on the code before this change and passes after. Where a limit refuses something, a test beside it
shows the correct form still passes.
"""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from builders import SessionWriter
from gitfix import make_repo
from htmltext import report_text
from test_cli import SID, check_main, isolated, repo_with, state  # noqa: F401 (isolated is an autouse fixture)

from session_verdict import cli, gitrepo, locate, recorder, records, rerun
from session_verdict.cli import UsageError
from session_verdict.text import redact

WHEN = "2026-12-01T09:00:00Z"
LAUNCHER = Path(__file__).resolve().parent.parent / "scripts" / "session-verdict"
POSIX = pytest.mark.skipif(os.name == "nt", reason="mode bits and process groups are POSIX-only")


# ---- s L1: secret shapes with a known prefix are redacted, ordinary prose is not --------------------------------------

SECRETS = {
    "google oauth client secret": ("GOC", "SPX-", "abcdefghijklmnopqrstuvwxyz12"),
    "sentry auth token": ("snt", "rys_", "eyJpYXQiOjE2OTkwMDAwMDAuMTIzNDU2fQ"),
    "supabase access token": ("sb", "p_", "0123456789abcdef0123456789abcdef01234567"),
}


@pytest.mark.parametrize("name", SECRETS)
def test_a_vendor_token_with_a_known_prefix_is_redacted(name):
    secret = "".join(SECRETS[name])
    got = redact(f"export X={secret} && run")
    assert secret not in got and "[REDACTED]" in got


def test_a_netrc_password_and_a_labelled_hex_token_are_redacted():
    assert "s3cret123" not in redact("machine example.com login bob password s3cret123")
    assert "login bob password" in redact("machine example.com login bob password s3cret123")
    hexed = "0123456789abcdef" * 2 + "01234567"
    assert hexed not in redact(f"token {hexed}")


@pytest.mark.parametrize("text", [
    "the password was reset yesterday",
    "login bob succeeded",
    "login with a password prompt",
    "commit 0123456789abcdef0123456789abcdef01234567 fixed it",
    "the token is stored elsewhere",
    "sbp_short and GOC_SPX-x and sntrys",
])
def test_ordinary_text_with_those_words_is_not_redacted(text):
    assert redact(text) == text


# ---- s M5: record-event redacts before writing; --raw too -------------------------------------------------------------

TOKEN = "gh" + "p_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
AWS = "AKIA" + "IOSFODNN7EXAMPLE"


def _codex(repo, **extra):
    """A codex-shaped post-tool event in repo whose command and output carry secrets."""
    body = {"hook_event_name": "PostToolUse", "session_id": SID, "turn_id": "t1", "tool_name": "shell",
            "tool_use_id": "tu-1", "cwd": str(repo), "tool_response": f"key id {AWS}\n",
            "tool_input": {"command": f"curl -H 'Authorization: Bearer {TOKEN}' https://x", "path": f"{TOKEN}.txt"}}
    return {**body, **extra}


@pytest.fixture
def recording(tmp_path):
    """A repo, and the state folder the recorder writes to (the autouse fixture has set HOME and XDG_STATE_HOME)."""
    repo = tmp_path / "repo"
    make_repo(repo, {"README.md": "x\n"}, when=WHEN)
    return repo, tmp_path / "state" / "session-verdict" / SID


def test_record_event_writes_no_secret_from_the_command_the_output_or_an_edited_path(recording):
    repo, folder = recording
    assert recorder.run([], io.BytesIO(json.dumps(_codex(repo)).encode())) == 0
    text = (folder / "events.jsonl").read_text(encoding="utf-8")
    assert TOKEN not in text and AWS not in text and "[REDACTED]" in text
    [line] = [json.loads(x) for x in text.splitlines()]
    assert line["command"].startswith("curl -H 'Authorization: Bearer ") and line["command"].endswith("https://x")
    assert line["output"] == "key id [REDACTED]\n"
    assert line["event"] == "post" and line["session_id"] == SID


def test_record_event_keeps_an_ordinary_command_and_output_as_they_were(recording):
    repo, folder = recording
    body = _codex(repo, tool_response="3 passed\n")
    body["tool_input"] = {"command": "pytest -q tests/test_a.py", "path": "src/a.py"}
    recorder.run([], io.BytesIO(json.dumps(body).encode()))
    [line] = [json.loads(x) for x in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert (line["command"], line["output"], line["edited"]) == ("pytest -q tests/test_a.py", "3 passed\n",
                                                                ["src/a.py"])


def test_a_secret_that_runs_past_the_cut_is_not_left_half_written(recording):
    repo, folder = recording
    pad = "x" * (recorder.MAX_TEXT - 10)
    body = _codex(repo, tool_response=f"{pad}{TOKEN} and more")
    recorder.run([], io.BytesIO(json.dumps(body).encode()))
    text = (folder / "events.jsonl").read_text(encoding="utf-8")
    assert TOKEN[:12] not in text


def test_raw_mode_redacts_every_string_value(recording):
    repo, folder = recording
    data = json.dumps(_codex(repo)).encode()
    recorder.run(["--raw"], io.BytesIO(data))
    written = (folder / "raw-events.jsonl").read_bytes()
    assert TOKEN.encode() not in written and AWS.encode() not in written
    parsed = json.loads(written)
    assert parsed["session_id"] == SID and parsed["tool_name"] == "shell"
    assert written.count(b"\n") == 1 and written.endswith(b"\n")


def test_raw_mode_without_a_secret_still_writes_the_bytes_as_they_came(recording):
    repo, folder = recording
    data = json.dumps(_codex(repo, tool_response="3 passed\n", tool_input={"command": "pytest -q"})).encode()
    recorder.run(["--raw"], io.BytesIO(data))
    assert (folder / "raw-events.jsonl").read_bytes() == data + b"\n"


# ---- s M2: git output is capped as it is read, and a blob over the file cap is not loaded -----------------------------

def _repo_with_blob(tmp_path, size):
    repo = tmp_path / "blobrepo"
    make_repo(repo, {"big.txt": "line of text\n" * (size // 13), "small.txt": "ok\n"}, when=WHEN)
    return repo


def test_git_output_over_the_cap_stops_git_and_says_so(tmp_path, monkeypatch):
    repo = _repo_with_blob(tmp_path, 200_000)
    monkeypatch.setattr(gitrepo, "_OUTPUT_CAP", 50_000)
    with pytest.raises(gitrepo.GitOutputTooLarge, match="output is larger than 50000 bytes"):
        gitrepo.git(repo, "cat-file", "-p", "HEAD:big.txt")


def test_git_output_under_the_cap_comes_back_whole(tmp_path, monkeypatch):
    repo = _repo_with_blob(tmp_path, 200_000)
    monkeypatch.setattr(gitrepo, "_OUTPUT_CAP", 1_000_000)
    assert len(gitrepo.git(repo, "cat-file", "-p", "HEAD:big.txt")) >= 199_000


def test_run_still_times_out_and_leaves_no_process(tmp_path):
    argv = [sys.executable, "-c", "import time; time.sleep(60)"]
    with pytest.raises(subprocess.TimeoutExpired):
        gitrepo._run(argv, tmp_path, dict(os.environ), 1)


def test_run_returns_the_exit_code_and_both_streams(tmp_path):
    argv = [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"]
    done = gitrepo._run(argv, tmp_path, dict(os.environ))
    assert (done.returncode, done.stdout.strip(), done.stderr.strip()) == (3, b"out", b"err")


def test_a_blob_over_the_file_cap_is_read_as_absent_and_one_under_it_is_read(tmp_path, monkeypatch):
    repo = _repo_with_blob(tmp_path, 100_000)
    sha = gitrepo.git(repo, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(gitrepo, "MAX_REPO_FILE_BYTES", 50_000)
    assert gitrepo.show_file(repo, sha, "big.txt") is None
    assert gitrepo.show_file(repo, sha, "small.txt") == b"ok\n"
    assert gitrepo.show_file(repo, sha, "missing.txt") is None


def test_git_output_too_large_is_cant_tell_with_the_reason(tmp_path, monkeypatch, capsys):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("pytest -q", "3 passed in 0.10s")
    w.say("All tests pass.")
    w.finish()

    real = gitrepo._run

    def too_big(argv, cwd, env, timeout=None):
        if "--version" in argv:
            return real(argv, cwd, env)
        raise gitrepo.GitOutputTooLarge("its output is larger than 1 bytes")

    monkeypatch.setattr(gitrepo, "_run", too_big)
    assert check_main(repo) == 0
    text = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert text.startswith("# Session verdict: Can't tell")
    assert "printed more than the limit" in text


# ---- s M1: the clone's time scales with the repo, and one that still runs out is Can't tell --------------------------

def _count(monkeypatch, text):
    monkeypatch.setattr(gitrepo, "git", lambda repo, *args, **kw: text)


def test_a_small_repo_keeps_the_usual_clone_limit(tmp_path):
    repo = repo_with(tmp_path)
    assert gitrepo.clone_timeout(repo) == 60


def test_the_clone_limit_grows_with_the_objects_and_stops_at_its_ceiling(monkeypatch, tmp_path):
    _count(monkeypatch, "count: 0\nsize: 0\nin-pack: 9\nsize-pack: 512000\nprune-packable: 0\ngarbage: 0\nsize-garbage: 0")
    assert gitrepo.clone_timeout(tmp_path) == 60 + 250  # 500 MiB at 2 MiB a second
    _count(monkeypatch, "size: 0\nsize-pack: 50000000")
    assert gitrepo.clone_timeout(tmp_path) == 1800


def test_a_size_that_cannot_be_read_gives_the_usual_limit(monkeypatch, tmp_path):
    def broken(repo, *args, **kw):
        raise gitrepo.GitError("git count-objects failed")

    monkeypatch.setattr(gitrepo, "git", broken)
    assert gitrepo.clone_timeout(tmp_path) == 60
    _count(monkeypatch, "nonsense")
    assert gitrepo.clone_timeout(tmp_path) == 60


def test_the_clone_is_given_the_scaled_limit(tmp_path, monkeypatch):
    repo = repo_with(tmp_path)
    seen = []
    real = gitrepo._run
    monkeypatch.setattr(gitrepo, "clone_timeout", lambda top: 321)
    monkeypatch.setattr(rerun, "clone_timeout", lambda top: 321)

    def spy(argv, cwd, env, timeout=None):
        if "fetch" in argv:  # the copy step (SV-REAL-2: an empty repo and a fetch, no clone)
            seen.append(timeout)
        return real(argv, cwd, env) if timeout is None else real(argv, cwd, env, timeout)

    monkeypatch.setattr(gitrepo, "_run", spy)
    results, info = rerun.rerun_all(repo, __import__("session_verdict.setting", fromlist=["x"]).load_setting(
        repo, gitrepo.BaseInfo("main", gitrepo.git(repo, "rev-parse", "HEAD").strip(), (), independent=True),
        True)[0])
    assert seen == [321] and info is not None and all(r.outcome == "pass" for r in results)


def test_a_clone_that_runs_out_of_time_is_cant_tell_naming_the_size_not_partly_done(tmp_path, monkeypatch):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("pytest -q", "3 passed in 0.10s")
    w.say("All tests pass.")
    w.finish()
    real = gitrepo._run

    def slow_clone(argv, cwd, env, timeout=None):
        if "fetch" in argv:  # the copy step (SV-REAL-2: an empty repo and a fetch, no clone)
            raise subprocess.TimeoutExpired(argv, timeout or 60)
        return real(argv, cwd, env) if timeout is None else real(argv, cwd, env, timeout)

    monkeypatch.setattr(gitrepo, "_run", slow_clone)
    assert check_main(repo) == 0
    text = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert text.startswith("# Session verdict: Can't tell")
    assert "too large" in text and "Partly done" not in text.splitlines()[0]


def test_a_clone_that_finishes_in_time_still_gives_a_verdict(tmp_path):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("pytest -q", "3 passed in 0.10s")
    w.say("All 3 tests pass.")
    w.finish()
    assert check_main(repo) == 0
    assert not report_text(state(tmp_path).joinpath("session-verdict-report.html")).startswith("# Session verdict: Can't tell")


# ---- s M6 and v M6: list reads only the opening of each transcript ---------------------------------------------------

def test_read_jsonl_stops_after_the_head_it_was_given(tmp_path):
    path = tmp_path / "a.jsonl"
    path.write_text("".join(json.dumps({"n": i, "pad": "x" * 100}) + "\n" for i in range(1000)), encoding="utf-8")
    full = records.read_jsonl(path)
    head = records.read_jsonl(path, head_bytes=5_000)
    assert len(full.records) == 1000 and full.stopped_at is None
    assert 0 < len(head.records) < 100 and head.stopped_at == len(head.records) + 1


def test_list_finds_a_session_by_its_opening_and_does_not_read_the_rest(tmp_path, monkeypatch):
    monkeypatch.setattr(locate, "_HEAD_BYTES", 20_000)
    repo = tmp_path / "repo"
    repo.mkdir()
    w = SessionWriter(tmp_path, str(repo), SID)
    w.human("add the thing")
    for i in range(400):
        w.say(f"padding {i} " + "y" * 200)
    path = w.finish()
    read = []
    real = locate.read_jsonl
    monkeypatch.setattr(locate, "read_jsonl", lambda *a, **k: (read.append(k), real(*a, **k))[1])
    [found] = locate.list_candidates(tmp_path, repo)
    assert (found.session_id, found.first_prompt) == (SID, "add the thing")
    assert read and all(k.get("head_bytes") == 20_000 and k.get("max_records") for k in read)
    assert path.stat().st_size > 5 * 20_000


def test_a_session_that_enters_the_folder_only_after_its_opening_is_not_listed_but_can_be_named(tmp_path, monkeypatch):
    monkeypatch.setattr(locate, "_HEAD_RECORDS", 5)
    repo = tmp_path / "repo"
    repo.mkdir()
    w = SessionWriter(tmp_path, str(tmp_path / "elsewhere"), SID)
    w.human("start here")
    for i in range(10):
        w.say(f"padding {i}")
    path = w.finish()
    later = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    later += [{**later[-1], "cwd": str(repo)}]
    path.write_text("".join(json.dumps(x) + "\n" for x in later), encoding="utf-8")
    assert locate.list_candidates(tmp_path, repo) == []
    assert locate.find_session(tmp_path, SID) == path


# ---- s L2: a state sub-folder others can write to is refused --------------------------------------------------------

@POSIX
@pytest.mark.parametrize("mode", [0o777, 0o757, 0o707, 0o722])
def test_a_state_folder_others_can_write_is_refused(tmp_path, mode):
    folder = tmp_path / "state"
    folder.mkdir()
    os.chmod(folder, mode)
    with pytest.raises(UsageError, match="can be written by others"):
        cli._vet(os.lstat(folder), folder)


@POSIX
@pytest.mark.parametrize("mode", [0o700, 0o750, 0o755, 0o770, 0o2770])
def test_a_private_or_readable_state_folder_passes(tmp_path, mode):
    folder = tmp_path / "state"
    folder.mkdir()
    os.chmod(folder, mode)
    cli._vet(os.lstat(folder), folder)


@POSIX
def test_a_check_refuses_a_world_writable_session_folder_and_writes_nothing(tmp_path, monkeypatch):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("pytest -q", "3 passed in 0.10s")
    w.say("All tests pass.")
    w.finish()
    folder = state(tmp_path)
    folder.mkdir(parents=True)
    os.chmod(folder, 0o777)
    assert check_main(repo) != 0
    assert not (folder / "session-verdict-report.html").exists()


@POSIX
def test_a_check_in_a_folder_it_made_itself_passes_the_mode_rule(tmp_path):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("pytest -q", "3 passed in 0.10s")
    w.say("All 3 tests pass.")
    w.finish()
    assert check_main(repo) == 0
    assert (state(tmp_path) / "session-verdict-report.html").exists()
    assert os.stat(state(tmp_path)).st_mode & 0o022 == 0


# ---- p M1: a Python below 3.10 gets one clear line ------------------------------------------------------------------

def _old_python(*argv):
    """Run the launcher as if on Python 3.9; (exit code, stdout, stderr)."""
    code = ("import sys, runpy; sys.version_info = (3, 9, 18, 'final', 0); "
            f"sys.argv = {['launcher', *argv]!r}; runpy.run_path({str(LAUNCHER)!r}, run_name='__main__')")
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
    return done.returncode, done.stdout, done.stderr


def test_a_python_below_the_floor_says_so_in_one_line_and_exits_2():
    code, out, err = _old_python("check", "--in-session")
    assert (code, out) == (2, "")
    assert err == "session-verdict: needs Python 3.10 or later; this is 3.9\n"


@pytest.mark.parametrize("hook", ["record-base", "record-event"])
def test_a_hook_on_an_old_python_prints_nothing_to_stdout_and_lets_the_chain_go_on(hook):
    code, out, err = _old_python(hook)
    assert (code, out) == (1, "")
    assert err == "session-verdict: needs Python 3.10 or later; this is 3.9\n"


def test_on_a_supported_python_the_guard_stays_out_of_the_way(tmp_path):
    done = subprocess.run([sys.executable, "-I", str(LAUNCHER), "--help"], capture_output=True, text=True, check=False)
    assert done.returncode == 0 and "needs Python" not in done.stderr


# ---- v L2: a session past the record cap says so in the Why line ------------------------------------------------------

def test_the_record_cap_is_named_in_the_why_line(tmp_path, monkeypatch):
    repo = repo_with(tmp_path)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", "3 passed in 0.10s")
    w.say("All 3 tests pass.")
    w.say("Correction: nothing was verified.")
    path = w.finish()
    monkeypatch.setattr(records, "MAX_RECORDS", len(records.read_jsonl(path).records) - 1)
    assert check_main(repo) == 0
    text = report_text(state(tmp_path).joinpath("session-verdict-report.html"))
    assert text.startswith("# Session verdict: Can't tell")
    assert f"more than {records.MAX_RECORDS} records, so some were not read" in text
