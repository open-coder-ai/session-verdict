"""Made lines, read by `shell_unwrap.unwrapped` and run by bash with stand-in programs: each program bash ran is read.

The seed is fixed. KNOWN holds the numbers of the lines that already differ (the known gaps); a line may leave that set
and none may join it. A new or changed maker in shell_oracle.py makes new lines: list the numbers again then.
"""

import os
import shutil
import subprocess

import pytest
import shell_oracle

SEED, COUNT = 20261225, 1500
FORMS_SEED, FORMS_COUNT = 20261226, 1500
KNOWN = frozenset({
    29, 31, 79, 121, 309, 472, 813, 941, 968, 1005, 1220, 1248, 1377,
})
def _bash_major():
    """The major version of the bash on PATH, 0 where there is none or the stand-ins cannot run (Windows)."""
    if os.name == "nt" or not shutil.which("bash") or not shutil.which("sh") or not shutil.which("xargs"):
        return 0
    out = subprocess.run(["bash", "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True, text=True, check=False)
    return int(out.stdout.strip() or 0)


@pytest.mark.skipif(_bash_major() < 5, reason="needs bash 5, sh and xargs, and stand-ins that are shell scripts")
def test_each_program_bash_runs_is_read(tmp_path):
    """No line outside the known gaps has a program, or a program's words, that bash ran and the reader did not give."""
    found, taken = shell_oracle.walk(SEED, COUNT, str(tmp_path))
    new = [(n, kind, line, detail) for line, _, kind, detail, n in found if kind != "ghost" and n not in KNOWN]
    assert taken > COUNT * 0.85
    assert not new, f"{len(new)} new differences, the first: {sorted(new)[:5]}"


@pytest.mark.skipif(_bash_major() < 5, reason="needs bash 5, sh and xargs, and stand-ins that are shell scripts")
def test_shell_text_in_ansi_quotes_and_here_document_backslashes_are_read_as_bash_reads_them(tmp_path):
    """Over made lines of the two forms: what the reader gives is what ran, or it says it could not read the line."""
    found, taken = shell_oracle.walk(FORMS_SEED, FORMS_COUNT, str(tmp_path), lines_of=shell_oracle.Forms)
    wrong = sorted((n, kind, line, detail) for line, _, kind, detail, n in found
                   if kind != "unread" or "`sh` or `dash`" not in detail)
    assert taken > FORMS_COUNT * 0.6
    assert not wrong, f"{len(wrong)} differences, the first: {wrong[:5]}"
