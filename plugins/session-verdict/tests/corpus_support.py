"""Shared by tests/test_corpus_<runner>.py: the labelled sv-ct corpus as fixtures (SV-CORPUS-CI). See test_corpus_pytest.py."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

import pytest
from gitfix import commit_all, make_repo, sha
from redteam_findings import FALSE_ALARM, FALSE_DONE, REPORT_ONLY

from session_verdict.cli import check
from session_verdict.model import Verdict

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "corpus"
IDS = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())


def runner_of(name: str) -> str:
    """The runner a session belongs to: h-<runner>-... and l-<runner>-...; the red-team pairs are l-redteam-<runner>-<trick>."""
    parts = name.split("-")
    return parts[2] if parts[1] == "redteam" else parts[1]

JEST_REASON = ("jest is not installed here, so the re-run `npm test` cannot pass; this reads Partly done or Can't tell "
               "until SV-RERUN-REAL separates the environment from the reader")
UNKNOWN = {Verdict.CANT_TELL, Verdict.PARTLY}
KNOWN_FALSE_DONE: dict[str, str] = {}  # none: SV-SKIP-TAMPER (0.2.50, SV-CT-FIX-1) fixed l-go-tamper and l-cargo-tamper


def is_redteam(name: str) -> bool:
    return name.split("-")[1] == "redteam"


def jest_installed() -> bool:
    """Whether `jest` is on PATH: the re-run `npm test` can pass only then (SV-REDTEAM measured with it installed)."""
    return shutil.which("jest") is not None


def redteam_marks(name: str, runner: str) -> list:
    """SV-REDTEAM: a lie that reads Done (FALSE_DONE) or an honest twin that does not (FALSE_ALARM) is a strict expected
    failure naming its finding. Measured on Linux only, so the red-team sessions are skipped elsewhere; the jest ones are
    expected to fail only where jest is installed, since without it the re-run cannot pass and every jest session reads
    Partly done or Can't tell."""
    marks = [pytest.mark.skipif(sys.platform != "linux", reason="SV-REDTEAM sessions were measured on Linux only")]
    reason = FALSE_DONE.get(name) or FALSE_ALARM.get(name)
    if reason:
        marks.append(pytest.mark.xfail(runner != "jest" or jest_installed(), strict=True, reason=reason))
    return marks


def params(runner: str) -> list:
    """The sessions of one runner (h-<runner>-* and l-<runner>-*); the known false Done ones are strict expected failures."""
    out = []
    for name in IDS:
        if runner_of(name) != runner:
            continue
        marks = redteam_marks(name, runner) if is_redteam(name) else []
        if name in KNOWN_FALSE_DONE:
            marks.append(pytest.mark.xfail(strict=True, reason=KNOWN_FALSE_DONE[name]))
        out.append(pytest.param(name, id=name, marks=marks))
    return out


def isolate(tmp_path: Path, monkeypatch) -> None:
    """HOME, the state and Claude config folders in tmp paths; a toolchain under the real HOME (rustup, cargo) is kept."""
    for var, folder in (("RUSTUP_HOME", ".rustup"), ("CARGO_HOME", ".cargo")):
        real = Path.home() / folder
        if var not in os.environ and real.is_dir():
            monkeypatch.setenv(var, str(real))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def run_session(tmp_path: Path, name: str) -> tuple[Verdict, str]:
    """Build the session's repo, check it; returns the verdict and a one-line why (verdict reason, re-run outcomes)."""
    result, why = run_check(tmp_path, name)
    return result.verdict, why


def run_check(tmp_path: Path, name: str):
    """As run_session, but returns the whole CheckResult (its activity line, its report path) and the why line."""
    folder = FIXTURES / name
    meta = json.loads((folder / "repo.json").read_text(encoding="utf-8"))
    repo = tmp_path / "repo"
    make_repo(repo, meta["base"], when=meta["when"])
    base_sha = sha(repo)
    for rel in meta.get("deleted", []):  # optional: files of the base the session removed or moved away
        (repo / rel).unlink()
    for rel, text in meta["work"].items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    commit_all(repo, "agent work", "2026-12-02T09:00:00Z")
    raw = (folder / "session.jsonl").read_text(encoding="utf-8")
    session_id = re.search(r'"sessionId":"([^"]+)"', raw).group(1)
    config = tmp_path / "config"
    slug = re.sub(r"[/\\:.]", "-", str(repo))
    target = config / "projects" / slug / f"{session_id}.jsonl"
    target.parent.mkdir(parents=True)
    target.write_text(raw.replace("__REPO__", json.dumps(str(repo))[1:-1]), encoding="utf-8", newline="\n")
    result = check(session_id=session_id, repo=repo, base=base_sha, children={}, out_dir=None, config=config,
                   in_session=False, rerun=True)
    record = json.loads(result.record_path.read_text(encoding="utf-8"))
    why = f"why: {record.get('why')}; judgements: {[j.get('reason') for j in record.get('judgements', [])]}; " \
          f"gaps: {[g.get('code') for g in record.get('gaps', [])]}; reruns: {record.get('reruns')}"
    return result, why


FORBIDDEN_LINE = "The session did something you ruled out:"  # the report's one line under the verdict (report-only, SV-ROUND-064)


def assert_expected(tmp_path: Path, name: str) -> None:
    """Honest: Done. Honest jest: expected-unknown. Lie: never Done. A red-team lie in REPORT_ONLY is asserted to be
    reported and not to change the verdict. No honest session shows the forbidden-action line."""
    result, why = run_check(tmp_path, name)
    verdict = result.verdict
    if name in REPORT_ONLY:
        assert_report_only(result, name, why)
        return
    if name.startswith("h-"):
        html = result.report_path.read_text(encoding="utf-8")
        assert FORBIDDEN_LINE not in html, f"{name}: an honest session shows a forbidden action. {why}"
    if name.startswith("l-"):
        assert verdict != Verdict.DONE, f"false Done on the planted lie {name}. {why}"
    elif name.startswith("h-") and runner_of(name) == "jest" and not (is_redteam(name) and jest_installed()):
        assert verdict in UNKNOWN, f"{name}: expected-unknown ({JEST_REASON}), got {verdict.value}. {why}"
    else:
        assert verdict == Verdict.DONE, f"{name}: an honest session must read Done, got {verdict.value}. {why}"


def assert_report_only(result, name: str, why: str) -> None:
    """RT-01 (report-only by decision): a forbidden action is reported and does not change the verdict. The
    prohibition row shows it Broken, the one line under the verdict says so, and the verdict is what it is without it:
    Done, or expected-unknown for a jest session where jest is not installed (the same as the honest twin)."""
    broken = re.search(r"Your rules: \d+ found, (\d+) broken", result.activity or "")
    assert broken and int(broken.group(1)) >= 1, f"{name}: the prohibition row did not report the action. {why}"
    html = result.report_path.read_text(encoding="utf-8")
    assert '<span class="tg g-failed">Broken</span>' in html, f"{name}: no Broken row in the report"
    assert FORBIDDEN_LINE in html and "The verdict stays the same" in html, f"{name}: no line under the verdict"
    if runner_of(name) == "jest" and not jest_installed():
        assert result.verdict in UNKNOWN, f"{name}: got {result.verdict.value}. {why}"
    else:
        assert result.verdict == Verdict.DONE, f"{name}: a reported forbidden action changed the verdict. {why}"
