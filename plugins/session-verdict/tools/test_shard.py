"""Print the test files of one CI shard.

    python tools/test_shard.py INDEX COUNT

Run from plugins/session-verdict. INDEX is 0-based, 0 <= INDEX < COUNT. The files are tests/test_*.py, split greedily
by size in bytes: largest file first, each into the lightest shard so far (ties go to the lower shard number, and
equal sizes sort by name). The same files give the same split, and every file lands in exactly one shard.
One path per line with LF line ends (also on Windows), and forward slashes. An empty shard is an error, so pytest is never run with no file list
(that would run everything).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def discover(root: Path = ROOT) -> list[tuple[str, int]]:
    return [(p.relative_to(root).as_posix(), p.stat().st_size) for p in (root / "tests").glob("test_*.py")]


def split(files: list[tuple[str, int]], count: int) -> list[list[str]]:
    shards: list[list[str]] = [[] for _ in range(count)]
    load = [0] * count
    for name, size in sorted(files, key=lambda f: (-f[1], f[0])):
        i = min(range(count), key=lambda k: (load[k], k))
        shards[i].append(name)
        load[i] += size
    return [sorted(s) for s in shards]


def main(argv: list[str]) -> int:
    try:
        index, count = int(argv[1]), int(argv[2])
        if len(argv) != 3 or count < 1 or not 0 <= index < count:
            raise ValueError
    except (IndexError, ValueError):
        print("usage: test_shard.py INDEX COUNT   (0 <= INDEX < COUNT)", file=sys.stderr)
        return 2
    chosen = split(discover(), count)[index]
    if not chosen:
        print(f"shard {index} of {count} has no test files", file=sys.stderr)
        return 1
    # raw bytes: text-mode stdout writes CRLF on Windows, and bash would keep the CR in each file name
    sys.stdout.buffer.write("".join(f"{name}\n" for name in chosen).encode())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
