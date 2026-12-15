"""The file-safety calls, behind one name.

Every open that must not follow a link, must not block, or must stay below a folder that is already open goes
through this module. The bodies here are the POSIX ones, moved unchanged from where they were written inline: the
same flags, modes and arguments. Callers hold file descriptors and pass the open folder to work below it.
Windows has its own branch in each function, built on winfs (CreateFileW with a reparse check, held folders, create
once by rename); the callers do not change. The POSIX bodies are the ones that were here before.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat

_NT = os.name == "nt"
if _NT:
    from . import winfs

# the POSIX-only flags are 0 where they do not exist, so this module imports on Windows
NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW
_NEW_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW
_REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
# what a file system without hard links answers when a temporary file is linked into place
_NO_LINK = (errno.EPERM, errno.ENOTSUP, errno.EMLINK, errno.EXDEV, errno.ENOSYS)


def open_nofollow(path, flags: int = os.O_RDONLY, folder: int | None = None, mode: int = 0o777) -> int:
    """os.open with O_NOFOLLOW added: a final link is refused, never followed."""
    if _NT:
        return winfs.open_nofollow(path, flags, folder)
    return os.open(path, flags | os.O_NOFOLLOW, mode, dir_fd=folder)


def open_dir(path, folder: int | None = None) -> int:
    """A descriptor on a folder, read-only, never through a final link; below the open folder when given."""
    if _NT:
        return winfs.open_nofollow(path, os.O_RDONLY, folder, directory=True)
    return os.open(path, DIR_FLAGS, dir_fd=folder)


def open_regular(path, flags: int = os.O_RDONLY) -> int:
    """os.open that cannot wait on a FIFO and never follows a final link; the type is checked on the open file."""
    if _NT:
        return winfs.open_regular(path, flags)
    return os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))


def mkdir_at(name, mode: int, folder: int) -> None:
    """Make a folder below the open folder."""
    if _NT:
        return winfs.mkdir_at(name, folder)
    os.mkdir(name, mode, dir_fd=folder)


def make_private_dir(path) -> None:
    """Make one folder, private from its first instant; FileExistsError when the name is taken, and an existing folder
    is left as it is. On Windows its protected access list (the user, SYSTEM and Administrators) is set by the
    creating call itself; on POSIX it is mode 0700."""
    if _NT:
        return winfs.create_private_dir(path)
    os.mkdir(path, 0o700)


def unlink_at(name, folder: int) -> None:
    """Remove a name (a link is removed, not followed) from the open folder."""
    if _NT:
        return winfs.unlink_at(name, folder)
    os.unlink(name, dir_fd=folder)


def stat_at(name, folder: int) -> os.stat_result:
    """lstat of a name below the open folder."""
    if _NT:
        return os.lstat(winfs.path_at(folder, name))
    return os.stat(name, dir_fd=folder, follow_symlinks=False)


def readlink_at(name, folder: int) -> str:
    """The target of a link below the open folder."""
    if _NT:
        return os.readlink(winfs.path_at(folder, name))
    return os.readlink(name, dir_fd=folder)


def symlink_at(target, name, folder: int) -> None:
    """Make a link below the open folder."""
    if _NT:
        return os.symlink(target, winfs.path_at(folder, name))
    os.symlink(target, name, dir_fd=folder)


def create_new(name, mode: int = 0o600, folder: int | None = None) -> int:
    """A write descriptor on a file that did not exist (O_EXCL), never through a link; below the folder if given."""
    if _NT:  # the mode has no meaning here: the file inherits the folder's access list
        return winfs.open_nofollow(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, folder)
    return os.open(name, _NEW_FLAGS, mode, dir_fd=folder)


def create_once(folder: int, name: str, data: bytes) -> bool:
    """Create `name` holding all of `data`, mode 0600, only if nothing is there (a link counts); True when created.

    The bytes go to a temporary file in the same folder first, are flushed to disk, and are then linked into place:
    link fails when the name exists and never follows a link there, and a crash leaves no half-written file.
    """
    if _NT:
        return _create_once_nt(folder, name, data)
    tmp = f".{name}.{os.getpid()}.tmp"
    fd = create_new(tmp, 0o600, folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
        except FileExistsError:
            return False
        except OSError as exc:
            if exc.errno not in _NO_LINK:
                raise
            return _create_direct(folder, name, data)  # a file system without hard links
        return True
    finally:
        with contextlib.suppress(OSError):
            unlink_at(tmp, folder)


def _create_direct(folder: int, name: str, data: bytes) -> bool:
    """Create `name` in place with O_EXCL; True when created, False when something is there."""
    try:
        fd = create_new(name, 0o600, folder)
    except FileExistsError:
        return False
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return True


def _create_once_nt(folder: int, name: str, data: bytes) -> bool:
    """create_once on Windows: the same temporary file, then os.rename, which never replaces what is there."""
    tmp = f".{name}.{os.getpid()}.tmp"
    fd = create_new(tmp, 0o600, folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        return winfs.rename_new(folder, tmp, name)  # closed first: an open file cannot be renamed
    finally:
        with contextlib.suppress(OSError):
            unlink_at(tmp, folder)


def is_link(info: os.stat_result) -> bool:
    """Whether a stat result (of lstat or an open file) describes a link: a symlink, or on Windows any reparse point
    (a junction and a mount point are not symlinks to S_ISLNK). On POSIX this is S_ISLNK."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & _REPARSE)


def owned_by_me(target) -> bool:
    """Windows only: whether a file or folder, given as an open descriptor or a path, belongs to this user.

    A path is opened without following a reparse point. Every failure is a refusal: False, never a pass.
    """
    fd = None
    try:
        if isinstance(target, int):
            return winfs.owner_is_me(target)
        fd = winfs.open_nofollow(target, os.O_RDONLY, None, directory=True)
        return winfs.owner_is_me(fd)
    except Exception:  # noqa: BLE001  anything that stops the owner being read is a refusal, never a pass
        return False
    finally:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)


def final_path(fd: int) -> str:
    """Windows only: where the open descriptor is now, as an ordinary path."""
    return winfs.final_path(fd)


def mine(info: os.stat_result, fd: int | None = None) -> bool:
    """Whether the user running this owns the file described by info (on Windows, the open file `fd`; when its owner
    cannot be read, it is not mine)."""
    if _NT:
        return fd is not None and owned_by_me(fd)
    return not hasattr(os, "getuid") or info.st_uid == os.getuid()


def append_capped(folder: int, name: str, data: bytes, cap: int, owner_check=None) -> bool:
    """Append `data` to `name` below the open folder, only to a plain file of the user's own with one link, within
    `cap` bytes; True when written.

    The open cannot block: O_NONBLOCK makes a FIFO with no reader fail at once, and a FIFO with a reader, a device, a
    folder, a file with a second hard link or someone else's file is opened and then left alone, judged by fstat.
    `owner_check(info, fd)` is the ownership test; by default it is mine.
    """
    return _append(folder, name, lambda lines: data, cap, False, owner_check)


def append_counted(folder: int, name: str, make, cap: int, owner_check=None) -> bool:
    """append_capped for a line that numbers itself: `make(lines)` gives the bytes, where `lines` is the number of
    newlines already in the file, counted through the same descriptor (opened read-write), at most `cap` bytes."""
    return _append(folder, name, make, cap, True, owner_check)


def _append(folder: int, name: str, make, cap: int, counted: bool, owner_check) -> bool:
    """The shared body of append_capped and append_counted; True when a line was written."""
    flags = (os.O_RDWR if counted else os.O_WRONLY) | os.O_APPEND | os.O_CREAT | NONBLOCK
    fd = open_nofollow(name, flags, folder, 0o600)
    try:
        info = os.fstat(fd)
        if not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and (owner_check or mine)(info, fd)):
            return False
        data = make(_count_lines(fd, info.st_size, cap) if counted else 0)
        if info.st_size + len(data) > cap:
            return False
        os.write(fd, data)
        return True
    finally:
        os.close(fd)


def _count_lines(fd: int, size: int, cap: int) -> int:
    """The newlines in the first min(size, cap) bytes of fd, read from its start."""
    left, count = min(size, cap), 0
    os.lseek(fd, 0, os.SEEK_SET)
    while left > 0:
        chunk = os.read(fd, min(65536, left))
        if not chunk:
            break
        count += chunk.count(b"\n")
        left -= len(chunk)
    return count
