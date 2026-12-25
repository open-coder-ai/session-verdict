"""tools/test_shard.py: every test file lands in exactly one shard, and the split is deterministic and time-balanced."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN / "tools"))

import test_shard

OSES = ("ubuntu-latest", "macos-latest", "windows-latest")


class TestShard(unittest.TestCase):
    def test_union_is_every_file_with_no_overlap(self):
        for os_name in OSES:
            files = test_shard.discover(os_name=os_name)
            names = sorted(n for n, _ in files)
            self.assertTrue(names)
            for count in (1, 2, 3, 4, 9, 10):
                shards = test_shard.split(files, count)
                self.assertEqual(len(shards), count)
                flat = [n for s in shards for n in s]
                self.assertEqual(len(flat), len(set(flat)), f"a file is in two shards for {os_name} COUNT {count}")
                self.assertEqual(sorted(flat), names)

    def test_same_input_same_output(self):
        for os_name in OSES:
            files = test_shard.discover(os_name=os_name)
            self.assertEqual(test_shard.split(files, 8), test_shard.split(files, 8))
            self.assertEqual(test_shard.split(files, 8), test_shard.split(list(reversed(files)), 8))

    def test_greedy_heaviest_first(self):
        files = [("a", 10), ("b", 7), ("c", 6), ("d", 5), ("e", 1)]
        self.assertEqual(test_shard.split(files, 2), [["a", "d"], ["b", "c", "e"]])

    def test_every_recorded_file_exists(self):
        times = test_shard.load_times()
        self.assertEqual(sorted(times), sorted(OSES))
        on_disk = {p.relative_to(PLUGIN).as_posix() for p in (PLUGIN / "tests").glob("test_*.py")}
        for os_name, recorded in times.items():
            for name, seconds in recorded.items():
                self.assertIn(name, on_disk, f"{name} is in test_times.json for {os_name} but is not a test file")
                self.assertGreaterEqual(seconds, 0)

    def test_unrecorded_file_falls_back_to_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tests").mkdir()
            (root / "tests" / "test_known.py").write_bytes(b"x" * 100)
            (root / "tests" / "test_new.py").write_bytes(b"x" * 300)
            weights = dict(test_shard.discover(root, "linux-x", {"linux-x": {"tests/test_known.py": 5.0}}))
            self.assertEqual(weights["tests/test_known.py"], 5.0)
            self.assertAlmostEqual(weights["tests/test_new.py"], 15.0)  # 300 bytes at the recorded 0.05 s per byte
            # with no recorded time at all, the weight is the size, as before
            weights = dict(test_shard.discover(root, "linux-x", {}))
            self.assertEqual(weights, {"tests/test_known.py": 100.0, "tests/test_new.py": 300.0})

    def test_recorded_times_balance_better_than_the_largest_file_split(self):
        for os_name in OSES:
            files = test_shard.discover(os_name=os_name)
            weight = dict(files)
            shards = test_shard.split(files, 4)
            loads = [sum(weight[n] for n in s) for s in shards]
            # greedy by time keeps the lightest and heaviest shard within the heaviest single file of each other
            self.assertLessEqual(max(loads) - min(loads), max(weight.values()), os_name)

    @staticmethod
    def _spread_ok(weights, count):
        loads = [sum(weights[n] for n in s) for s in test_shard.split(list(weights.items()), count)]
        return max(loads) <= 1.05 * sum(loads) / count

    def test_recorded_times_split_evenly_on_windows_and_ubuntu(self):
        # Windows runs 10 shards under a 30 minute job limit; a stale times file left shard 4 at 27 minutes.
        # Only recorded files count, so a new test file without an entry yet never fails this.
        for os_name, count in (("windows-latest", 10), ("ubuntu-latest", 3)):
            recorded = test_shard.load_times()[os_name]
            self.assertTrue(self._spread_ok(recorded, count), os_name)

    def test_the_spread_check_flags_an_uneven_split(self):
        self.assertFalse(self._spread_ok({"a": 100.0, "b": 1.0, "c": 1.0}, 3))
        self.assertTrue(self._spread_ok({"a": 10.0, "b": 10.0, "c": 10.0}, 3))

    def test_command_line_matches_split(self):
        raw = subprocess.run(
            [sys.executable, str(PLUGIN / "tools" / "test_shard.py"), "3", "8"],
            cwd=PLUGIN, capture_output=True, check=True,
        ).stdout
        self.assertNotIn(b"\r", raw)  # a CR would stay in each file name when bash splits the output
        expected = test_shard.split(test_shard.discover(os_name=test_shard.current_os()), 8)[3]
        self.assertEqual(raw.decode().split("\n")[:-1], expected)

    def test_command_line_takes_an_os(self):
        raw = subprocess.run(
            [sys.executable, str(PLUGIN / "tools" / "test_shard.py"), "0", "10", "windows-latest"],
            cwd=PLUGIN, capture_output=True, check=True,
        ).stdout
        expected = test_shard.split(test_shard.discover(os_name="windows-latest"), 10)[0]
        self.assertEqual(raw.decode().split("\n")[:-1], expected)

    def test_an_empty_shard_is_refused(self):
        count = len(test_shard.discover()) + 1
        r = subprocess.run(
            [sys.executable, str(PLUGIN / "tools" / "test_shard.py"), str(count - 1), str(count)],
            cwd=PLUGIN, capture_output=True, text=True, check=False,
        )
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, "")

    def test_bad_arguments_fail(self):
        for args in (["8", "8"], ["-1", "4"], ["0", "0"], ["x", "4"], ["1"], ["0", "2", "solaris"], ["0", "2", "x", "y"]):
            r = subprocess.run(
                [sys.executable, str(PLUGIN / "tools" / "test_shard.py"), *args],
                cwd=PLUGIN, capture_output=True, text=True, check=False,
            )
            self.assertEqual(r.returncode, 2, args)
            self.assertEqual(r.stdout, "")

    def test_times_file_is_valid_json_with_a_source(self):
        data = json.loads((PLUGIN / "tools" / "test_times.json").read_text(encoding="utf-8"))
        self.assertEqual(data["unit"], "seconds")
        self.assertTrue(data["source"])


if __name__ == "__main__":
    unittest.main()
