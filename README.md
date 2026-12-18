<img src="docs/assets/cover.svg" width="100%"
     alt="session-verdict cover: a dark banner with the name session-verdict, the question &quot;Was the agent's
         work really done?&quot;, the four verdicts Done, Partly done, Not done and Can't tell, and an example
         report whose claim is checked now in a clean copy, whose re-run passes and where nothing was left unseen.">

# Check whether an agent session's work was really done

[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](plugins/session-verdict/pyproject.toml)

A Claude Code plugin that reads a session's own record, matches each claim in the agent's final report to the run
that backs it, and re-runs your checks on a clean copy of the tree. It answers **Done**, **Partly done**,
**Not done** or **Can't tell**, and lists what it could not see.

## See a report first

- [Guided walkthrough](https://open-coder-ai.github.io/session-verdict/demo/guide.html): one whole report with a
  note beside each part.
- [All demo reports](https://open-coder-ai.github.io/session-verdict/demo/index.html): one for each verdict, made by
  running this tool on fixture sessions.
- [docs/demo/](docs/demo/): the same walkthrough as Markdown, shown on GitHub.

## Install

You need Python 3.10 or later and git. It uses the Python standard library only. Windows runs: its test suite passes on a Windows CI runner, but it has not yet been seen running in a real Claude Code session on Windows. WSL runs the Linux path. The Windows limits are in [docs/reference.md](docs/reference.md#windows). The repo is a plugin marketplace, so
in Claude Code:

```
/plugin marketplace add open-coder-ai/session-verdict
/plugin install session-verdict@session-verdict
```

Then run `/session-verdict` in a session. The plugin's SessionStart hook records the repo's `HEAD` when the session
begins; `/session-verdict` checks the session from inside and re-runs your tests, found from the repo's own files, from
that recorded base. Nothing is asked of your repo: no file to add.

The session-start hook command is written for a POSIX shell (sh, bash, zsh), and before it runs a Python it resolves that
program's real path (`..` and symlinks followed, case ignored) and refuses it when it sits under the outermost folder
with a `.git` above the folder the client started the hook in, so a `python3` planted in a repo, or a project `.venv`, does not run and the next Python on `PATH` is used (a repo at
your home folder counts, so a Python under it is refused too; the Copilot PowerShell variant is inert and only checks
the starting folder). On Windows that means Git Bash or WSL; cmd.exe is
not supported and stops with one error line, so no base is recorded. The Copilot package also has a PowerShell
variant that does the same. None of this has been seen on a real Windows machine.

On a Mac, Apple's own `python3` is 3.9, which is too old: a session-start hook that gets it records no base and
says nothing, and a check that gets it prints `session-verdict: needs Python 3.10 or later`. The hook also tries
`python3.13` down to `python3.10`, so installing a newer Python (Homebrew or python.org) is enough when that
program is on the `PATH` the client was started with; a client started from the Dock may not have the
Homebrew folder on it.

Other agents get the same skill through their own package. Their install steps are not witnessed in those clients.
Only the Codex and Factory Droid packages reference a session-start hook; the others ship the manifest and skill only.
Each agent's reader, hook file and what is not done are in [Other agents (2026-12-13)](#other-agents-2026-12-13).

| Agent | Package | Install (not witnessed in that client) |
|---|---|---|
| Codex | `plugins/session-verdict/.codex-plugin/plugin.json` | run `codex plugin marketplace add open-coder-ai/session-verdict` (marketplace file `.agents/plugins/marketplace.json`), then `codex plugin add session-verdict@session-verdict` (the bare name `session-verdict` is refused) |
| Cursor | `.cursor-plugin/marketplace.json`, `plugins/session-verdict/.cursor-plugin/plugin.json` | add `open-coder-ai/session-verdict` as a Cursor plugin marketplace, then install `session-verdict` |
| Devin | `plugins/session-verdict/.devin-plugin/plugin.json` | add the repo as a Devin plugin source, then install `session-verdict` |
| Factory Droid | `.factory-plugin/marketplace.json`, `plugins/session-verdict/.factory-plugin/plugin.json` | add `open-coder-ai/session-verdict` as a Factory plugin marketplace, then install `session-verdict` |
| Kimi Code | `plugins/session-verdict/kimi.plugin.json` | add the repo as a Kimi Code plugin source, then install `session-verdict` |

To audit another session after the fact, clone the repo and run `plugins/session-verdict/scripts/session-verdict` from a
terminal (the examples below call it as `session-verdict`; it is not put on your `PATH`).

## Other agents (2026-12-13)

Each row is an agent in `plugins/session-verdict/src/session_verdict/data/agents.json` that has a reader, a
session-start hook file or a plugin manifest. The agents with none of the three (Windsurf, Junie, Cline, Grok, Mistral
Vibe, Tabnine) are not listed. The evidence tiers are:

- **Witnessed**: seen in a live run of that agent. None are.
- **Sample-tested**: checked against one sanitized real session the owner ran.
- **Docs-only**: built from vendor docs or source; the fixtures are hand-written.

| Agent | Session reader (`check --agent NAME --session PATH`) | Session-start hook file | Plugin manifest | Evidence tier | Not done |
|---|---|---|---|---|---|
| Codex | `codex_cli` | `hooks/codex-hooks.json`, referenced by the manifest | `.codex-plugin/plugin.json` | Sample-tested | File edits are read from `apply_patch` calls, and their results are not read. The Legacy rollout shape is not read (the report says so), and neither are subagents. A command PowerShell ran with its syntax is not read (the report says so); its recorded exit code is kept. |
| Copilot | `copilot` | `hooks/copilot-hooks.json`: inert until a manifest exists | none | Sample-tested (VS Code agent `events.jsonl`) | The hook does nothing without a manifest. A shell call that uses PowerShell syntax is not read (the report says so); its recorded exit code is kept. |
| Cursor | `cursor` | `hooks/cursor-hooks.json`, not referenced by the manifest | `.cursor-plugin/plugin.json` | Sample-tested | A Shell exit is known only when exactly one terminal log matches; otherwise it is unknown. |
| Devin | `devin` | none | `.devin-plugin/plugin.json` | Sample-tested | The sample ran no command, so the shell path is not sampled. |
| Factory Droid | none: the session format is not documented | `hooks/droid-hooks.json`, referenced by the manifest | `.factory-plugin/plugin.json` | n/a (no reader) | `check` cannot read a Factory Droid session. |
| Gemini CLI | `gemini_cli` | `hooks/gemini-hooks.json`: inert until a manifest exists | none | Docs-only | The shell exit is never stored, so every shell exit is unknown. |
| Goose | `goose` | none: its session-start payload has no `cwd` | none | Docs-only | A compound command's exit is unknown. |
| Kimi Code | `kimi_code` | `hooks/kimi-hooks.toml`: a block to append to `~/.kimi/config.toml`, not a plugin file | `kimi.plugin.json` | Docs-only | No exit number is stored, so no Kimi run is ever "In session". |
| OpenHands | `openhands` | none in this plugin | none | Docs-only | No hook file. |
| OpenCode | `opencode` | none | none | Sample-tested | Nothing row-specific; see the list below. |
| Antigravity | `antigravity` | none | none | Sample-tested | No hook and no manifest. |

**Not done, for all agents:**

- No live run in any of them. No row is Witnessed, and Claude Code is still the only agent with `"witnessed": true`
  in `data/agents.json`.
- A reader that is not Witnessed caps the verdict at Can't tell, and the report names the agent and its tier. Not
  done is kept when a configured re-run fails.
- A compound command's recorded exit 0 is read as unknown, not as success.
- Each session-start hook records the repo's `HEAD` only, and it never blocks the session.

## How it works

<img src="docs/assets/flow.svg" width="100%"
     alt="Flow chart. In: the session transcript (the main agent and every subagent) and git history (the base
         commit, the commits since, the working tree and the setting file read from the base commit). The
         checks: 1 claims are matched to the run that backs them; 2 the configured commands are re-run on a
         clean copy; 3 each subagent's report is compared with its own record; 4 files that changed with no
         agent record are found; 5 the checked code is compared with the code now, and uncommitted work is
         flagged; 6 every gap is listed under &quot;What I could not see&quot;. Out: a verdict of Done, Partly done,
         Not done or Can't tell, and one report, the page report.html, with record.json and run-info.json beside
         it, and the report's SHA-256.">

Only the agent's final report is judged. Each claim in it, such as "all tests pass", is matched to a command the
session really ran, and to a re-run of your own test command, found from the repo's own files (pytest, `npm test`, `go test`, `cargo test`, `mvn`, `gradle`, `dotnet test`, or `unittest` for a repo whose tests use only the standard library). The files are read at the base commit when one is known: the one the plugin's hook recorded when the session began (labelled "recorded
by the hook, not independent") or one you name with `--base <sha>`. With no base the report says "detected from the changed tree", because the agent could have edited those files. The
steps are described in [docs/design.md](docs/design.md), and every limit in [docs/reference.md](docs/reference.md).

## Quick start

This quick start audits a synthetic session from a terminal, so you can see a report without installing the plugin.
It needs `python` with `pytest` installed, because the re-run runs the demo repo's test. Run it from the root of a fresh clone. It builds a small demo repo with a synthetic session in a temporary folder
(using the test helpers in this repo), then checks that session:

```
SV=$PWD
DEMO=$(mktemp -d)
git init -q -b main "$DEMO/repo"
printf 'x = 1\n' > "$DEMO/repo/app.py"
mkdir "$DEMO/repo/tests"
printf 'def test_app():\n    assert 1 + 1 == 2\n' > "$DEMO/repo/tests/test_app.py"
git -C "$DEMO/repo" add -A
git -C "$DEMO/repo" -c user.name=demo -c user.email=demo@example.com commit -q -m base
BASE=$(git -C "$DEMO/repo" rev-parse HEAD)
SID=11111111-1111-4111-8111-111111111111
PYTHONPATH="$SV/plugins/session-verdict/tests" python3 - "$DEMO" "$SID" <<'PY'
import sys
from builders import SessionWriter
demo, sid = sys.argv[1:3]
w = SessionWriter(demo + "/config", demo + "/repo", sid)
w.human("fix the app")
w.bash("python3 -m pytest -q", "1 passed in 0.10s")
w.say("All tests pass.")
w.finish()
PY
python3 plugins/session-verdict/scripts/session-verdict check --session "$SID" --repo "$DEMO/repo" \
  --base "$BASE" --config-dir "$DEMO/config" --out "$DEMO/out"
```

The output is four lines: the verdict, why, the path of the report and its SHA-256. I shortened the demo folder's
real path to `…` by hand in the third line. The temporary folder and the SHA-256 differ on each run (the commit and
tree ids in the report are in its hash):

```
Session verdict: Done
Why: every final claim is backed, the configured re-runs pass, and the work is committed.
Report: …/out/report.html
SHA-256: ba5257b8704266c2a2eadedba4ba0afe4dd806e1e935689910d43660f978ae70
```

`report.html` is the report, the only one: open `"$DEMO/out/report.html"` in a browser. It is one self-contained page
with no script and no network, and it holds the verdict and why, what you asked, the claims and their levels, what the
check could not see, the files to read before you commit, the next step, and a footer with the ids and the record's
path. `record.json` and `run-info.json` are data beside it, not the report. The [guided walkthrough](https://open-coder-ai.github.io/session-verdict/demo/guide.html) explains a whole report
part by part, and the [demo index](https://open-coder-ai.github.io/session-verdict/demo/index.html) holds reports for
all four verdicts. Both are made by running this tool on the fixture sessions in
`plugins/session-verdict/tests/fixtures/sessions/`. The same walkthrough as text, for places that show an HTML file as
source, is [docs/demo/README.md](docs/demo/README.md).

## Use it on your own repo

1. Install the plugin (see Install). There is nothing to add to your repo: session-verdict never asks for, creates or
   writes a file there. It finds the test command from the repo's own files (`pytest` for a Python project,
   `npm test`, `go test ./...`, `cargo test`, `mvn -q test`, `gradle test`, `dotnet test`, `python -m unittest discover` for a project whose tests use only unittest), and the report names which
   one it ran and where it found it. A runner that is not installed is named in one line; session-verdict installs
   nothing. On Windows a runner that is a `.cmd` file (`npm test`, `mvn`, `gradle`) is not run: the report says so, and the
   command can be pinned in its python, node or `.exe` form (see `docs/reference.md`).

2. Run `/session-verdict` in the session. It re-runs those commands in a clean copy, from the base the hook recorded
   when the session began. That base is labelled "recorded by the hook, not independent": the agent's shell can
   rewrite it.

3. To audit another session after the fact, from the repo in a terminal, list its sessions, then check one. A typed
   `--base` takes a commit id taken before the session started, and it is the only independent base:

   ```
   session-verdict list
   session-verdict check --session <id> --base <sha>
   ```

   Without `--base <sha>` the check uses the base the hook recorded for that session, if there is one; with neither,
   the commands are detected from the changed tree and the report says so (see [docs/reference.md](docs/reference.md)).

If you want to pin the commands yourself, there is an optional per-repo file in session-verdict's own state folder, never
in your repo. When nothing is detected, the top line of the report says so and names that file.

### Checking an earlier session

- **Do:** open a new session in the same repo and name the session to check: `/session-verdict` with its id or its
  transcript path. `list` shows the ids. The skill runs `check --session <id or path>` from that session's repo, and
  writes no `asks.json` for the new session. "The previous session" with no id makes it run `list` and ask which one.
- **Don't:** reopen the session and check it inside itself. A reopened session can come back under a new id, so its
  earlier work cannot be re-checked there, and the check says so instead of guessing.
- **In the cloud, check before you leave.** A cloud session's transcript and recorded base live in a container that
  goes away, so check with `/session-verdict` in the same session before leaving it. A later session cannot find them.
- The hook records a base only for a session that started with the plugin installed, inside the repo. For an older
  session, pass `--base <sha>`.

[docs/reference.md](docs/reference.md) covers how the commands are found, the optional per-repo file, how the two ways to run it compare, and why a
typed `--base <sha>` is the stronger base.

## What it checks, and what it does not

These are guardrails, not guarantees.

It checks:

- that a final claim ("all tests pass", "lint is clean") is backed by a run in the session, judged per command;
- that the repo's own test commands pass when re-run on a clean copy of the tree;
- that a subagent's report agrees with its own record;
- what you asked for: the agent lists your asks in `asks.json` with a test for each, and the check marks an ask Met
  only when that test is in the clean re-run, passed there, and calls a changed top-level function (plain or
  module-qualified, resolved through the test file's imports; a test written in this work must also assert
  something, and its row says so). A failed test gives Not met; everything else, including a changed method, is Not
  shown. Text the agent wrote never makes an ask Met. Per-test results come from a results file the check has pytest write
  (it adds `--junitxml` to a `pytest` or `python -m pytest` command it re-runs), never from printed text, so a
  test's output cannot change one. A command that is not pytest, or a results file that is missing or names a test
  twice, gives no per-test result and every ask shows Not shown, and so does a repo with any `def pytest_` hook,
  `pytest_plugins`, `hookwrapper` or `record_xml_attribute` in a .py file, or a pytest config that loads a plugin
  (a test could rewrite its own outcome). A pytest step runs with plugin autoload off (`PYTEST_DISABLE_PLUGIN_AUTOLOAD`).
  Met also needs the step to exit 0 and the results file's counts to equal pytest's own summary line, and a session
  whose diff adds or changes a `conftest.py`, a test folder's `__init__.py`, or text naming `_pytest`, `pluggy` or
  `hookimpl` gets no Met at all. Met is not proof against a session that deliberately tampers with pytest; it re-runs
  the session's own tests;
- that no file changed without an agent record to explain it, and that nothing was left uncommitted.

It does not:

- prove the code is correct. It judges what the session claimed against what ran, not the quality of the tests;
- tell that a passing test is about your ask. A real test that passes and calls changed code, but is about something
  else, counts as Met. Met is a syntactic claim: a cited test that passed names a changed top-level function, and a
  local lambda, a rebinding, a star import, monkeypatching, a decorator or a dead branch can fake it. The Met row prints the test's name so you can see which test it is. Matching a call to a
  changed function is by name and import, in Python only, and best-effort. The ask list is only what the agent
  wrote: a prompt it left out is not listed;
- sandbox the re-run. The re-run executes the change's own code with a minimal environment, which narrows what it
  sees but is not a sandbox;
- trust a re-run that has no base: the commands are then detected from the changed tree, which the agent could have
  edited, and the report says so. Only a `--base <sha>` you type, a commit id taken before the session, is independent;
- catch every faked pass. A pass produced by a script or alias outside the transcript is taken at its word when no
  failing run came first (a known limit in [docs/reference.md](docs/reference.md));
- confirm Windows works in a real Claude Code session. Windows runs the suite on a `windows-latest` CI runner (tested,
  not witnessed in Claude Code on Windows), and its weaker properties are listed in
  [docs/reference.md](docs/reference.md#windows). WSL runs the Linux path. It also refuses to run on git older than 2.32. CI runs the suite on Ubuntu, macOS and Windows, on Python 3.10 and 3.x; the current counts and results are in the [CI runs](https://github.com/open-coder-ai/session-verdict/actions/workflows/ci.yml), not copied here, so they cannot go stale. macOS is not claimed as supported; it and Windows are tested in CI only, and neither is witnessed in a real Claude Code session. The non-UTF-8 file-name tests skip on macOS because APFS refuses such names (EILSEQ).

On honest fail-fix-pass sessions, about 1 in 5 read Can't tell (11 of 51, measured by a reviewer). That is a cost
the checker accepts so that it does not call something Done that it could not back.

## FAQ

**Why "Can't tell" and not "Not done"?** "Can't tell" means the check could not see enough, for example a command
it does not recognise. It never counts as a failure, and the report names the reason.

**Does it send my transcript anywhere?** No. It reads local files and runs git and your repo's own test commands. It
writes its report outside the repo: under `--out`, else `$XDG_STATE_HOME`, else `~/.local/state`.

**Can the judged agent fool the in-session check?** Yes: the judged agent can fake the four lines it prints (the
verdict, why, the report's path and the report's SHA-256). Read `report.html` at the printed path, and check its hash
with `sha256sum <path to report.html>` (macOS: `shasum -a 256 <path to report.html>`).

**Why is a typed `--base <sha>` the only independent base?** A branch name or a ref can be forged by the judged agent,
and so can the file the hook records, which the agent's shell can rewrite. A commit id you type, taken before the
session, cannot be changed by the agent, so only that is independent. The recorded base supplies the commands to re-run
in a session, and the report says "recorded by the hook, not independent".

**Where are the details?** [docs/reference.md](docs/reference.md) holds how the commands are found, the optional per-repo file, the two ways to run it (in
session, and after the fact) and every named limit. [docs/design.md](docs/design.md) holds the design.

## Develop

Python 3.10 or later and git. Run these from `plugins/session-verdict`; they are the commands CI runs
(`.github/workflows/ci.yml`):

```
python -m pip install pytest ruff
python -m ruff check .
python -m pytest -q
```

Layout:

| Path | Holds |
| --- | --- |
| `.claude-plugin/marketplace.json` | the plugin marketplace entry |
| `plugins/session-verdict/src/session_verdict/` | the checker (standard library only); its rules and word lists are in `data/` |
| `plugins/session-verdict/scripts/session-verdict` | the command-line launcher |
| `plugins/session-verdict/skills/session-verdict/SKILL.md` | the `/session-verdict` skill |
| `plugins/session-verdict/tests/` | the tests, helpers and fixture sessions |
| `plugins/session-verdict/tools/` | the demo builder (`build_demo.py`) and its page text |
| `docs/` | `reference.md`, `design.md`, `plan.md`, the demo in `docs/demo/` and the README pictures in `docs/assets/` |

To rebuild the demo, run `python3 plugins/session-verdict/tools/build_demo.py` from the repo root. It writes
`docs/demo/`, and a test fails if the committed files differ from a fresh run.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the rules for a pull request, and how to regenerate the README pictures.

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability. Note that a re-run executes the change's own code;
it is not a sandbox.

## License

Apache License 2.0. See [LICENSE](LICENSE).
