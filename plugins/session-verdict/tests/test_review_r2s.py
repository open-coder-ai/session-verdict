"""PR 11 security round 2: state root group rule and swap, linear redaction and scrub, new secret shapes."""
import os
import subprocess
import time
from dataclasses import replace

import pytest
from review_c import SID, check_main, done_session, repo_with
from test_export import all_claims, outcome
from test_report import timeline
from test_review_b_redaction import _finishes

from session_verdict import cli
from session_verdict.cli import UsageError
from session_verdict.export import record_json
from session_verdict.text import redact, scrub


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """HOME, the Claude config folder and the state root in tmp paths."""
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def grant(folder, sid):
    """Windows: give the SID (Everyone S-1-1-0, Users S-1-5-32-545) write on the folder: the form of chmod o+w / g+w."""
    subprocess.run(["icacls", str(folder), "/grant", f"*{sid}:W"], check=True, capture_output=True)


def state_root(tmp_path):
    """The folder the state rules apply to, made empty: the state home on POSIX; on Windows session-verdict's own folder
    below it, because the home may be writable by others there and only that folder is vetted."""
    home = tmp_path / "state"
    home.mkdir()
    if os.name != "nt":
        return home
    root = home / "session-verdict"
    root.mkdir()
    return root


# T1: the state root group rule

@pytest.mark.parametrize("mode", [0o700, 0o755, 0o775, 0o770])
def test_a_state_root_closed_to_others_and_writable_only_by_the_own_group_works(isolated, tmp_path, mode):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    (tmp_path / "state").mkdir()
    os.chmod(tmp_path / "state", mode)
    assert check_main(repo) == 0
    assert (tmp_path / "state" / "session-verdict" / SID / "session-verdict-report.html").is_file()


def test_a_group_writable_state_root_of_a_foreign_group_is_refused(isolated, tmp_path, monkeypatch, capsys):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    root = state_root(tmp_path)
    if os.name == "nt":  # a group that is not the user's: Users, given write
        grant(root, "S-1-5-32-545")
    else:
        os.chmod(root, 0o775)
        monkeypatch.setattr(os, "getgid", lambda: os.stat(root).st_gid + 1)
    assert check_main(repo) == 2
    assert "not yours" in capsys.readouterr().err and list(root.iterdir()) == []


@pytest.mark.parametrize("mode", [0o777, 0o1777, 0o757, 0o702])
def test_a_world_writable_state_root_is_refused(isolated, tmp_path, capsys, mode):
    repo = repo_with(tmp_path)
    done_session(tmp_path, repo)
    root = state_root(tmp_path)
    if os.name == "nt":  # mode bits mean nothing on Windows: the same state is write given to Everyone
        grant(root, "S-1-1-0")
    else:
        os.chmod(root, mode)
    assert check_main(repo) == 2
    assert "by others" in capsys.readouterr().err and list(root.iterdir()) == []


def _held_root_cannot_be_swapped(root, repo):
    """Windows form of "a swap after the open is refused": the swap itself fails, because a folder that is held open
    cannot be renamed (an OSError), and the folder is still where it was."""
    with pytest.raises(OSError):
        fd = cli._open_state_root(root, repo)  # the patched _vet_root tries the swap and its rename fails
        os.close(fd)
    assert root.is_dir() and not root.is_symlink()


# T7: a swap between the check and the open

def test_a_state_root_swapped_after_it_was_opened_is_refused(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    root = tmp_path / "state"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    real = cli._vet_root

    def swap(fd, where):
        real(fd, where)
        os.rename(root, tmp_path / "moved")
        os.symlink(elsewhere, root)

    monkeypatch.setattr(cli, "_vet_root", swap)
    if os.name == "nt":  # the same property: NTFS refuses to rename the held folder, so no swap can happen
        _held_root_cannot_be_swapped(root, repo)
        assert list(elsewhere.iterdir()) == []
        return
    with pytest.raises(UsageError, match="changed while it was opened"):
        cli._open_state_root(root, repo)
    assert list(elsewhere.iterdir()) == []


def test_a_swap_is_caught_without_proc_by_comparing_the_folder_with_the_path(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    root = tmp_path / "state"
    real = cli._vet_root

    def swap(fd, where):
        real(fd, where)
        os.rename(root, tmp_path / "moved")
        root.mkdir(mode=0o700)

    monkeypatch.setattr(cli, "_vet_root", swap)
    monkeypatch.setattr(os.path, "exists", lambda p: False)
    if os.name == "nt":
        _held_root_cannot_be_swapped(root, repo)
        return
    with pytest.raises(UsageError, match="changed while it was opened"):
        cli._open_state_root(root, repo)


def test_a_root_that_was_moved_into_the_repo_is_refused(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    root = tmp_path / "state"
    real = cli._vet_root

    def swap(fd, where):
        real(fd, where)
        os.rename(root, repo / "state")
        root.mkdir(mode=0o700)

    monkeypatch.setattr(cli, "_vet_root", swap)
    if os.name == "nt":
        _held_root_cannot_be_swapped(root, repo)
        assert not (repo / "state").exists()
        return
    with pytest.raises(UsageError):
        cli._open_state_root(root, repo)


# T2: redaction of wrapped secrets is linear

def test_four_megabytes_of_wrapped_secrets_are_redacted_in_seconds():
    unit = "ghp_" + "a" * 20 + "\\\n" + "a" * 20 + " x\n"
    text = unit * (4_000_000 // len(unit))
    start = time.perf_counter()
    out = redact(text)
    elapsed = time.perf_counter() - start
    assert out.count("[REDACTED]") == text.count("ghp_") and "ghp_" not in out
    assert elapsed < 20, elapsed


def test_a_wrapped_secret_is_replaced_once_and_the_text_around_it_stays():
    secret = "ghp_" + "a" * 20 + "\\\n" + "a" * 16
    assert redact(f"a {secret} b") == "a [REDACTED] b"


# T4: scrub is one regex pass

def test_scrub_of_a_fifteen_megabyte_token_takes_seconds():
    text = "ab\u200bcd" * 3_000_000
    start = time.perf_counter()
    cleaned, dropped = scrub(text)
    elapsed = time.perf_counter() - start
    assert dropped == 3_000_000 and cleaned == "abcd" * 3_000_000
    assert elapsed < 10, elapsed


# T5: more shapes

PW = "hunt" + "er2xyz"


@pytest.mark.parametrize("command", [
    f"mysql -u root -p{PW} -h db app",
    f"mysqldump -p{PW} app",
    f"sshpass -p {PW} ssh me@host",
    f"sshpass -p '{PW}' ssh me@host",
    f"docker login -u me -p {PW} registry.example.com",
    f"docker login registry.example.com --password {PW}",
    f"curl -ualice:{PW} https://x/y",
    f"curl -s -u alice:{PW} https://x/y",
    f"curl -H 'Cookie: session={PW}; theme=dark' https://x/y",
    f"curl --cookie sid={PW} https://x/y",
], ids=["mysql", "mysqldump", "sshpass", "sshpass_quoted", "docker_p", "docker_password", "curl_attached",
        "curl_spaced", "cookie_header", "cookie_option"])
def test_new_secret_shapes_are_redacted_in_text_and_in_the_record(command):
    assert PW not in redact(command) and "[REDACTED]" in redact(command)
    o = outcome()
    tl = timeline(o)
    event = tl.events[0]
    tl.events[0] = replace(event, detail={**event.detail, "command": command})
    assert PW not in record_json(o, tl, all_claims(o))


@pytest.mark.parametrize("command", ["ssh -i ~/.ssh/id_ed25519 host", "mkdir -p out/dir", "mysql -p", "mysql --version",
                                     "sshpass -f file ssh host", "docker login registry.example.com"])
def test_the_new_option_patterns_leave_ordinary_commands_alone(command):
    assert redact(command) == command


@pytest.mark.parametrize("text", ["mysql " * 150_000, "sshpass " * 100_000, "docker login " * 70_000,
                                  "curl -u " * 110_000, "curl " * 180_000, "Cookie:" * 120_000, "--cookie " * 100_000,
                                  "mysql -h " * 100_000, "sshpass -x " * 80_000])
def test_the_new_patterns_do_not_backtrack(text):
    assert _finishes_all(text)


def _finishes_all(text):
    """Whether every redaction pattern returns on text within a second."""
    import json
    from pathlib import Path
    data = Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "redaction.json"
    names = {"mysql_password_attached", "sshpass_password", "login_password", "cookie_header", "cookie_option",
             "user_option", "key_value", "pass_value"}
    return all(_finishes(e["pattern"], text, 2.0) for e in json.loads(data.read_text())["patterns"] if e["name"] in names)


# T6: ordinary words after key: and pass: stay

@pytest.mark.parametrize("text", ["pass: 12 tests", "key: lookup", "pass: true", "primary key: id", "sort -u a:b",
                                  "docker run -u root:root img", "pass: none", "key: 42"])
def test_ordinary_text_is_not_over_redacted(text):
    assert redact(text) == text


@pytest.mark.parametrize("text", [f"key: {PW}", f"pass: {PW}", "key=lookup", "pass=true", f'"key": "{PW}"',
                                  "key: Hunter", f"curl -u alice:{PW} x", "key: abcdefghijklmn"])
def test_a_real_looking_value_after_key_or_pass_is_still_redacted(text):
    assert "[REDACTED]" in redact(text)
