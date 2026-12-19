#!/usr/bin/env python3
"""
Compare pytest durations between two runs and identify slow tests.
"""
import re
from pathlib import Path
from typing import Dict, List, Tuple


def parse_durations_output(text: str) -> Dict[str, float]:
    """Parse pytest durations section and return dict of test -> seconds."""
    durations = {}
    # Match lines like: "0.42s call     tests/test_verdict.py::test_check_verdict_ok"
    # or: "0.42 s call     tests/test_verdict.py::test_check_verdict_ok"
    pattern = r'(\d+\.\d+)\s*s\s+\w+\s+(tests/[^\s]+)'
    
    for match in re.finditer(pattern, text):
        seconds = float(match.group(1))
        test_path = match.group(2)
        durations[test_path] = seconds
    
    return durations


def parse_total_time(text: str) -> float:
    """Parse total test execution time."""
    # Match "passed in 123.45s" or similar
    match = re.search(r'in\s+([\d.]+)s\b', text)
    if match:
        return float(match.group(1))
    return 0.0


def compare_durations(sv_style_text: str, main_text: str) -> None:
    """Compare durations and identify slow tests."""
    sv_durations = parse_durations_output(sv_style_text)
    main_durations = parse_durations_output(main_text)
    
    sv_total = parse_total_time(sv_style_text)
    main_total = parse_total_time(main_text)
    
    print("=" * 100)
    print("TOTAL EXECUTION TIME COMPARISON")
    print("=" * 100)
    print(f"sv-style (branch) total: {sv_total:.2f}s")
    print(f"main (baseline) total:   {main_total:.2f}s")
    print(f"Difference:              {sv_total - main_total:+.2f}s")
    print(f"Percentage change:       {((sv_total - main_total) / main_total * 100):+.1f}%")
    print()
    
    # Find tests that got slower
    slower_tests: List[Tuple[str, float, float, float]] = []
    
    for test_path in sv_durations:
        if test_path in main_durations:
            sv_time = sv_durations[test_path]
            main_time = main_durations[test_path]
            diff = sv_time - main_time
            if diff > 0.01:  # Only report if at least 10ms slower
                ratio = sv_time / main_time if main_time > 0 else 1.0
                slower_tests.append((test_path, main_time, sv_time, diff))
    
    # Sort by difference (largest first)
    slower_tests.sort(key=lambda x: x[3], reverse=True)
    
    print("=" * 100)
    print("TESTS THAT GOT SLOWER ON sv-style (sorted by time difference)")
    print("=" * 100)
    print(f"{'Test Path':<70} {'Main':<10} {'sv-style':<10} {'Diff':<10} {'Ratio':<8}")
    print("-" * 100)
    
    very_slow_threshold = 2.0  # 2x slower or more
    for test_path, main_time, sv_time, diff in slower_tests:
        ratio = sv_time / main_time if main_time > 0 else 1.0
        marker = " ⚠️ VERY SLOW" if ratio >= very_slow_threshold else ""
        print(f"{test_path:<70} {main_time:>8.2f}s {sv_time:>8.2f}s {diff:>8.2f}s {ratio:>6.2f}x{marker}")
    
    print()
    print("=" * 100)
    print("SUMMARY")
    print("=" * 100)
    very_slow = [t for t in slower_tests if t[1] > 0 and t[2] / t[1] >= 2.0]
    somewhat_slow = [t for t in slower_tests if t[1] > 0 and t[2] / t[1] < 2.0]
    
    print(f"Total tests analyzed: {len(sv_durations)}")
    print(f"Tests that got slower: {len(slower_tests)}")
    print(f"  - Very slow (2x+ slower): {len(very_slow)}")
    print(f"  - Somewhat slower: {len(somewhat_slow)}")
    print()
    
    if very_slow:
        print("VERY SLOW TESTS (2x+ slower on sv-style):")
        total_extra_time = 0
        for test_path, main_time, sv_time, diff in very_slow:
            print(f"  - {test_path}")
            print(f"    main: {main_time:.2f}s, sv-style: {sv_time:.2f}s, diff: +{diff:.2f}s ({sv_time/main_time:.1f}x)")
            total_extra_time += diff
        print(f"  Total extra time from very slow tests: {total_extra_time:.2f}s")
        print()


if __name__ == "__main__":
    import sys
    
    if len(sys.argv) != 3:
        print("Usage: python compare_durations.py <sv_style_output> <main_output>")
        sys.exit(1)
    
    sv_style_file = sys.argv[1]
    main_file = sys.argv[2]
    
    with open(sv_style_file) as f:
        sv_text = f.read()
    
    with open(main_file) as f:
        main_text = f.read()
    
    compare_durations(sv_text, main_text)
