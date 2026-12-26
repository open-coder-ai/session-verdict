"""Test-output reader: pass and fail counts, no-tests, collection errors and per-test results."""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

_DATA = json.loads(Path(__file__).with_name("data").joinpath("test_output.json").read_text(encoding="utf-8"))
_ANSI = re.compile(_DATA["ansi"])
_P = {e["id"]: (e["runner"], re.compile(e["pattern"], re.MULTILINE)) for e in _DATA["patterns"]}
_KINDS = {e["id"]: e["kind"] for e in _DATA["patterns"]}
_FLAGS = {e["id"]: e["flag"] for e in _DATA["patterns"] if e["kind"] == "flag"}
_STATUS = _DATA["status"]
# other runners' own success and failure lines: no counts are read from them, only whether they print one
_MARKERS = [(e["kind"], re.compile(e["pattern"], re.MULTILINE)) for e in _DATA["markers"]]
# the failure lines that cannot appear in a run that exited 0 and passed
_CONTRADICTS = [re.compile(e["pattern"], re.MULTILINE) for e in _DATA["markers"] if e["id"] in _DATA["contradicts_exit_zero"]]
_COLLECT = {k: re.compile(v, re.MULTILINE) for k, v in _DATA["collection"].items() if k != "note"}
_NO_RUN = [re.compile(p, re.MULTILINE) for p in _DATA["no_run"]["none"]]
_SOME_RUN = [re.compile(p, re.MULTILINE) for p in _DATA["no_run"]["some"]]
_QUIET_TOOLS = [tuple(t.split()) for t in _DATA["no_run"]["tools"]]
_OK = {e["id"]: re.compile(e["pattern"], re.MULTILINE) for e in _DATA["markers"] if e["kind"] == "ok"}
# what the other runners' summary lines count: tests that passed, and tests that ran without passing or were left out
_TALLIES = [(t.get("sum", False), re.compile(t["pattern"], re.MULTILINE), re.compile(t["passed"]),
             re.compile(t["beside"])) for t in _DATA["tallies"]]
_BESIDE = re.compile(r"\b(\d+) (?:skipped|xfailed|xpassed)\b|\bskipped=(\d+)")
_INTERRUPTED = re.compile(_DATA["interrupted"])
_THOUSANDS = re.compile(r"(?<![\d.,])\d{1,3}(?:[,\u00a0\u202f]\d{3})+(?![\d,]*\d)"
                        r"|(?<![\w.,-])[1-9]\d{0,2}(?:\.\d{3})+(?= tests?\b)"
                        r"|(?<![\w.,-])(?<!\w )[1-9]\d{0,2}(?: \d{3})+(?= tests?\b)")
# a piped run's own final summary: per runner, the lines that prove a pass; output that shows a kill or a crash proves none
_PIPED = _DATA["piped"]
_CRASH = re.compile(_PIPED["crash"], re.MULTILINE)
_BY_COMMAND = sorted(((tuple(c.split()), e) for e in _PIPED["runners"] for c in e["commands"]), key=lambda x: -len(x[0]))
SINKS = _PIPED["sinks"]
_TAIL = _PIPED["tail"]
BEYOND = 10**9  # what a count too long to be a real one reads as


@dataclass(frozen=True)
class TestSummary:
    """What a test run printed; a field with no evidence is None (counts) or False (flags)."""

    __test__ = False
    runner: str | None
    passed: int | None
    failed: int | None
    errors: int | None
    no_tests: bool
    collection_error: bool
    per_test: dict[str, str] = field(default_factory=dict)
    skipped: int | None = None
    ok: bool = False
    bad: bool = False
    contradicted: bool = False


def count(digits: str) -> int:
    """A printed count; one of ten digits or more reads as BEYOND, so it stays above zero and above any real count."""
    digits = digits.lstrip("0") or "0"
    return int(digits) if len(digits) < len(str(BEYOND)) else BEYOND


def _num(rx, text):
    """Return the first captured integer of rx in text, or None."""
    m = rx.search(text)
    return count(m.group(1)) if m else None


def _pytest_counts(body):
    """Counts from one pytest summary body; absent categories are zero, a no-tests body has none."""
    if body == "no tests ran":
        return None, None, None
    return tuple(_num(_P[i][1], body) or 0 for i in ("pytest_passed", "pytest_failed", "pytest_errors"))


def _unittest_counts(ran, detail):
    """Counts from Ran N plus a verdict detail such as 'failures=2, errors=1'."""
    failed, errors, skipped = (_num(_P[i][1], detail) or 0 for i in ("unittest_failures", "unittest_errors", "unittest_skipped"))
    return max(ran - failed - errors - skipped, 0), failed, errors


def _summaries(text):
    """Find every run summary as (start, end, runner, counts), in text order."""
    found = []
    for m in _P["pytest_summary"][1].finditer(text):
        found.append((m.start(), m.end(), "pytest", _pytest_counts(m.group("body"))))
    ver = _P["unittest_verdict"][1]
    for m in _P["unittest_ran"][1].finditer(text):
        v = ver.match(text, re.compile(r"\s*").match(text, m.end()).end())
        if v:
            counts = _unittest_counts(count(m.group("n")), v.group("detail") or "")
            found.append((m.start(), v.end(), "unittest", counts))
    return sorted(found, key=lambda f: f[0])


def summarize(output: str) -> TestSummary:
    """Read a test run's printed output; with several runs in it, only the last counts."""
    text = _ANSI.sub("", output).replace("\r\n", "\n").replace("\r", "\n")
    sums = _summaries(text)
    start = sums[-2][1] if len(sums) > 1 else 0
    seg = text[start:]
    runner, counts = (sums[-1][2], sums[-1][3]) if sums else (None, (None, None, None))
    flags = {"no_tests": False, "collection_error": False}
    per_test: dict[str, str] = {}
    last_hit, hit_runner = -1, None
    for eid, (r, rx) in _P.items():
        kind = _KINDS[eid]
        if kind in ("summary", "count", "ran", "verdict", "detail"):
            continue
        for m in rx.finditer(seg):
            if kind == "flag":
                flags[_FLAGS[eid]] = True
            else:
                name, status = m.group("name"), _STATUS[m.group("status")]
                if per_test.get(name) != "fail":
                    per_test[name] = status
            if m.start() >= last_hit:
                last_hit, hit_runner = m.start(), r
    if runner is None:
        runner = hit_runner
        if runner is None and _P["unittest_ran"][1].search(seg):
            runner = "unittest"
    skipped = None
    if sums and counts[0] is not None:
        span = text[sums[-1][0]:sums[-1][1]]
        skipped = _num(_P["pytest_skipped"][1], span) or _num(_P["unittest_skipped"][1], span)
    ok = bad = False
    if runner is None:
        ok = any(rx.search(text) for kind, rx in _MARKERS if kind == "ok")
        bad = any(rx.search(text) for kind, rx in _MARKERS if kind == "bad")
    contradicted = runner is None and any(rx.search(text) for rx in _CONTRADICTS)
    if runner is None and not bad and _none_ran(text):
        flags["no_tests"] = True
    return TestSummary(runner, *counts, flags["no_tests"], flags["collection_error"], per_test, skipped, ok, bad,
                       contradicted)


def digits(text: str) -> str:
    """The text with the commas or narrow blanks inside numbers dropped: "1,204 tests" is 1204 tests, and so is
    "1 204 tests"."""
    return _THOUSANDS.sub(lambda m: re.sub(r"\D", "", m.group()), text)


def plain_text(output: str) -> str:
    """The output without colours, with one kind of line end."""
    return _ANSI.sub("", output).replace("\r\n", "\n").replace("\r", "\n")


def _summary_tallies(text: str) -> list[tuple[int, int]]:
    """(passed, skipped or expected to fail) of every pytest and unittest summary."""
    return [(counts[0], sum(count(a or b) for a, b in _BESIDE.findall(text[start:end])))
            for start, end, _, counts in _summaries(text) if counts[0] is not None]


def _line_tallies(text: str) -> list[tuple[int, int]]:
    """(passed, skipped) of the summary lines of the other runners that print counts; one that prints a line per binary
    or project is added up."""
    found = []
    for whole, rx, passed, beside in _TALLIES:
        each = [tuple(sum(count(n) for n in part.findall(m.group("line"))) for part in (passed, beside))
                for m in rx.finditer(text)]
        found += [(sum(p for p, _ in each), sum(b for _, b in each))] if whole and each else each
    return found


def tallies(output: str) -> list[tuple[int, int]]:
    """(passed, skipped or expected to fail) of every test summary the output shows."""
    text = plain_text(output)
    return _summary_tallies(text) + _line_tallies(text)


def last_tally(output: str) -> tuple[int, int] | None:
    """(passed, skipped or expected to fail) of the summary that counts: pytest's or unittest's last one, else the last
    one of another runner; None when the output shows no count."""
    text = plain_text(output)
    found = _summary_tallies(text) or _line_tallies(text)
    return found[-1] if found else None


def _none_ran(text: str) -> bool:
    """Whether a runner other than pytest and unittest says it ran no test, and nothing says that one did."""
    return any(rx.search(text) for rx in _NO_RUN) and not any(rx.search(text) for rx in _SOME_RUN)


def silent(output: str, words: tuple[str, ...]) -> bool:
    """Whether words name a runner that can print nothing about its tests, and this output shows none that ran."""
    if not any(words[:1] == t if len(t) == 1 else words[:1] == t[:1] and t[1] in words for t in _QUIET_TOOLS):
        return False
    text = _ANSI.sub("", output).replace("\r\n", "\n").replace("\r", "\n")
    return not _summaries(text) and not any(rx.search(text) for rx in _SOME_RUN)


def ran_nothing(output: str, expected: str) -> bool:
    """Whether the output shows that no test ran: its pytest or unittest summaries all ran none (none found, or all
    skipped), or, with no such summary, another runner says so (see _none_ran). expected is the pattern of an expected
    failure, which is a test that did run."""
    text = _ANSI.sub("", output).replace("\r\n", "\n").replace("\r", "\n")
    sums = _summaries(text)
    if not sums:
        return _none_ran(text)
    return all(not any(counts) and not re.search(expected, text[start:end]) for start, end, _, counts in sums)


def collection_cause(output: str, tree: str | None = None, is_repo_top=lambda name: False) -> str:
    """What a pytest collection error was, from the failure text it printed: `code` when the repo's own code does not
    load (a SyntaxError, an IndentationError, a TabError, or an import of a name its own module lacks), `missing` when a
    module that is not installed was imported, else `unknown`.

    A `cannot import name` that names a file outside tree (an installed package in another version) is the
    environment's, not the repo's, and reads as `missing`. A missing module whose top-level name is a file or folder at
    the top of the repo (is_repo_top says so) is the repo's own code, so `code`.
    """
    text = _ANSI.sub("", output).replace("\r\n", "\n").replace("\r", "\n")
    if _COLLECT["broken_code"].search(text):
        return "code"
    cause = "unknown"
    for m in _COLLECT["cannot_import"].finditer(text):
        where = m.group(1)
        if where is None or tree is None or not (where.startswith("/") or os.path.isabs(where)) or os.path.realpath(where).startswith(tree):
            return "code"
        cause = "missing"
    for m in _COLLECT["missing_module"].finditer(text):
        if is_repo_top(m.group(1).split(".")[0]):
            return "code"
        cause = "missing"
    return cause


def junit_counts(data: bytes) -> tuple[int, int, int] | None:
    """(failed, passed, skipped) from the test cases of a pytest --junitxml file; None when it does not parse or declares
    entities. An error counts as a failure. Unlike junit_results it does not need to place each test in a file."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        return None
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return None
    failed = passed = skipped = 0
    for case in root.iter("testcase"):
        kinds = {child.tag for child in case}
        if kinds & {"failure", "error"}:
            failed += 1
        elif "skipped" in kinds:
            skipped += 1
        else:
            passed += 1
    return failed, passed, skipped


def final_pass(output: str, words: tuple[str, ...]) -> bool:
    """Whether output ends in the passing final summary of the runner that words name, whole and uncrashed."""
    entry = next((e for prefix, e in _BY_COMMAND if words[:len(prefix)] == prefix), None)
    text = _ANSI.sub("", output).replace("\r\n", "\n").replace("\r", "\n")
    if entry is None or _CRASH.search(text):
        return False
    if "summary" in entry:
        found = summarize(text)
        return found.runner == entry["summary"] and bool(found.passed) and not (found.failed or found.errors)
    ok = sum(len(_OK[i].findall(text)) for i in entry["ok"])
    # a runner that prints one summary per binary or package: every one it printed must be a pass
    return ok > 0 and (("each" not in entry) or len(re.findall(entry["each"], text, re.MULTILINE)) == ok)


def interrupted(output: str) -> bool:
    """Whether pytest says, on the line directly above the last summary, that the run was stopped before its end: the
    summary then counts only the tests that ran until there. What a test prints stands further up."""
    text = plain_text(output)
    ends = [start for start, _, runner, *_ in _summaries(text) if runner == "pytest"]
    above = text[:ends[-1]].splitlines() if ends else []
    return bool(above) and _INTERRUPTED.match(above[-1]) is not None


def one_line_kept(words: tuple[str, ...], stages) -> bool:
    """Whether words run pytest and a later stage of its pipe keeps only the last line, which a stopped run prints like
    a finished one: its own words for that stand on the lines above."""
    entry = next((e for prefix, e in _BY_COMMAND if words[:len(prefix)] == prefix), None)
    last = (("-1",), ("-n1",), ("-n", "1"))
    return entry is not None and entry.get("summary") == "pytest" and any(
        argv[:1] and os.path.basename(argv[0]) == "tail" and argv[1:] in last for argv in stages)


def crashed(output: str) -> bool:
    """Whether the output shows that something in the call was killed or crashed."""
    return _CRASH.search(_ANSI.sub("", output)) is not None


def tail_ok(args: tuple[str, ...]) -> bool:
    """Whether tail's arguments are only a positive line count: `-n N`, `-nN` or `-N`."""
    count, opt = _TAIL["count"], _TAIL["option"]
    if len(args) == 2 and args[0] == opt:
        return re.fullmatch(count, args[1]) is not None
    return len(args) == 1 and re.fullmatch(f"{opt}?{count}", args[0]) is not None


def single_summary(words: tuple[str, ...]) -> bool:
    """Whether the runner words name a runner that prints one whole-run final summary, not one per binary or package."""
    entry = next((e for prefix, e in _BY_COMMAND if words[:len(prefix)] == prefix), None)
    return entry is not None and entry["single"]


def junit_results(data: bytes, has_file) -> dict[str, str] | None:
    """Per-test outcomes (ok, fail, skip) from a pytest --junitxml file, keyed by the test's id; None when the file
    cannot be trusted: it does not parse, declares entities, names a test whose file is not in the tree, or repeats an id.

    Output a test prints goes into system-out, so it cannot change an outcome. has_file(path) says whether the tree holds it.
    """
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        return None
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return None
    found: dict[str, str] = {}
    for case in root.iter("testcase"):
        parts = (case.get("classname") or "").split(".")
        path = next((p for k in range(1, len(parts) + 1) if has_file(p := "/".join(parts[:k]) + ".py")), None)
        if path is None:
            return None
        node = "::".join([path, *parts[len(path[:-3].split("/")):], case.get("name") or ""])
        kinds = {child.tag for child in case}
        if node in found:
            return None
        found[node] = "fail" if kinds & {"failure", "error"} else "skip" if "skipped" in kinds else "ok"
    return found


def pytest_totals(output: str) -> tuple[int, int] | None:
    """(failing, not failing) test counts from pytest's last summary line, or None when it printed none."""
    text = _ANSI.sub("", output).replace("\r\n", "\n").replace("\r", "\n")
    found = [f for f in _summaries(text) if f[2] == "pytest" and f[3][0] is not None]
    if not found:
        return None
    counts = {kind: count(n) for n, kind in re.findall(r"\b(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)",
                                                       text[found[-1][0]:found[-1][1]])}
    bad = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
    return bad, sum(counts.values()) - bad
