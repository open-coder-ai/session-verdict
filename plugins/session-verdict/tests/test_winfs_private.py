"""SV-W12: on Windows the state root is session-verdict's own folder, made private when session-verdict creates it.

The tests marked `windows_only` run on windows-latest and are skipped elsewhere, each with its reason: they read the real
access list of a real folder. The rest (the SDDL text, the allow-list, the POSIX branch) run everywhere.
"""
import ctypes
import json
import os
import subprocess
from pathlib import Path

import pytest

from session_verdict import cli, fsops, winfs
from session_verdict.cli import UsageError, _open_state, _open_state_root, _out_dir, _recheck_root, _state_split

windows_only = pytest.mark.skipif(os.name != "nt", reason="needs Windows: CreateDirectoryW with security attributes")
posix_only = pytest.mark.skipif(os.name == "nt", reason="the POSIX branch")
RULES = json.loads((Path(winfs.__file__).parent / "data" / "windows_acl.json").read_text(encoding="utf-8"))
USERS = "S-1-5-32-545"
EVERYONE = "S-1-1-0"
INHERITED_ACE = 0x10
SE_DACL_PROTECTED = 0x1000


# ---- everywhere: the access list we ask for ------------------------------------------------------------------------

def test_the_sddl_is_protected_and_grants_only_the_user_system_and_administrators():
    text = winfs.private_sddl("S-1-5-21-1-2-3-1001")
    assert text == "D:P(A;OICI;FA;;;S-1-5-21-1-2-3-1001)(A;OICI;FA;;;S-1-5-18)(A;OICI;FA;;;S-1-5-32-544)"


def test_the_sddl_names_a_sid_once_when_the_user_is_one_of_the_grants():
    assert winfs.private_sddl("S-1-5-18").count("S-1-5-18") == 1


def test_the_grants_are_in_the_allow_list_and_the_list_is_unchanged():
    assert set(winfs.PRIVATE_GRANTS) <= set(RULES["allowed_sids"])
    assert not [sid for sid in (*RULES["allowed_sids"], *winfs.PRIVATE_GRANTS) if sid.startswith("S-1-15-3-")]
    assert set(RULES["allowed_sids"]) == {
        "S-1-5-18", "S-1-5-32-544", "S-1-3-0", "S-1-3-4",
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"}
    assert "S-1-15-3" not in winfs.private_sddl("S-1-5-21-1-2-3-1001")


# ---- POSIX is as it was --------------------------------------------------------------------------------------------

@posix_only
def test_posix_state_root_is_the_state_home_and_the_folders_below_are_two(tmp_path):
    root, parts = _state_split(tmp_path / "home" / "session-verdict" / "abc")
    assert root == tmp_path / "home" and parts == ("session-verdict", "abc")


@posix_only
def test_posix_makes_the_root_with_mode_0700_and_never_calls_the_windows_layer(tmp_path, monkeypatch):
    monkeypatch.setattr(winfs, "create_private_dir", lambda path: pytest.fail("Windows only"))
    where = tmp_path / "deep" / "state"
    cli._make_root(where)
    assert where.is_dir() and where.stat().st_mode & 0o777 == 0o700


@posix_only
def test_posix_make_private_dir_is_mode_0700_and_leaves_an_existing_folder_alone(tmp_path):
    folder = tmp_path / "x"
    fsops.make_private_dir(folder)
    assert folder.stat().st_mode & 0o777 == 0o700
    (folder / "keep").write_text("1")
    with pytest.raises(FileExistsError):
        fsops.make_private_dir(folder)
    assert (folder / "keep").read_text() == "1"


def test_a_file_planted_at_the_name_of_the_root_is_refused_and_left_alone(tmp_path):
    parent = tmp_path / "state"
    parent.mkdir()
    planted = parent / "session-verdict"
    planted.write_text("planted")
    with pytest.raises(UsageError, match="session-verdict"):
        _open_state_root(planted, tmp_path / "repo")
    assert planted.read_text() == "planted"


# ---- Windows: a real folder ----------------------------------------------------------------------------------------

def icacls(folder, *args):
    subprocess.run(["icacls", str(folder), *args], check=True, capture_output=True)


def grant_users_write(folder):
    """Give the Users group Modify on the folder, inherited by what is made inside: the parent of the real case."""
    icacls(folder, "/grant", f"*{USERS}:(OI)(CI)M")


def my_sid():
    return winfs.sid_text(winfs._token_sid(winfs.TOKEN_USER))


def aces_of(folder):
    fd = fsops.open_dir(folder)
    try:
        return winfs.acl_aces(fd)
    finally:
        os.close(fd)


def sids_of(aces):
    return {winfs.sid_text(ace[8:]) for ace in aces}


def is_protected(folder):
    api = winfs._load()
    fd = fsops.open_dir(folder)
    descriptor, control, revision = ctypes.c_void_p(), ctypes.c_uint16(), ctypes.c_uint32()
    try:
        code = api.adv.GetSecurityInfo(winfs._handle(fd), winfs.SE_FILE_OBJECT, winfs.DACL_SECURITY_INFORMATION, None,
                                       None, None, None, ctypes.byref(descriptor))
        assert code == 0
        assert api.adv.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision))
        return bool(control.value & SE_DACL_PROTECTED)
    finally:
        api.k32.LocalFree(descriptor)
        os.close(fd)


@pytest.fixture
def release():
    yield
    winfs.release()


@windows_only
def test_a_new_folder_is_protected_with_no_inherited_entry_and_no_foreign_writer_below_a_writable_parent(
        tmp_path, release):
    parent = tmp_path / "state"
    parent.mkdir()
    grant_users_write(parent)
    # the control: an ordinary folder made below that parent inherits the Users entry, so the grant is really there
    ordinary = parent / "ordinary"
    ordinary.mkdir()
    assert USERS in sids_of(aces_of(ordinary))
    assert not is_protected(ordinary)
    root = parent / "session-verdict"
    fd = _open_state_root(root, tmp_path / "repo")
    try:
        aces = aces_of(root)
        assert is_protected(root)
        assert not [ace for ace in aces if ace[1] & INHERITED_ACE]
        assert sids_of(aces) <= {my_sid(), *winfs.PRIVATE_GRANTS}
        assert my_sid() in sids_of(aces)
        assert winfs.writable_by_others(fd) is None
    finally:
        os.close(fd)


@windows_only
def test_what_is_made_inside_the_new_folder_inherits_only_those_entries(tmp_path, release, monkeypatch):
    parent = tmp_path / "state"
    parent.mkdir()
    grant_users_write(parent)
    monkeypatch.setenv("XDG_STATE_HOME", str(parent))
    target = _out_dir(None, "abc")
    shown, parts = _state_split(target)
    assert shown == parent / "session-verdict" and parts == ("abc",)
    root_fd = _open_state_root(shown, tmp_path / "repo")
    try:
        state_fd = _open_state(root_fd, shown, parts)
    finally:
        os.close(root_fd)
    os.close(state_fd)
    assert sids_of(aces_of(target)) <= {my_sid(), *winfs.PRIVATE_GRANTS}
    (target / "base.json").write_text("{}")
    fd = fsops.open_regular(target / "base.json")
    try:
        assert sids_of(winfs.acl_aces(fd)) <= {my_sid(), *winfs.PRIVATE_GRANTS}
    finally:
        os.close(fd)


@windows_only
def test_a_parent_that_others_can_write_is_no_longer_refused(tmp_path, release):
    parent = tmp_path / "state"
    parent.mkdir()
    icacls(parent, "/grant", f"*{EVERYONE}:(OI)(CI)W")
    fd = _open_state_root(parent / "session-verdict", tmp_path / "repo")
    os.close(fd)


@windows_only
def test_the_second_open_uses_the_folder_made_the_first_time_and_leaves_its_list_alone(tmp_path, release):
    root = tmp_path / "state" / "session-verdict"
    os.close(_open_state_root(root, tmp_path / "repo"))
    before = aces_of(root)
    os.close(_open_state_root(root, tmp_path / "repo"))
    assert aces_of(root) == before


@windows_only
def test_an_existing_folder_with_a_foreign_writer_is_refused_naming_it_and_is_not_repaired(tmp_path, release):
    root = tmp_path / "state" / "session-verdict"
    root.mkdir(parents=True)
    icacls(root, "/grant", f"*{EVERYONE}:(OI)(CI)W")
    before = aces_of(root)
    with pytest.raises(UsageError) as caught:
        _open_state_root(root, tmp_path / "repo")
    message = str(caught.value)
    assert str(root) in message and EVERYONE in message
    assert "delete that folder so session-verdict can create it privately" in message
    assert "nothing was written" in message
    assert aces_of(root) == before
    assert EVERYONE in sids_of(before)


@windows_only
def test_an_existing_folder_whose_group_can_write_is_refused_even_when_it_is_the_users_group(tmp_path, release):
    root = tmp_path / "state" / "session-verdict"
    root.mkdir(parents=True)
    grant_users_write(root)
    with pytest.raises(UsageError, match="delete that folder"):
        _open_state_root(root, tmp_path / "repo")
    assert USERS in sids_of(aces_of(root))


@windows_only
def test_a_swapped_folder_is_refused(tmp_path, release):
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    fd = fsops.open_dir(one)
    try:
        with pytest.raises(UsageError, match="changed while it was opened"):
            _recheck_root(fd, two, tmp_path / "repo")
        _recheck_root(fd, one, tmp_path / "repo")
    finally:
        os.close(fd)


@windows_only
def test_the_open_root_cannot_be_renamed_away_while_it_is_held(tmp_path, release):
    root = tmp_path / "state" / "session-verdict"
    fd = _open_state_root(root, tmp_path / "repo")
    try:
        with pytest.raises(OSError):
            os.rename(root, tmp_path / "state" / "moved")
    finally:
        os.close(fd)


@windows_only
def test_a_folder_replaced_after_the_check_is_refused_by_the_recheck(tmp_path, release, monkeypatch):
    root = tmp_path / "state" / "session-verdict"
    other = tmp_path / "state" / "other"
    other.mkdir(parents=True)
    root.mkdir()
    real_open = fsops.open_dir
    calls = []

    def open_dir(path, folder=None):
        # the descriptor the check holds is the folder `other`, as if the name had been pointed there in between
        calls.append(path)
        return real_open(other if len(calls) == 1 else path, folder)

    monkeypatch.setattr(fsops, "open_dir", open_dir)
    with pytest.raises(UsageError, match="changed while it was opened"):
        _open_state_root(root, tmp_path / "repo")


@posix_only
def test_posix_never_asks_whether_the_state_home_is_a_link(tmp_path):
    os.symlink(tmp_path, tmp_path / "alias")
    assert cli._home_is_link(tmp_path / "alias") is False


@windows_only
def test_a_link_at_the_state_home_is_refused_as_it_was_when_the_home_was_the_root(tmp_path, release):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = tmp_path / "state"
    try:
        os.symlink(elsewhere, link, target_is_directory=True)
    except OSError:
        pytest.skip("this user may not create symlinks (SeCreateSymbolicLinkPrivilege)")
    with pytest.raises(UsageError, match="symlink"):
        _open_state_root(link / "session-verdict", tmp_path / "repo")
    assert list(elsewhere.iterdir()) == []
