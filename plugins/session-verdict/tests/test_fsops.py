"""The POSIX file-safety calls in fsops: the exact flags and modes each one passes, and what each one refuses."""

import errno
import os
import stat

import pytest

from session_verdict import fsops

CLOEXEC = getattr(os, "O_CLOEXEC", 0)
posix_args = pytest.mark.skipif(os.name == "nt", reason="pins the os.open arguments of the POSIX bodies (O_NOFOLLOW, "
                                "O_NONBLOCK, modes); the Windows bodies are tested in test_winfs.py")
posix_link = pytest.mark.skipif(os.name == "nt", reason="the hard-link fallback is POSIX-only; Windows creates once "
                                "by os.rename, tested in test_winfs.py")
no_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Windows has no FIFO: a pipe has no file-system name")



@pytest.fixture
def seen(monkeypatch):
    """Record the arguments of every os.open and return a real descriptor on /dev/null."""
    calls = []
    real = os.open

    def fake(path, flags, mode=0o777, *, dir_fd=None):
        calls.append((path, flags, mode, dir_fd))
        return real(os.devnull, os.O_RDONLY)

    monkeypatch.setattr(os, "open", fake)
    return calls


def _close(fd):
    os.close(fd)


@posix_args
def test_open_nofollow_adds_nofollow_and_keeps_the_other_flags_and_mode(seen):
    _close(fsops.open_nofollow("n", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK, 7, 0o600))
    assert seen == [("n", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600, 7)]


@posix_args
def test_open_nofollow_defaults_are_read_only_mode_0777_and_no_folder(seen):
    _close(fsops.open_nofollow("n"))
    assert seen == [("n", os.O_RDONLY | os.O_NOFOLLOW, 0o777, None)]


@posix_args
def test_open_dir_is_read_only_directory_nofollow_and_nothing_else(seen):
    _close(fsops.open_dir("d"))
    _close(fsops.open_dir("d", 5))
    want = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    assert seen == [("d", want, 0o777, None), ("d", want, 0o777, 5)]
    assert fsops.DIR_FLAGS == want


@posix_args
def test_open_regular_adds_nonblock_nofollow_and_cloexec_without_a_folder(seen):
    _close(fsops.open_regular("r"))
    _close(fsops.open_regular("r", os.O_RDONLY | os.O_WRONLY))
    base = os.O_NONBLOCK | os.O_NOFOLLOW | CLOEXEC
    assert seen == [("r", os.O_RDONLY | base, 0o777, None), ("r", os.O_RDONLY | os.O_WRONLY | base, 0o777, None)]


@posix_args
def test_create_new_is_write_create_excl_nofollow_mode_0600_by_default(seen):
    _close(fsops.create_new("c"))
    _close(fsops.create_new("c", 0o644, 9))
    want = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    assert seen == [("c", want, 0o600, None), ("c", want, 0o644, 9)]


def test_open_dir_refuses_a_link_to_a_folder_and_a_file(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "file").write_text("x")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    (tmp_path / "filelink").symlink_to(tmp_path / "file")
    for name in ("link", "filelink", "file", "missing"):
        with pytest.raises(OSError):
            fsops.open_dir(tmp_path / name)
    fd = fsops.open_dir(tmp_path / "real")
    assert stat.S_ISDIR(os.fstat(fd).st_mode)
    os.close(fd)


def test_open_dir_below_an_open_folder_refuses_a_link_there(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    top = fsops.open_dir(tmp_path)
    try:
        with pytest.raises(OSError):
            fsops.open_dir("link", top)
        os.close(fsops.open_dir("real", top))
    finally:
        os.close(top)


def test_open_nofollow_refuses_a_final_link(tmp_path):
    (tmp_path / "f").write_text("x")
    (tmp_path / "l").symlink_to(tmp_path / "f")
    with pytest.raises(OSError):
        fsops.open_nofollow(tmp_path / "l")
    os.close(fsops.open_nofollow(tmp_path / "f"))


@no_fifo
def test_open_regular_refuses_a_final_link_and_does_not_wait_on_a_fifo(tmp_path):
    (tmp_path / "f").write_text("x")
    (tmp_path / "l").symlink_to(tmp_path / "f")
    os.mkfifo(tmp_path / "p")
    with pytest.raises(OSError):
        fsops.open_regular(tmp_path / "l")
    fd = fsops.open_regular(tmp_path / "p")  # O_NONBLOCK: a FIFO with no writer opens at once, and is not a file
    try:
        assert not stat.S_ISREG(os.fstat(fd).st_mode)
    finally:
        os.close(fd)
    fd = fsops.open_regular(tmp_path / "f")
    assert stat.S_ISREG(os.fstat(fd).st_mode)
    os.close(fd)


def test_create_new_refuses_an_existing_name_and_a_dangling_link(tmp_path):
    folder = fsops.open_dir(tmp_path)
    try:
        os.close(fsops.create_new("a", 0o600, folder))
        with pytest.raises(FileExistsError):
            fsops.create_new("a", 0o600, folder)
        (tmp_path / "dangling").symlink_to(tmp_path / "nowhere")
        with pytest.raises(FileExistsError):
            fsops.create_new("dangling", 0o600, folder)
        assert not (tmp_path / "nowhere").exists()
        if os.name != "nt":  # mode bits mean nothing on Windows: the file inherits the folder's access list
            assert stat.S_IMODE(os.stat(tmp_path / "a").st_mode) == 0o600
    finally:
        os.close(folder)


def test_folder_calls_work_below_the_open_folder_and_do_not_follow_links(tmp_path):
    folder = fsops.open_dir(tmp_path)
    try:
        fsops.mkdir_at("sub", 0o700, folder)
        with pytest.raises(FileExistsError):
            fsops.mkdir_at("sub", 0o700, folder)
        if os.name != "nt":  # mode bits mean nothing on Windows: the file inherits the folder's access list
            assert stat.S_IMODE(os.stat(tmp_path / "sub").st_mode) == 0o700
        fsops.symlink_at("sub", "ln", folder)
        assert fsops.readlink_at("ln", folder) == "sub"
        assert stat.S_ISLNK(fsops.stat_at("ln", folder).st_mode)
        assert stat.S_ISDIR(fsops.stat_at("sub", folder).st_mode)
        fsops.unlink_at("ln", folder)  # the link goes, its target stays
        assert not os.path.lexists(tmp_path / "ln") and (tmp_path / "sub").is_dir()
        with pytest.raises(FileNotFoundError):
            fsops.unlink_at("ln", folder)
        with pytest.raises(FileNotFoundError):
            fsops.stat_at("ln", folder)
    finally:
        os.close(folder)


def test_create_once_writes_once_and_a_second_call_leaves_the_first(tmp_path):
    folder = fsops.open_dir(tmp_path)
    try:
        assert fsops.create_once(folder, "base.json", b"first") is True
        assert fsops.create_once(folder, "base.json", b"second") is False
        assert (tmp_path / "base.json").read_bytes() == b"first"
        if os.name != "nt":  # mode bits mean nothing on Windows: the file inherits the folder's access list
            assert stat.S_IMODE(os.stat(tmp_path / "base.json").st_mode) == 0o600
        assert sorted(p.name for p in tmp_path.iterdir()) == ["base.json"]  # the temporary file is gone
    finally:
        os.close(folder)


def test_create_once_never_writes_through_a_link_and_reports_not_created(tmp_path):
    (tmp_path / "victim").write_text("keep")
    (tmp_path / "base.json").symlink_to(tmp_path / "victim")
    folder = fsops.open_dir(tmp_path)
    try:
        assert fsops.create_once(folder, "base.json", b"new") is False
        assert (tmp_path / "victim").read_text() == "keep"
        assert (tmp_path / "base.json").is_symlink()
    finally:
        os.close(folder)


def test_create_once_names_its_temporary_file_from_the_name_and_pid(tmp_path, monkeypatch):
    made = []
    real = fsops.create_new
    monkeypatch.setattr(fsops, "create_new", lambda name, mode=0o600, folder=None: made.append((name, mode)) or
                        real(name, mode, folder))
    folder = fsops.open_dir(tmp_path)
    try:
        fsops.create_once(folder, "base.json", b"x")
    finally:
        os.close(folder)
    assert made == [(f".base.json.{os.getpid()}.tmp", 0o600)]


@pytest.mark.parametrize("code", [errno.EPERM, errno.ENOTSUP, errno.EMLINK, errno.EXDEV, errno.ENOSYS])
def test_create_once_falls_back_to_a_direct_exclusive_create_when_hard_links_are_refused(tmp_path, monkeypatch, code):
    def refuse(*args, **kwargs):
        raise OSError(code, "no hard links")

    monkeypatch.setattr(os, "link", refuse)
    folder = fsops.open_dir(tmp_path)
    try:
        assert fsops.create_once(folder, "base.json", b"direct") is True
        assert fsops.create_once(folder, "base.json", b"again") is False
        assert (tmp_path / "base.json").read_bytes() == b"direct"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["base.json"]
    finally:
        os.close(folder)


@posix_link
def test_create_once_raises_any_other_link_error_and_removes_its_temporary_file(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError(errno.EIO, "disk")

    monkeypatch.setattr(os, "link", refuse)
    folder = fsops.open_dir(tmp_path)
    try:
        with pytest.raises(OSError) as info:
            fsops.create_once(folder, "base.json", b"x")
        assert info.value.errno == errno.EIO
        assert list(tmp_path.iterdir()) == []
    finally:
        os.close(folder)


def test_the_direct_create_refuses_a_link_and_an_existing_file(tmp_path):
    (tmp_path / "victim").write_text("keep")
    (tmp_path / "l").symlink_to(tmp_path / "victim")
    (tmp_path / "f").write_text("here")
    folder = fsops.open_dir(tmp_path)
    try:
        assert fsops._create_direct(folder, "l", b"new") is False
        assert fsops._create_direct(folder, "f", b"new") is False
        assert fsops._create_direct(folder, "g", b"new") is True
        assert (tmp_path / "victim").read_text() == "keep" and (tmp_path / "f").read_text() == "here"
    finally:
        os.close(folder)
