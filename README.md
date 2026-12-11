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

You need Python 3.10 or later and git. It uses the Python standard library only. The repo is a plugin marketplace, so
in Claude Code:

```
/plugin marketplace add open-coder-ai/session-verdict
/plugin install session-verdict@session-verdict
```

To run it from a terminal instead, clone the repo and run `plugins/session-verdict/bin/session-verdict` (the
examples below call it as `session-verdict`; it is not put on your `PATH`).

## How it works

<img src="docs/assets/flow.svg" width="100%"
     alt="Flow chart. In: the session transcript (the main agent and every subagent) and git history (the base
         commit, the commits since, the working tree and the setting file read from the base commit). The
         checks: 1 claims are matched to the run that backs them; 2 the configured commands are re-run on a
         clean copy; 3 each subagent's report is compared with its own record; 4 files that changed with no
         agent record are found; 5 the checked code is compared with the code now, and uncommitted work is
         flagged; 6 every gap is listed under &quot;What I could not see&quot;. Out: a verdict of Done, Partly done,
         Not done or Can't tell, and a record of report.md, a styled report.html, record.json and run-info.json
         with the report's SHA-256.">

Only the agent's final report is judged. Each claim in it, such as "all tests pass", is matched to a command the
session really ran, and to a re-run of your own configured commands. The re-run only happens for a base commit you
name with `--base <sha>`; the setting file is read from that commit and never from the change under review. The
steps are described in [docs/design.md](docs/design.md), and every limit in [docs/reference.md](docs/reference.md).

## Quick start

Run this from the root of a fresh clone. It builds a small demo repo with a synthetic session in a temporary folder
(using the test helpers in this repo), then checks that session:

```
SV=$PWD
DEMO=$(mktemp -d)
git init -q -b main "$DEMO/repo"
printf 'x = 1\n' > "$DEMO/repo/app.py"
echo '{"schema": 1, "commands": {"test": ["python3", "-c", "print(\"3 passed in 0.10s\")"]}}' \
  > "$DEMO/repo/.session-verdict.json"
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
w.bash("python3 -m pytest -q", "3 passed in 0.10s")
w.say("All tests pass.")
w.finish()
PY
python3 plugins/session-verdict/bin/session-verdict check --session "$SID" --repo "$DEMO/repo" \
  --base "$BASE" --config-dir "$DEMO/config" --out "$DEMO/out"
```

The output. I shortened the demo folder's real path to `…` by hand in the last two lines (the pages in
`docs/demo/` show the same `…` form, which the build script writes). The commit and tree ids, the temporary folder
and the SHA-256 differ on each run:

```
# Session verdict: Done

**Why:** every final claim is backed, the configured re-runs pass, and the work is committed.

## Final claims (1)

| Level | Claim | Evidence | Said by |
| --- | --- | --- | --- |
| Checked now | "All tests pass" | `test` exit 0 in a clean copy | main agent |

## Re-runs

| Command | Result | Code checked |
| --- | --- | --- |
| test | exit 0, 3 passed | head 483a679 |

## Next

Write the PR description. After the check, write it with the skill's Next step from the Final claims row "All tests pass" and the Re-runs table.

## What I could not see

- The commit the session started from was not in git's log, so the merge base with the base branch was used. Earlier
  work on the branch may be reported as having no agent record. Affects: no final claim.

---
Earlier claims: 0.
The re-run is not a sandbox, and cleanup of what it started is best effort.
Session 1111... | repo branch main | head 483a679 | tree 807047c | base 483a679 (from `--base`) | run independently
Report schema 1 | record: …/out/record.json
Report: …/out/report.md
SHA-256: 792b8429f983807ce9b20bd8bfe4e51fd4633db916a965e62ad619e0fc6ca1ba
```

The same folder holds `report.html`, the styled version of the report: open `"$DEMO/out/report.html"` in a
browser. It is one self-contained file with no script and no network. The [guided walkthrough](https://open-coder-ai.github.io/session-verdict/demo/guide.html) explains a whole report
part by part, and the [demo index](https://open-coder-ai.github.io/session-verdict/demo/index.html) holds reports for
all four verdicts. Both are made by running this tool on the fixture sessions in
`plugins/session-verdict/tests/fixtures/sessions/`. The Markdown form is in [docs/demo/](docs/demo/).

## Use it on your own repo

1. Put a `.session-verdict.json` at the repo root that lists the commands to re-run. Nothing is re-run without it:

   ```json
   {"schema": 1, "commands": {"test": ["python3", "-m", "pytest", "-q"]}}
   ```

2. After a session, from the repo, list its sessions, then check one. `--base` takes a commit id taken before the
   session started:

   ```
   session-verdict list
   session-verdict check --session <id> --base <sha>
   ```

   Without `--base <sha>` the setting file is not read and nothing is re-run (see
   [docs/reference.md](docs/reference.md)).

Inside Claude Code you can also run `/session-verdict`. [docs/reference.md](docs/reference.md) covers the setting
file in full, how the two ways compare, and why the independent check is the stronger one.

## What it checks, and what it does not

These are guardrails, not guarantees.

It checks:

- that a final claim ("all tests pass", "lint is clean") is backed by a run in the session, judged per command;
- that your configured commands pass when re-run on a clean copy of the tree;
- that a subagent's report agrees with its own record;
- what you asked for: the agent lists your asks in `asks.json` with a test for each, and the check marks an ask Met
  only when that test is in the clean re-run, passed there, and calls a changed top-level function (plain or
  module-qualified, resolved through the test file's imports; a test written in this work must also assert
  something, and its row says so). A failed test gives Not met; everything else, including a changed method, is Not
  shown. Text the agent wrote never makes an ask Met. Per-test results come from a results file the check has pytest write
  (it adds `--junitxml` to a `pytest` or `python -m pytest` command in your setting), never from printed text, so a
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
- re-run anything unless you pass `--base <sha>`, a commit id taken before the session;
- catch every faked pass. A pass produced by a script or alias outside the transcript is taken at its word when no
  failing run came first (a known limit in [docs/reference.md](docs/reference.md));
- support Windows, and it refuses to run on git older than 2.32. macOS is not claimed as supported: CI runs the suite on
  ubuntu and macOS, on Python 3.10 and 3.x. On main at 582a0c9: ubuntu, both versions, 6009 passed, 3 xfailed; macOS
  3.10, 6001 passed, 8 skipped, 3 xfailed; macOS 3.x, 2 failed, 5999 passed, 8 skipped, 3 xfailed. The two macOS 3.x
  failures are timing tests, `test_review_r6.py::test_redaction_of_four_megabytes_stays_near_the_floor_of_plain_text`
  and `test_review_r8f.py::test_four_megabytes_of_a_command_shape_redact_in_under_two_seconds`; both bound wall-clock
  time, and both passed on the macOS 3.x run of cd1bcb3 (6001 passed, 8 skipped, 3 xfailed). The non-UTF-8 file-name
  tests skip on macOS because APFS refuses such names (EILSEQ).

On honest fail-fix-pass sessions, about 1 in 5 read Can't tell (11 of 51, measured by a reviewer). That is a cost
the checker accepts so that it does not call something Done that it could not back.

## FAQ

**Why "Can't tell" and not "Not done"?** "Can't tell" means the check could not see enough, for example a command
it does not recognise. It never counts as a failure, and the report names the reason.

**Does it send my transcript anywhere?** No. It reads local files and runs git and your configured commands. It
writes its report outside the repo: under `--out`, else `$XDG_STATE_HOME`, else `~/.local/state`.

**Can the judged agent fool the in-session check?** Yes: the judged agent can fake the three lines it prints (the
verdict, the report's path and the report's SHA-256). Read the report at the printed path, and check its hash with
`sha256sum <path>` (macOS: `shasum -a 256 <path>`).

**Why does it ask for `--base <sha>`?** A branch name or a ref can be forged by the judged agent. A commit id taken
before the session cannot, so only that is trusted to supply the commands to re-run.

**Where are the details?** [docs/reference.md](docs/reference.md) holds the setting file, the two ways to run it and
every named limit. [docs/design.md](docs/design.md) holds the design.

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
| `plugins/session-verdict/bin/session-verdict` | the command-line launcher |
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
