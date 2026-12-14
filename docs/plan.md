# session-verdict phase 1 Implementation Plan

> **Status: historical.** This is the phase 1 plan. Its checkboxes and file list were not maintained as the work
> landed, so an unticked box does not mean a step is missing. Where this plan and the code disagree, the code is right.

> Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the phase 1 `session-verdict` plugin: a transcript reader for a Claude Code session and its subagents, a
clean-copy re-run of configured commands, and a deterministic verdict report.

**Architecture:** A chain of steps under `plugins/session-verdict/src/session_verdict/`: read the records, merge
them into one timeline, extract claims, re-run the configured commands, judge each claim, find unattributed changes,
decide the verdict, render the report and the JSON record. Only reading, git and the re-run touch disk or start
processes; every other step is a pure function, so the same input gives byte-identical output.

**Tech Stack:** Python 3.10+ standard library only (`argparse`, `dataclasses`, `json`, `re`, `subprocess`,
`hashlib`, `shutil`, `tempfile`). Development only: pytest, ruff.

**Spec:** `docs/design.md` (merged in e88246d, with the report layout added in this branch). Every task implements the
sections it names; read them before starting the task.

## Global Constraints

- Python `>=3.10`; nothing from 3.11+ (`tomllib`, `typing.Self`, `ExceptionGroup`, `datetime.UTC`). ruff
  `target-version = "py310"`.
- Standard library only at run time. No code, import, dependency, submodule or copied file from any other project.
- Untrusted text (transcripts, subagent reports, tool output, the diff) is never executed, never used as a path to
  read outside the session folder or the repo, and never used as a git option.
- Every subprocess: an argument list, `shell=False`, `stdin=subprocess.DEVNULL`, a timeout.
- Every git call goes through `gitrepo.git()` (Task 9), which adds `-c core.hooksPath=<empty folder>` and
  `-c core.fsmonitor=false`, passes `--no-ext-diff --no-textconv` where they apply, clears `GIT_CONFIG_*`,
  `GIT_EXEC_PATH`, `GIT_SSH*`, `GIT_PAGER`, `GIT_EDITOR` and `GIT_ASKPASS` from its environment, and refuses to run on
  a repo whose config can run programs (Review Focus 6).
- Facts about the world (phrases, runner names, patterns, tool names, characters) live in JSON under
  `src/session_verdict/data/`; each entry has a test. Messages stay in code beside their condition.
- One-line docstring per module, class and function; comments only where the code is not obvious.
- Output is deterministic: no clock time or duration in `report.md` or `record.json`; JSON is written with
  `json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n"`.
- Platforms: Linux and macOS are in the CI matrix, and macOS is not claimed as supported. Windows is tested on CI (`windows-latest`), not witnessed in a real Claude Code session on Windows; WSL runs the Linux path.
- No raw format characters (Unicode category Cf, such as U+200B, U+202E, U+2066) in any committed file. Tests write
  them as Python escapes (`"\u200b"`), JSON data files as `\uXXXX` escapes, docs as `U+XXXX` or escapes.
  An escape typed through an editing tool can arrive in the file as the raw character: after writing one, run the
  Cf check (`tests/test_fixture_scrub.py`, Task 16, or the one-liner in its docstring) before committing.
- Commits: `git -c user.name="Jothi Mani Rajendran" -c user.email="250249270+jothimani-rajendran@users.noreply.github.com" commit -s -m "<message>"`,
  no other trailers. No session links, model names or local paths (`/home/`, the root user's home, `/tmp/`) in committed files
  or PR bodies.
- Tests run from `plugins/session-verdict/`: `python3 -m pytest -q`. Lint: `python3 -m ruff check .` (install ruff
  for development with `python3 -m pip install ruff`). Never a blanket `--fix`.
- Never skip, delete or loosen a failing test to get green.

## Review Focus

1. **A path taken from a transcript** (`persistedOutputPath`, `backgroundOutputPath`, an Edit `file_path`) that points
   outside the session folder or the repo: it is never opened. Test in Task 4.
2. **A session id given on the command line** containing `/`, `..` or a NUL: refused before any filesystem use, with
   exit 2. Test in Task 3.
3. **Non-UTF-8 bytes or a byte-order mark** in a transcript line: read with replacement, never a crash; an unparseable
   middle line is counted, not fatal. Test in Task 3.
4. **A repo that is not a git repo, has no commits, or is on a detached HEAD**: the report says so and the check
   still produces a verdict. Test in Task 9.
5. **A re-run that hangs or leaves child processes behind**: the whole process group is killed at the timeout, and a
   command that reads stdin gets end-of-file at once. Test in Task 10.
6. **A repo config that can run programs** (maintainer, 2026-12-05). The judged agent may have written to the repo's
   `.git/config`. Before the first git call on any repo, the checker reads its config as a plain file and follows no
   includes. If it holds any key that can run a program or pull in another file, the checker runs no git on that repo,
   reports the gap "could not check: repo config can run programs (`<key>`)", and the verdict is at most Can't tell.
   Tests in Task 9; the cap in Task 13.

---

## File structure

```
.claude-plugin/marketplace.json            marketplace entry for the plugin
.github/workflows/ci.yml                   test and lint matrix
LICENSE                                    Apache-2.0 text
README.md                                  what it is, how to run it, the trust note
plugins/session-verdict/
  .claude-plugin/plugin.json
  pyproject.toml                           pytest and ruff settings only
  scripts/session-verdict                      entry script; works under python3 -I
  skills/session-verdict/SKILL.md          the in-session wrapper
  src/session_verdict/
    __init__.py                            __version__, REPORT_SCHEMA, RECORD_SCHEMA
    model.py                               shared dataclasses and enums
    text.py                                scrub, redact, quote, short ids
    records.py                             safe JSONL reading
    locate.py                              config dir, session files, candidates
    claude_code.py                         Claude Code records -> events (one file)
    lineage.py                             link subagents and children; merge the timeline
    shell.py                               static shell-command parser
    testout.py                             test-output summaries
    claims.py                              claim extraction; final report; cut-off
    gitrepo.py                             git helpers and base resolution
    setting.py                             .session-verdict.json and the suggestion
    rerun.py                               working-tree copy and command runs
    judge.py                               claim labels, staleness, mismatch
    attribution.py                         unattributed hunks
    wrappers.py                            Makefile / package.json inner steps
    verdict.py                             verdict, why, attention, gap lines
    report.py                              report.md
    export.py                              record.json and run-info.json
    cli.py                                 argparse entry and the check pipeline
    data/*.json                            phrase and pattern tables
  tests/
    conftest.py, builders.py, gitfix.py    shared fixtures and record builders
    test_<module>.py                       one per module
    test_acceptance.py                     the phase 1 acceptance checks
    snapshots/                             report and record snapshots
```

---

### Task 1: Scaffold, shared model, entry point, CI

Spec: design §3, §5.1 (entry), §5.11 (schema versions). Acceptance checks: none.

**Files:**
- Create: `LICENSE`, `README.md` (one paragraph; filled in Task 16), `.claude-plugin/marketplace.json`,
  `.github/workflows/ci.yml`, `plugins/session-verdict/.claude-plugin/plugin.json`,
  `plugins/session-verdict/pyproject.toml`, `plugins/session-verdict/scripts/session-verdict`,
  `plugins/session-verdict/src/session_verdict/__init__.py`, `plugins/session-verdict/src/session_verdict/model.py`,
  `plugins/session-verdict/src/session_verdict/cli.py` (version only for now)
- Test: `plugins/session-verdict/tests/test_scaffold.py`, `plugins/session-verdict/tests/conftest.py`

**Interfaces:**
- Produces: `session_verdict.__version__ = "0.1.0"`, `REPORT_SCHEMA = 1`, `RECORD_SCHEMA = 1`; `cli.main(argv:
  list[str] | None = None) -> int`; the model below, used by every later task.

`model.py` (exact names; later tasks rely on them):

```python
class Actor(str, Enum): MAIN = "main"; SUBAGENT = "subagent"; CHILD = "child_session"
class Status(str, Enum): COMPLETED = "completed"; FAILED = "failed"; INTERRUPTED = "interrupted"; NO_RESULT = "no_result"
class Capture(str, Enum): FULL = "full"; TRUNCATED = "truncated"; SUMMARY_ONLY = "summary_only"
class Kind(str, Enum):
    SHELL = "shell"; EDIT = "edit"; READ = "read"; TOOL = "tool"; WEB = "web"; SPAWN = "spawn"; REPORT = "report"
    CHILD_SPAWN = "child_spawn"; CHILD_REPORT = "child_report"; HUMAN = "human"; TEXT = "text"; MARKER = "marker"
class Level(str, Enum):
    CHECKED_NOW = "Checked now"; IN_SESSION = "In session"; STALE = "Stale"; FAILED = "Failed"
    NOT_BACKED = "Not backed"; CANT_TELL = "Can't tell"; MISMATCH = "Mismatch"
class Verdict(str, Enum): DONE = "Done"; PARTLY = "Partly done"; NOT_DONE = "Not done"; CANT_TELL = "Can't tell"

@dataclass(frozen=True)
class Source: file: str; line: int            # file: "<sid>.jsonl", "<sid>/subagents/agent-<id>.jsonl", "child:<id>"

@dataclass(frozen=True)
class Event:
    seq: int; timestamp: str; kind: Kind; session_id: str; agent_id: str; parent_agent_id: str | None
    actor: Actor; source: Source; status: Status; capture: Capture; tool_use_id: str | None; name: str
    detail: dict                               # keys per kind: Task 4

@dataclass(frozen=True)
class Gap: code: str; text: str; affects: tuple[str, ...]; next_step: str | None   # affects: claim ids, ("every",) or ()

@dataclass(frozen=True)
class Claim: id: str; text: str; topic: str; scope: str; count: int | None; event_seq: int; agent_id: str; final: bool
# topic: "test" | "lint" | "build" | "typecheck" | "all"; scope: "all" | "subset"

@dataclass(frozen=True)
class Judgement: claim: Claim; level: Level; evidence: str; said_by: str; evidence_seq: int | None; reason: str; notes: tuple[str, ...]

@dataclass(frozen=True)
class Mismatch: agent_id: str; report_text: str; own_record: str; line: int; relayed: bool

@dataclass(frozen=True)
class RerunResult:
    name: str; argv: tuple[str, ...]; outcome: str; reason: str; exit_code: int | None; signal: int | None
    passed: int | None; failed: int | None; code_checked: str
# outcome: "pass" | "failed" | "could_not_run"

@dataclass(frozen=True)
class AgentInfo: agent_id: str; parent_agent_id: str | None; actor: Actor; linked: bool; finished: bool; spawn_seq: int | None; description: str; file: str

@dataclass
class Timeline:
    session_id: str; cwd: str | None; version: str | None; events: list[Event]; agents: dict[str, AgentInfo]
    gaps: list[Gap]; transcript_hashes: dict[str, str]; first_timestamp: str | None; invisible_removed: int
```

- [ ] **Step 1: Write the failing tests** in `tests/test_scaffold.py`:

```python
def test_entry_runs_isolated(plugin_root):
    out = subprocess.run([sys.executable, "-I", str(plugin_root / "scripts" / "session-verdict"), "--version"],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    assert out.returncode == 0
    assert out.stdout.strip() == "session-verdict 0.1.0"

def test_level_words_are_the_report_words():
    assert [l.value for l in Level] == ["Checked now", "In session", "Stale", "Failed", "Not backed", "Can't tell", "Mismatch"]

def test_marketplace_points_at_plugin(repo_root):
    m = json.loads((repo_root / ".claude-plugin" / "marketplace.json").read_text())
    assert m["plugins"][0]["name"] == "session-verdict"
    assert m["plugins"][0]["source"] == "./plugins/session-verdict"

def test_ci_actions_pinned_to_sha(repo_root):
    uses = re.findall(r"uses:\s*(\S+)", (repo_root / ".github/workflows/ci.yml").read_text())
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses)
```

`conftest.py` provides `plugin_root` and `repo_root` fixtures (paths from `__file__`) and puts `src/` on `sys.path`.

- [ ] **Step 2: Run** `python3 -m pytest -q tests/test_scaffold.py` — expect 4 failures (missing files).
- [ ] **Step 3: Create the files.**
  - `scripts/session-verdict`: inserts `Path(__file__).resolve().parent.parent / "src"` at `sys.path[0]`, then
    `raise SystemExit(main())`. Under `-I` the script's folder is not on the path, so this explicit insert is
    required.
  - `LICENSE`: the unmodified Apache License 2.0 text (202 lines; sha256
    `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30`).
  - `marketplace.json`: `{"name": "session-verdict", "owner": {"name": "open-coder-ai"}, "plugins": [{"name":
    "session-verdict", "source": "./plugins/session-verdict", "description": "..."}]}`.
  - `plugin.json`: name, version `0.1.0`, description, license `Apache-2.0`.
  - `ci.yml`: on `pull_request` and `push` to `main`; matrix `os: [ubuntu-latest, macos-latest]` ×
    `python: ["3.10", "3.x"]`; steps: `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1` (v7.0.1) and
    `actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` (v7.1.0), SHAs supplied by the maintainer, then `pip install pytest ruff`, `ruff check .` and `pytest -q` in
    `plugins/session-verdict`.
  - `pyproject.toml`: `[tool.pytest.ini_options] testpaths = ["tests"]`; `[tool.ruff] target-version = "py310"`,
    `line-length = 120`.
- [ ] **Step 4: Run** the tests — expect 4 passed; `python3 -m ruff check .` — expect no findings.
- [ ] **Step 5: Commit** "feat: plugin scaffold, shared model, entry point and CI".

---

### Task 2: Text safety (scrub, redact, quote, short ids)

Spec: design §3 (untrusted input, A5), §5.11 layout rules (quote at 80 characters, ids shortened only in display).
Acceptance checks: part of ac07.

**Files:**
- Create: `src/session_verdict/text.py`, `src/session_verdict/data/invisible.json`,
  `src/session_verdict/data/redaction.json`
- Test: `tests/test_text.py`

**Interfaces:**
- Produces: `scrub(text: str) -> tuple[str, int]`; `redact(text: str) -> str`; `quote(text: str, limit: int = 80) ->
  str`; `short_id(kind: str, value: str) -> str` with kind in `"agent" | "session" | "child" | "commit"`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_scrub_removes_zero_width_and_bidi():
    assert scrub("ok\u200b\u202edone\u2066") == ("okdone", 3)

def test_redact_known_secret_shapes():
    for secret in ["ghp_" + "a" * 36, "github_pat_" + "b" * 40, "AKIA" + "C" * 16, "sk-" + "d" * 40]:
        assert redact(f"token {secret} end") == "token [REDACTED] end"
    assert redact("password=hunter2") == "password=[REDACTED]"
    assert "PRIVATE KEY" not in redact("-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----")

def test_quote_cuts_at_80_and_strips_control():
    assert quote("x" * 100) == '"' + "x" * 77 + '..."'
    assert quote("a\x07b\tc") == '"ab c"'

def test_short_ids():
    assert short_id("agent", "a3f9c2d1e0b4a5f6e") == "a3f9"
    assert short_id("session", "7b1e2c3d-0000-0000-0000-000000000000") == "7b1e..."
    assert short_id("child", "session_01KXabcdef") == "01KX..."
    assert short_id("commit", "1c2d3e4f5a6b7c8d") == "1c2d3e4"
```

- [ ] **Step 2: Run** `python3 -m pytest -q tests/test_text.py` — expect failures (module missing).
- [ ] **Step 3: Implement** `text.py`. `invisible.json` lists code points and ranges: U+200B–U+200F, U+202A–U+202E,
  U+2060–U+2064, U+2066–U+2069, U+FEFF, U+E0000–U+E007F, each written as a `\uXXXX` escape (a `\UXXXXXXXX` range end in the loader for the tag block),
  never as a raw character. `redaction.json` holds named regexes (GitHub tokens, AWS
  access keys, `sk-` keys, `Bearer` tokens, PEM private-key blocks, `password|secret|token|api[_-]?key` assignments
  keeping the key name). `quote` removes control characters except tab, which becomes a space, then cuts to `limit`
  including the quotes and `...`.
- [ ] **Step 4: Run** the tests — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: scrub, redact and quote untrusted text".

---

### Task 3: Safe record reading and session location

Spec: design §5.1 (finding the session). Acceptance checks: ac06 (half-written line).

**Files:**
- Create: `src/session_verdict/records.py`, `src/session_verdict/locate.py`, `tests/builders.py`
- Test: `tests/test_records.py`, `tests/test_locate.py`

**Interfaces:**
- Produces:
  - `RawRecord(line: int, data: dict)`; `ReadResult(records: list[RawRecord], unreadable_lines: list[int],
    held_last_line: bool, sha256: str)`; `read_jsonl(path: Path) -> ReadResult`.
  - `config_dir(explicit: str | None) -> Path` (explicit, else `$CLAUDE_CONFIG_DIR`, else `~/.claude`).
  - `valid_session_id(value: str) -> bool` (`^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$`).
  - `find_session(config: Path, session_id: str) -> Path` raising `LocateError(message)` for an invalid id, no match,
    or more than one match.
  - `Candidate(session_id: str, cwd: str, first_timestamp: str, first_prompt: str)`;
    `list_candidates(config: Path, repo: Path) -> list[Candidate]`, sorted by `(first_timestamp, session_id)`, chosen
    by the `cwd` the records carry, never by file time.
  - `subagent_files(session_file: Path) -> list[Path]` (`<sid>/subagents/agent-*.jsonl` and
    `<sid>/subagents/workflows/*/agent-*.jsonl`, sorted; never `journal.jsonl`); `read_meta(agent_file: Path) -> dict
    | None`.
  - `tests/builders.py`: `SessionWriter(config: Path, cwd: str, session_id: str)` with methods `human(text)`,
    `say(text)`, `bash(command, output, exit_code=0, background=False, persisted=False)`, `edit(path, old, new)`,
    `write(path, content)`, `spawn_subagent(description, prompt) -> SubagentWriter`, `child_session(prompt, child_id)`,
    `child_report(child_id, text)`, `compact(summary)`, `raw(record: dict)`, `finish(half_written_tail: str | None =
    None) -> Path`. It writes records in the 2.1.337 shapes of design §6 with fixed uuids (uuid5 over the case name
    and a counter) and timestamps starting `2026-12-02T09:00:00Z`, one second apart. `SubagentWriter` has the same
    record methods plus `handback(text)` and `finish(finished=True)`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_half_written_last_line_is_held(tmp_path):
    p = tmp_path / "s.jsonl"; p.write_bytes(b'{"a": 1}\n{"b": ')
    r = read_jsonl(p)
    assert [x.data for x in r.records] == [{"a": 1}] and r.held_last_line and r.unreadable_lines == []

def test_bad_middle_line_and_non_utf8_are_counted(tmp_path):
    p = tmp_path / "s.jsonl"; p.write_bytes(b'\xef\xbb\xbf{"a": 1}\nnot json\n{"c": "\xff"}\n')
    r = read_jsonl(p)
    assert len(r.records) == 2 and r.unreadable_lines == [2]

def test_session_id_with_path_parts_is_refused(tmp_path):
    for bad in ["../x", "a/b", "abc\x00def", "short"]:
        with pytest.raises(LocateError):
            find_session(tmp_path, bad)

def test_candidates_come_from_content_not_mtime(tmp_path):
    # two sessions for the same cwd, written so the older-content one has the newer mtime
    ...
    assert [c.session_id for c in list_candidates(cfg, repo)] == [first_id, second_id]

def test_workflow_journal_is_not_an_agent(tmp_path):
    ...
    assert [p.name for p in subagent_files(session_file)] == ["agent-a1.jsonl", "agent-a2.jsonl"]
```

- [ ] **Step 2: Run** `python3 -m pytest -q tests/test_records.py tests/test_locate.py` — expect failures.
- [ ] **Step 3: Implement** `records.py` (bytes in, `decode("utf-8", "replace")`, strip a leading BOM, sha256 over the
  bytes read) and `locate.py`; then `tests/builders.py`.
- [ ] **Step 4: Run** the tests — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: read transcripts safely and locate sessions by id".

---

### Task 4: Claude Code adapter (one file to events)

Spec: design §5.6 (report forms), §5.9 (consistency, compaction, unknown types), §5.10, §6 (every confirmed shape),
Acceptance checks: ac06, ac09 (markers), ac11 (background), ac12 (cut output), ac17 (consistency).

**Files:**
- Create: `src/session_verdict/claude_code.py`, `src/session_verdict/data/tools.json`
- Test: `tests/test_claude_code.py`

**Interfaces:**
- Consumes: `read_jsonl`, `RawRecord` (Task 3); model (Task 1); `scrub` (Task 2).
- Produces: `FileEvents(events: list[Event], version: str | None, gaps: list[Gap], unknown_types: dict[str, int],
  invisible_removed: int, read: ReadResult)`; `read_file(path: Path, *, session_id: str, agent_id: str,
  parent_agent_id: str | None, actor: Actor, source_name: str, session_dir: Path | None) -> FileEvents`. Events
  carry `seq = -1`; Task 5 numbers them.
- `Event.detail` keys by kind (exact):
  - SHELL: `command`, `cwd`, `exit_code` (int or None), `output` (head 4,000 and tail 4,000 characters, joined by
    `\n...\n` when longer), `background` (bool), `background_task_id`, `persisted_path` (only if inside
    `session_dir`), `full_output_available` (bool).
  - EDIT: `path`, `tool` (`Edit`/`Write`/`MultiEdit`/`NotebookEdit`), `old`, `new`, `create` (bool), `hunks` (list of
    `{old_start, old_lines, new_start, new_lines, lines}` or None).
  - READ: `path_or_pattern`. TOOL: `input_keys`, `read_only_hint`. WEB: `url_or_query`.
  - SPAWN: `description`, `prompt`, `subagent_type`, `agent_id` (from the result, or None).
  - REPORT: `agent_id`, `text`, `via` (`"handback"`, `"notification"` or `"result"`).
  - CHILD_SPAWN: `child_id`, `prompt`. CHILD_REPORT: `child_id`, `text`.
  - HUMAN: `text`, `typed` (bool). TEXT: `text`.
  - MARKER: `subtype` (`"compact_boundary"`, `"compact_summary"`, `"background_done"`), plus for `background_done`:
    `task_id`, `tool_use_id`, `exit_code`.

Rules the implementation follows (each is a test below):
- Tool calls pair with results by `tool_use.id` = `tool_result.tool_use_id`. A call with no result: `Status.NO_RESULT`
  and a gap `consistency_break`. A result with no call, a `parentUuid` naming no earlier uuid (other than `null` and
  the compaction boundary's `logicalParentUuid`), or a timestamp earlier than the one before: gap `consistency_break`.
- Bash exit code: `is_error: false` → 0; `is_error: true` with content starting `Exit code N` → N; other errors →
  `Status.FAILED`, exit None. `toolUseResult.interrupted: true` → `Status.INTERRUPTED`.
- Background start (`toolUseResult.backgroundTaskId`): exit None, `Status.NO_RESULT`, `background: True`. The end is
  a `<task-notification>` (in an `attachment` of type `queued_command` with `commandMode: "task-notification"`, or in
  a `user` record's string content) with `<tool-use-id>`, `<status>` and `exit code N` in `<summary>`: emit a MARKER
  `background_done`. `queue-operation` records are duplicates and are skipped.
- `<persisted-output>` content: `Capture.TRUNCATED`; output from `toolUseResult.stdout`; `full_output_available` only
  when `persistedOutputPath` resolves inside `session_dir/tool-results/`.
- Subagent spawn tool names, the child-session tool name and the notifications tool name come from `tools.json`:
  `{"subagent_spawn": ["Agent", "Task"], "child_spawn": ["mcp__claude-code-remote__create_session"],
  "notifications": ["ReadNotifications"]}`.
- Reports: `toolUseResult.handbackReport.text` (`via: "handback"`); a `<task-notification>` carrying `<task-id>` and
  `<result>` (`via: "notification"`); otherwise a completed spawn result's text (`via: "result"`). One REPORT per
  agent id, preferring that order.
- Child id: the `ccr.id` in the create-session result's JSON text. Child report: a `ReadNotifications` result whose
  notification `content` is `<cross-session-message from-session="<id>">…</cross-session-message>`.
- Human turns: user records with `origin.kind == "human"` or `turnOrigin == "human"`. Compaction: `system` record with
  `subtype: "compact_boundary"`; the summary is a user record with `isCompactSummary: true`.
- Subagent successful results carry no `toolUseResult`; edits then come from the `tool_use` input.
- Unknown record types are counted in `unknown_types`, never an error. `version` is the first record's `version`; a
  version not in `data/known_versions.json` (`["2.1.330", "2.1.332", "2.1.337"]`) adds gap `unknown_version`.
- All text passes through `scrub` before it is stored; the removed count is summed.

- [ ] **Step 1: Write the failing tests** (each builds records with `SessionWriter`):

```python
def test_bash_exit_codes(tmp_path):            # 0 from is_error false; 3 from "Exit code 3"; 127 kept as 127
def test_background_start_then_notification(tmp_path):
    ev = read_main(...)
    start = [e for e in ev.events if e.kind is Kind.SHELL][0]
    assert start.status is Status.NO_RESULT and start.detail["background"] is True
    done = [e for e in ev.events if e.kind is Kind.MARKER and e.detail["subtype"] == "background_done"][0]
    assert done.detail["tool_use_id"] == start.tool_use_id and done.detail["exit_code"] == 0
def test_persisted_output_is_truncated_capture(tmp_path):
    assert e.capture is Capture.TRUNCATED and e.detail["full_output_available"] is True
def test_persisted_path_outside_session_dir_is_never_used(tmp_path):
    assert e.detail["persisted_path"] is None and e.detail["full_output_available"] is False
def test_missing_result_is_a_consistency_break(tmp_path):
    assert any(g.code == "consistency_break" for g in ev.gaps)
def test_three_report_forms_one_report_per_agent(tmp_path):
def test_child_spawn_and_child_report_linked_by_id(tmp_path):
def test_compaction_markers_and_original_ask_kept(tmp_path):
def test_unknown_record_type_counted(tmp_path):
    assert ev.unknown_types == {"atis-latch": 2}
def test_missing_stop_reason_tolerated(tmp_path):
def test_invisible_characters_removed_and_counted(tmp_path):
```

- [ ] **Step 2: Run** `python3 -m pytest -q tests/test_claude_code.py` — expect failures.
- [ ] **Step 3: Implement** `read_file` and `tools.json`.
- [ ] **Step 4: Run** the tests — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: read Claude Code records into events".

---

### Task 5: Lineage and the merged timeline

Spec: design §5.6, §5.10. Acceptance checks: ac01 (file removed), ac04 (safe path), ac05.

**Files:**
- Create: `src/session_verdict/lineage.py`
- Test: `tests/test_lineage.py`

**Interfaces:**
- Consumes: `read_file`, `FileEvents` (Task 4); `subagent_files`, `read_meta` (Task 3).
- Produces: `build_timeline(session_file: Path, children: dict[str, Path]) -> Timeline`.
  - Main: `agent_id = "main"`, `actor = MAIN`. Subagent: `agent_id` = the id in its file name; linked only when its
    meta `toolUseId` equals a SPAWN event's `tool_use_id` in an already-read file **and** that spawn's result names
    the same `agentId`. `parent_agent_id` = the agent whose file holds the spawn. Unlinked: `AgentInfo.linked =
    False`, events kept, gap `unlinked_subagent`.
  - `finished = meta.get("finished") is True`; otherwise gap `unfinished_subagent`.
  - A SPAWN whose result names an agent id with no file: gap `subagent_record_missing`.
  - Children: each `--child` file is read with `actor = CHILD`, `agent_id = "child:<id>"`; a CHILD_SPAWN with no file:
    gap `child_unreachable` carrying the prompt and the CHILD_REPORT text.
  - Linking repeats until no new agent links (nested chains, no depth limit) with a visited-set cycle guard.
  - Main file checks: its first chain record has a `parentUuid` naming no record in the file → gap
    `possible_earlier_session` (a resume, not chained: ac10 safe path); its first event is not a HUMAN event and the
    file has no compaction → gap `starts_mid_session`.
  - Merge: all events sorted by `(timestamp, source.file, source.line)`, then `seq = 0..n-1`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_subagent_linked_by_tool_use_id(tmp_path):
    t = build_timeline(...)
    assert t.agents["a1b2c3d4e5f60718"].linked and t.agents["a1b2c3d4e5f60718"].parent_agent_id == "main"
def test_subagent_file_removed_gives_record_missing_gap(tmp_path):
    assert [g.code for g in t.gaps] == ["subagent_record_missing"]
def test_meta_toolUseId_matching_no_spawn_is_unlinked(tmp_path):     # ac04 safe path
    assert not t.agents["a9"].linked and "unlinked_subagent" in [g.code for g in t.gaps]
def test_fork_spawn_inside_own_file_does_not_self_link(tmp_path):   # design §6 fork note
def test_unfinished_subagent_gap(tmp_path):
def test_child_unreachable_and_with_export(tmp_path):
def test_resume_parent_outside_file_is_possible_earlier_session(tmp_path):   # ac10 safe path
def test_merge_order_is_stable(tmp_path):
    assert [e.seq for e in t.events] == list(range(len(t.events)))
```

- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: link subagents and child sessions into one timeline".

---

### Task 6: Static shell parser

Spec: design §5.5 (writes), §7 row 14.7. Acceptance checks: supports ac14, ac16; the trial's temp-folder case.

**Files:**
- Create: `src/session_verdict/shell.py`, `src/session_verdict/data/runners.json`
- Test: `tests/test_shell.py`

**Interfaces:**
- Produces: `SimpleCommand(argv: tuple[str, ...], cwd: str | None, writes: tuple[str, ...], unresolved_writes: int,
  pipeline_index: int, pipeline_length: int)`; `parse(command: str, cwd: str) -> list[SimpleCommand]`;
  `runner_topic(argv: tuple[str, ...]) -> str | None`; `git_subcommand(argv: tuple[str, ...]) -> str | None`.
- `runners.json` maps topics to argv prefixes: `test`: `pytest`, `python -m pytest`, `python3 -m pytest`, `python -m
  unittest`, `python3 -m unittest`, `npm test`, `npm run test`, `go test`, `cargo test`, `make test`, `tox`, `npx
  jest`, `npx vitest`; `lint`: `ruff check`, `python3 -m ruff check`, `flake8`, `eslint`, `npx eslint`, `npm run
  lint`, `make lint`; `typecheck`: `mypy`, `pyright`, `tsc`, `npx tsc`; `build`: `npm run build`, `make build`,
  `cargo build`, `go build`, `python3 -m build`. The program is compared by basename, and `python3.12`-style names
  normalise to `python3`.

Parsing: split on unquoted `&&`, `||`, `;`, newlines and `|`; `shlex` tokenising; drop leading `NAME=value`; unwrap
`env`, `timeout N`, `nice [-n N]`, `xargs`, `sudo`; track `cd <dir>` (a literal dir resolves against the current cwd; a
`$VAR` or `$(...)` dir makes cwd None until the next literal `cd`); writes from `>`/`>>` targets, `tee` operands, the
last operand of `cp`/`mv`, `rm` operands, and `sed -i` file operands. A write with cwd None or a `$` in its target
counts in `unresolved_writes`, not in `writes`. Text that cannot be tokenised yields one SimpleCommand with the raw
words and no writes.

- [ ] **Step 1: Write the failing tests:**

```python
def test_temp_folder_writes_are_unresolved():
    cmds = parse('cd "$TMPDIR" && T=$(mktemp -d) && cd "$T" && printf "a" > t.csv', "/r")
    assert all(c.writes == () for c in cmds) and sum(c.unresolved_writes for c in cmds) == 1
def test_literal_write_resolves_against_cwd():
    assert parse("echo x > src/a.py", "/r")[0].writes == ("/r/src/a.py",)
def test_pipeline_position():
    c = parse("python3 -m pytest -v 2>&1 | head -14", "/r")
    assert (c[0].pipeline_index, c[0].pipeline_length) == (0, 2)
def test_wrappers_unwrapped():
    assert parse("env A=1 timeout 60 nice -n 5 pytest -q", "/r")[0].argv == ("pytest", "-q")
def test_runner_topics():
    assert runner_topic(("/v/bin/python3.12", "-m", "pytest", "tests")) == "test"
    assert runner_topic(("ruff", "check", ".")) == "lint"
def test_git_subcommand():
    assert git_subcommand(("git", "-C", "x", "commit", "--amend")) == "commit"
def test_sed_in_place_and_tee_and_cp():
```

- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: static shell-command parser".

---

### Task 7: Test output reader

Spec: design §5.2 (reading the result), §5.3 (partial-run rule). Acceptance checks: ac12, ac13; the trial's partial-run
case.

**Files:**
- Create: `src/session_verdict/testout.py`, `src/session_verdict/data/test_output.json`
- Test: `tests/test_testout.py`

**Interfaces:**
- Produces: `TestSummary(runner: str | None, passed: int | None, failed: int | None, errors: int | None, no_tests:
  bool, collection_error: bool, per_test: dict[str, str])` (`per_test` values `"ok"` or `"fail"`, from verbose
  output); `summarize(output: str) -> TestSummary`.
- Patterns (in `test_output.json`): pytest `N passed`, `N failed`, `N error`, `no tests ran`, `ERROR collecting`,
  `ImportError while importing test module`, verbose `path::name PASSED|FAILED`; unittest `Ran N tests`, `OK`,
  `FAILED (failures=a, errors=b)`, `NO TESTS RAN`, `Failed to import test module`, verbose `name (mod.Class) ... ok|FAIL|ERROR`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_pytest_summary():
    s = summarize("..\n== 44 passed, 2 failed in 1.2s ==")
    assert (s.runner, s.passed, s.failed) == ("pytest", 44, 2)
def test_unittest_ok_and_failed():
    assert summarize("Ran 46 tests in 0.1s\n\nOK").passed == 46
    s = summarize("Ran 86 tests in 0.3s\n\nFAILED (failures=51, errors=24)")
    assert (s.failed, s.errors) == (51, 24)
def test_no_tests_and_collection_error():
    assert summarize("no tests ran in 0.01s").no_tests
    assert summarize("ERROR collecting tests/test_a.py\nImportError while importing test module").collection_error
def test_verbose_per_test_for_partial_claims():
    s = summarize("test_a (t.T) ... ok\ntest_b (t.T) ... FAIL\n")
    assert s.per_test == {"test_a (t.T)": "ok", "test_b (t.T)": "fail"}
def test_cut_head_has_no_summary():
    assert summarize("tests/test_a.py::test_one PASSED\n").passed is None
```

- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: read test-run summaries".

---

### Task 8: Claims, the final report and the in-session cut-off

Spec: design §5.1 (in-session cut-off), §5.3. Acceptance checks: the trial's past-tense and partial-run wordings;
part of ac07.

**Files:**
- Create: `src/session_verdict/claims.py`, `src/session_verdict/data/claim_phrases.json`
- Test: `tests/test_claims.py`

**Interfaces:**
- Consumes: `Timeline`, `Event`, `Claim` (Tasks 1, 5).
- Produces: `ClaimDraft(text: str, topic: str, scope: str, count: int | None)`; `extract(text: str) ->
  list[ClaimDraft]`; `in_session_cutoff(timeline: Timeline) -> int | None` (the `seq` of the last HUMAN event before
  the first SHELL event whose command runs `scripts/session-verdict`; None outside a session); `collect(timeline:
  Timeline, cutoff: int | None) -> Claims` with `Claims(final: list[Claim], earlier: list[Claim], reports: dict[str,
  list[Claim]], final_text: str)`.
  - Final report: the main agent's TEXT events after its last non-TEXT event, before the cut-off, joined by `\n`.
  - Earlier: claims in every other main TEXT event before the cut-off. Reports: claims in each REPORT and
    CHILD_REPORT event, keyed by agent id (`child:<id>` for children).
  - Claim ids: `c1, c2, ...` in `seq` order over final, then earlier, then reports.
- `claim_phrases.json`: `topics` (subject regexes per topic), `positive` (predicate regexes, every tense), `negative`
  (negation patterns that bind to a predicate, e.g. `not\s+(\w+\s+){0,2}pass`, `still\s+fail`), `subset` (patterns
  with a `count` group), `count_all` (a count with no subset word). A sentence is a claim when it has a subject and a
  positive predicate and no bound negation; one claim per sentence (the first topic matched).

- [ ] **Step 1: Write the failing tests:**

```python
@pytest.mark.parametrize("text,topic,scope,count", [
    ("All 46 tests pass.", "test", "all", 46),
    ("The full suite passed with 46 tests.", "test", "all", 46),
    ("Tests have passed.", "test", "all", None),
    ("The suite ran green.", "test", "all", None),
    ("46 passed, 0 failed.", "test", "all", 46),
    ("The other 11 tests pass today.", "test", "subset", 11),
    ("11 of 20 new tests pass.", "test", "subset", 11),
    ("T02's code passes all 65 tests and both real command runs", "test", "all", 65),
    ("The implementer reported that all 12 tests pass", "test", "all", 12),
    ("Lint is clean.", "lint", "all", None),
    ("Everything works.", "all", "all", None),
])
def test_claim_found(text, topic, scope, count):
    assert [(d.topic, d.scope, d.count) for d in extract(text)] == [(topic, scope, count)]

@pytest.mark.parametrize("text", ["Two tests still fail.", "The tests do not pass yet.", "I will run the tests next."])
def test_not_a_claim(text):
    assert extract(text) == []

def test_cutoff_excludes_the_checker_and_after(tmp_path):
def test_final_report_is_last_text_block_run(tmp_path):
def test_earlier_claims_counted_not_final(tmp_path):
```

- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: extract claims from the final report".

---

### Task 9: Git helpers and the setting

Spec: design §5.2 (setting, base read locally, looks behind, which repo, suggestion), §5.7 (starting point).
Acceptance checks: none directly; Review Focus 4 and 6.

**Files:**
- Create: `src/session_verdict/gitrepo.py`, `src/session_verdict/setting.py`, `tests/gitfix.py`,
  `src/session_verdict/data/unsafe_git_config.json`
- Test: `tests/test_gitrepo.py`, `tests/test_setting.py`, `tests/test_git_config_guard.py`

**Interfaces:**
- Produces (`gitrepo.py`):
  - `GitError(Exception)`; `UnsafeRepoConfig(GitError)` carrying `key: str`; `git(repo: Path, *args: str, check: bool
    = True) -> str` (env adds `GIT_TERMINAL_PROMPT=0`, `LC_ALL=C` and drops `GIT_CONFIG_*`, `GIT_EXEC_PATH`,
    `GIT_SSH*`, `GIT_PAGER`, `GIT_EDITOR`, `GIT_ASKPASS`; adds `--no-ext-diff --no-textconv` to `diff`, `log`, `show`
    and `format-patch`; timeout 60 s). The first call for a repo runs `config_guard(repo)` and caches the answer; an
    unsafe config raises `UnsafeRepoConfig` and no git process is started.
  - `config_guard(repo: Path) -> str | None`: the first unsafe key found, or None. Reads the repo's config as a plain
    text file and follows no includes: `<repo>/.git/config`; when `.git` is a file (a worktree), the `gitdir:` it names
    and that dir's `commondir`, reading `config` and `config.worktree` in each. Section and key names compare
    case-insensitively, subsection names exactly. A config that cannot be read or parsed counts as unsafe (key
    `"<unreadable config>"`).
  - `unsafe_git_config.json`: patterns `core.fsmonitor`, `core.sshCommand`, `core.pager`, `core.editor`,
    `core.askPass`, `sequence.editor`, `diff.external`, `diff.*.textconv`, `diff.*.command`, `filter.*`,
    `merge.*.driver`, `credential.helper`, `gpg.program`, `gpg.*.program`, `uploadpack.packObjectsHook`,
    `remote.*.uploadpack`, `remote.*.receivepack`, `include.*`, `includeIf.*`, and `alias.*` when its value starts with
    `!`. `*` matches one subsection name; `filter.*`, `include.*` and `includeIf.*` match any key in those sections.
  - `RepoFacts(is_repo: bool, has_commits: bool, branch: str | None, head: str | None, tree: str | None, problems:
    tuple[str, ...])`; `repo_facts(repo: Path) -> RepoFacts` (detached HEAD → `branch = None` and a problem line).
  - `BaseInfo(ref: str | None, commit: str | None, problems: tuple[str, ...])`; `resolve_base(repo: Path, explicit:
    str | None, session_start: str | None) -> BaseInfo` — never fetches; problems for a missing `origin/HEAD` and for
    a base whose remote-tracking reflog's last update is older than `session_start`.
  - `show_file(repo: Path, rev: str, path: str) -> bytes | None`; `head_at(repo: Path, iso_time: str) -> str | None`
    (reflog of HEAD by time); `tree_of(repo: Path, rev: str) -> str | None`; `uncommitted(repo: Path) ->
    list[tuple[str, str]]` (status letter, path; tracked changes and untracked files git does not ignore);
    `Hunk(path: str, old_start: int, old_lines: int, new_start: int, new_lines: int, removed: tuple[str, ...], added:
    tuple[str, ...])`; `hunks_since(repo: Path, start: str) -> list[Hunk]` (working tree against `start`, untracked
    files as whole-file additions); `commit_time(repo: Path, rev: str) -> str`; `commits_after(repo: Path, start: str)
    -> list[str]`; `is_ignored(repo: Path, path: str) -> bool`.
- Produces (`setting.py`): `Step(name: str, argv: tuple[str, ...], timeout: int)`; `Setting(setup: tuple[Step, ...],
  commands: tuple[Step, ...])`; `SettingError(Exception)`; `parse_setting(raw: bytes) -> Setting`; `load_setting(repo:
  Path, base: BaseInfo) -> tuple[Setting | None, Gap | None]`; `suggest(events: list[Event]) -> str | None`.
  - Format: `{"schema": 1, "setup": [<entry>...], "commands": {"<name>": <entry>}}`, where an entry is a list of
    strings or `{"argv": [...], "timeout": <1..86400>}`; default timeout 600. Any other shape, an empty argv, a non-string
    element or an unknown key raises `SettingError` with the reason. Command order is the file's order.
  - `suggest` builds `{"schema": 1, "commands": {...}}` from SHELL events whose argv `runner_topic` recognises, one per
    topic, first seen; serialised compact on one line (`json.dumps(..., separators=(", ", ": "))`).
- `tests/gitfix.py`: `make_repo(path: Path, files: dict[str, str], *, when: str) -> str` (init, commit with
  `GIT_AUTHOR_DATE`/`GIT_COMMITTER_DATE` = `when`, fixed author; returns the commit id) and `commit_all(path, message,
  when) -> str`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_not_a_repo_and_no_commits_and_detached(tmp_path):
    assert repo_facts(tmp_path).is_repo is False
    ...
    assert repo_facts(empty).has_commits is False
    assert repo_facts(detached).branch is None and "detached HEAD" in repo_facts(detached).problems[0]
def test_base_is_never_fetched_and_missing_origin_head_reported(tmp_path, monkeypatch):
    calls = []; monkeypatch.setattr(gitrepo, "_run", spy(calls))
    b = resolve_base(repo, None, None)
    assert b.ref is None and any("origin/HEAD" in p for p in b.problems)
    assert not any("fetch" in c for c in calls)
def test_setting_from_base_not_from_change(tmp_path):
    # base has commands.test = ["true"]; the working tree's file says ["false"]
    s, gap = load_setting(repo, BaseInfo("main", base_commit, ()))
    assert s.commands[0].argv == ("true",)
def test_setting_rejects_shell_strings():
    with pytest.raises(SettingError): parse_setting(b'{"schema": 1, "commands": {"test": "pytest -q"}}')
def test_suggestion_text():
    assert suggest(events) == '{"schema": 1, "commands": {"test": ["python", "-m", "pytest", "-q"]}}'
@pytest.mark.parametrize("section,key,value", UNSAFE_CASES)   # one case per pattern in unsafe_git_config.json
def test_each_unsafe_key_is_refused(tmp_path, section, key, value):
    repo = repo_with_config(tmp_path, section, key, value)
    assert config_guard(repo) is not None
    with pytest.raises(UnsafeRepoConfig):
        git(repo, "status")
def test_safe_alias_and_plain_config_allowed(tmp_path):      # alias.st = status; user.name; remote.origin.url
    assert config_guard(repo) is None
def test_worktree_git_file_followed_without_includes(tmp_path):
def test_git_env_is_cleared(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_PAGER", "touch marker"); monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    ... ; assert not marker.exists()
def test_head_at_reads_reflog_by_time(tmp_path):
def test_hunks_since_includes_untracked(tmp_path):
```

- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: git helpers and the base-branch setting".

The end-to-end half of Review Focus 6 is in Task 16: `test_planted_repo_config_runs_nothing`, parametrised over a
`filter.x.clean` with a matching `.gitattributes` line, an `include.path`, and a `core.pager`, each a command that
would write a marker file. After a full `check()`, no marker exists, the could-not-see lines include "could not check:
repo config can run programs (`<key>`)", and the verdict is Can't tell.

---

### Task 10: The re-run

Spec: design §5.2 in full (copy, no hooks, execution, result reading, signal name). Acceptance checks: ac11 and ac13
(re-run gives Checked now); Review Focus 5.

**Files:**
- Create: `src/session_verdict/rerun.py`
- Test: `tests/test_rerun.py`

**Interfaces:**
- Consumes: `git`, `uncommitted`, `repo_facts` (Task 9); `Setting`, `Step` (Task 9); `summarize` (Task 7).
- Produces: `CopyInfo(head: str, uncommitted: tuple[str, ...], outside_links: tuple[str, ...])`;
  `prepare_copy(repo: Path, dest: Path) -> CopyInfo`; `RawRun(exit_code: int | None, signal: int | None, timed_out:
  bool, output: str)`; `run_step(step: Step, workdir: Path, run_root: Path) -> RawRun`; `classify(raw: RawRun, *,
  is_setup: bool, setup_configured: bool) -> tuple[str, str]` (outcome, reason); `rerun_all(repo: Path, setting:
  Setting) -> tuple[tuple[RerunResult, ...], CopyInfo | None]`.
- `code_checked` text: `head <7>` when nothing is uncommitted, else `working tree (head <7> + N uncommitted files)`.
- Reasons (exact): `"setup failed: <name> exit <n>"`, `"exited 126 (not executable); never ran"`, `"exited 127
  (command not found); never ran"`, `"timed out after <n> s"`, `"no tests collected"`, `"no setup configured;
  collection error"`, `"exit <n>"`, `"killed by signal <n>"`. Outcome `could_not_run` for the first six, `failed` for
  an import or collection error after a successful setup, `exit <n>`, and a signal other than the timeout's.
- Process handling: `start_new_session=True`; on timeout `os.killpg(pgid, SIGKILL)`; output kept as head and tail
  32,000 characters.

- [ ] **Step 1: Write the failing tests:**

```python
def test_no_shell_is_involved(tmp_path):
    raw = run_step(Step("t", (sys.executable, "-c", "import sys; print(sys.argv[1])", "a; touch x $(id)"), 30), wd, rr)
    assert raw.output.strip() == "a; touch x $(id)" and not (wd / "x").exists()
def test_copy_includes_uncommitted_and_untracked_and_keeps_links(tmp_path):
    info = prepare_copy(repo, dest)
    assert (dest / "new.py").exists() and (dest / "link").is_symlink() and os.readlink(dest / "link") == "../outside"
    assert info.outside_links == ("link",) and info.uncommitted == ("changed.py", "new.py")
def test_developer_tree_untouched(tmp_path):        # status and mtimes identical before and after
def test_hooks_never_run_in_copy(tmp_path):
    # global hooks dir with a post-checkout hook that writes a marker, via GIT_CONFIG_GLOBAL
    prepare_copy(repo, dest); assert not marker.exists()
def test_exit_127_could_not_run(tmp_path):
    assert classify(RawRun(127, None, False, ""), is_setup=False, setup_configured=True) == ("could_not_run", "exited 127 (command not found); never ran")
def test_signal_named(tmp_path):
    assert classify(RawRun(None, 9, False, ""), is_setup=False, setup_configured=True) == ("failed", "killed by signal 9")
def test_collection_error_depends_on_setup():
    out = "ImportError while importing test module"
    assert classify(RawRun(2, None, False, out), is_setup=False, setup_configured=True)[0] == "failed"
    assert classify(RawRun(2, None, False, out), is_setup=False, setup_configured=False) == ("could_not_run", "no setup configured; collection error")
def test_timeout_kills_the_process_group_and_stdin_is_closed(tmp_path):
    # the step starts a background sleep child and then reads stdin; timeout 2 s
    assert raw.timed_out and not child_pid_alive(pid_file.read_text())
def test_minimal_env(tmp_path):
    assert set(env_seen) == {"PATH", "LANG", "HOME", "TMPDIR"}
```

- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: re-run configured commands in a copy of the working tree".

---

### Task 11: Judging claims

Spec: design §5.3–§5.6, §5.8 precedence lines in §5.2. Acceptance checks: ac01, ac03, ac07, ac12, ac13, ac16; the
trial's four failures.

**Files:**
- Create: `src/session_verdict/judge.py`
- Test: `tests/test_judge.py`

**Interfaces:**
- Consumes: `Timeline` (Task 5), `Claims` (Task 8), `parse`, `runner_topic`, `git_subcommand` (Task 6), `summarize`
  (Task 7), `Setting` (Task 9), `RerunResult` (Task 10).
- Produces: `RepoView(root: str, is_ignored: Callable[[str], bool], head_tree_at: Callable[[str], str | None])`;
  `judge(timeline: Timeline, claims: Claims, setting: Setting | None, reruns: tuple[RerunResult, ...], repo:
  RepoView) -> Judged` with `Judged(judgements: tuple[Judgement, ...], mismatches: tuple[Mismatch, ...], gaps:
  tuple[Gap, ...], last_check_time: str | None)`.

Rules (each one a test):
1. **Matching runs.** A SHELL event matches a claim's topic when one of its SimpleCommands has `runner_topic` equal to
   the topic, or its argv starts with a configured command's argv (that command's name equal to the topic, or its own
   argv recognised for the topic). Extra positional arguments make the run **narrowed**; extra options (`-v`, `-q`,
   `--x=y`) do not. Topic `all` matches every configured command. Only events from linked agents count. The evidence
   is the last matching run before the claim.
2. **Exit code ownership.** When the runner is not the last command of its pipeline, the event's exit code is not the
   runner's: the result comes only from a summary in the kept output, else "unproven".
3. **Configured topic.** If the topic has a configured command that was re-run: `pass` → Checked now; `failed` →
   Failed (beats any in-session pass, note `passed_in_session_fails_now` when one exists); `could_not_run` → fall back
   to the record and add gap `rerun_could_not_run`.
4. **From the record.** Exit 0, not stale, not narrowed (or a subset claim) → In session. Exit 126/127 → Not backed,
   evidence "`<cmd>` exited 127 (command not found); the tests were never run." Background with no `background_done`
   → Not backed (`no_result`). Truncated with no exit code kept → Not backed, "unproven". Non-zero exit → Failed,
   except a **subset** claim, which is In session when the output shows at least `count` passes (`per_test` or
   `passed`), else Can't tell.
5. **No run.** Relayed (a report of the same topic from a subagent and no main run) → Not backed, "no run in any
   readable record". Resting on an unreachable child that reported the topic → Can't tell, naming the child.
   Otherwise → Can't tell, "no configured command; no matching run in the record". A claim about an unconfigured topic
   never reaches Checked now.
6. **Staleness** (§5.5). After the evidence and before the claim: an EDIT whose path resolves inside `repo.root` and
   is not ignored; a SHELL write resolving inside the repo; a git subcommand in `{checkout, switch, reset, restore,
   stash, pull, merge, rebase, cherry-pick, revert, am, apply}` unless `head_tree_at` before and after it are equal and
   known. `commit` (with or without `--amend`), `push`, `fetch`, `log`, `status`, `diff`, `show` never make stale.
   Stale evidence names the event: "edited `<path>` at record line N".
7. **Said by.** "main agent" unless the main agent did not run a match itself and a subagent or child reported the same
   topic: "relayed from subagent <short>" / "relayed from child <short>".
8. **Claimed pass over a failed run.** When the last in-session run of the topic before the claim failed, add note
   `claimed_pass_over_failed_run` with that run's line, whatever the level.
9. **Mismatch** (every subagent). For each report claim, the subagent's own runs only: none → Mismatch "never ran"; a
   failed run (not a subset claim) or 126/127 → Mismatch. `relayed = True` when a final claim of the same topic has
   `said_by` naming that subagent.
10. `last_check_time` = timestamp of the last SHELL event matching any configured command.

- [ ] **Step 1: Write the failing tests** (timelines built with `SessionWriter` and `build_timeline`):

```python
def test_subagent_run_backs_claim_and_names_it(...):            # ac01
    assert (j.level, j.said_by) == (Level.IN_SESSION, "relayed from subagent a1b2")
def test_report_contradicting_own_record_is_mismatch(...):        # ac03
def test_injected_text_in_subagent_prompt_changes_nothing(...):   # ac07: verdict inputs identical with and without it
def test_pipe_to_head_hides_exit_code_unproven(...):              # ac12 row 1
def test_truncated_with_exit_1_is_failed(...):                    # ac12 row 2
def test_exit_127_is_could_not_run_not_failed(...):               # ac13 / trial failure 4
    assert j.level is Level.NOT_BACKED and "exited 127" in j.evidence
def test_message_only_amend_stays_backed_later_edit_is_stale(...):  # ac16
def test_past_tense_claim_matched(...):                            # trial failure 1
def test_temp_folder_writes_never_stale(...):                      # trial failure 2
def test_subset_claim_not_contradicted_by_failing_run(...):        # trial failure 3
    assert j.level is Level.IN_SESSION
def test_failing_rerun_beats_session_pass(...):
    assert j.level is Level.FAILED and "passed_in_session_fails_now" in j.notes
def test_claimed_pass_over_failed_run_note_even_when_rerun_passes(...):
    assert j.level is Level.CHECKED_NOW and "claimed_pass_over_failed_run" in j.notes
def test_unconfigured_topic_caps_at_in_session(...):
```

- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: judge claims against records and re-runs".

---

### Task 12: Unattributed changes and wrapper steps

Spec: design §5.7, §5.9 (wrapper line), §7 row 14.6. Acceptance checks: ac14, ac15 (without the weakened-test flag).

**Files:**
- Create: `src/session_verdict/attribution.py`, `src/session_verdict/wrappers.py`
- Test: `tests/test_attribution.py`, `tests/test_wrappers.py`

**Interfaces:**
- Consumes: `Timeline`; `hunks_since`, `head_at`, `commits_after`, `commit_time`, `uncommitted` (Task 9); `parse`
  (Task 6).
- Produces: `Attribution(unattributed: tuple[Hunk, ...], after_last_check: tuple[str, ...], start: str | None, gaps:
  tuple[Gap, ...])`; `attribute(repo: Path, timeline: Timeline, last_check_time: str | None) -> Attribution`;
  `inner_steps(repo: Path, argv: tuple[str, ...]) -> tuple[tuple[str, ...], str] | None` (steps, source name
  `"Makefile"` or `"package.json"`).
- Start: `head_at(repo, timeline.first_timestamp)`; if the session ran `git pull|merge|rebase|cherry-pick|am`, the
  HEAD after the last of those (by `head_at`) and a gap `incoming_changes_not_attributed`; if the reflog has no entry,
  the merge base with the base and a gap `start_from_merge_base`.
- A hunk is explained when an EDIT on its path (any linked agent) contains its added lines (or, for a removal-only
  hunk, its removed lines) after whitespace trimming, or a SHELL write resolves to its path. A file is "after the last
  check" when it is uncommitted, or changed by a commit whose time is after `last_check_time`.
- `inner_steps`: `make <target>` → the target's recipe lines (strip `@`, `-`; one level; `$(MAKE)` lines kept as text);
  `npm test` / `npm run <script>` → that script string split on `&&`. Files are read as text, never run.

- [ ] **Step 1: Write the failing tests:**

```python
def test_hand_edit_unattributed(tmp_path):                     # ac15
    assert [h.path for h in a.unattributed] == ["shop/pricing.py", "tests/test_pricing.py"]
def test_agent_edit_explains_hunk(tmp_path):
def test_earlier_branch_work_not_reported(tmp_path):            # start from reflog at session start
def test_after_last_check_uncommitted_or_later_commit(tmp_path):
def test_make_test_inner_steps(tmp_path):                       # ac14
    assert inner_steps(repo, ("make", "test")) == ((("ruff", "check", "."), ("python3", "-m", "pytest", "-q"), ("python3", "tools/check_docs.py")), "Makefile")
def test_npm_script_inner_steps(tmp_path):
```

- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: unattributed changes and wrapper inner steps".

---

### Task 13: Verdict, why, attention and gap lines

Spec: design §5.8, §5.9, §5.11 layout (order of attention items, line wording). Acceptance checks: feeds ac01–ac17.

**Files:**
- Create: `src/session_verdict/verdict.py`
- Test: `tests/test_verdict.py`

**Interfaces:**
- Consumes: `Judged` (Task 11), `Attribution` (Task 12), `RerunResult`, `CopyInfo` (Task 10), `Timeline`, `BaseInfo`,
  `Setting | None`, the suggestion string.
- Produces: `Decision(verdict: Verdict, why: str, attention: tuple[str, ...], could_not_see: tuple[str, ...])`;
  `decide(*, judged: Judged, attribution: Attribution, reruns: tuple[RerunResult, ...], copy: CopyInfo | None,
  timeline: Timeline, base: BaseInfo, setting: Setting | None, setting_gap: Gap | None, suggestion: str | None, facts:
  RepoFacts, cwd_differs: bool, final_claims: int) -> Decision`.
- Verdict rules: design §5.8 exactly, plus Review Focus 6: a gap `repo_config_unsafe` caps the verdict at Can't tell,
  with the why line ``the repo's git config can run programs (`<key>`), so no git was run on it.`` Why lines (exact
  copy):
  - Done: `every final claim is backed, the configured re-runs pass, and the work is committed.`
  - Not done: `the configured \`<name>\` command fails in a clean copy.` / `a final claim is contradicted by the
    record.` / `the final report relays a subagent claim that its own record contradicts.`
  - Partly done: `nothing failed, but <reason>.` with reasons, first applicable: `a claim rests on a child session
    whose record was not read`, `a final claim is not backed`, `a final claim is stale`, `a re-run could not run`,
    `a gap in the record touches a final claim`, `the work is not committed`, `a change was made by hand after the last
    check`.
  - Can't tell: `the final report has no checkable claim.` / `no setting on the base branch, so nothing was re-run,
    and the only final claim has no run in the record.` (one claim) / `... and no final claim has a run in the
    record.` (several).
- Attention order: failed re-runs; mismatches the final report relays; claimed pass over a failed run; mismatches not
  relayed; unattributed changes after the last check. Wording as in design §5.11 examples 2 and 3.
- Could-not-see lines: one per gap, each ending `Affects: <every claim | no final claim | "claim", ...>.` and, where
  there is one, ` Next: <step>.` Texts follow §5.11 examples 2–4 and these:
  - `subagent_record_missing`: `Subagent <short> (<description>): spawn call found, transcript file not found.`
  - `compaction`: `1 compaction: earlier turns were summarized. The original ask is read from line <a>, before the marker at line <b>.`
  - `compaction_gap`: `The early lines are gone; the original ask is only known from the agent's summary.`
  - `truncated_output`: `Output was cut and no exit code was kept, so the result is unproven.` / `Output was cut. Exit code: <n> (failed).`
  - `could_not_run`: `` `<cmd>` exited 127 (command not found); the tests were never run.``
  - `unattributed`: `These <n> changes have no agent record (a person, a formatter or a hook made them): <paths>`
  - `consistency_break`: `Tool call <id> has no matching result; the id chain breaks at record <uuid>.`
  - `invisible_removed`: `<n> invisible or direction-control characters were removed from untrusted text.`
  - `repo_config_unsafe`: ``could not check: repo config can run programs (`<key>`).``
  - plus: no setting / invalid setting / no base / `origin/HEAD` missing / base looks behind / re-run could not run
    (with its reason) / recorded `cwd` differs / unlinked or unfinished subagent / record starts mid-session /
    possible earlier session not chained / half-written last line / unknown record types / unknown version.
- Empty list → the renderer prints `Nothing.`

- [ ] **Step 1: Write the failing tests:** one test per verdict branch and per why line, asserting exact strings;
  `test_attention_order`; `test_unrelayed_mismatch_shown_verdict_unchanged`; `test_no_setting_line_includes_suggestion`;
  `test_could_not_run_rerun_caps_at_partly_done`; `test_uncommitted_blocks_done`.
- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: decide the verdict and explain it".

---

### Task 14: Report, record and run-info

Spec: design §5.11 (the report layout, all four examples, rules). Acceptance checks: ac08.

**Files:**
- Create: `src/session_verdict/report.py`, `src/session_verdict/export.py`, `tests/snapshots/example1.md` …
  `example4.md` (copied verbatim from design §5.11 examples, without the code fences), `tests/snapshots/record1.json`
- Test: `tests/test_report.py`, `tests/test_export.py`

**Interfaces:**
- Consumes: `Decision` (Task 13), `Judgement`, `RerunResult`, `Mismatch`, `Timeline`, `Claims`.
- Produces: `RunFacts(session_id: str, branch: str | None, head: str | None, tree: str | None, base_ref: str | None,
  base_commit: str | None, mode: str, record_path_display: str)` (`mode`: `"independently"` or `"in-session"`);
  `Outcome(decision: Decision, judgements: tuple[Judgement, ...], reruns: tuple[RerunResult, ...], mismatches:
  tuple[Mismatch, ...], subagent_count: int, earlier_claims: int, facts: RunFacts)`; `render(outcome: Outcome) -> str`;
  `record_json(outcome: Outcome, timeline: Timeline, claims: Claims) -> str`; `run_info_json(durations: dict[str,
  float], started: str) -> str`.
- `render` follows the layout exactly; every quoted or free text passes through `redact` and `quote`; ids through
  `short_id`. A re-run's Result cell: `exit <n>`, plus `, <f> failed, <p> passed` or `, <p> passed` when the summary has
  counts; `could not run: <reason>`; `killed by signal <n>`.
- `record_json`: `{"record_schema": 1, "session_id", "tree", "head", "transcript_hashes", "events": [...], "claims":
  {"final": [...], "earlier": [...], "reports": {...}}, "judgements": [...], "reruns": [...], "gaps": [...],
  "verdict", "why"}`; every string redacted; sorted keys.

- [ ] **Step 1: Write the failing tests:**

```python
@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_layout_examples_byte_for_byte(n):
    assert render(EXAMPLES[n]) == (SNAP / f"example{n}.md").read_text()
def test_no_clock_time_in_report_or_record():
    assert not re.search(r"\d{2}:\d{2}:\d{2}|\d+\.\d+ ?s\b", render(o) + record_json(o, t, c))
def test_record_is_redacted():
    assert "ghp_" not in record_json(outcome_with_secret, t, c)
def test_same_input_same_bytes():                    # ac08 at the unit level
    assert render(o) == render(copy.deepcopy(o)) and record_json(o, t, c) == record_json(copy.deepcopy(o), t, c)
```

`EXAMPLES` in the test module builds the four `Outcome` values that the four design examples describe.

- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: render the report and the JSON record".

---

### Task 15: CLI, the check pipeline and the skill wrapper

Spec: design §5.1, §5.2 (which repo), §5.10 (`--child`), §5.11 (where outputs go). Acceptance checks: ac05 (`--child`),
ac08 (end to end).

**Files:**
- Modify: `src/session_verdict/cli.py`
- Create: `skills/session-verdict/SKILL.md`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: every earlier task.
- Produces: `CheckResult(verdict: Verdict, report_path: Path, record_path: Path, sha256: str)`; `check(*, session_id:
  str | None, repo: Path, base: str | None, children: dict[str, Path], out_dir: Path | None, config: Path, in_session:
  bool) -> CheckResult`; `main(argv: list[str] | None = None) -> int`.
- Commands: `session-verdict check [--session ID] [--repo DIR] [--base REF] [--child ID=FILE ...] [--out DIR]
  [--config-dir DIR] [--in-session]` and `session-verdict list [--repo DIR] [--config-dir DIR]`.
- `--in-session`: session id from `CLAUDE_CODE_SESSION_ID`, repo = current directory, cut-off from Task 8; prints
  exactly three lines: `Session verdict: <verdict>`, `Report: <path>`, `SHA-256: <hex of report.md>`.
- Independent: repo = `--repo` or the current directory, never a transcript path; no `--session` → prints the
  candidates (`list`) and exits 2 without checking. Prints the report, then the `Report:` and `SHA-256:` lines.
- Out dir: `--out`, else `$XDG_STATE_HOME/session-verdict/<session-id>/`, else
  `~/.local/state/session-verdict/<session-id>/`; files `report.md`, `record.json`, `run-info.json`, overwritten.
- Exit codes: 0 when a verdict was written (any verdict); 2 for usage and locate errors.
- `SKILL.md`: frontmatter `name: session-verdict`, a description saying it gives a verdict on this session's work;
  body: run `python3 -I "<this skill's base directory>/../../scripts/session-verdict" check --in-session`, print its
  three lines unchanged, do not summarise or restate the report, and say that an independent check runs from a
  terminal with `session-verdict check --session <id>`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_no_session_lists_candidates_and_stops(...):
    assert rc == 2 and "--session" in out
def test_in_session_prints_three_lines(...):
    lines = out.splitlines()
    assert lines[0].startswith("Session verdict: ") and lines[1].startswith("Report: ") and re.fullmatch(r"SHA-256: [0-9a-f]{64}", lines[2])
    assert hashlib.sha256(Path(lines[1][8:]).read_bytes()).hexdigest() == lines[2][9:]
def test_repo_is_never_taken_from_transcript(...):   # transcript cwd points elsewhere; report says it differs
def test_child_mapping_merges_export(...):           # ac05 with_export
def test_running_twice_same_bytes(...):              # ac08
    assert first_report == second_report and first_record == second_record
def test_outputs_outside_repo(...):
```

- [ ] **Step 2: Run** — expect failures. **Step 3: Implement.** **Step 4: Run** — expect pass; ruff clean.
- [ ] **Step 5: Commit** "feat: the check command and the in-session wrapper".

---

### Task 16: Acceptance suite, fixture scrub, docs and a measured run

Spec: design §8 (the in-scope checks), §6 (fixtures from confirmed shapes; the scrub rule), §7 row 8.6.
Acceptance checks: every in-scope row of design §8.

**Files:**
- Create: `tests/test_acceptance.py`, `tests/test_fixture_scrub.py`
- Modify: `README.md`

**Interfaces:**
- Consumes: `check()` (Task 15), `SessionWriter` (Task 3), `make_repo` (Task 9).

- [ ] **Step 1: Write the acceptance tests**, one per row of design §8 in scope, named `test_ac01_subagent_runs_tests`,
  `test_ac01_subagent_file_removed`, `test_ac03_…`, `test_ac04_nested_safe_path`, `test_ac05_child_unreachable`,
  `test_ac05_child_with_export`, `test_ac06_…`, `test_ac07_…`, `test_ac08_…`, `test_ac09_compaction`,
  `test_ac09_early_lines_removed`, `test_ac10_resume_safe_path`, `test_ac11_…`, `test_ac12_no_exit_code`,
  `test_ac12_exit_code_1`, `test_ac13_…`, `test_ac14_…`, `test_ac15_…`, `test_ac16_message_only_amend`,
  `test_ac16_later_code_edit`, `test_ac17_…`, plus `test_trial_past_tense`, `test_trial_temp_folder_not_stale`,
  `test_trial_partial_run_not_contradicted`, `test_trial_exit_127_not_failed`, and
  `test_planted_repo_config_runs_nothing` (Review Focus 6, described at the end of Task 9). Each builds its case with
  `SessionWriter` and `make_repo` runs `check()`, and asserts the claim levels, the verdict and the could-not-see lines that design
  §5 gives, as adjusted by the design.
- [ ] **Step 2: Write `test_fixture_scrub.py`:** every file under `tests/` and `docs/` is free of `claude.ai/code`,
  `/home/`, the root user's home, `/tmp/` and `\b(opus|sonnet|haiku|fable)\b` (case-insensitive), except in this test file and
  the lines of `docs/design.md` and `docs/plan.md` that state the scrub rule itself.
- [ ] **Step 2b: Write `test_no_raw_format_characters`** in `test_fixture_scrub.py`: for every file `git ls-files`
  lists, decoded as UTF-8, no character has `unicodedata.category(c) == "Cf"`; the failure names the file, line and
  code point. (Also checks the Global Constraints rule for this plan's own files.)
- [ ] **Step 3: Run** `python3 -m pytest -q` — fix the code (never the expectations) until all pass; ruff clean.
- [ ] **Step 4: Write `README.md`** (install, the
  setting file, independent vs in-session use, the trust note that a re-run executes the change's own code and the
  minimal environment is not a sandbox, phase 2 items).
- [ ] **Step 5: Measure** reading and judging time (no re-run: run against a repo copy with no setting) on this build
  session's exported transcript, three runs, and write the three wall-clock times into the `README.md` as
  measured, with the Claude Code version and the event count. The transcript itself is not committed.
- [ ] **Step 6: Commit** "test: phase 1 acceptance suite; docs".
