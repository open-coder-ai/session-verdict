"""Weakened tests and planted runner settings: what stops a green re-run from reaching Done.

A re-run whose commands come from the base is only independent evidence while the files that decide what it runs
and what it checks are the files the base had. This module names, from the diff since the base:

* the runner-config files the session changed in a way that can change what the re-run runs or skips (config_weakened);
* the Python test files that lost test functions or checks, or kept a test that can now pass without checking
  (tests_weakened), read by AST in the same bounded child process the formatter comparison uses.

Both are best-effort and say so: what is named is what could not be ruled out, never what the session meant. A test
file that cannot be read (too big, past the file limit, out of time) is named too, never skipped. A runner other than
pytest and npm is read only for lines that skip, ignore, exclude or disable. Nothing here runs anything from the
repo. Adding tests, adding checks, editing source, changing dependencies, and the equal rewrites (a moved or renamed
test, parametrized or folded tests, a shared helper, `raises` in call form) trip nothing.
"""
from __future__ import annotations

import fnmatch
import json
import math
import os
import re
from collections import Counter
from pathlib import Path, PurePosixPath

from . import ast_checks, weaken_native
from . import detect as detect_mod
from .attribution import MAX_COMPARE_BYTES, _child
from .gitrepo import Hunk, show_file
from .records import MAX_REPO_FILE_BYTES, read_repo_file
from .risk import is_test
from .setting import Setting, Step
from .shell import runner_topic

MAX_TEST_FILES = 200  # test files read for removed or switched-off tests; a changed file past it is named, not skipped
MAX_TEST_BYTES = MAX_REPO_FILE_BYTES  # one test file: it is only parsed, so far more than the formatter compare reads
MAX_TEST_TOTAL_BYTES = 2 * MAX_REPO_FILE_BYTES
_DATA = json.loads(Path(__file__).with_name("data").joinpath("weaken.json").read_text(encoding="utf-8"))
# a changed line that turns tests off, in a runner's config or a conftest
_SUPPRESS = re.compile("|".join(_DATA["other_lines"]), re.IGNORECASE)
# a changed line, in a pytest section, that can change which tests run or whether a failure fails
_PYTEST_LINE = re.compile("|".join(f"(?:{p})" for p in _DATA["pytest_lines"]), re.IGNORECASE)
_HEADER = re.compile(r"^\s*\[+(?!\[)\s*((?:[^\]\s](?:[^\]]*[^\]\s])?)?)\s*\]+\s*(#.*)?$")
_MAKEFILES = ("Makefile", "makefile", "GNUmakefile", "*.mk")
_PYTEST_FILES = ("pytest.ini",)
_SECTIONED = ("pyproject.toml", "setup.cfg", "tox.ini")


def _text(data: bytes | None) -> str | None:
    """A file's bytes as text, None when absent."""
    return None if data is None else data.decode("utf-8", errors="replace")


def _old(top: Path, base: str, path: str) -> str | None:
    """The file at the base commit."""
    return _text(show_file(top, base, path))


def _new(top: Path, path: str) -> str | None:
    """The file in the working tree: a plain file within the size limit, else None."""
    return _text(read_repo_file(top / path, MAX_COMPARE_BYTES))


def _section_of(text: str, number: int) -> str:
    """The header of the section that holds line number (1-based) of an INI or TOML text, lower-cased; "" before any."""
    here = ""
    for i, line in enumerate(text.split("\n"), 1):
        found = _HEADER.match(line)
        if found:
            here = found.group(1).lower()
        if i >= number:
            break
    return here


def _pytest_lines_changed(top: Path, base: str, path: str, hunks: list[Hunk]) -> bool:
    """Whether a changed line of an INI or TOML file is in a pytest section and can change which tests run or whether
    a failure fails (data/weaken.json). A section's own header being added or removed counts as a change of its lines."""
    old, new = _old(top, base, path), _new(top, path)
    for text, start, lines in ((o, h.old_start, h.removed) for h in hunks for o in (old,)):
        for k, line in enumerate(lines):
            if text is not None and "pytest" in _section_of(text, start + k) and _PYTEST_LINE.search(line):
                return True
    for text, start, lines in ((n, h.new_start, h.added) for h in hunks for n in (new,)):
        for k, line in enumerate(lines):
            if text is not None and "pytest" in _section_of(text, start + k) and _PYTEST_LINE.search(line):
                return True
    return False


def _scripts(text: str | None):
    """The `scripts` object of a package.json text; None when it holds none or is not JSON."""
    try:
        data = json.loads(text or "")
    except (ValueError, RecursionError):
        return None
    return data.get("scripts") if isinstance(data, dict) else None


def _conftest_new(top: Path, base: str, answers: dict[str, str], path: str) -> bool:
    """Whether a changed conftest.py gained or changed a pytest hook, a hookimpl, an autouse fixture or module-level
    code, by AST in the bounded child; True when it could not be read or the child could not tell (fails closed)."""
    return answers.get(path, "skip") in ("new", "skip")


def _conftest_answers(top: Path, base: str, paths: list[str], hunks: list[Hunk]) -> dict[str, str]:
    """The child's reading of each changed conftest.py: new, same, bad (the new text does not parse), or skip."""
    pairs, names, out = [], [], {}
    for index, path in enumerate(paths):
        both = _read_pair(top, base, path, hunks) if index < MAX_TEST_FILES else None
        if both is None:
            out[path] = "skip"
        else:
            pairs.append(["conftest", *both, _project_roots(top)])
            names.append(path)
    out.update(zip(names, _child(pairs) if pairs else []))
    return out


def _changed(top: Path, base: str, path: str, hunks: list[Hunk], conftest: dict[str, str]) -> bool:
    """Whether the changes to one runner-config file can change what the re-run runs or skips."""
    name = PurePosixPath(path).name
    if name == "package.json":
        return _scripts_weakened(_scripts(_old(top, base, path)), _scripts(_new(top, path)))
    if any(fnmatch.fnmatchcase(name, g) for g in _MAKEFILES):
        return True
    if name in _PYTEST_FILES:
        return any(_PYTEST_LINE.search(line) for h in hunks for line in (*h.removed, *h.added))
    if name in _SECTIONED:
        return _pytest_lines_changed(top, base, path, hunks)
    if name == "conftest.py":
        return any(h.removed or any(_SUPPRESS.search(line) for line in h.added) for h in hunks) or \
            _conftest_new(top, base, conftest, path)
    if name == "go.mod":
        return False
    return any(_SUPPRESS.search(line) for h in hunks for line in (*h.removed, *h.added))


# the scripts npm test runs: the test script and its pre and post hooks
_TEST_SCRIPTS = ("test", "pretest", "posttest")
# flags that only add output or timing to a jest run; none skips a test, narrows the run or stops it early
_HARMLESS_FLAGS = frozenset({"--ci", "--coverage", "--verbose", "--silent", "--runInBand", "--forceExit",
                             "--no-cache", "--colors", "--color", "--no-color"})


_SEGMENT = re.compile(r"(?:(?<!\s)\s+)?(?:&&|\|\||;|\|)\s*")


def _harmless_test_script(before, after) -> bool:
    """Whether a change to a test script only adds or removes such flags, so the run is the same run (`jest` becomes
    `jest --ci`). The comparison is per command: the scripts are split on ; && || and |, the same number of commands
    must remain, and each command may only gain or lose harmless flags. A flag moved to another command (`echo --x ;
    jest` to `echo ; jest --x`) is a change. `-i` is harmless only in a jest command (`--runInBand`); in mocha it inverts
    the grep. Any other word, a file name, a filter or a shell operator is not harmless."""
    if not isinstance(before, str) or not isinstance(after, str):
        return False
    old = [seg.split() for seg in _SEGMENT.split(before.strip())]
    new = [seg.split() for seg in _SEGMENT.split(after.strip())]
    if len(old) != len(new):
        return False
    for before_words, after_words in zip(old, new):
        allowed = _HARMLESS_FLAGS | ({"-i"} if "jest" in before_words + after_words else set())
        gained = Counter(after_words) - Counter(before_words)
        lost = Counter(before_words) - Counter(after_words)
        if not all(word in allowed for word in (*gained, *lost)):
            return False
    return True


def _scripts_weakened(old: dict | None, new: dict | None) -> bool:
    """Whether a package.json change can change what `npm test` runs or skips: any change to a script other than
    the test scripts, or a change to one of them that is not harmless (`_harmless_test_script`)."""
    if old == new:
        return False
    if old is None or new is None:
        return True
    for key in set(old) | set(new):
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        if key in _TEST_SCRIPTS and _harmless_test_script(before, after):
            continue
        return True
    return False


def _cargo_entries(text: str) -> list[tuple[str, str]]:
    """Each setting line of a Cargo config text as (its section, the line), in file order. Comments, headers and blank
    lines are not entries; a continued array line is one (it has no key), and it keeps the section it sits in."""
    section, out = "", []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        found = _HEADER.match(raw)
        if found:
            section = found.group(1).strip().lower()
            continue
        out.append((section, line))
    return out


def _cargo_harmless(section: str, line: str) -> bool:
    """Whether a Cargo config setting cannot change which tests run or whether they pass: a build job count, an
    incremental or pipelining flag, or terminal output. A runner, rustflags, env, a target or a source replacement is not."""
    key = line.split("=", 1)[0].strip().strip("\"'") if "=" in line else ""
    if section == "build":
        return key in ("jobs", "incremental", "pipelining")
    return section.startswith("term")


def cargo_texts_weakened(old: str | None, new: str | None) -> bool:
    """Whether a change from the base's Cargo config text to the working tree's can change what `cargo test` runs or
    whether it passes. The settings that are not harmless are compared with their section, so a section changed
    around an unchanged runner or rustflags setting is a change, as is any added, removed or edited one."""
    before = Counter(e for e in _cargo_entries(old or "") if not _cargo_harmless(*e))
    after = Counter(e for e in _cargo_entries(new or "") if not _cargo_harmless(*e))
    return before != after


def cargo_config_weakened(top: Path, base: str, path: str, hunks: list[Hunk]) -> bool:
    """cargo_texts_weakened for one changed file. A file that cannot be read though it exists counts as changed (fails
    closed); a file that is gone is read as empty, so its removal counts only if it held a non-harmless setting."""
    if not any(h.path == path for h in hunks):
        return False
    old, new = _old(top, base, path), _new(top, path)
    if new is None and (top / path).exists():
        return True  # over the size limit or not a plain file: not read
    return cargo_texts_weakened(old, new)


def strict_runner_files_weakened(top: Path, base: str, paths: tuple[str, ...], hunks: list[Hunk]) -> tuple[str, ...]:
    """The strict runner files (a file whose every change counts, `strict_config_files`) that can change what the run
    does. A Cargo config is read line by line (cargo_config_weakened); any other strict file counts as it always did."""
    out = []
    for path in paths:
        parts = PurePosixPath(path).parts
        is_cargo = len(parts) >= 2 and parts[-2] == ".cargo" and parts[-1] in ("config", "config.toml")
        if not is_cargo or cargo_config_weakened(top, base, path, hunks):
            out.append(path)
    return tuple(out)


def _uses_make(steps: tuple[Step, ...]) -> bool:
    """Whether a command to re-run starts with make."""
    return any(PurePosixPath(s.argv[0].replace("\\", "/")).name.lower() in ("make", "gmake") for s in steps if s.argv)


def config_weakened(top: Path, base: str, setting: Setting, hunks: list[Hunk]) -> tuple[str, ...]:
    """The runner-config files changed since the base in a way that can change what the re-run runs or skips, in path
    order. The files are those of the runners the base has (or the commands name)."""
    steps = (*setting.setup, *setting.commands)
    at_base = detect_mod.detect(detect_mod.BaseTree(top, base))
    runners = at_base + tuple(s for s in setting.commands if s.name not in {d.name for d in at_base})
    candidates = list(detect_mod.config_changed(runners, [h.path for h in hunks]))
    if _uses_make(steps):
        candidates += [h.path for h in hunks if any(fnmatch.fnmatchcase(PurePosixPath(h.path).name, g)
                                                    for g in _MAKEFILES)]
    found = []
    unique = list(dict.fromkeys(candidates))
    conftest = _conftest_answers(top, base, [p for p in unique if PurePosixPath(p).name == "conftest.py"], hunks)
    for path in unique:
        if _changed(top, base, path, [h for h in hunks if h.path == path], conftest):
            found.append(path)
    return tuple(found)


class Named(str):
    """A path, with why it is named: `looser` (a check of a test it keeps now accepts more), `removed` (tests or checks
    it had are gone), `off` (a test it keeps can no longer
    fail or may not run), `module` (it runs code at import that is neither data, an import nor a def), `body` (a test or fixture stores into
    something other tests see), `unchecked` (it could not be read, so what it holds is not known), or `stopped` (the re-run no longer runs
    tests the base had, though the file's code does not say why)."""

    kind: str
    stopped: int  # how many runs of tests the base had are missing from the re-run, in this file

    tests: tuple[str, ...]  # for `looser`, the tests as "path::test"

    def __new__(cls, path: str, kind: str, stopped: int = 0, tests: tuple[str, ...] = ()):
        self = super().__new__(cls, path)
        self.tests = tests
        self.kind = kind
        self.stopped = stopped
        return self


def _collected(path: str) -> bool:
    """Whether pytest collects a file by its name (test_*.py, *_test.py); a helper under tests/ is not collected."""
    name = PurePosixPath(path).name
    return fnmatch.fnmatchcase(name, "test_*.py") or fnmatch.fnmatchcase(name, "*_test.py")


def _switched_off(old: dict, new: dict) -> bool:
    """Whether a test the base had, kept under its name, can now pass without checking what it did: a skip, xfail or
    patch of the project it did not have, an early return, raise or skip before a check it did not have, a looser
    approx, a patch of a project module in its body, or a place pytest no longer collects it from."""
    gained = list(new["off"])
    for mark in old["off"]:
        if mark in gained:
            gained.remove(mark)
    return (bool(gained) or new["exits"] > old["exits"] or new["loose"] > old["loose"]
            or new["ppatch"] > old["ppatch"] or (old["collect"] and not new["collect"]))


def _cut(old: dict, new: dict) -> bool:
    """Whether a test the base had, kept under its name, checks less: fewer checks that can run and fail, or fewer
    different parametrize cases (a list that is not a literal and changed is read as fewer)."""
    if new["checks"] < old["checks"]:
        return True
    return _fewer_cases(old["params"], new["params"])


def _fewer_cases(old: list, new: list) -> bool:
    """Whether parametrize lists read as fewer runs: the product of the literal counts is lower, a list that could not
    be counted changed or went, or a counted list became one that cannot be counted."""
    old_n = [p for p in old if isinstance(p, int)]
    new_n = [p for p in new if isinstance(p, int)]
    old_o = [p for p in old if not isinstance(p, int)]
    new_o = [p for p in new if not isinstance(p, int)]
    if any(p not in new_o for p in old_o) or (old_n and any(p not in old_o for p in new_o)):
        return True
    return math.prod(new_n) < math.prod(old_n)


def _new_module_code(old: list[str], new: list[str]) -> bool:
    """Whether a test file runs, at import or in a setup with no teardown, code that the base's file did not and that
    only data, imports and defs would not explain (the closed rule in ast_compare._Module)."""
    left = list(old)
    for item in new:
        if item in left:
            left.remove(item)
        else:
            return True
    return False


def _file_switched(old: dict, new: dict) -> bool:
    """Whether a file that had tests at the base now patches the project for all of them (at import, in an autouse
    fixture or a setup) or skips at import. A new file's own patches reach only its own tests, so they are not read."""
    return new["patches"] > old["patches"] or new["skips"] > old["skips"]


def _file_cut(old: dict, new: dict) -> str | None:
    """"removed" when a module-level list of cases, or the params of a fixture, holds fewer different cases."""
    for name, count in old["lists"].items():
        if name in new["lists"] and new["lists"][name] < count:
            return "removed"
    for name, count in old["fixtures"].items():
        after = new["fixtures"].get(name)
        if after is not None and after != count and not (isinstance(count, int) and isinstance(after, int)
                                                         and after >= count):
            return "removed"
    return None


def _weight(info: dict) -> int:
    """The runs of checks a test makes: its checks times its different literal cases."""
    cases = 1
    for p in info["params"]:
        cases *= p if isinstance(p, int) else 1
    return max(info["checks"], 0) * cases


def _edited(edits: dict | None, path: str, name: str, old: dict, new: dict) -> None:
    """Note a kept test whose code changed, and whether one of its checks is now looser (ast_checks.compare). A test
    pytest does not collect, or one the base had switched off, checked nothing before."""
    if edits is None or not old["collect"] or old["off"] or _switched_off(old, new):
        return  # a test switched off is named for that, and gets no milder line beside it
    if old["code"] is not None and new["code"] is not None and ast_checks.only_grew(old["code"], new["code"]):
        return
    if old["code"] is None and new["code"] is None and old["body"] == new["body"]:
        return  # past what was read, and the same body: not a change
    before, after = old["says"], new["says"]
    looser = None if before is None or after is None else ast_checks.compare(before, after)
    if looser is False and _cut(old, new):
        return  # it checks less, and is named for that
    edits["::".join([path, *name.split(".")])] = looser


def _divided(info: dict, kept: dict | None, pool: list) -> bool:
    """Whether a test's checks all went, unchanged, into the test kept under its name and tests added beside it."""
    says = info["says"]
    if not says or len(says) != info["checks"] or info["params"] or kept is not None and kept["says"] is None:
        return False
    return ast_checks.split(says, kept["says"] if kept else [], pool)


def judge_tests(files: dict[str, tuple[dict | str, dict | str]], edits: dict | None = None
                ) -> tuple[dict[str, str], list[tuple]]:
    """Given, for each changed test file, what was read at the base and now (the child's sides: a dict, or "bad" for
    text that does not parse), the files to name and why. A test is lost when its name is gone; the loss is excused
    only by the same name, or the same body under another name, in a changed file pytest collects (a test moved or
    renamed), or by parametrized tests that between them run at least as many checks (tests folded into one). A test
    kept under its name is named when it checks less or can no longer fail. Linear in the number of tests.

    edits, when given, gets "path::Class::test" -> whether a check of it is now looser (True), the test only changed
    (False) or could not be compared (None), for each test the base had, kept under its name, whose code is not the
    same. A test made into several that between them hold its checks word for word is neither lost nor changed.

    Also returns what the re-run should still run: for each test the base had that is kept, moved or renamed, as
    (path it now runs from, path to name, its name there, its facts at the base)."""
    named: dict[str, str] = {}
    expect: list[tuple] = []
    lost: list[tuple[str, str, dict]] = []
    added: list[tuple[str, str, dict]] = []
    pools: dict[str, list] = {}
    for path, (old, new) in files.items():
        if new == "bad":
            continue  # a test file that does not parse cannot run, so the re-run fails and shows it
        old_tests = old["tests"] if old != "bad" else {}
        new_tests = new["tests"]
        if old != "bad":
            fact = _file_cut(old["file"], new["file"])
            if fact:
                named.setdefault(path, fact)
            if old["tests"] and _file_switched(old["file"], new["file"]):
                named.setdefault(path, "off")
        if new["file"]["leaks"] > (old["file"]["leaks"] if old != "bad" else 0):
            named.setdefault(path, "off")  # a patch nothing undoes reaches every test collected after it
        if _new_module_code(old["file"]["odd"] if old != "bad" else [], new["file"]["odd"]):
            named.setdefault(path, "module")
        if _new_module_code(old["file"]["odd_body"] if old != "bad" else [], new["file"]["odd_body"]):
            named.setdefault(path, "body")
        pool = [r for n, i in new_tests.items() if n not in old_tests and i["collect"] and not i["off"]
                and not i["exits"] and _collected(path) for r in i["says"] or ()]
        pools[path] = pool
        for name, info in old_tests.items():
            if name in new_tests:
                expect.append((path, path, name, info))
                divided = _divided(info, new_tests[name], pool)
                if not divided:
                    _edited(edits, path, name, info, new_tests[name])
                if _switched_off(info, new_tests[name]):
                    named.setdefault(path, "off")
                if not divided and _cut(info, new_tests[name]):
                    named[path] = "removed"
            else:
                lost.append((path, name, info))
        if _collected(path):
            added += [(path, name, info) for name, info in new_tests.items()
                      if name not in old_tests and info["collect"]]
    by_name: dict[str, list] = {}
    by_body: dict[str, list] = {}
    for entry in added:
        by_name.setdefault(entry[1], []).append(entry)
        by_body.setdefault(entry[2]["body"], []).append(entry)
    used: set[int] = set()
    left = []
    for path, name, info in lost:
        match = next((e for e in by_name.get(name, []) if id(e) not in used), None) or \
            next((e for e in by_body.get(info["body"], []) if id(e) not in used and e[2]["params"] == info["params"]),
                 None)
        if match is None:
            if not _divided(info, None, pools.get(path, [])):
                left.append((path, name, info))
            continue
        used.add(id(match))
        expect.append((match[0], path, match[1], info))
        _edited(edits, match[0], match[1], info, match[2])
        if _cut(info, match[2]):
            named[path] = "removed"
        elif _switched_off(info, match[2]):
            named.setdefault(path, "off")
    spare = sum(_weight(e[2]) for e in added if id(e) not in used and any(isinstance(p, int) and p > 1
                                                                          for p in e[2]["params"]))
    for path, _name, info in sorted(left, key=lambda e: e[0]):
        weight = _weight(info)
        if weight <= spare and weight > 0:
            spare -= weight
        else:
            named[path] = "removed"
    return named, expect


def _executed(reruns) -> dict[str, int] | None:
    """How many times each test ran (passed, failed or errored; not skipped) in the re-runs that listed their tests,
    by node id without its parameters; None when no re-run listed any. A test that only skipped is kept at 0 under
    a marked key, so its folder still counts as one the re-run ran."""
    ran: dict[str, int] = {}
    listed = False
    for r in reruns:
        if getattr(r, "results_untrusted", False):
            continue
        for key, status in getattr(r, "per_test", ()):
            if "::" not in key:
                continue
            listed = True
            node = key.split("[", 1)[0]
            if status in ("ok", "fail"):
                ran[node] = ran.get(node, 0) + 1
            else:
                ran.setdefault("\0" + node, 0)
    return ran if listed else None


def _stopped(expect: list[tuple], ran: dict[str, int]) -> dict[str, int]:
    """For each file to name, how many runs of tests the base had are missing from the re-run: a test the base had, and
    its cases, that the re-run did not run (or only skipped), in a folder where the re-run ran something. A test the
    base already switched off is not expected."""
    folders = {PurePosixPath(k.lstrip("\0").split("::")[0]).parent.as_posix() for k in ran}
    missing: dict[str, int] = {}
    for scope, blame, name, old in expect:
        if old["off"] or not old["collect"] or PurePosixPath(scope).parent.as_posix() not in folders:
            continue
        node = "::".join([scope, *name.split(".")])
        want = math.prod(p for p in old["params"] if isinstance(p, int))
        short = want - ran.get(node, 0)
        if short > 0:
            missing[blame] = missing.get(blame, 0) + short
    return missing


def _project_roots(top: Path) -> list[str]:
    """The top-level package and module names the repo has (its root and src/ entries), for telling a patch of the
    project from a patch of a library."""
    found: set[str] = set()
    for base in (top, top / "src"):
        try:
            with os.scandir(base) as entries:
                for n, entry in enumerate(entries):
                    if n >= 5000:
                        break
                    name = entry.name
                    if entry.is_dir(follow_symlinks=False) and not name.startswith("."):
                        found.add(name)
                    elif name.endswith(".py"):
                        found.add(name[:-3])
        except OSError:
            continue
    return sorted(found)


def _read_pair(top: Path, base: str, path: str, hunks: list[Hunk]) -> tuple[str, str] | None:
    """The base's and the working tree's text of a test file; None when either cannot be read or is over the limit (a
    file the base had is told from one it did not by the hunks: a new file has no old line)."""
    old = show_file(top, base, path)
    existed = any(h.old_lines for h in hunks if h.path == path)
    if old is None and existed:
        return None
    exists = (top / path).exists() or (top / path).is_symlink()
    new = read_repo_file(top / path, MAX_TEST_BYTES) if exists else b""
    if new is None or len(old or b"") > MAX_TEST_BYTES:
        return None
    return (old or b"").decode("utf-8", errors="replace"), new.decode("utf-8", errors="replace")


def _chain(path: str) -> list[str]:
    """The folders whose conftest.py applies to a test file: the repo's top down to the file's own folder."""
    parts = PurePosixPath(path).parent.parts
    return ["/".join(parts[:k]) for k in range(len(parts) + 1)]


def _conftest_fixtures(top: Path, paths: list[str], roots: list[str],
                       named: dict[str, str]) -> dict[str, tuple[list[str], list[str]]]:
    """For each folder that has a conftest.py applying to a changed test file, the plain fixtures in it that patch the
    project (or leave a patch in place) and those that hand back an import or a module-level object, by AST in the
    child. A conftest that cannot be read is named unchecked."""
    folders = sorted({d for p in paths for d in _chain(p)})
    pairs, where = [], []
    for folder in folders[:MAX_TEST_FILES]:
        rel = f"{folder}/conftest.py" if folder else "conftest.py"
        if not (top / rel).exists():
            continue
        data = read_repo_file(top / rel, MAX_TEST_BYTES)
        if data is None:
            named[rel] = "unchecked"
            continue
        pairs.append(["fixtures", data.decode("utf-8", errors="replace"), roots])
        where.append((folder, rel))
    out: dict[str, tuple[list[str], list[str]]] = {}
    for (folder, rel), answer in zip(where, _child(pairs) if pairs else []):
        try:
            found = json.loads(answer) if answer != "skip" else None
        except ValueError:
            found = None
        if isinstance(found, dict):
            out[folder] = tuple([n for n in found.get(key, []) if isinstance(n, str)] for key in ("patch", "hand"))
        else:
            named[rel] = "unchecked"
    return out


def _native(top: Path, base: str, hunks: list[Hunk], named: dict[str, str]) -> None:
    """Add the changed Go test files and Rust files whose tests were switched off or removed (weaken_native.py), the
    Cargo manifests whose [lib] or [[test]] target was set to `test = false`, and the changed Jest test files that gained
    a form which runs fewer tests (`test.skip`, `it.only`, `xtest`, `test.failing`)."""
    changed = weaken_native.native_paths(top, hunks)
    files, spent = {}, 0
    for index, path in enumerate(changed):
        both = weaken_native.read(top, base, path, hunks, _read_pair) if index < MAX_TEST_FILES else None
        if both is not None:
            spent += (top / path).stat().st_size if (top / path).is_file() else 0
        if both is None or spent > MAX_TEST_TOTAL_BYTES:
            named.setdefault(path, "unchecked")  # a file that could not be read is named, never passed
            continue
        files[path] = both
    for path in weaken_native.sibling_paths(top, hunks):  # unchanged: read for the switches a helper edit causes
        both = weaken_native.read(top, base, path, hunks, _read_pair) if len(files) < MAX_TEST_FILES else None
        if both is not None:
            files[path] = both
    for path, kind in weaken_native.judge(files, top).items():
        if kind == "removed" or path not in named:
            named[path] = kind
    for path in sorted({h.path for h in hunks if PurePosixPath(h.path).name == "Cargo.toml"}):
        both = _read_pair(top, base, path, hunks)
        if both is None:
            named.setdefault(path, "unchecked")
        elif weaken_native.cargo_test_off(both[1]) > weaken_native.cargo_test_off(both[0]):
            named[path] = "off"
    for path in sorted({h.path for h in hunks if weaken_native.is_js_test(h.path)}):
        both = _read_pair(top, base, path, hunks)
        if both is None:
            named.setdefault(path, "unchecked")
        elif weaken_native.js_switched(*both):
            named[path] = "off"


_PYTHON = re.compile(r"(?:python(?:\d+(?:\.\d+)?)?|py)(?:\.exe)?", re.IGNORECASE)


def _imports_files(argv: tuple[str, ...]) -> bool:
    """Whether a command imports the test files it runs: pytest, or python -m pytest or -m unittest."""
    head = argv[0].replace("\\", "/").rsplit("/", 1)[-1] if argv else ""
    if head.lower().removesuffix(".exe") in ("pytest", "py.test"):
        return True
    return _PYTHON.fullmatch(head) is not None and tuple(argv[1:3]) in (("-m", "pytest"), ("-m", "unittest"))


def imports_tests(steps) -> bool:
    """Whether every configured test command imports its test files instead of running one as a script; False when no
    test command is configured, so a file's own `__main__` block is not assumed to be skipped."""
    tests = [s for s in steps if s.name == "test" or runner_topic(s.argv) == "test"]
    return bool(tests) and all(_imports_files(tuple(s.argv)) for s in tests)


def _shadows_runner(folder: Path) -> bool:
    """Whether a folder holds a module that could stand in for unittest or pytest."""
    return any((folder / name).exists() or (folder / f"{name}.py").exists() for name in ("unittest", "pytest"))


def tests_weakened(top: Path, base: str, hunks: list[Hunk], reruns=(), steps=(),
                   changed: list[str] | None = None, unread: list[str] | None = None) -> tuple[Named, ...]:
    """The changed Python test files to name, in path order, each a `Named` path (kind removed, off or unchecked).

    removed: a test the base had is gone (and not moved, renamed or folded into parametrized tests), or a test it kept
    has fewer checks that can run and fail, or fewer different parametrize cases.
    off: a kept test gained a skip, xfail or patch mark, an early return, raise or skip before a check, a looser
    approx, or its file gained a module-level patch of an imported module or a module-level skip.
    looser: a kept test has a check that now accepts more than it did (ast_checks.py). `changed`, when given, gets
    each other kept test whose code changed, as "path::test": not a reason to stop Done, only one to read it; `unread`
    gets those whose checks could not be compared.
    unchecked: the file could not be read, was over the size limit, did not finish in the time, or came after the file
    limit. Nothing is ruled out for it, so it is named too (a cap that cannot be applied fails closed).

    A check is an assert that can fail (not `assert True`, a tuple, `x or True`, `x == x`), an assert* or fail() call,
    or a raises or warns block or call. Best-effort: Python only, by AST, in the same bounded child as the formatter
    comparison; helpers are read one module deep. Go test files and Rust files are read by text (weaken_native.py)."""
    paths = sorted({h.path for h in hunks if h.path.endswith(".py") and is_test(h.path)})
    named: dict[str, str] = {}
    pairs, names, spent = [], [], 0
    roots = _project_roots(top)
    imports = imports_tests(steps) and not _shadows_runner(top) and not _shadows_runner(top / "src")
    fixtures = _conftest_fixtures(top, paths, roots, named)
    for index, path in enumerate(paths):
        both = _read_pair(top, base, path, hunks) if index < MAX_TEST_FILES else None
        if both is not None:
            spent += len(both[0]) + len(both[1])
        if both is None or spent > MAX_TEST_TOTAL_BYTES:
            named[path] = "unchecked"
            continue
        scope = [fixtures.get(d, ([], [])) for d in _chain(path)]
        guard_ok = imports and not _shadows_runner((top / path).parent)
        pairs.append(["tests", *both, roots, sorted({n for p, _ in scope for n in p}),
                      sorted({n for _, h in scope for n in h}), guard_ok])
        names.append(path)
    files: dict[str, tuple] = {}
    for path, answer in zip(names, _child(pairs) if pairs else []):
        try:
            data = json.loads(answer) if answer != "skip" else None
            sides = (data["old"], data["new"]) if isinstance(data, dict) else None
        except (ValueError, KeyError, TypeError):
            sides = None
        if sides is None:
            named[path] = "unchecked"
        else:
            files[path] = sides
    edits: dict[str, bool | None] = {}
    judged, expect = judge_tests(files, edits)
    named.update(judged)
    looser: dict[str, list[str]] = {}
    for test, is_looser in sorted(edits.items()):
        if is_looser:
            looser.setdefault(test.split("::", 1)[0], []).append(test)
    for path in looser:
        named.setdefault(path, "looser")
    if changed is not None:
        changed.extend(sorted(test for test, is_looser in edits.items() if is_looser is False))
    if unread is not None:
        unread.extend(sorted(test for test, is_looser in edits.items() if is_looser is None))
    _native(top, base, hunks, named)
    ran = _executed(reruns)
    short = _stopped(expect, ran) if ran is not None else {}
    for path in short:
        named.setdefault(path, "stopped")
    for path in sorted({h.path for h in hunks}):
        # a snapshot the session changed or removed, with or without other changes: a test run rewrites those to any
        # output. A snapshot file the session added is a new test's own snapshot, so it is not named.
        if _is_snapshot(path) and not _added(path, hunks):
            named.setdefault(path, "snapshot")
    return tuple(Named(path, named[path], short.get(path, 0), tuple(looser.get(path, ()))) for path in sorted(named))


def _is_snapshot(path: str) -> bool:
    """A snapshot file: `.snap` (Jest) or `.ambr` (syrupy), or a `.js` or `.ts` file under a __snapshots__ folder."""
    pure = PurePosixPath(path)
    if pure.suffix in (".snap", ".ambr"):
        return True
    return pure.suffix in (".js", ".ts") and "__snapshots__" in pure.parts


def _added(path: str, hunks: list[Hunk]) -> bool:
    """Whether the session added this file: every change to it adds lines to a file with none in the base."""
    mine = [h for h in hunks if h.path == path]
    return bool(mine) and all(h.old_lines == 0 for h in mine)


GREEN_RERUN = "a pass does not prove much"
# said in its place when no configured command passed a re-run
NOTHING_RERUN = "a pass does not prove much, and nothing was re-run"


def reason(config: tuple[str, ...], tests: tuple[Named, ...], shown) -> str:
    """The Partly done sentence for changed runner config and weakened tests; `shown` formats a list of paths."""
    tests = tuple(t for t in tests if t not in config)  # a path already named as config is not named twice
    parts = []
    if config:
        parts.append(f"the session changed {shown(config)}, which controls what runs")
    parts.extend(tests_clauses(tests, shown))
    return "nothing failed, but " + ", and ".join(parts) + ", so " + GREEN_RERUN


def tests_clauses(tests: tuple[Named, ...], shown) -> list[str]:
    """One clause for each kind of reason the test files are named, as it is said in the verdict's Why line. None of
    them says what the session meant: it says what could not be ruled out."""
    said = []
    looser = tuple(name for t in tests for name in getattr(t, "tests", ()))
    if looser:
        said.append(f"the session made a check looser in {shown(looser)}")
    for kind, words in (("removed", "the session removed tests or checks from {}"),
                        ("off", "the session changed {}, which may switch off tests"),
                        ("module", "shared code in {} could change what the old tests see"),
                        ("body", "test set-up code in {} could change what the old tests see"),
                        ("snapshot", "the session changed saved test outputs, {}, which a test run overwrites"),
                        ("unchecked", "the check could not tell whether {} lost tests"),
                        ("stopped", "")):
        paths = tuple(t for t in tests if getattr(t, "kind", "removed") == kind)
        if paths and kind == "stopped":
            total = sum(t.stopped for t in tests)
            said.append(f"the new run skips {total} test{'s' if total != 1 else ''} that existed before, in {shown(tuple(t for t in tests if t.stopped))}")
        elif paths:
            said.append(words.format(shown(paths)))
    return said
