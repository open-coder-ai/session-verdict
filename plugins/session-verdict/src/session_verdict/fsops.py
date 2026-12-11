"""The file-safety calls, behind one name.

Every open that must not follow a link, must not block, or must stay below a folder that is already open goes
through this module. The bodies here are the POSIX ones, moved unchanged from where they were written inline: the
same flags, modes and arguments. Callers hold file descriptors and pass the open folder to work below it.
A second platform adds a branch here; the callers do not change.
"""

from __future__ import annotations

import contextlib
import errno
import os

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_NEW_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
# what a file system without hard links answers when a temporary file is linked into place
_NO_LINK = (errno.EPERM, errno.ENOTSUP, errno.EMLINK, errno.EXDEV, errno.ENOSYS)


def open_nofollow(path, flags: int = os.O_RDONLY, folder: int | None = None, mode: int = 0o777) -> int:
    """os.open with O_NOFOLLOW added: a final link is refused, never followed."""
    return os.open(path, flags | os.O_NOFOLLOW, mode, dir_fd=folder)


def open_dir(path, folder: int | None = None) -> int:
    """A descriptor on a folder, read-only, never through a final link; below the open folder when given."""
    return os.open(path, DIR_FLAGS, dir_fd=folder)


def open_regular(path, flags: int = os.O_RDONLY) -> int:
    """os.open that cannot wait on a FIFO and never follows a final link; the type is checked on the open file."""
    return os.open(path, flags | os.O_NONBLOCK | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))


def mkdir_at(name, mode: int, folder: int) -> None:
    """Make a folder below the open folder."""
    os.mkdir(name, mode, dir_fd=folder)


def unlink_at(name, folder: int) -> None:
    """Remove a name (a link is removed, not followed) from the open folder."""
    os.unlink(name, dir_fd=folder)


def stat_at(name, folder: int) -> os.stat_result:
    """lstat of a name below the open folder."""
    return os.stat(name, dir_fd=folder, follow_symlinks=False)


def readlink_at(name, folder: int) -> str:
    """The target of a link below the open folder."""
    return os.readlink(name, dir_fd=folder)


def symlink_at(target, name, folder: int) -> None:
    """Make a link below the open folder."""
    os.symlink(target, name, dir_fd=folder)


def create_new(name, mode: int = 0o600, folder: int | None = None) -> int:
    """A write descriptor on a file that did not exist (O_EXCL), never through a link; below the folder if given."""
    return os.open(name, _NEW_FLAGS, mode, dir_fd=folder)


def create_once(folder: int, name: str, data: bytes) -> bool:
    """Create `name` holding all of `data`, mode 0600, only if nothing is there (a link counts); True when created.

    The bytes go to a temporary file in the same folder first, are flushed to disk, and are then linked into place:
    link fails when the name exists and never follows a link there, and a crash leaves no half-written file.
    """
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
