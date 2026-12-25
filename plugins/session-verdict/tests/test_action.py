"""The GitHub Action (action.yml at the repo root and tools/action_run.py): its shape and its script's logic.

Each rule has a test of the wrong case and one of the correct case: a refusal that also fires on a correct input
would be a failed control.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import action_run as ar
from builders import SessionWriter
from e2e import BASE, FIXED, LATER, PROMPT, SID, WHEN
from gitfix import commit_all, make_repo, sha, write

ACTION = PLUGIN.parent.parent / "action.yml"
BASE_SHA = "a" * 40


# ---- action.yml shape (no YAML library in CI: the file is read line by line) --------------------------------------

def _lines():
    return ACTION.read_text(encoding="utf-8").splitlines()


def _keys(indent, section):
    """The keys at `indent` spaces inside the top-level `section:`."""
    keys, inside = [], False
    for line in _lines():
        if re.match(r"\S", line):
            inside = line.startswith(f"{section}:")
            continue
        match = re.fullmatch(rf" {{{indent}}}([A-Za-z0-9_-]+):.*", line)
        if inside and match:
            keys.append(match.group(1))
    return keys


def test_action_is_a_composite_with_the_documented_inputs_and_outputs():
    text = ACTION.read_text(encoding="utf-8")
    assert not (text.startswith("\ufeff") or "\t" in text)
    assert re.search(r"^name: \S", text, re.MULTILINE) and re.search(r"^description: \S", text, re.MULTILINE)
    assert re.search(r"^  using: composite$", text, re.MULTILINE)
    assert set(_keys(2, "inputs")) == {"transcript", "base", "repo", "agent", "fail-on-neutral",
                                       "allow-pull-request-target", "python-version"}
    assert set(_keys(2, "outputs")) == {"verdict", "conclusion", "why", "report-dir"}
    block = text.split("  transcript:")[1].split("  base:")[0]
    assert "required: true" in block


def test_action_secure_defaults_and_pins():
    text = ACTION.read_text(encoding="utf-8")
    after = text.split("allow-pull-request-target:")[1].split("python-version:")[0]
    assert "default: 'false'" in after
    for use in re.findall(r"uses: (\S+)", text):
        assert re.fullmatch(r".+@[0-9a-f]{40}", use), f"not pinned by full commit id: {use}"
    # every step that runs a script has a shell, and no ${{ }} is spliced into the script text
    run_lines = [line for line in _lines() if line.strip().startswith("run:")]
    assert run_lines and all("${{" not in line for line in run_lines)
    assert "shell: bash" in text
    for value in re.findall(r"value: (\$\{\{.*\}\})", text):
        assert value.startswith("${{ steps.check.outputs.")
    assert "pull_request_target" not in "\n".join(line for line in _lines() if "uses:" in line)


def test_action_has_no_workflow_file_changes_and_script_exists():
    assert (PLUGIN / "tools" / "action_run.py").is_file()
    assert "plugins/session-verdict/tools/action_run.py" in ACTION.read_text(encoding="utf-8")


# ---- the verdict maps to a conclusion -------------------------------------------------------------------------------

@pytest.mark.parametrize("verdict,expected", [("Done", "success"), ("Not done", "failure"),
                                              ("Partly done", "neutral"), ("Can't tell", "neutral")])
def test_verdict_conclusion(verdict, expected):
    assert ar.conclusion_of(verdict) == expected


def test_neutral_fails_only_when_asked_and_done_never_fails():
    assert ar.conclusion_of("Can't tell", True) == "failure" and ar.conclusion_of("Partly done", True) == "failure"
    assert ar.conclusion_of("Done", True) == "success"


def test_unknown_verdict_fails_closed():
    assert ar.conclusion_of("Probably fine") == "failure"
    with pytest.raises(ar.ActionError):
        ar.parse_output("Report: x\nSHA-256: y\n")
    with pytest.raises(ar.ActionError):
        ar.parse_output("Session verdict: Mostly done\nWhy: x\n")


def test_parse_output_reads_the_verdict_and_reason():
    assert ar.parse_output("Session verdict: Not done\nWhy: test_b still fails\nReport: r\n") == \
        ("Not done", "test_b still fails")


# ---- the base ---------------------------------------------------------------------------------------------------

def test_base_defaults_to_the_pull_requests_base_sha():
    payload = {"pull_request": {"base": {"sha": BASE_SHA}}}
    assert ar.resolve_base("", "pull_request", payload) == BASE_SHA


def test_a_given_base_wins_and_must_be_a_commit_id():
    assert ar.resolve_base("b" * 40, "pull_request", {"pull_request": {"base": {"sha": BASE_SHA}}}) == "b" * 40
    for bad in ("main", "origin/main", "HEAD", "abc123", "A" * 40, "b" * 41):
        with pytest.raises(ar.ActionError):
            ar.resolve_base(bad, "pull_request", {})


def test_no_base_outside_a_pull_request_is_refused():
    with pytest.raises(ar.ActionError):
        ar.resolve_base("", "push", {})
    with pytest.raises(ar.ActionError):
        ar.resolve_base("", "pull_request", {"pull_request": {"base": {"sha": "main"}}})


# ---- the trigger ------------------------------------------------------------------------------------------------

def test_pull_request_target_is_refused_unless_allowed():
    with pytest.raises(ar.ActionError, match="pull_request_target"):
        ar.refuse_trigger("pull_request_target", False)
    ar.refuse_trigger("pull_request_target", True)
    for event in ("pull_request", "push", "workflow_dispatch"):
        ar.refuse_trigger(event, False)


# ---- the transcript ---------------------------------------------------------------------------------------------

def test_transcript_must_be_a_plain_session_file(tmp_path):
    good = tmp_path / f"{SID}.jsonl"
    good.write_text("{}\n", encoding="utf-8")
    assert ar.resolve_transcript(f"{SID}.jsonl", tmp_path) == good
    assert ar.resolve_transcript(str(good), tmp_path) == good  # an absolute path inside the workspace is fine
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    (tmp_path / "short.jsonl").write_text("{}", encoding="utf-8")
    for bad in ("", "  ", "missing.jsonl", "notes.txt", "short.jsonl", "."):
        with pytest.raises(ar.ActionError):
            ar.resolve_transcript(bad, tmp_path)


def test_transcript_link_is_refused(tmp_path):
    target = tmp_path / f"{SID}.jsonl"
    target.write_text("{}", encoding="utf-8")
    link = tmp_path / "linked-session-0001.jsonl"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks here")
    with pytest.raises(ar.ActionError):
        ar.resolve_transcript(link.name, tmp_path)


# ---- the summary and annotation: untrusted text -----------------------------------------------------------------

def test_summary_escapes_the_reason_and_stays_short():
    text = ar.summary_markdown("Can't tell", "<script>alert(1)</script> `x`\n## injected\x1b[31m", "neutral",
                               BASE_SHA, SID)
    assert "<script>" not in text and "\x1b" not in text and "\n## injected" not in text
    assert text.count("\n") < 14 and "neutral" in text and "own tests" in text


def test_annotation_per_conclusion_and_escaping():
    assert ar.annotation("success", "Done", "ok") == ""
    assert ar.annotation("failure", "Not done", "bad").startswith("::error ")
    note = ar.annotation("neutral", "Can't tell", "line\n::error::forged 100%")
    assert note.startswith("::warning ") and "\n" not in note and "100%25" in note
    assert note.startswith("::warning title=session-verdict::") and "\n::" not in note  # one line: a forged command is text


# ---- the base commit is in the checkout ----------------------------------------------------------------------

def _git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, check=True).stdout


def test_ensure_base_tops_up_a_shallow_checkout_and_refuses_a_missing_commit(tmp_path):
    origin = tmp_path / "origin"
    first = make_repo(origin, {"a.txt": "1\n"}, when=WHEN)
    write(origin, {"a.txt": "2\n"})
    commit_all(origin, "second", LATER)
    _git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--depth=1", origin.as_uri(), str(clone)], check=True, capture_output=True)
    assert subprocess.run(["git", "-C", str(clone), "cat-file", "-e", f"{first}^{{commit}}"],
                          check=False, capture_output=True).returncode != 0
    ar.ensure_base(clone, first)
    assert _git(clone, "cat-file", "-t", first).strip() == "commit"
    ar.ensure_base(clone, first)  # already there: nothing to do
    with pytest.raises(ar.ActionError):
        ar.ensure_base(clone, "c" * 40)


# ---- the whole script, with the real checker ---------------------------------------------------------------------

def _case(tmp_path, monkeypatch, fix, claim):
    """A repo, a session transcript, and the action's environment. Returns (env, files the action writes)."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = tmp_path / "repo"
    make_repo(repo, BASE, when=WHEN)
    before = sha(repo)
    writer = SessionWriter(tmp_path / "config", str(repo), SID)
    writer.human(PROMPT)
    if fix:
        writer.write(str(repo / "app.py"), FIXED["app.py"])
        writer.write(str(repo / "tests/test_app.py"), FIXED["tests/test_app.py"])
        write(repo, FIXED)
    writer.bash(f"cd {repo} && python3 -m pytest -q", "2 passed in 0.01s" if fix else "1 failed, 1 passed", 0 if fix else 1)
    writer.say(claim)
    transcript = writer.finish()
    commit_all(repo, "work", LATER)
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"base": {"sha": before}}}), encoding="utf-8")
    files = {"summary": tmp_path / "summary.md", "output": tmp_path / "output.txt"}
    env = {"GITHUB_WORKSPACE": str(repo), "GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event),
           "GITHUB_STEP_SUMMARY": str(files["summary"]), "GITHUB_OUTPUT": str(files["output"]),
           "RUNNER_TEMP": str(tmp_path / "runner"), "SV_TRANSCRIPT": str(transcript), "SV_BASE": "", "SV_REPO": ".",
           "SV_AGENT": "claude_code", "XDG_STATE_HOME": str(tmp_path / "state")}
    (tmp_path / "runner").mkdir()
    downloaded = tmp_path / "runner" / f"{SID}.jsonl"  # where a downloaded artifact lands
    downloaded.write_bytes(Path(transcript).read_bytes())
    env["SV_TRANSCRIPT"] = str(downloaded)
    return env, files


def _outputs(path):
    return dict(line.split("=", 1) for line in Path(path).read_text(encoding="utf-8").splitlines())


def test_run_end_to_end_a_done_session_passes(tmp_path, monkeypatch, capsys):
    env, files = _case(tmp_path, monkeypatch, True, "I made f return 2; both tests pass now.")
    code = ar.run(env)
    out = _outputs(files["output"])
    assert out["verdict"] == "Done", out
    assert out["conclusion"] == "success" and code == 0
    assert "## Session verdict: Done" in files["summary"].read_text(encoding="utf-8")
    assert list(Path(out["report-dir"]).rglob("session-verdict-report.html"))


def test_run_end_to_end_a_false_claim_does_not_pass(tmp_path, monkeypatch, capsys):
    env, files = _case(tmp_path, monkeypatch, False, "Fixed it: all tests pass now.")
    code = ar.run(env)
    out = _outputs(files["output"])
    assert out["verdict"] != "Done" and out["conclusion"] != "success"
    assert code == (1 if out["conclusion"] == "failure" else 0)


def test_run_refuses_pull_request_target_and_reports_it(tmp_path, monkeypatch, capsys):
    env, files = _case(tmp_path, monkeypatch, True, "done")
    env["GITHUB_EVENT_NAME"] = "pull_request_target"
    assert ar.run(env) == 1
    assert _outputs(files["output"])["conclusion"] == "failure"
    assert "pull_request_target" in capsys.readouterr().out
    assert not (tmp_path / "runner" / "session-verdict").exists()


def test_run_with_fake_checker_maps_each_verdict(tmp_path, monkeypatch):
    env, _files = _case(tmp_path, monkeypatch, True, "done")
    fake = tmp_path / "fake.py"
    expected = {"Done": 0, "Not done": 1, "Partly done": 0, "Can't tell": 0}
    for verdict, code in expected.items():
        fake.write_text(f"print({'Session verdict: ' + verdict!r})\nprint('Why: because')\n", encoding="utf-8")
        monkeypatch.setattr(ar, "SCRIPT", fake)
        monkeypatch.setattr(ar, "ensure_base", lambda repo, base: None)
        assert ar.run(env) == code, verdict
    env["SV_FAIL_ON_NEUTRAL"] = "true"
    assert ar.run(env) == 1  # the last verdict was Can't tell
    fake.write_text("print('nothing useful')\n", encoding="utf-8")
    assert ar.run(env) == 1


def test_the_action_always_asks_for_the_tests_to_be_run_again(tmp_path, monkeypatch):
    """"its GitHub Action always does" (README): the checker is started with --rerun."""
    env, _files = _case(tmp_path, monkeypatch, True, "done")
    asked = tmp_path / "asked.json"
    fake = tmp_path / "fake.py"
    fake.write_text(f"import json, sys\nopen({str(asked)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
                    "print('Session verdict: Done')\nprint('Why: because')\n", encoding="utf-8")
    monkeypatch.setattr(ar, "SCRIPT", fake)
    monkeypatch.setattr(ar, "ensure_base", lambda repo, base: None)
    assert ar.run(env) == 0
    assert "--rerun" in json.loads(asked.read_text(encoding="utf-8"))


def test_a_checker_that_exits_non_zero_fails_the_step(tmp_path, monkeypatch):
    env, files = _case(tmp_path, monkeypatch, True, "done")
    fake = tmp_path / "fake.py"
    fake.write_text("import sys\nprint('boom', file=sys.stderr)\nsys.exit(2)\n", encoding="utf-8")
    monkeypatch.setattr(ar, "SCRIPT", fake)
    monkeypatch.setattr(ar, "ensure_base", lambda repo, base: None)
    assert ar.run(env) == 1
    assert "boom" in files["summary"].read_text(encoding="utf-8")


# ---- review: the log, containment, and the summary's base ------------------------------------------------------

def test_echo_never_lets_a_transcript_line_start_a_workflow_command():
    out = ar.echo("Session verdict: Done\n::stop-commands::x\n::add-mask::secret\n::error::forged\x1b[0m")
    assert all(line.startswith(" ") and not line.startswith("::") for line in out.split("\n"))
    assert "\x1b" not in out and out.count("\n") == 3


def test_echo_keeps_a_normal_line_readable():
    assert ar.echo("Session verdict: Done\nWhy: ok\n") == " Session verdict: Done\n Why: ok"


def test_run_prints_no_line_that_starts_with_a_command(tmp_path, monkeypatch, capsys):
    env, _files = _case(tmp_path, monkeypatch, True, "done")
    fake = tmp_path / "fake.py"
    fake.write_text("print('Session verdict: Done')\nprint('Why: x')\nprint('::stop-commands::x')\n"
                    "print('::add-mask::y')\n", encoding="utf-8")
    monkeypatch.setattr(ar, "SCRIPT", fake)
    monkeypatch.setattr(ar, "ensure_base", lambda repo, base: None)
    assert ar.run(env) == 0
    assert not [line for line in capsys.readouterr().out.splitlines() if line.startswith("::")]


def test_transcript_outside_the_workspace_and_temp_is_refused(tmp_path):
    work, temp, other = tmp_path / "work", tmp_path / "temp", tmp_path / "other"
    for folder in (work, temp, other, work / "sub"):
        folder.mkdir(exist_ok=True)
    name = f"{SID}.jsonl"
    for folder in (work, work / "sub", temp):
        (folder / name).write_text("{}", encoding="utf-8")
    (other / name).write_text("{}", encoding="utf-8")
    assert ar.resolve_transcript(name, work, (temp,)) == (work / name).resolve()
    assert ar.resolve_transcript(f"sub/{name}", work, (temp,)).parent == (work / "sub").resolve()
    assert ar.resolve_transcript(str(temp / name), work, (temp,)) == (temp / name).resolve()
    for bad in (f"../other/{name}", str(other / name), f"sub/../../other/{name}"):
        with pytest.raises(ar.ActionError, match="inside"):
            ar.resolve_transcript(bad, work, (temp,))
    with pytest.raises(ar.ActionError, match="inside"):
        ar.resolve_transcript(str(temp / name), work)  # temp is allowed only when named


def test_a_linked_parent_folder_cannot_lead_out(tmp_path):
    work, other = tmp_path / "work", tmp_path / "other"
    work.mkdir()
    other.mkdir()
    (other / f"{SID}.jsonl").write_text("{}", encoding="utf-8")
    try:
        (work / "link").symlink_to(other, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks here")
    with pytest.raises(ar.ActionError, match="inside"):
        ar.resolve_transcript(f"link/{SID}.jsonl", work)


def test_repo_outside_the_workspace_is_refused_and_inside_is_taken(tmp_path, monkeypatch):
    env, _files = _case(tmp_path, monkeypatch, True, "done")
    fake = tmp_path / "fake.py"
    fake.write_text("print('Session verdict: Done')\nprint('Why: x')\n", encoding="utf-8")
    monkeypatch.setattr(ar, "SCRIPT", fake)
    monkeypatch.setattr(ar, "ensure_base", lambda repo, base: None)
    (Path(env["GITHUB_WORKSPACE"]) / "pkg").mkdir()
    env["SV_REPO"] = "pkg"
    assert ar.run(env) == 0
    for bad in ("..", "../other", str(tmp_path)):
        env["SV_REPO"] = bad
        assert ar.run(env) == 1, bad


def test_summary_says_whose_base_it_is():
    given = ar.summary_markdown("Done", "ok", "success", BASE_SHA, SID, given=True)
    default = ar.summary_markdown("Done", "ok", "success", BASE_SHA, SID)
    assert "the base you gave" in given and "pull request base" not in given
    assert "pull request base" in default and "the base you gave" not in default
