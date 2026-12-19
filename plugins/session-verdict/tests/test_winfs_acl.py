"""SV-W4: the access list (DACL) of the state root on Windows.

The ACE walk is split so most of it runs everywhere: `ace_refusal` and `sid_text` are plain Python over bytes, and
`writable_by_others` is driven with a stubbed list. The tests marked `windows_only` read a real folder's list and
run on windows-latest only.
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

from session_verdict import fsops, winfs
from session_verdict.cli import UsageError, _vet_root

windows_only = pytest.mark.skipif(os.name != "nt", reason="needs Windows: the access list of a real folder")
RULES = json.loads((Path(winfs.__file__).parent / "data" / "windows_acl.json").read_text(encoding="utf-8"))
USER = "S-1-5-21-1-2-3-1001"
EVERYONE = "S-1-1-0"
USERS = "S-1-5-32-545"
FILE_GENERIC_WRITE = 0x00120116  # what icacls /grant X:W gives a folder
FILE_GENERIC_READ = 0x00120089


def sid(text: str) -> bytes:
    parts = [int(p) for p in text.split("-")[1:]]
    return bytes([parts[0], len(parts) - 2]) + parts[1].to_bytes(6, "big") + b"".join(
        p.to_bytes(4, "little") for p in parts[2:])


def ace(kind: int, mask: int, who: str, flags: int = 0) -> bytes:
    body = mask.to_bytes(4, "little") + sid(who)
    return bytes([kind, flags]) + (4 + len(body)).to_bytes(2, "little") + body


def object_ace(kind: int, mask: int, who: str, object_flags: int) -> bytes:
    guids = b"\x07" * 16 * object_flags.bit_count()
    body = mask.to_bytes(4, "little") + object_flags.to_bytes(4, "little") + guids + sid(who)
    return bytes([kind, 0]) + (4 + len(body)).to_bytes(2, "little") + body


def refusal(*aces: bytes) -> str | None:
    for one in aces:
        why = winfs.ace_refusal(one, frozenset({USER}), RULES)
        if why:
            return why
    return None


# ---- the allow-list is data -------------------------------------------------------------------------------------

def test_the_allow_list_holds_the_five_well_known_sids_as_data():
    assert set(RULES["allowed_sids"]) == {
        "S-1-5-18", "S-1-5-32-544", "S-1-3-0", "S-1-3-4",
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"}


def test_the_write_rights_include_the_five_of_the_design():
    rights = RULES["write_rights"]
    assert (rights["FILE_WRITE_DATA"], rights["FILE_APPEND_DATA"], rights["DELETE"], rights["WRITE_DAC"],
            rights["WRITE_OWNER"]) == (0x2, 0x4, 0x10000, 0x40000, 0x80000)


# ---- the SID text -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [EVERYONE, "S-1-5-18", "S-1-5-32-544", USER, "S-1-3-0"])
def test_a_sid_round_trips_to_its_text(text):
    assert winfs.sid_text(sid(text)) == text


@pytest.mark.parametrize("raw", [b"", b"\x01", b"\x02\x01" + bytes(6) + bytes(4), b"\x01\x02" + bytes(6) + bytes(4)])
def test_bytes_that_are_not_a_whole_sid_raise(raw):
    with pytest.raises(ValueError):
        winfs.sid_text(raw)


# ---- the ACE rules ----------------------------------------------------------------------------------------------

def test_write_given_to_everyone_is_refused_with_the_sid_and_the_rights():
    why = refusal(ace(0, FILE_GENERIC_WRITE, EVERYONE))
    assert why and EVERYONE in why and "FILE_WRITE_DATA" in why


@pytest.mark.parametrize("name", ["FILE_WRITE_DATA", "FILE_APPEND_DATA", "DELETE", "WRITE_DAC", "WRITE_OWNER"])
def test_each_of_the_five_rights_alone_is_refused_for_a_stranger(name):
    why = refusal(ace(0, RULES["write_rights"][name], USERS))
    assert why and name in why


@pytest.mark.parametrize("who", [USER, "S-1-5-18", "S-1-5-32-544", "S-1-3-0", "S-1-3-4",
                                 "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"])
def test_full_control_for_the_user_and_the_allow_list_is_accepted(who):
    assert refusal(ace(0, 0x1F01FF, who)) is None


def test_read_only_for_everyone_is_accepted():
    assert refusal(ace(0, FILE_GENERIC_READ, EVERYONE)) is None


def test_a_deny_entry_grants_nothing():
    assert refusal(ace(1, FILE_GENERIC_WRITE, EVERYONE)) is None


def test_an_inherit_only_entry_is_still_counted():
    assert refusal(ace(0, FILE_GENERIC_WRITE, EVERYONE, flags=0x08)) is not None


@pytest.mark.parametrize("kind", [2, 3, 7, 8, 13, 14, 15, 16, 17, 18, 19, 20, 21, 99, 255])
def test_an_ace_of_an_unknown_type_is_refused_with_a_reason(kind):
    why = refusal(ace(kind, 0, USER))
    assert why and "unknown type" in why


def test_a_callback_entry_is_counted_as_a_grant():
    assert refusal(ace(9, FILE_GENERIC_WRITE, EVERYONE)) is not None


@pytest.mark.parametrize("object_flags", [0, 1, 2, 3])
def test_an_object_entry_is_read_past_its_guids(object_flags):
    assert refusal(object_ace(5, FILE_GENERIC_WRITE, EVERYONE, object_flags)).startswith(EVERYONE)
    assert refusal(object_ace(5, FILE_GENERIC_WRITE, "S-1-5-18", object_flags)) is None


def test_an_entry_whose_sid_is_cut_short_is_refused_with_a_reason():
    cut = bytes([0, 0]) + (8).to_bytes(2, "little") + FILE_GENERIC_WRITE.to_bytes(4, "little")
    assert "cannot be read" in refusal(cut)


# ---- the walk: any failure is a reason ----------------------------------------------------------------------------

@pytest.fixture
def stub(monkeypatch):
    def put(aces=None, error=None):
        def read(fd):
            if error:
                raise error
            return aces

        monkeypatch.setattr(winfs, "acl_aces", read)
        monkeypatch.setattr(winfs, "_token_sids", lambda: frozenset({sid(USER)}))

    return put


def test_a_list_with_only_the_user_and_system_passes(stub):
    stub([ace(0, 0x1F01FF, USER), ace(0, 0x1F01FF, "S-1-5-18"), ace(0, FILE_GENERIC_READ, EVERYONE)])
    assert winfs.writable_by_others(3) is None


INHERITED_OI_CI = 0x10 | 0x03  # an inherited entry, for the folder and what is made inside
INHERIT_ONLY_IO = 0x08 | 0x03  # CREATOR OWNER on a profile: it grants the creator, on what is made inside only
AUTHENTICATED_USERS = "S-1-5-11"


# These pin the existing rules; they pass on the base too. They do NOT show the owner's false refusal fixed: that
# needs the exact error and the folder's access list from the owner's machine.
def test_a_default_per_user_folder_passes_with_its_inherited_entries(stub):
    # the access list of a folder made in a normal user's %LOCALAPPDATA%: the user, SYSTEM and Administrators in full,
    # CREATOR OWNER for what is made inside, and the read-and-execute grants of the profile's parents
    stub([ace(0, 0x1F01FF, USER, INHERITED_OI_CI), ace(0, 0x1F01FF, "S-1-5-18", INHERITED_OI_CI),
          ace(0, 0x1F01FF, "S-1-5-32-544", INHERITED_OI_CI), ace(0, 0x1F01FF, "S-1-3-0", INHERIT_ONLY_IO),
          ace(0, 0x1200A9, AUTHENTICATED_USERS, INHERITED_OI_CI), ace(0, 0x1200A9, USERS, INHERITED_OI_CI)])
    assert winfs.writable_by_others(3) is None


def test_the_same_folder_with_users_granted_modify_is_still_refused(stub):
    # the same list with the Users group given Modify, inherited: a folder other users can write to is refused
    stub([ace(0, 0x1F01FF, USER, INHERITED_OI_CI), ace(0, 0x1F01FF, "S-1-5-18", INHERITED_OI_CI),
          ace(0, 0x1301BF, USERS, INHERITED_OI_CI)])
    assert USERS in winfs.writable_by_others(3)


def test_the_first_stranger_with_write_is_reported(stub):
    stub([ace(0, 0x1F01FF, USER), ace(0, FILE_GENERIC_WRITE, EVERYONE)])
    assert EVERYONE in winfs.writable_by_others(3)


def test_a_list_that_cannot_be_read_is_a_reason_not_a_pass(stub):
    stub(error=OSError("access denied"))
    assert "could not be read" in winfs.writable_by_others(3)


def test_an_unknown_entry_in_the_list_is_a_reason_not_a_pass(stub):
    stub([ace(0, 0x1F01FF, USER), ace(2, 0, USER)])
    assert "unknown type" in winfs.writable_by_others(3)


def test_missing_rules_are_a_reason_not_a_pass(stub, monkeypatch):
    stub([])
    monkeypatch.setattr(winfs, "_ACL_DATA", Path("does-not-exist.json"))
    assert "could not be read" in winfs.writable_by_others(3)


# ---- a real folder, on Windows ------------------------------------------------------------------------------------

def icacls(folder, *args):
    subprocess.run(["icacls", str(folder), *args], check=True, capture_output=True)


@windows_only
def test_a_folder_with_write_granted_to_everyone_is_refused_with_a_reason(tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    icacls(folder, "/grant", "*S-1-1-0:W")  # Everyone, by SID so the language of the machine does not matter
    fd = fsops.open_dir(folder)
    try:
        assert EVERYONE in winfs.writable_by_others(fd)
        with pytest.raises(UsageError, match="by others"):
            _vet_root(fd, folder)
    finally:
        os.close(fd)
        winfs.release()


@windows_only
def test_a_folder_made_in_the_users_temp_folder_is_accepted(tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    fd = fsops.open_dir(folder)
    try:
        assert winfs.writable_by_others(fd) is None
        _vet_root(fd, folder)
    finally:
        os.close(fd)
        winfs.release()


@windows_only
def test_the_localappdata_default_is_accepted():
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        pytest.skip("LOCALAPPDATA is not set")
    fd = fsops.open_dir(Path(base))
    try:
        assert winfs.writable_by_others(fd) is None
    finally:
        os.close(fd)
        winfs.release()


@windows_only
def test_a_folder_where_everyone_may_only_read_is_accepted(tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    icacls(folder, "/grant", "*S-1-1-0:R")
    fd = fsops.open_dir(folder)
    try:
        assert winfs.writable_by_others(fd) is None
    finally:
        os.close(fd)
        winfs.release()


# ---- the other platforms are untouched ----------------------------------------------------------------------------

@pytest.mark.skipif(os.name == "nt", reason="the POSIX branch")
def test_a_world_writable_root_is_still_refused_on_posix_and_never_reaches_the_access_list(tmp_path, monkeypatch):
    monkeypatch.setattr(winfs, "writable_by_others", lambda fd: pytest.fail("the access list is Windows only"))
    folder = tmp_path / "state"
    folder.mkdir()
    os.chmod(folder, 0o777)
    fd = os.open(folder, os.O_RDONLY)
    try:
        with pytest.raises(UsageError, match="by others"):
            _vet_root(fd, folder)
    finally:
        os.close(fd)
