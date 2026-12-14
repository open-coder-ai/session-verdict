"""tools/test_shard.py: every test file lands in exactly one shard, and the split is deterministic."""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN / "tools"))

import test_shard


class TestShard(unittest.TestCase):
    def test_union_is_every_file_with_no_overlap(self):
        files = test_shard.discover()
        names = sorted(n for n, _ in files)
        self.assertTrue(names)
        for count in (1, 4, 8):
            shards = test_shard.split(files, count)
            self.assertEqual(len(shards), count)
            flat = [n for s in shards for n in s]
            self.assertEqual(len(flat), len(set(flat)), f"a file is in two shards for COUNT {count}")
            self.assertEqual(sorted(flat), names)

    def test_same_input_same_output(self):
        files = test_shard.discover()
        self.assertEqual(test_shard.split(files, 8), test_shard.split(files, 8))
        self.assertEqual(test_shard.split(files, 8), test_shard.split(list(reversed(files)), 8))

    def test_greedy_largest_first(self):
        files = [("a", 10), ("b", 7), ("c", 6), ("d", 5), ("e", 1)]
        self.assertEqual(test_shard.split(files, 2), [["a", "d"], ["b", "c", "e"]])

    def test_command_line_matches_split(self):
        raw = subprocess.run(
            [sys.executable, str(PLUGIN / "tools" / "test_shard.py"), "3", "8"],
            cwd=PLUGIN, capture_output=True, check=True,
        ).stdout
        self.assertNotIn(b"\r", raw)  # a CR would stay in each file name when bash splits the output
        self.assertEqual(raw.decode().split("\n")[:-1], test_shard.split(test_shard.discover(), 8)[3])

    def test_bad_arguments_fail(self):
        for args in (["8", "8"], ["-1", "4"], ["0", "0"], ["x", "4"], ["1"]):
            r = subprocess.run(
                [sys.executable, str(PLUGIN / "tools" / "test_shard.py"), *args],
                cwd=PLUGIN, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r.returncode, 2, args)
            self.assertEqual(r.stdout, "")


if __name__ == "__main__":
    unittest.main()
