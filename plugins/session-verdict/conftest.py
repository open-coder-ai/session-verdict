"""Measurement only (removed before merge): print seconds per test file."""
import collections

_t = collections.defaultdict(float)


def pytest_runtest_logreport(report):
    _t[report.nodeid.split("::")[0]] += report.duration


def pytest_terminal_summary(terminalreporter):
    for k, v in sorted(_t.items()):
        terminalreporter.write_line(f"PERFILE {k} {v:.2f}")
