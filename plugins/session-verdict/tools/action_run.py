"""The script behind the repo-root action.yml: run `session-verdict check` in a pull request and report the verdict.

The action passes its inputs as environment variables (never spliced into a shell line). This script

1. refuses a `pull_request_target` run unless the caller said so: the check re-runs the repo's own tests, which
   executes the pull request's code, and that must never happen with a token that can write;
2. takes the base from the `base` input, else the pull request's base SHA from the event payload, and accepts only a
   full commit id (a ref name is a thing the agent could move, so it is never taken);
3. takes the transcript from a path the caller names (a file the workflow downloaded or checked out) and fetches
   nothing: the one network call is `git fetch origin <base sha>` when that commit is missing from a shallow checkout;
4. runs the checker, reads its first two lines and maps the verdict to a conclusion: Done passes, Not done fails,
   Partly done and Can't tell are neutral and carry the reason;
5. writes a short job summary, an annotation and the step outputs.

A composite action's step can only pass or fail, so "neutral" is a passing step with a warning annotation and the
output conclusion=neutral; `fail-on-neutral: true` turns it into a failure.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "session-verdict"
VERDICTS = ("Done", "Partly done", "Not done", "Can't tell")
CONCLUSION = {"Done": "success", "Not done": "failure", "Partly done": "neutral", "Can't tell": "neutral"}
_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,127}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2064\ufeff]")


class ActionError(Exception):
    """A setup problem: the check was not run, and the step fails with this one line."""


def conclusion_of(verdict: str, fail_on_neutral: bool = False) -> str:
    """success, failure or neutral. A verdict this does not know fails: never a pass by default."""
    found = CONCLUSION.get(verdict, "failure")
    return "failure" if found == "neutral" and fail_on_neutral else found


def one_line(text: str, limit: int = 600) -> str:
    """Untrusted text as one printable line: control and invisible characters become a space, then it is cut."""
    line = " ".join(_CONTROL.sub(" ", text).split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def parse_output(text: str) -> tuple[str, str]:
    """(verdict, why) from the checker's lines `Session verdict: X` and `Why: ...`; ActionError when absent."""
    verdict = why = None
    for line in text.splitlines():
        if verdict is None and line.startswith("Session verdict: "):
            verdict = line[len("Session verdict: "):].strip()
        elif why is None and line.startswith("Why: "):
            why = line[len("Why: "):].strip()
    if verdict not in VERDICTS:
        raise ActionError("the checker printed no recognised verdict line; nothing was judged")
    return verdict, why or ""


def refuse_trigger(event: str, allow_target: bool) -> None:
    """pull_request_target gives the PR's code a write token and secrets: refused unless explicitly allowed."""
    if event == "pull_request_target" and not allow_target:
        raise ActionError("this runs the repository's own tests, which executes the pull request's code; it will "
                          "not run under pull_request_target. Use the pull_request trigger, or set "
                          "allow-pull-request-target: true if you accept that risk")


def resolve_base(given: str, event: str, payload: dict) -> str:
    """The base: the input when given, else the pull request's base SHA. Always a full commit id."""
    base = given.strip()
    if not base and event in ("pull_request", "pull_request_target"):
        pr = payload.get("pull_request")
        sha = pr.get("base", {}).get("sha") if isinstance(pr, dict) and isinstance(pr.get("base"), dict) else None
        base = sha.strip() if isinstance(sha, str) else ""
    if not base:
        raise ActionError("no base: this is not a pull_request event, so pass the base input (a full commit id)")
    if not _COMMIT.fullmatch(base):
        raise ActionError("the base must be a full commit id (40 hex characters), not a branch or tag name: "
                          "a ref is something the agent could move")
    return base


def inside(path: Path, roots: tuple[Path, ...]) -> bool:
    """Whether path, fully resolved (links in any parent followed), sits under one of the resolved roots."""
    real = path.resolve()
    return any(real == root or root in real.parents for root in (r.resolve() for r in roots))


def resolve_transcript(value: str, workspace: Path, extra_roots: tuple[Path, ...] = ()) -> Path:
    """The transcript file the caller named: a plain file called <session id>.jsonl, never a link, and (fully
    resolved) under the workspace or one of extra_roots (the runner's temp folder, where a download lands)."""
    if not value.strip():
        raise ActionError("the transcript input is empty: name the session transcript file (<session id>.jsonl)")
    path = Path(value.strip())
    if not path.is_absolute():
        path = workspace / path
    if path.is_symlink() or not path.is_file():
        raise ActionError(f"the transcript is not a plain file: {one_line(value, 120)}")
    if not inside(path, (workspace, *extra_roots)):
        raise ActionError("the transcript must be inside the workspace or the runner's temp folder")
    if path.suffix != ".jsonl" or not _SESSION_ID.fullmatch(path.stem):
        raise ActionError("the transcript file must be named <session id>.jsonl")
    return path.resolve()


def echo(text: str) -> str:
    """The checker's output for the log, one line per line, each led by a space: text taken from a transcript must
    never start a line with `::`, which the runner would read as a workflow command (add-mask, stop-commands...)."""
    return "\n".join(" " + one_line(line, 2000) for line in text.rstrip().splitlines())


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=300,
                          stdin=subprocess.DEVNULL, check=False)


def ensure_base(repo: Path, base: str) -> None:
    """The base commit must be in the checkout; a shallow one is topped up from origin, nothing else is fetched."""
    if _git(repo, "cat-file", "-e", f"{base}^{{commit}}").returncode == 0:
        return
    _git(repo, "fetch", "--no-tags", "--depth=1", "origin", base)
    if _git(repo, "cat-file", "-e", f"{base}^{{commit}}").returncode:
        raise ActionError("the base commit is not in the checkout and could not be fetched; check out with "
                          "fetch-depth: 0")


def summary_markdown(verdict: str, why: str, conclusion: str, base: str, session: str, given: bool = False) -> str:
    """The short job summary. The reason is untrusted text: one line, HTML-escaped, in a quote."""
    safe = one_line(why).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("`", "&#96;")
    label = {"success": "passes", "failure": "fails", "neutral": "neutral"}[conclusion]
    return (f"## Session verdict: {verdict}\n\n"
            f"The check {label}.\n\n> {safe}\n\n"
            f"Base: `{base[:12]}` ({'the base you gave' if given else 'the pull request base, which the agent cannot move'}). "
            f"Session: `{session}`.\n\n"
            "The report lists what the checker could not see. The check re-ran the repository's own tests, so it "
            "ran this pull request's code.\n")


def annotation(conclusion: str, verdict: str, why: str) -> str:
    """A workflow command for the log: an error, a warning, or nothing; the text is escaped as GitHub requires."""
    if conclusion == "success":
        return ""
    kind = "error" if conclusion == "failure" else "warning"
    message = f"Session verdict: {verdict}. {one_line(why)}"
    message = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return f"::{kind} title=session-verdict::{message}"


def _append(path: str | None, text: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(text)


def run(env: dict[str, str]) -> int:
    """Run the check from the action's environment; 0 passes (neutral included), 1 fails."""
    try:
        return _run(env)
    except ActionError as exc:
        message = one_line(str(exc))
        print(f"::error title=session-verdict::{message}")
        _append(env.get("GITHUB_STEP_SUMMARY"), f"## Session verdict: not run\n\n> {message}\n")
        _append(env.get("GITHUB_OUTPUT"), "conclusion=failure\nverdict=not run\n")
        return 1


def _run(env: dict[str, str]) -> int:
    workspace = Path(env.get("GITHUB_WORKSPACE") or ".").resolve()
    event = env.get("GITHUB_EVENT_NAME", "")
    refuse_trigger(event, env.get("SV_ALLOW_TARGET", "false").lower() == "true")
    payload: dict = {}
    event_path = env.get("GITHUB_EVENT_PATH")
    if event_path and Path(event_path).is_file():
        loaded = json.loads(Path(event_path).read_text(encoding="utf-8"))
        payload = loaded if isinstance(loaded, dict) else {}
    base = resolve_base(env.get("SV_BASE", ""), event, payload)
    temp = Path(env["RUNNER_TEMP"]) if env.get("RUNNER_TEMP") else None
    transcript = resolve_transcript(env.get("SV_TRANSCRIPT", ""), workspace, (temp,) if temp else ())
    repo = (workspace / (env.get("SV_REPO") or ".")).resolve()
    if not repo.is_dir() or not inside(repo, (workspace,)):
        raise ActionError("the repo input must be a folder inside the workspace")
    ensure_base(repo, base)
    out = Path(env.get("RUNNER_TEMP") or ".").resolve() / "session-verdict"
    command = [sys.executable, str(SCRIPT), "check", "--session", str(transcript), "--repo", str(repo),
               "--base", base, "--out", str(out), "--agent", env.get("SV_AGENT") or "claude_code", "--rerun"]
    done = subprocess.run(command, capture_output=True, text=True, timeout=int(env.get("SV_TIMEOUT") or 3000),
                          stdin=subprocess.DEVNULL, check=False)
    if done.returncode:
        raise ActionError(f"the checker stopped with exit code {done.returncode}: {one_line(done.stderr, 300)}")
    verdict, why = parse_output(done.stdout)
    conclusion = conclusion_of(verdict, env.get("SV_FAIL_ON_NEUTRAL", "false").lower() == "true")
    print(echo(done.stdout))
    note = annotation(conclusion, verdict, why)
    if note:
        print(note)
    _append(env.get("GITHUB_STEP_SUMMARY"), summary_markdown(verdict, why, conclusion, base, transcript.stem,
                                                                  bool(env.get("SV_BASE", "").strip())))
    _append(env.get("GITHUB_OUTPUT"),
            f"verdict={verdict}\nconclusion={conclusion}\nwhy={one_line(why)}\nreport-dir={out}\n")
    return 1 if conclusion == "failure" else 0


if __name__ == "__main__":
    sys.exit(run(dict(os.environ)))
