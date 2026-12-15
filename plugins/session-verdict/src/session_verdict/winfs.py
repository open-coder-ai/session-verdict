"""The Windows file layer: the calls fsops makes on Windows, built on ctypes (standard library only).

The properties are the POSIX ones:
- a final link is never followed: every open passes FILE_FLAG_OPEN_REPARSE_POINT, so a symlink, a junction or any
  other reparse point is opened as itself, and the open handle is then checked for the reparse attribute. The check
  is on the handle that is used, so there is no gap between checking and using;
- a folder is opened and held, and what is made below it is made below that handle's path: a folder opened below
  another keeps the other open (share mode without FILE_SHARE_DELETE), so NTFS refuses to rename or remove the chain
  while it is in use;
- a file is created once: CREATE_NEW is the O_EXCL, and a file is put in place by os.rename, which fails when the
  target exists, links included;
- the owner of an open folder is read from its security descriptor and compared with the SIDs of the process token.
  Any call that fails raises, and fsops turns that into a refusal: nothing is skipped when a call fails.

Nothing here runs on another platform: the DLLs load on first use and raise OSError(ENOSYS) when os.name is not "nt".
Every Windows behaviour here is unmeasured until a windows-latest run exists.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import json
import os
import stat
import subprocess
import time
from pathlib import Path

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_APPEND_DATA = 0x00000004
FILE_READ_ATTRIBUTES = 0x00000080
READ_CONTROL = 0x00020000
FILE_SHARE_READ, FILE_SHARE_WRITE, FILE_SHARE_DELETE = 1, 2, 4
CREATE_NEW, OPEN_EXISTING, OPEN_ALWAYS = 1, 3, 4
FILE_ATTRIBUTE_DIRECTORY = 0x10
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
TOKEN_QUERY = 0x0008
TOKEN_USER, TOKEN_GROUPS, TOKEN_OWNER = 1, 2, 4
SE_FILE_OBJECT = 1
OWNER_SECURITY_INFORMATION = 1
DACL_SECURITY_INFORMATION = 4
ACL_SIZE_INFORMATION = 2
ERROR_INSUFFICIENT_BUFFER = 122
CREATE_SUSPENDED, CREATE_NEW_PROCESS_GROUP = 0x4, 0x200
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x100
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 1, 9
SDDL_REVISION_1 = 1
# the SIDs a private folder grants full control besides the user: SYSTEM and Administrators, both in windows_acl.json
PRIVATE_GRANTS = ("S-1-5-18", "S-1-5-32-544")
_ELOOP = getattr(errno, "ELOOP", 40)
_BINARY = getattr(os, "O_BINARY", 0)  # without it the C runtime turns \n into \r\n and stops reading at 0x1A
# names Windows treats as devices in any folder, with or without an extension
_DIGITS = "123456789\u00b9\u00b2\u00b3"
_DEVICES = frozenset({"con", "prn", "aux", "nul", "conin$", "conout$"}
                     | {f"com{i}" for i in _DIGITS} | {f"lpt{i}" for i in _DIGITS})
_PREFIX = "\\\\?\\"
_UNC = "\\\\?\\UNC\\"


class SecurityAttributes(ctypes.Structure):
    """SECURITY_ATTRIBUTES: what CreateDirectoryW takes to give a new folder its access list at creation."""

    _fields_ = [("nLength", ctypes.c_uint32), ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", ctypes.c_int32)]


_api = None
# child descriptor -> (its handle, a duplicate of the descriptor of the folder it was opened below)
_held: dict[int, tuple[int, int]] = {}


def _load():
    """The Win32 functions with their argument types, loaded once; OSError(ENOSYS) when this is not Windows."""
    global _api
    if _api is not None:
        return _api
    if os.name != "nt":
        raise OSError(errno.ENOSYS, "the Windows file layer runs on Windows only")
    from ctypes import wintypes
    from types import SimpleNamespace

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    ptr = ctypes.c_void_p
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ptr, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    k32.GetCurrentProcess.argtypes = []
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.LocalFree.argtypes = [ptr]
    k32.LocalFree.restype = ptr
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.OpenProcessToken.restype = wintypes.BOOL
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ptr, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    adv.GetTokenInformation.restype = wintypes.BOOL
    adv.GetSecurityInfo.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ptr),
                                    ctypes.POINTER(ptr), ctypes.POINTER(ptr), ctypes.POINTER(ptr),
                                    ctypes.POINTER(ptr)]
    adv.GetSecurityInfo.restype = wintypes.DWORD
    adv.GetAclInformation.argtypes = [ptr, ptr, wintypes.DWORD, ctypes.c_int]
    adv.GetAclInformation.restype = wintypes.BOOL
    adv.GetAce.argtypes = [ptr, wintypes.DWORD, ctypes.POINTER(ptr)]
    adv.GetAce.restype = wintypes.BOOL
    adv.GetLengthSid.argtypes = [ptr]
    adv.GetLengthSid.restype = wintypes.DWORD
    convert = adv.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ptr), ctypes.POINTER(wintypes.DWORD)]
    convert.restype = wintypes.BOOL
    k32.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes)]
    k32.CreateDirectoryW.restype = wintypes.BOOL
    k32.CreateJobObjectW.argtypes = [ptr, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ptr, wintypes.DWORD]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ptr, wintypes.DWORD, ptr]
    k32.QueryInformationJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateJobObject.restype = wintypes.BOOL
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    ntdll.NtResumeProcess.restype = ctypes.c_long
    _api = SimpleNamespace(k32=k32, adv=adv, ntdll=ntdll, wintypes=wintypes, invalid=ctypes.c_void_p(-1).value)
    return _api


def _fail(code: int | None = None) -> OSError:
    """The OSError for a Win32 error code (the last one when none is given); ctypes picks the matching subclass."""
    return ctypes.WinError(ctypes.get_last_error() if code is None else code)


def _device(part: str) -> bool:
    """Whether a path component is a reserved device name (NUL, CON, COM1, ... with or without an extension)."""
    return part.split(".", 1)[0].rstrip(" ").casefold() in _DEVICES


def _leaf(name) -> str:
    """name when it is one plain path component; anything else (a separator, a stream, a dot, a device name) is
    refused."""
    text = os.fspath(name)
    if (not text or text in (".", "..") or any(c in text for c in '\\/:\0') or text[-1] in ". "):
        raise OSError(errno.EINVAL, f"not a plain name: {text!r}")
    if _device(text):
        raise OSError(errno.EINVAL, f"a device name is refused: {text!r}")
    return text


def extended(path) -> str:
    """path as an absolute \\\\?\\ path: no DOS device names (NUL, CON), no stripped dots, no / separators."""
    text = os.fspath(path)
    if text.startswith(_PREFIX):
        return text
    if text.startswith(("\\\\.\\", "//./")):
        raise OSError(errno.EINVAL, f"a device path is refused: {text!r}")
    if any(_device(part) for part in text.replace("/", "\\").split("\\")):
        raise OSError(errno.EINVAL, f"a device name in the path is refused: {text!r}")
    text = os.path.abspath(text)
    if text.startswith(("\\\\.\\", "\\\\?\\")):  # abspath turns a bare NUL into \\.\NUL
        raise OSError(errno.EINVAL, f"a device path is refused: {text!r}")
    return _UNC + text[2:] if text.startswith("\\\\") else _PREFIX + text


def _handle(fd: int) -> int:
    """The Win32 handle behind a descriptor."""
    import msvcrt

    return msvcrt.get_osfhandle(fd)


def _final_raw(fd: int) -> str:
    """The final path of an open descriptor, with the \\\\?\\ prefix, as the system resolves it now."""
    api = _load()
    handle = _handle(fd)
    size = 512
    while True:
        buf = ctypes.create_unicode_buffer(size)
        got = api.k32.GetFinalPathNameByHandleW(handle, buf, size, 0)
        if got == 0:
            raise _fail()
        if got < size:
            return buf.value
        size = got + 1


def strip_prefix(text: str) -> str:
    """A \\\\?\\ path as the ordinary path it names."""
    if text.startswith(_UNC):
        return "\\\\" + text[len(_UNC):]
    return text.removeprefix(_PREFIX)


def final_path(fd: int) -> str:
    """Where an open file or folder is now, as an ordinary path: the analogue of /proc/self/fd/<fd>."""
    return strip_prefix(_final_raw(fd))


def path_at(folder: int, name) -> str:
    """The path of `name` directly below the open folder."""
    return _final_raw(folder).rstrip("\\") + "\\" + _leaf(name)


def _sweep() -> None:
    """Drop the held folder of every descriptor that has been closed since (its handle is gone or is another one)."""
    for child, (handle, parent) in list(_held.items()):
        try:
            alive = _handle(child) == handle
        except OSError:
            alive = False
        if not alive:
            del _held[child]
            with contextlib.suppress(OSError):
                os.close(parent)


def release() -> None:
    """Close every held folder now. For the end of a test; a command that ends does this by ending."""
    for child, (_, parent) in list(_held.items()):
        del _held[child]
        with contextlib.suppress(OSError):
            os.close(parent)


def _access(flags: int, directory: bool) -> int:
    """The access mask for POSIX-style open flags; always enough to read attributes and the owner."""
    base = FILE_READ_ATTRIBUTES | READ_CONTROL
    if directory:
        return base | GENERIC_READ
    mode = flags & (os.O_WRONLY | os.O_RDWR)
    access = base
    if mode in (os.O_RDONLY, os.O_RDWR):
        access |= GENERIC_READ
    if mode in (os.O_WRONLY, os.O_RDWR):
        access |= GENERIC_WRITE
    if flags & os.O_APPEND:
        access = (access & ~GENERIC_WRITE) | FILE_APPEND_DATA  # append only: no right to rewrite what is there
    return access


def open_nofollow(path, flags: int = os.O_RDONLY, folder: int | None = None, *, directory: bool = False) -> int:
    """A descriptor on `path` (below the open `folder` when given), never through a reparse point.

    Raises FileNotFoundError, FileExistsError and the like as os.open does, OSError(ELOOP) when what is there is a
    reparse point (a symlink, a junction, a mount point), and NotADirectoryError when a folder was asked for and a file
    is there. A folder opened below another keeps the other open until the next sweep finds it closed.
    """
    import msvcrt

    api = _load()
    if flags & os.O_TRUNC:
        raise OSError(errno.EINVAL, "O_TRUNC is not supported")
    full = path_at(folder, path) if folder is not None else extended(path)
    creating = bool(flags & os.O_CREAT) and not directory
    disposition = (CREATE_NEW if flags & os.O_EXCL else OPEN_ALWAYS) if creating else OPEN_EXISTING
    share = FILE_SHARE_READ | FILE_SHARE_WRITE | (0 if directory else FILE_SHARE_DELETE)
    extra = FILE_FLAG_OPEN_REPARSE_POINT | (FILE_FLAG_BACKUP_SEMANTICS if directory else 0)
    handle = api.k32.CreateFileW(full, _access(flags, directory), share, None, disposition,
                                 extra | (FILE_ATTRIBUTE_NORMAL if creating else 0), None)
    if handle in (None, 0, api.invalid):
        raise _fail()
    try:
        fd = msvcrt.open_osfhandle(handle, (os.O_APPEND if flags & os.O_APPEND else os.O_RDONLY) | _BINARY)
    except OSError:
        api.k32.CloseHandle(handle)
        raise
    try:
        attrs = os.fstat(fd).st_file_attributes
        if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(_ELOOP, f"{strip_prefix(full)} is a link or another reparse point")
        if directory and not attrs & FILE_ATTRIBUTE_DIRECTORY:
            raise NotADirectoryError(errno.ENOTDIR, f"{strip_prefix(full)} is not a folder")
        if directory and folder is not None:
            _sweep()
            _held[fd] = (handle, os.dup(folder))
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_regular(path, flags: int = os.O_RDONLY) -> int:
    """open_nofollow for a file by path, refusing anything that is not a disk file or folder (a pipe, a device)."""
    fd = open_nofollow(path, flags)
    mode = os.fstat(fd).st_mode
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        os.close(fd)
        raise OSError(errno.EINVAL, f"{os.fspath(path)} is not a disk file")
    return fd


def mkdir_at(name, folder: int) -> None:
    """Make a folder directly below the open folder; the mode is the folder's own inheritance (no mode applies)."""
    os.mkdir(path_at(folder, name))


def unlink_at(name, folder: int) -> None:
    """Remove a name below the open folder: a file, or a link or junction (removed, not followed). Never a real folder."""
    full = path_at(folder, name)
    try:
        os.unlink(full)
    except PermissionError:
        info = os.lstat(full)
        if info.st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT and info.st_file_attributes & FILE_ATTRIBUTE_DIRECTORY:
            os.rmdir(full)
        else:
            raise


def rename_new(folder: int, source: str, target: str) -> bool:
    """Rename `source` to `target` in the open folder; False when `target` exists (a link counts). os.rename on
    Windows never replaces an existing target."""
    try:
        os.rename(path_at(folder, source), path_at(folder, target))
    except FileExistsError:
        return False
    return True


def _sid_bytes(psid) -> bytes:
    """A SID as bytes, to compare two of them."""
    api = _load()
    return ctypes.string_at(psid, api.adv.GetLengthSid(psid))


def _token_sid(kind: int) -> bytes:
    """One SID of the process token: TOKEN_USER (its user) or TOKEN_OWNER (the default owner of what it makes)."""
    api = _load()
    wt = api.wintypes
    token = wt.HANDLE()
    if not api.adv.OpenProcessToken(api.k32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise _fail()
    try:
        need = wt.DWORD(0)
        api.adv.GetTokenInformation(token, kind, None, 0, ctypes.byref(need))
        if ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER or need.value == 0:
            raise _fail()
        buf = ctypes.create_string_buffer(need.value)
        if not api.adv.GetTokenInformation(token, kind, buf, need.value, ctypes.byref(need)):
            raise _fail()
        # TOKEN_USER and TOKEN_OWNER both start with a pointer to the SID
        return _sid_bytes(ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0])
    finally:
        api.k32.CloseHandle(token)


def _token_sids() -> frozenset[bytes]:
    """The SIDs this process counts as itself: the token's user, and the token's default owner (Administrators when
    the process is elevated, which is who owns what an elevated process makes). A test replaces this with a stub."""
    return frozenset(_token_sid(kind) for kind in (TOKEN_USER, TOKEN_OWNER))


def private_sddl(user: str) -> str:
    """The access list of a private folder as SDDL: protected (it inherits nothing from the parent), and full control,
    inherited by what is made inside, for the user, SYSTEM and Administrators only."""
    return "D:P" + "".join(f"(A;OICI;FA;;;{who})" for who in dict.fromkeys((user, *PRIVATE_GRANTS)))


def create_private_dir(path) -> None:
    """Make the folder `path` with its protected access list set by CreateDirectoryW itself, so it is never open to
    anyone else, not even for an instant. The parent must exist. Raises FileExistsError when the name is taken (the
    existing folder is never touched: the caller vets it), and OSError for any other failure."""
    api = _load()
    descriptor = ctypes.c_void_p()
    sddl = private_sddl(sid_text(_token_sid(TOKEN_USER)))
    if not api.adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, SDDL_REVISION_1,
                                                                        ctypes.byref(descriptor), None):
        raise _fail()
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, 0)
        if not api.k32.CreateDirectoryW(extended(path), ctypes.byref(attributes)):
            raise _fail()
    finally:
        api.k32.LocalFree(descriptor)


def owner_sid(fd: int) -> bytes:
    """The owner SID of an open file or folder, from its security descriptor."""
    api = _load()
    owner, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    code = api.adv.GetSecurityInfo(_handle(fd), SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION, ctypes.byref(owner),
                                   None, None, None, ctypes.byref(descriptor))
    if code != 0:
        raise _fail(code)
    try:
        if not owner.value:
            raise OSError(errno.EACCES, "the object has no owner")
        return _sid_bytes(owner)
    finally:
        api.k32.LocalFree(descriptor)


ADMINISTRATORS = bytes([1, 2, 0, 0, 0, 0, 0, 5]) + (32).to_bytes(4, "little") + (544).to_bytes(4, "little")
FULL_CONTROL = 0x1F01FF  # FILE_ALL_ACCESS
GENERIC_ALL = 0x10000000


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", ctypes.c_uint32)]


def _token_in_administrators() -> bool:
    """Whether the token lists the Administrators group, in any state (a process that is not elevated holds it as
    deny-only). A test replaces this with a stub."""
    api = _load()
    wt = api.wintypes
    token = wt.HANDLE()
    if not api.adv.OpenProcessToken(api.k32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise _fail()
    try:
        need = wt.DWORD(0)
        api.adv.GetTokenInformation(token, TOKEN_GROUPS, None, 0, ctypes.byref(need))
        if ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER or need.value == 0:
            raise _fail()
        buf = ctypes.create_string_buffer(need.value)
        if not api.adv.GetTokenInformation(token, TOKEN_GROUPS, buf, need.value, ctypes.byref(need)):
            raise _fail()
        count = ctypes.c_uint32.from_buffer(buf).value
        first = ctypes.alignment(_SidAndAttributes)  # the array starts after the count, aligned to a pointer
        for index in range(count):
            entry = _SidAndAttributes.from_buffer(buf, first + index * ctypes.sizeof(_SidAndAttributes))
            if entry.Sid and _sid_bytes(entry.Sid) == ADMINISTRATORS:
                return True
        return False
    finally:
        api.k32.CloseHandle(token)


_ACCOUNT_PREFIXES = ("S-1-5-21-", "S-1-12-1-")  # a local, domain or Microsoft account; an Azure AD account


def _granted_to_me(fd: int, mine: frozenset[bytes]) -> bool:
    """Whether the folder's access list has an allow entry giving full control to one of this process's SIDs that is
    a user account. SYSTEM, Administrators and the other well-known SIDs do not count: the folders of every user
    grant them, so they say nothing about whose folder this is."""
    for ace in acl_aces(fd):
        if ace[0] != 0 or len(ace) < 12 or ace[8:] not in mine:  # a plain ACCESS_ALLOWED entry only
            continue
        mask = int.from_bytes(ace[4:8], "little")
        if (mask & FULL_CONTROL == FULL_CONTROL or mask & GENERIC_ALL) and sid_text(ace[8:]).startswith(
                _ACCOUNT_PREFIXES):
            return True
    return False


def owner_is_me(fd: int) -> bool:
    """True when the open file or folder is this user's. Raises when it cannot tell.

    The owner is one of the process's SIDs (its user, its default owner). One more owner counts: Administrators, for a
    folder this user made in an elevated process, whose default owner is that group; Git Bash's token names the user
    as default owner instead, so the two shells would otherwise refuse each other's folders. It counts only when the
    token lists Administrators and the folder's access list gives this user's own SID full control, so another
    user's folder (owned by Administrators too, but granting its own SID) is still refused.
    """
    owner = owner_sid(fd)
    mine = _token_sids()
    if owner in mine:
        return True
    return owner == ADMINISTRATORS and _token_in_administrators() and _granted_to_me(fd, mine)


# ---- who may write: the access list (DACL) of an open folder ------------------------------------------------------

_ACL_DATA = Path(__file__).with_name("data").joinpath("windows_acl.json")


def sid_text(raw: bytes) -> str:
    """A binary SID as S-1-..., or raises ValueError when the bytes are not a whole SID."""
    if len(raw) < 8 or raw[0] != 1 or len(raw) < 8 + 4 * raw[1]:
        raise ValueError("not a SID")
    parts = [str(raw[0]), str(int.from_bytes(raw[2:8], "big"))]
    parts += [str(int.from_bytes(raw[8 + 4 * i:12 + 4 * i], "little")) for i in range(raw[1])]
    return "S-" + "-".join(parts)


def acl_aces(fd: int) -> list[bytes]:
    """The ACEs of the open folder's access list, each as its raw bytes. Raises when the list cannot be read, and
    when the folder has no access list at all (a null DACL gives everyone full access)."""
    api = _load()
    dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    code = api.adv.GetSecurityInfo(_handle(fd), SE_FILE_OBJECT, DACL_SECURITY_INFORMATION, None, None,
                                   ctypes.byref(dacl), None, ctypes.byref(descriptor))
    if code != 0:
        raise _fail(code)
    try:
        if not dacl.value:
            raise OSError(errno.EACCES, "the folder has no access list, so everyone can write to it")
        info = (ctypes.c_uint32 * 3)()  # AceCount, AclBytesInUse, AclBytesFree
        if not api.adv.GetAclInformation(dacl, info, ctypes.sizeof(info), ACL_SIZE_INFORMATION):
            raise _fail()
        aces = []
        for index in range(info[0]):
            pace = ctypes.c_void_p()
            if not api.adv.GetAce(dacl, index, ctypes.byref(pace)) or not pace.value:
                raise _fail()
            size = int.from_bytes(ctypes.string_at(pace.value + 2, 2), "little")  # the size is in the ACE header
            if size < 8:
                raise OSError(errno.EINVAL, "an access list entry is too short to read")
            aces.append(ctypes.string_at(pace.value, size))
        return aces
    finally:
        api.k32.LocalFree(descriptor)


def ace_refusal(ace: bytes, mine: frozenset[str], rules: dict) -> str | None:
    """Why one ACE makes a folder writable by someone else; None when it does not. An unknown type, or an ACE that
    cannot be read, is a reason too: nothing is skipped."""
    kind = ace[0]
    types = rules["ace_types"]
    if str(kind) in types["deny"]:
        return None  # a deny grants nothing
    if str(kind) not in types["grant"]:
        return f"an access list entry of unknown type {kind}"
    try:
        mask = int.from_bytes(ace[4:8], "little")
        at = 8
        if str(kind) in types["object"]:
            flags = int.from_bytes(ace[8:12], "little")
            at = 12 + 16 * bool(flags & 1) + 16 * bool(flags & 2)
        who = sid_text(ace[at:])
    except ValueError:
        return f"an access list entry of type {types['grant'][str(kind)]} whose SID cannot be read"
    if who in mine or who in rules["allowed_sids"]:
        return None
    rights = [name for name, bit in rules["write_rights"].items() if mask & bit]
    return f"{who} may write ({', '.join(rights)})" if rights else None


def writable_by_others(fd: int) -> str | None:
    """None when no SID outside the user, the allow-list and the process token can write to the open folder; else the
    reason. Any failure to read the list is a reason, never a pass. A test replaces _token_sids with a stub."""
    try:
        rules = json.loads(_ACL_DATA.read_text(encoding="utf-8"))
        mine = frozenset(sid_text(raw) for raw in _token_sids())
        for ace in acl_aces(fd):
            why = ace_refusal(ace, mine, rules)
            if why:
                return why
    except Exception as exc:  # noqa: BLE001  anything that stops the list being read is a refusal, never a pass
        return f"its access list could not be read ({exc})"
    return None


_END = 10  # seconds a process that was told to end may take


class JobError(OSError):
    """A step could not be put in a job object, so it was not left running (or could not be ended: see `ended`).

    `process` is the Popen that was started suspended, `ended` is whether it is gone."""

    process: subprocess.Popen | None = None
    ended: bool = True


def _limit_information():
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION: the structure that sets kill-on-close for a job."""
    wt = _load().wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wt.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD)]

    class Counters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Counters), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    return Extended()


def _accounting_information():
    """JOBOBJECT_BASIC_ACCOUNTING_INFORMATION: the structure that says how many processes are alive in a job."""
    wt = _load().wintypes

    class Accounting(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                    ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                    ("TotalPageFaultCount", wt.DWORD), ("TotalProcesses", wt.DWORD),
                    ("ActiveProcesses", wt.DWORD), ("TotalTerminatedProcesses", wt.DWORD)]

    return Accounting()


class Job:
    """A Job Object that holds a step and every process it starts, whatever happens to their parents.

    Closing the last handle kills what is left (kill-on-close), so a checker that dies takes the step with it.
    The job holds the step's own process tree: no breakaway flag is set, so a process the step starts with
    CreateProcess stays in it. A process the step asks another service to start (through WMI or the Task Scheduler)
    is a child of that service, not of the step, and is outside the job.
    """

    def __init__(self, memory: int | None = None) -> None:
        """`memory`, when given, is the most committed bytes any one process in the job may hold (the RLIMIT_AS of
        POSIX): an allocation past it fails in that process with MemoryError and the rest of the system is untouched."""
        api = _load()
        handle = api.k32.CreateJobObjectW(None, None)
        if not handle:
            raise _fail()
        self._handle = handle
        info = _limit_information()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if memory is not None:
            info.BasicLimitInformation.LimitFlags |= JOB_OBJECT_LIMIT_PROCESS_MEMORY
            info.ProcessMemoryLimit = memory
        if not api.k32.SetInformationJobObject(handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info),
                                               ctypes.sizeof(info)):
            error = _fail()
            self.close()
            raise error

    def assign(self, process: int) -> None:
        """Put a process in the job; raises OSError when the system refuses."""
        if not _load().k32.AssignProcessToJobObject(self._handle, process):
            raise _fail()

    def terminate(self, code: int = 1) -> None:
        """End every process in the job now."""
        if not _load().k32.TerminateJobObject(self._handle, code):
            raise _fail()

    def active(self) -> int:
        """How many processes in the job are still alive."""
        info = _accounting_information()
        if not _load().k32.QueryInformationJobObject(self._handle, JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
                                                      ctypes.byref(info), ctypes.sizeof(info), None):
            raise _fail()
        return info.ActiveProcesses

    def wait_empty(self, seconds: float) -> bool:
        """Wait until no process is left in the job; False when some are still alive after `seconds`."""
        deadline = time.monotonic() + seconds
        while True:
            if self.active() == 0:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    def close(self) -> None:
        """Close the handle; anything still in the job is killed by kill-on-close."""
        handle, self._handle = self._handle, None
        if handle:
            _load().k32.CloseHandle(handle)


_own_job: Job | None = None


def limit_own_memory(memory: int) -> None:
    """Put this process in a job whose per-process memory limit is `memory` bytes, and keep the job for the life of
    the process. Raises OSError when the system refuses: the caller must not go on unlimited."""
    global _own_job
    job = Job(memory)
    try:
        job.assign(_load().k32.GetCurrentProcess())
    except OSError:
        job.close()
        raise
    _own_job = job


def start_in_job(job: Job, argv, *, executable: str, cwd, env: dict[str, str], stdout) -> subprocess.Popen:
    """Start a program suspended, put it in the job, and only then let it run: it cannot start a child first.

    No shell. When the process cannot be put in the job it is ended and JobError is raised: a step is never left
    running outside a job. A program that cannot be started raises the OSError Popen raised.
    """
    api = _load()
    proc = subprocess.Popen(
        list(argv), executable=executable, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stdout,
        stderr=subprocess.STDOUT, shell=False, creationflags=CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP,
    )
    handle = int(proc._handle)  # Popen holds the only handle it opened, with all access
    try:
        job.assign(handle)
    except OSError as exc:
        raise _refused(proc, handle, exc.errno, f"could not put the step in a job object: {exc.strerror}") from exc
    if api.ntdll.NtResumeProcess(handle) != 0:
        with contextlib.suppress(OSError):
            job.terminate()
        raise _refused(proc, handle, errno.EIO, "could not put the step in a job object: it could not be started")
    return proc


def _refused(proc: subprocess.Popen, handle: int, code: int | None, message: str) -> JobError:
    """End a process that never ran and was not put in a job, and return the error to raise; it never waits without
    a bound: a process that does not end is said so in the error."""
    _load().k32.TerminateProcess(handle, 1)
    error = JobError(code, message)
    error.process = proc
    try:
        proc.wait(timeout=_END)
    except subprocess.TimeoutExpired:
        error.ended = False
        error.strerror = f"{message}; the process did not end"
    return error
