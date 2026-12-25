"""One Go build cache for a test process: a re-run's HOME is new each time, so `go test` would compile testing each time."""
from __future__ import annotations

import os
import shlex
import shutil
from pathlib import Path


def go_shim(folder: Path) -> Path | None:
    """A `go` in folder/bin that runs the real one with folder/build as its build cache and no cached test result;
    None on Windows and where go is not installed."""
    real = shutil.which("go")
    if real is None or os.name != "posix":
        return None
    shim = folder / "bin" / "go"
    shim.parent.mkdir()
    shim.write_text(f"#!/bin/sh\nGOCACHE={shlex.quote(str(folder / 'build'))} GOFLAGS=-count=1 "
                    f"exec {shlex.quote(real)} \"$@\"\n", encoding="utf-8")
    shim.chmod(0o755)
    return shim.parent
