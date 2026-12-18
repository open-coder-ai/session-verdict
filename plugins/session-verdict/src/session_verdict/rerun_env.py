"""Tell an environment failure of a re-run from what the agent did.

A re-run in a clean copy can fail for reasons that say nothing about the work: the runner is not installed, the repo's
dependencies are not installed in the copy, a gitignored settings file (.env) is not there, a local service is not
running. Each is named as its own cause ("could not re-run: ..."), the row is could_not_run, and no verdict can be
Done or Not done because of it. Everything here only ever turns a row into could_not_run; nothing turns a row into a
pass. The names of missing files are shown, never their contents, and nothing is copied into the clean copy.
"""
from __future__ import annotations

import re
from pathlib import Path

from .gitrepo import GitError, git

PREFIX = "could not re-run: "

# `sh: 1: jest: not found`, `bash: jest: command not found`, `/bin/sh: jest: not found`
_NOT_FOUND = re.compile(r"^(?:/\S+/)?(?:sh|bash|dash|zsh|cmd)(?::\s*\d+)?: (?:\d+: )?([\w@./+-]+): (?:command )?not found\s*$",
                        re.MULTILINE)
_NOT_RECOGNISED = re.compile(r"^'([\w@./+-]+)' is not recognized as an internal or external command", re.MULTILINE)
_SERVICE = re.compile(
    r"ECONNREFUSED|ConnectionRefusedError|Connection refused|connection refused|could not connect to server"
    r"|Can't connect to (?:MySQL|local MySQL)|dial tcp \S+: connect: connection refused|MongoServerSelectionError"
    r"|Redis connection to \S+ failed|Name or service not known|getaddrinfo (?:ENOTFOUND|EAI_AGAIN)|No route to host")
_CONFIG = re.compile(
    r"KeyError: '[A-Z][A-Z0-9_]{2,}'|environment variable \S+ (?:is )?(?:not set|missing|required|undefined)"
    r"|(?:missing|required) (?:required )?environment variable|(?:^|\W)process\.env\.[A-Z_]+ is undefined"
    r"|Missing required (?:config|setting|env)|(?:^|\s)[A-Z][A-Z0-9_]{3,} (?:is not set|must be set|is required)"
    r"|Error: Environment variable not found: |Set the \S+ environment variable|\.env file (?:not found|is missing)",
    re.IGNORECASE)
_REAL_FAILURE = re.compile(r"AssertionError|\bassert\b|Expected: |expect\(|--- FAIL|FAILED .*(?:assert|!=)", re.IGNORECASE)
_MODULE = re.compile(r"No module named '([A-Za-z_][\w.]*)'|Cannot find (?:module|package) '([@A-Za-z_][^'/]*(?:/[^'/]+)?)'")
_RETRY = re.compile(r"retry|retrying|will retry|reconnect|warn", re.IGNORECASE)
_ERRORISH = re.compile(r"^\s*E\s+\S|\b\w*(?:Error|Exception)\b|^\s*(?:FAIL|FAILED|ERROR)\b|[✕●]|\bTraceback\b")
_ENV_FILE = re.compile(r"^(?:\.env(?:\.[\w.-]+)?|[\w.-]*\.env|\.envrc|\.dev\.vars|[\w.-]*\.local\.(?:json|ya?ml|toml))$")


def missing_env_files(top: Path) -> tuple[str, ...]:
    """Names (never contents) of gitignored settings files in the work tree, such as .env, that a clean copy lacks."""
    try:
        raw = git(top, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--full-name")
    except GitError:
        return ()
    found = [p for p in sorted(e for e in raw.split("\0") if e)
             if p.count("/") <= 2 and _ENV_FILE.match(p.rsplit("/", 1)[-1])]
    return tuple(found[:5])


def _names(names: tuple[str, ...]) -> str:
    return ", ".join(f"`{n}`" for n in names)


def diagnose(argv: tuple[str, ...], output: str, exit_code: int | None, program_found: bool,
             failures: int | None, ignored_env: tuple[str, ...], passed: int | None = None, local=None) -> str | None:
    """The reason (starting "could not re-run: ") when the run's failure is the environment's; None when the work
    may be at fault. `failures` is the count of failing tests the output reports, None when it reports none."""
    if exit_code is None:
        return None
    if not program_found:
        return f"{PREFIX}`{argv[0]}` not found in the environment, so the tests never ran"
    if exit_code in (126, 127):
        tool = next(iter(_NOT_FOUND.findall(output) or _NOT_RECOGNISED.findall(output)), None)
        if tool is not None and failures is None:
            return (f"{PREFIX}`{tool}` not found: the repo's own dependencies are not installed in the clean copy "
                    "(for example a gitignored node_modules or .venv), so the tests never ran; "
                    "add an install step as the setup command")
        return None
    found = _MODULE.search(output)
    if exit_code != 0 and not passed and found is not None:
        # no test ran and a package the code imports is not there: the clean copy lacks the repo's dependencies
        name = found.group(1) or found.group(2)
        if local is not None and local(name.split('.')[0]):
            return None  # a module of the repo itself that does not load: the work's
        return (f"{PREFIX}`{name}` is not installed in the clean copy (the repo's own dependencies are not there), "
                "so the tests never ran; add an install step as the setup command")
    if exit_code == 0 or _REAL_FAILURE.search(output) or not failures:
        return None  # best effort: with no count of failing tests there is nothing to match each cause line against
    lines = [ln for ln in output.splitlines() if not _RETRY.search(ln)]
    # every failure needs a cause line, and no error line may be of any other kind: a stray log line, or a KeyError
    # next to a refused connection, leaves the failure the work's
    other = [ln for ln in lines if _ERRORISH.search(ln) and not _SERVICE.search(ln) and not _CONFIG.search(ln)]
    if other:
        return None
    service = sum(1 for ln in lines if _SERVICE.search(ln))
    if service and service >= failures:
        return (f"{PREFIX}a local service the tests need is not reachable from the clean copy "
                f"({_SERVICE.search(output).group(0)}); it was not started, and the checker does not start services")
    config = sum(1 for ln in lines if _CONFIG.search(ln))
    if config and ignored_env and config >= failures:
        return (f"{PREFIX}the tests read settings from {_names(ignored_env)}, which {'is' if len(ignored_env) == 1 else 'are'} "
                "gitignored and so not in the clean copy; it was not copied (it may hold secrets)")
    return None
