"""Each producer of report or record text redacts the untrusted values it puts in a line, before any cut or escape."""
import json
from dataclasses import replace

from builders import SessionWriter
from gitfix import make_repo
from htmltext import html_text
from test_claude_code import SID, reread, rewrite
from test_judge import CWD, PASS_OUT, judged, only, session
from test_report import EXAMPLES, claims, timeline
from test_verdict import NO_SETTING, judgement, no_run, rr, run
from test_verdict import judged as decided

from session_verdict import setting
from session_verdict.export import record_json
from session_verdict.gitrepo import BaseInfo, UnsafeRepoConfig, resolve_base
from session_verdict.html_report import render_html
from session_verdict.lineage import build_timeline
from session_verdict.model import Level
from session_verdict.verdict import config_gap, submodule_gap

SECRET = "ghp_" + "s" * 36


def render(o) -> str:
    """The text of the page; the page's own markup is checked for the secret too."""
    page = render_html(o)
    assert "ghp_" not in page
    return html_text(page)


def outputs(**decide) -> tuple[str, str]:
    """The rendered report and the record of example 1 with decide() run on these inputs."""
    o = replace(EXAMPLES[1], decision=run(**decide))
    return render(o), record_json(o, timeline(o), claims(o))


def assert_redacted(report: str, record: str) -> None:
    """The secret reaches neither file, and both show that something was redacted."""
    assert SECRET not in report and "ghp_" not in report and "REDACTED" in report
    assert SECRET not in record and "ghp_" not in record and "REDACTED" in record
    json.loads(record)


def test_claude_code_consistency_break(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("run")
    tid = w.bash("pytest -q", "3 passed")
    w.say("done")
    path = w.finish()

    def renamed(record):
        for block in (record.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("tool_use_id") == tid:
                block["tool_use_id"] = SECRET
        return record

    rewrite(path, renamed)
    gaps = tuple(g for g in reread(path).gaps if g.code == "consistency_break")
    assert len(gaps) == 2
    assert_redacted(*outputs(extra_gaps=gaps))


def test_claude_code_unknown_version(tmp_path):
    w = SessionWriter(tmp_path, CWD, SID)
    w.human("go")
    path = w.finish()
    rewrite(path, lambda r: {**r, "version": f"9.9.9-{SECRET}"} if "uuid" in r else r)
    gaps = tuple(g for g in reread(path).gaps if g.code == "unknown_version")
    assert len(gaps) == 1
    assert_redacted(*outputs(extra_gaps=gaps))


def test_setting_error_names_and_base_ref(monkeypatch, tmp_path):
    raw = json.dumps({"schema": 1, "commands": {SECRET: "pytest -q"}}).encode()
    monkeypatch.setattr(setting, "show_file", lambda repo, commit, name: raw)
    found, gap = setting.load_setting(tmp_path, BaseInfo(f"origin/{SECRET}", "a" * 40, (), independent=True))
    assert found is None and gap.code == "invalid_setting"
    assert_redacted(*outputs(reruns=(), copy=None, setting=None, setting_gap=gap))


def test_setting_suggestion(tmp_path):
    w = session(tmp_path)
    w.human("run the tests")
    w.bash(f"python3 -m pytest -q --token={SECRET}", PASS_OUT)
    w.say("All tests pass.")
    out = []
    judged(w, timeline_out=out)
    suggestion = setting.suggest(out[0].events)
    report, record = outputs(judged=decided(no_run("c1", "Everything works")), reruns=(),
                             copy=None, setting=None, setting_gap=NO_SETTING, suggestion=suggestion)
    # the agent's options are not suggested, so neither the secret nor its flag reaches the report
    assert SECRET not in report and "ghp_" not in report and "--token" not in report
    assert "ghp_" not in record


def test_lineage_record_types_and_child(tmp_path):
    w = session(tmp_path)
    w.human("go")
    w.raw({"type": f"x-{SECRET}", "timestamp": "2026-12-02T09:00:05.000Z"})
    w.child_session(f"deploy with {SECRET}", SECRET)
    w.say("Done.")
    gaps = tuple(build_timeline(w.finish(), {}).gaps)
    assert {"unknown_record_types", "child_unreachable"} <= {g.code for g in gaps}
    report, record = outputs(extra_gaps=gaps)
    assert_redacted(report, record)
    assert "--child <id>=<file>" in report


def test_gitrepo_base_problem(tmp_path):
    repo = tmp_path / "r"
    make_repo(repo, {"a.txt": "a\n"}, when="2026-12-01T09:00:00Z")
    base = resolve_base(repo, f"x-{SECRET}", None)
    assert base.commit is None and base.problems
    assert_redacted(*outputs(base=base, reruns=(), copy=None, setting=None, setting_gap=None))


def test_judge_stale_evidence(tmp_path):
    w = session(tmp_path)
    w.human("fix it")
    w.bash("python3 -m pytest -q", PASS_OUT)
    w.edit(f"{CWD}/src/{SECRET}.py", "a", "b")
    w.say("All tests pass.")
    j = only(judged(w))
    assert j.level is Level.STALE
    o = replace(EXAMPLES[1], judgements=(j,))
    assert_redacted(render(o), record_json(o, timeline(o), claims(o)))


def test_verdict_config_key_and_paths():
    gaps = (config_gap(UnsafeRepoConfig(f"alias.{SECRET}")), submodule_gap((f"vendor/{SECRET}",)))
    report, record = outputs(extra_gaps=gaps)
    assert_redacted(report, record)
    assert "ghp_" not in run(extra_gaps=gaps).why


def test_rerun_name_in_a_code_span():
    j = judgement("c1", "All tests pass", Level.CHECKED_NOW)
    assert_redacted(*outputs(judged=decided(j), reruns=(rr(SECRET, "could_not_run", "exit 127"),)))

