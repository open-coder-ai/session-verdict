"""Review R9c point 6: attribution._text_strict reads "" only for a file that is gone, never through a link or a locked folder."""
import os

import pytest

from session_verdict import attribution as rule


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_a_file_in_a_folder_that_cannot_be_searched_is_unreadable_not_empty(tmp_path, monkeypatch):
    folder = tmp_path / "locked"
    folder.mkdir()
    (folder / "o.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    real = os.lstat

    def lstat(path, *args, **kwargs):
        """lstat that is refused inside the locked folder, as it is for a user who cannot search it."""
        if str(path).startswith(str(folder) + os.sep):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    assert rule._text_strict(str(tmp_path), "locked/o.py") is None


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root can search a mode 000 folder; the monkeypatched test above covers it")
def test_a_file_in_a_mode_000_folder_is_unreadable_not_empty(tmp_path):
    folder = tmp_path / "locked"
    folder.mkdir()
    (folder / "o.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    folder.chmod(0)
    try:
        assert rule._text_strict(str(tmp_path), "locked/o.py") is None
    finally:
        folder.chmod(0o700)


def test_a_file_whose_parent_folder_is_a_link_is_not_followed(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "o.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    (tmp_path / "dirlink").symlink_to(real, target_is_directory=True)
    assert rule._text_strict(str(tmp_path), "dirlink/o.py") is None
    assert rule._text_strict(str(tmp_path), "real/o.py") == "x = 1\n"


def test_a_missing_file_or_a_missing_parent_folder_reads_as_empty(tmp_path):
    assert [rule._text_strict(str(tmp_path), p) for p in ("gone.py", "nofolder/o.py", "nofolder/deeper/o.py")] == ["", "", ""]


def test_a_parent_that_exists_but_is_a_regular_file_is_unreadable_not_empty(tmp_path):
    (tmp_path / "plain").write_text("x\n", encoding="utf-8")
    assert rule._text_strict(str(tmp_path), "plain/o.py") is None
    assert rule._text_strict(str(tmp_path), "plain/deeper/o.py") is None
