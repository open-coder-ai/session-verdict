"""Print the test files of one CI shard.

    python tools/test_shard.py INDEX COUNT [OS]

Run from plugins/session-verdict. INDEX is 0-based, 0 <= INDEX < COUNT. OS is a GitHub runner label
(ubuntu-latest, macos-latest or windows-latest); it defaults to the OS this runs on.

The files are tests/test_*.py, split greedily by weight: heaviest file first, each into the lightest shard so far
(ties go to the lower shard number, and equal weights sort by name). The weight is the seconds recorded for that file
and OS in tools/test_times.json. A file with no recorded time gets its size in bytes times the OS's recorded
seconds-per-byte, so a new test file is still placed sensibly. The same data gives the same split, and every file
lands in exactly one shard. A file is never split: its time is a floor for the shard that holds it.

One path per line with LF line ends (also on Windows), and forward slashes. An empty shard is an error, so pytest is
never run with no file list (that would run everything).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMES = Path(__file__).resolve().parent / "test_times.json"
PLATFORMS = {"linux": "ubuntu-latest", "darwin": "macos-latest", "win32": "windows-latest"}


def current_os() -> str:
    return PLATFORMS.get(sys.platform, "ubuntu-latest")


def load_times(path: Path = TIMES) -> dict[str, dict[str, float]]:
    return json.loads(path.read_text(encoding="utf-8"))["os"]


def discover(root: Path = ROOT, os_name: str | None = None, times: dict[str, dict[str, float]] | None = None
             ) -> list[tuple[str, float]]:
    """(path, weight) for every tests/test_*.py: recorded seconds, else size times the recorded seconds per byte."""
    recorded = (load_times() if times is None else times).get(os_name or current_os(), {})
    sized = [(p.relative_to(root).as_posix(), p.stat().st_size) for p in (root / "tests").glob("test_*.py")]
    known = [(recorded[n], size) for n, size in sized if n in recorded]
    total_bytes = sum(size for _, size in known)
    rate = sum(sec for sec, _ in known) / total_bytes if total_bytes else 1.0
    return [(n, float(recorded[n]) if n in recorded else size * rate) for n, size in sized]


def split(files: list[tuple[str, float]], count: int) -> list[list[str]]:
    shards: list[list[str]] = [[] for _ in range(count)]
    load = [0.0] * count
    for name, weight in sorted(files, key=lambda f: (-f[1], f[0])):
        i = min(range(count), key=lambda k: (load[k], k))
        shards[i].append(name)
        load[i] += weight
    return [sorted(s) for s in shards]


def main(argv: list[str]) -> int:
    try:
        if len(argv) not in (3, 4):
            raise ValueError
        index, count = int(argv[1]), int(argv[2])
        os_name = argv[3] if len(argv) == 4 else current_os()
        if count < 1 or not 0 <= index < count or os_name not in PLATFORMS.values():
            raise ValueError
    except ValueError:
        print("usage: test_shard.py INDEX COUNT [OS]   (0 <= INDEX < COUNT; OS is ubuntu-latest, macos-latest or "
              "windows-latest)", file=sys.stderr)
        return 2
    chosen = split(discover(os_name=os_name), count)[index]
    if not chosen:
        print(f"shard {index} of {count} has no test files", file=sys.stderr)
        return 1
    # raw bytes: text-mode stdout writes CRLF on Windows, and bash would keep the CR in each file name
    sys.stdout.buffer.write("".join(f"{name}\n" for name in chosen).encode())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
