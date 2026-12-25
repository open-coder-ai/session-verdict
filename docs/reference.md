# session-verdict reference

The full reference for how the commands are found, the two ways to run the check (in session, and after the fact), and what it trusts and what it does not.
The short version is in the [README](../README.md); the design is in [design.md](design.md).

## What is re-run

**The re-run is opt-in.** By default `check` reads the session's own record and runs nothing: no copy of the tree is
made and no test command is started. With `--rerun` the configured commands below run once each in a clean copy of the
tree. What a re-run adds: what it shows is on the current code, independent of what the agent saw. What it costs: the
time the tests take, the environment they need, and that the clean copy executes the repository's own code. When the
re-run is not asked for, the report's footer says: "Tests were not re-run (run with --rerun to re-run them in a copy of
the repository)." The rest of this section describes the re-run when it is asked for.

**What a new run clears.** A run of the session that failed and never passed later counts as cleared by the re-run only
when a configured command of the same runner ran it again in the same folder (or the top folder's run includes that
folder's failing tests by name), showed that tests ran, and the commit checked holds the work that run tested.
Otherwise the claim is judged from the session record, and the report names the command. A passing run of the session on work that commit does not hold
(a branch left behind) is not confirmed by the re-run either.
A run's work is every commit `HEAD` stood on from the call to its result, so a command that switches and tests is
judged by both sides; a `git stash` that set the session's own edits aside and was still open at the run (not popped,
applied, dropped or cleared) is not the work.
A committed file the session wrote that changed after the last recorded run is no reason against Done when the re-run passed on that
state; the report names it as covered. A test or runner setting that someone else's commit changed still is. The footer names the branch
and commit the re-run ran on.

session-verdict asks nothing of your repo. It never asks for, creates or writes a file there: its outputs stay in its
own state folder. The commands to re-run come from the first of these that applies, and the report names which one:

1. **An optional per-repo file in session-verdict's state folder**, keyed by the repo's real path, for people who want
   to pin the commands. It is never required, and never in the repo. It sits at `<state folder>/session-verdict/repos/<key>.json`
   (`<state folder>` is `$XDG_STATE_HOME`, else `~/.local/state`; on Windows `%LOCALAPPDATA%`), and when nothing is
   detected the report's top line gives its exact path. It is read only when it is a plain file of your own, no part of
   its path is a link, and it is outside the repo. Its shape is the one below. The agent's shell can write to that folder,
   so the file is **never read when you pass `--base <sha>`** (an independent base wins, and the report says the file was
   not used); when it is used, the report says "Commands from the per-repo file in session-verdict's state folder, a
   file the agent could have written (so the re-run is not independent)", gives its hash and time, and a file changed
   after the session began (its modification time, or on Linux and macOS its inode change time, whichever is later: a
   shell can set a file's modification time back, not its change time) caps the verdict at Partly done. Command names are 1 to 40 letters, digits, `_`, `.` or `-`
   (at most 32 commands).
2. **A `.session-verdict.json` that already exists at the base commit.** It is still read when it is there (same shape,
   below), and no document, skill or message asks for one. The report says "Commands from .session-verdict.json on the
   base."
3. **Detection from the repo's own files**, by the rules in `data/detect.json`:

   | The repo has, at its top | It re-runs |
   | --- | --- |
   | `pytest.ini`, `pyproject.toml`, `setup.cfg` or `tox.ini`; or a `test_*.py` or `*_test.py` at the top, or in `tests/` or `test/`; or, with a `setup.py` or a `requirements*.txt` at the top, one in a folder below `tests/` or `test/` (`tests/unit/`) or in `src/<package>/tests/` | `python -m pytest -q` |
   | `package.json` with a `scripts.test` that is not npm's "no test specified" placeholder | `npm test` |
   | `go.mod` | `go test ./...` |
   | `Cargo.toml` | `cargo test` |
   | `pom.xml` | `mvn -q test` |
   | `build.gradle`, `build.gradle.kts`, `settings.gradle` or `settings.gradle.kts` | `gradle test` |
   | a `*.sln`, `*.csproj`, `*.fsproj` or `*.vbproj` | `dotnet test` |
   | test files named `test*.py` in `tests/` or `test/` or one folder below it, every one of them unittest (a `TestCase`, no pytest, no bare `def test_`), and no pytest configuration | `python -m unittest discover -s <folder>`, once for each folder that holds test files |

   A pytest configuration is a `pytest.ini` or a `conftest.py` (at the top or in `tests/`), or a `pyproject.toml`,
   `setup.cfg` or `tox.ini` that names pytest; with one, pytest keeps the job. The unittest rule adds `-t .` only for a
   folder that is a package (it and every folder above it hold an `__init__.py`): unittest refuses `-t .` for any
   other folder, and `discover -s tests` finds nothing below a folder that is not a package, so a plain layout such as
   `tests/unit`, `tests/invariants`, `tests/e2e` is one run for each folder, as a CI that runs `discover -s tests/unit`
   does. A unittest project that sits in a package folder below the top (`pkg/` with an `__init__.py` and `pkg/tests/`)
   is run from the repo's top with `-s pkg/tests -t .`, since `-t .` inside the package could not import it by name. A
   test file counts as pytest's only where it imports pytest, calls `pytest.` something or defines a bare `def test_`:
   the word "pytest" in a comment does not. A unittest run is judged by its own summary: exit 0 with no `Ran N tests` line, with parsed failures, or with
   no test that passed is not a pass. Workflow files are never read for commands.

   With nothing at the top or directly under it, the packages two folders down under `packages/`, `apps/`, `services/`,
   `libs/`, `modules/` or `crates/` are looked at, and are run only when at most five commands cover them all.

   Every rule gives a fixed argument list, never a shell string. The files are read **at the base commit** when the
   base is known and trusted (a typed `--base <sha>`, or the commit the hook recorded, not moved and shown unchanged);
   the report says "Commands detected from the base commit." When there is no trusted base (a ref name, a moved base,
   no base at all) or the base holds none of these files (a new project the agent built from nothing), they are read
   from the working tree, and the report says "Commands found in your changed files." and adds a line to "What I
   could not see": the agent could have edited the files the commands came from. A `.session-verdict.json` in the
   changed tree is never read.

   When none of these is at the top of the repo, the folders directly under it (at most five steps, no hidden folder, no
   `node_modules`, `vendor`, `venv`, `build`, `dist`, `target` or `docs`) are looked at the same way, and a match runs
   the same command in that folder; its name carries the folder, for example `pytest (backend)`.

The asks' cited tests run with the detected runner: a `pytest` run reports each test, so a cited test id is Met or Not
met by that run. For another runner there is no per-test result, so a cited test stays Not shown.

When nothing can be detected, the report's top line says so (no test command was detected in the repo, so nothing was
re-run) and names the per-repo file. It is not a bare Can't tell.

How a re-run reads what happened:

- **Exit 0 is not enough.** A run that exits 0 while its own output or, for pytest, its results file records a failure
  is failed. A pytest run that exits 0 but wrote no readable results file, or in which no test passed, could not run
  (Can't tell), not a pass.
- **A collection error is a failure when the code does not load**: a `SyntaxError`, `IndentationError` or `TabError`, a
  name the repo's own module does not define, or a missing submodule of a package at the top of the repo. A module that
  is not installed, and a package that needs installing first (a `src/` layout), is could not run.
- **The runner starts through a launcher the repo cannot shadow.** `python -m pytest` and `python -m unittest` run as
  `python -I launch.py <runner> ...`: the runner and its own modules are imported before the repo's folder joins
  `sys.path`, so a `pytest.py`, `unittest.py`, `pluggy.py` or `_pytest/` in the repo cannot take its place, and for pytest
  the folder joins only after the plugins of the installed packages are loaded (a repo-local `*.dist-info` or
  `*.egg-info` with a `[pytest11]` entry point is not one of them; `-p name` for a plugin file in the repo's top needs a
  `pythonpath` setting). The tests and conftest files still import the repo's modules as they do under `python -m`. The launcher also writes each test result to a pipe
  as it happens. A step that exits 0 with a failure in that record is failed, and one whose record does not end with the
  exit the step reported, or counts the tests differently from pytest's results file, could not run. That record is
  evidence, not proof: the per-test record came from the same process and can be forged too (see
  [SECURITY.md](../SECURITY.md)). On Windows the
  launcher is used without the record (unmeasured).
- **Python is found.** A step that starts with `python` or `python3` and finds none on its `PATH` runs with the other
  name, then `py -3`, then the Python that runs session-verdict, and the report row says which ran.
- **Plugins stay as the user has them.** A pytest step runs first with plugin autoload off, which gives the trusted
  per-test results the asks read. A suite that does not pass that way runs once more as you have it, and that run
  decides pass or fail; if it passes, the row says so and no per-test result is shown.
- **Toolchains are found.** `RUSTUP_HOME`, `PYENV_ROOT`, `ASDF_DATA_DIR` and `VOLTA_HOME` are passed on, as you have
  them set or as the folder under your home when it exists, because those managers choose a version through `HOME`;
  `RUSTUP_AUTO_INSTALL=0` stops rustup installing a toolchain a repo asks for. A manager that still cannot choose a
  version is could not run, never Not done.
- **A failure the base already had.** When a command fails and the base commit is known, the command is run once at the
  base commit. If the failing tests there include every failing test now, the row says so and the verdict is Partly done,
  not Not done. This needs per-test results, so it applies to pytest.
- **Limits.** At most 20 steps and 2 hours in all, counted from one deadline that every run keeps, a second pytest run
  and the run at the base included; a step past either could not run ("limit"). A step's output keeps its first and last
  characters and the rest is dropped as it is written, so a step that prints without end cannot fill the disk (POSIX). A SIGTERM or SIGINT stops the
  running step's process group, deletes the copy, and ends the re-run with every unfinished step marked interrupted, so a
  partial report is still written.
- **Files the runners read are config.** Besides each runner's own config files, a change to (or a new) `.pytest.ini`,
  `.npmrc`, `.yarnrc`, `.pnpmfile.cjs`, `.cargo/config.toml`, `rust-toolchain(.toml)`, `.mvn/maven.config`,
  `gradle.properties`, `init.d/*`, `Directory.Build.targets`, `*.runsettings`, `global.json` or `go.work` (the exact list
  is `strict_config_files` in `data/detect.json`) caps a passing re-run at Partly done, whichever way the commands
  were found: such a file can change the shell a script runs in or the program a test runs through, with no line to
  read for a skip.
- **The base run has its own folder.** The run at the base commit gets a new folder (new `HOME`, `TMPDIR` and copy)
  whose name the changed code could not have known while it ran, so nothing it left in its own `HOME` reaches the base
  run.
- **Build output is not work.** `__pycache__/`, `*.pyc`, `node_modules/`, `target/` and `.DS_Store` are laid into the
  copy like any file but are not counted as uncommitted or as changes with no agent record.

What a re-run never does:

- It never runs a command taken from the agent's transcript. The agent chooses those, so it could choose one that hides
  a failure. The suggestion the report may print (a JSON block built from the runners seen in the session) is text for
  you to paste into the per-repo file; it is never run.
- It never runs in your working copy. Each command runs once in session-verdict's own clean copy of the tree, with no
  shell, no stdin and a minimal environment, and the copy is deleted afterwards.
- It installs nothing, and takes only third-party dependencies from your installed environment (see below). If the detected runner is not installed for the Python (or other program) the re-run uses, the
  step is "could not run" with one line saying so, for example that `pytest` is not installed for the Python that runs
  session-verdict. Install it yourself; a later toolchain item may do more.

A clean checkout is not a sandbox. The re-run executes the repo's own code (its tests, its conftest, its build scripts)
as you, with your network and your files; the minimal environment narrows what that code sees but does not contain
it. Only re-run a repo you would run yourself.

When the re-run cannot run because of the environment, not the work (SV-RERUN-REAL), it is "could not run", the `Why:`
line ends with its own sentence ("Could not re-run: ..."), and it is never Done or Not done because of it:

| What is missing in the clean copy | What the report says |
|---|---|
| the program itself (`npm`, `go`, `cargo`) | "`npm` not found in the environment" |
| a tool the repo's own scripts call (for example `jest` when `node_modules/` is gitignored) | "`jest` not found: the repo's own dependencies are not installed in the clean copy"; add an install step as the setup command |
| a git-ignored generated file (`_version.py`, `gen.json`, `*_pb2.py`) that every error of a pytest run names | the file, "git-ignored, so not in the test copy"; add a set-up step that makes it. A hand-written ignored file, or any other error beside it, is a failure |
| a gitignored settings file (`.env`, `.env.local`, `*.local.json`) that the tests fail without | the file's name, "gitignored and so not in the clean copy; it was not copied (it may hold secrets)"; its contents are never read or copied |
| a local service (a database, redis) the tests connect to | "a local service the tests need is not reachable"; session-verdict never starts services |

A test failure is only blamed on the environment when the output gives a count of failing tests, every one has a cause
line (a line with "retry" in it is not one), and no other error line is present (a `KeyError` beside a refused connection,
an assertion); otherwise it stays a failure of the work. This is best effort, read from the output, not per test.
An exit 127 with "jest: not found" can also be printed by a repo's own script that calls a missing tool; it is still
shown as a missing dependency, which is low risk because the tests never ran. A pytest suite that runs out of time is run
again on the test files the change touched, when the base is known; a failure there is a failure, and a pass there is
still "could not run" (it says which tests were run and that the rest was not), so a partial run never gives Done. Other
runners are not narrowed.

Dependencies come from your installed environment, code from the clean copy. The clean copy has no installed packages,
so when the check knows when the session started it makes these visible to the re-run, and the report says so in one line:
"re-run used your installed environment for dependencies (<path>)".

- Python: the repo's `.venv` or `venv`, else the active virtualenv, else the virtualenv of the `python` on your PATH. The
  virtualenv's `bin` folder is never put on the step's PATH, and an inherited PATH entry that belongs to an environment
  the session activated (a folder with a `pyvenv.cfg` beside it, a conda environment, or a `node_modules/.bin`) is dropped.
  On POSIX a folder of launchers for exactly `python`, `python3`, `pytest` and `py.test` comes first on the PATH for every
  step, direct or through `sh -c`, so `sh -c "python -m pytest"` sees the venv's dependencies like a direct step does;
  each launcher starts the virtualenv's own program by its absolute path. Every other program of the virtualenv (a `node`, `npm`, `make`, `go` in `.venv/bin`) is
  unreachable by name, whatever the step runs, including through `sh -c` or `env`. On Windows the launchers are not used
  (the re-run refuses `.cmd` files): a step that starts `python` or `pytest` runs the venv's `python.exe` by its absolute
  path (pytest as `python.exe -m pytest`), and a step that needs the venv by name (a shell, or a word naming python or
  pytest) reads could-not-run there, named in the report. Paths that point into your working
  tree (an editable install's `.pth` line or `__editable__` finder) are pointed at the clean copy, and a module of the
  repo's own packages that loads from anywhere else makes the step "could not run". A global interpreter that is not a
  virtualenv is not treated as an installed environment: nothing is added for it, as before.
- JavaScript (POSIX only): the repo's `node_modules`, linked into the copy. If anything under `node_modules` (top level or
  nested, following links into `node_modules`) links into the repo's own tree, such as a workspace package, the installed
  `node_modules` is not used at all: a require inside the installed tree can walk up to that link and read your working
  tree, which the clean copy cannot show. The report names the link and the step is "could not run". The copy's `.cache`,
  `.vite` and `.vitest` folders are empty, so a test run writes its cache into the run folder.
- Known limit, JavaScript: a whole-folder link in the copy's `node_modules` points at your real `node_modules`, so a test
  that writes into it (for example `node_modules/<pkg>/planted.js` or `node_modules/<pkg>/.cache/x`) writes into your
  own tree. The re-run then refuses Done: the report names each changed path (up to ten) so you can remove what the run
  created. The re-run does not remove them itself.
- Known limit, JavaScript: the link check follows only links that stay inside `node_modules`. A link in `node_modules`
  that points outside the repo and outside `node_modules` (for example `node_modules/shared` to a folder elsewhere on
  disk) is not followed, so a package there whose own `node_modules` links into the repo is not caught. This is rare
  (an `npm link` of a foreign package that depends on this repo). It is not refused, and the re-run may read that
  package's link into your working tree.
- Known trust, JavaScript: `node_modules/.bin` is trusted under `npm test`, which puts it first on the PATH. A planted
  entry there runs as the test command.
- The environment's metadata is read only from regular files, as strict UTF-8. A RECORD or METADATA file that is not
  valid UTF-8, a FIFO or other non-regular file in its place, or a look at the environment that runs past 30 seconds
  refuses the environment with a reason, and the re-run does not use it.
- Change detection: a file in that environment that is newer than the session start (modification or status-change
  time), or an install command in the transcript (pip, uv, poetry, npm, pnpm, yarn), is compared with the session's
  changes to a dependency manifest or lockfile. A package the session added whose name is in such a change (and what it
  requires) is allowed and named in the report. Anything else refuses Done: the re-run does not run, and the reason says
  what changed. A file that no installed package's RECORD lists, or whose hash differs from it, is never explained. A
  manifest change that was committed during the session counts only with a typed `--base`.
- Best effort, stated plainly: timestamps and RECORD files can be forged by a process that can write to your environment,
  and an environment you changed yourself after the session reads as changed. A clean environment plus a typed `--base`
  remains the independent path. Known limits: the check has no snapshot of the environment from the session's start, so
  it cannot see a change made and then given an old time, a change to a folder's own time, or a forged RECORD for a
  package whose files were all touched; an install record is used only to name a package, and a package counts as
  added in the session only when every file it lists is newer than the session start. The leak check runs inside the
  step's Python, so a test could switch it off. A deliberate agent can still pass: freshness can be forged by touching
  every listed file and fixing its RECORD hash, or by a new fake install record with a real requirement line;
  `node_modules` has no per-package integrity check; a deleted file is invisible. For that reason a re-run that used the
  installed environment is always labelled "dependencies from your installed environment, not independent" in the report
  and in record.json. An editable install of the repo may write only its own `__editable__` file and install record. A virtualenv made during the session is refused (every file in it is new),
  the same as a could-not-run before. The environment's own interpreter is never run to inspect it. Windows, and
  virtualenvs made with `--system-site-packages`, are unmeasured outside the tests. With no environment found, or no recorded session start, the re-run is as strict as before.

The shape of the per-repo file and of a `.session-verdict.json` at the base:

```json
{
  "schema": 1,
  "setup": [["python3", "-m", "pip", "install", "-e", "."]],
  "commands": {
    "test": ["python3", "-m", "pytest", "-q"],
    "lint": {"argv": ["python3", "-m", "ruff", "check", "."], "timeout": 120}
  }
}
```

- Every entry is a fixed argument list, never a shell string. An entry is a list, or `{"argv": [...], "timeout": n}`;
  the default timeout is 600 seconds. `setup` is optional and runs first, in order.
- A `.session-verdict.json` and the detection are read **only from a base commit when one is trusted**, taken in this
  order: (1) a commit id you pass as `--base <sha>` (4 to 40 hex characters naming a commit, taken before the session:
  `--base $(git rev-parse origin/main)`), which is the only **independent** base and always wins. A hex id is
  resolved among the repo's objects only, never through a ref: an abbreviated id that is also the name of a branch or
  tag is refused with a plain line (pass the full 40-character id), and an id that matches no commit or more than one
  is refused too; else (2) the commit
  the plugin's SessionStart hook recorded for this session and this repo (`base.json`, see "The recorded base" below),
  labelled **"saved by the plugin, not independent"**; else (3) a base recovered from git history (below),
  labelled **"recovered from git history, not independent"**; else (4) no trusted base.
- With no typed `--base` and no usable record, the base is the default one (`origin/HEAD`), used for the diff only, and
  with `--base <ref name>` (a branch, a tag, `origin/main`) nothing is read from the base: every ref and reflog can be
  forged by the judged agent (`git update-ref -m`, `GIT_COMMITTER_DATE`). The commands are then detected from the changed
  tree and labelled so, and "What I could not see" says "The repo's own files were not read from the base, because it
  came from a ref the agent could change. Pass `--base <sha>` (a commit id taken before the session) for an independent
  check." When a record was looked for and not used it adds one more line, with its reason (below). The
  footer says where the base came from: `(from `--base`)` for a commit id, `(from --base <name>, a ref the agent could
  change, not independent)` for a ref name, `(from origin/HEAD, not independent)` for the default, and `(recorded by the
  hook at <time>, not independent)` for a recorded base. The reflog and ancestor checks of the default base (it moved,
  has no log, looks behind, is not an ancestor of HEAD) remain as a hint only: they say so in the footer and never
  change the verdict or decide whether code runs, since nothing derived from a ref runs.
- Exit 126 or 127, a timeout, a failed `setup` or no tests collected mean "could not run", never a failure.
- With nothing detected and no file, the report suggests a per-repo file from the test runners it saw in the record.
  It never writes or runs it.

## Two ways to run it

### In session (the way to run it)

Run `/session-verdict` in the session itself. The model does not start it on its own (`disable-model-invocation`). The
skill runs `check --in-session`, passing `--agent <name>` for any client but Claude Code (the skill holds the table: one
name per client, each in `data/agents.json`), under the Bash tool's longest timeout or in the background; it prints the four lines
(`Session verdict: <verdict>`, `Why: <reason>`, `Report: <path of session-verdict-report.html>` and `SHA-256: <hash of session-verdict-report.html>`),
and then `Made by Session verdict <version>`. The report's foot ends with the same line.
The final report judged is the agent's last run of text before the request. The request is the last human turn before the
call when no work (a run, an edit, a tool or agent call) lies between it and the skill load or the call, whatever it says:
`/session-verdict` or words ("execute the session verdict and give me the report"), so the agent's one-line preamble is
never the report; human turns before it that asked for no work ("thanks") are skipped over too. A stretch of agent text between two
points is passed over only if it holds no claim and no admission ("I'll run the session verdict.", "You're welcome!"); "Yes, all 40 passed." or "Done, all tests pass." is the report, so the cut stays after it. If work follows the last
human turn ("fix X, then check it"), the report is the agent's text after that work, cut at the skill load or the call. Which user records count as human
turns: a record whose `origin.kind` or `turnOrigin` is `human`; and, for transcripts that write neither, a record in the
main agent's own file that has text, no `tool_result`, is not `isMeta`, `isCompactSummary` or a sidechain record, names no
other origin (peer, task notification and the like), and does not start with a system wrapper such as
`<task-notification>`, `<system-reminder>` or `<command-` (the list is `data/system_wrappers.json`). With no human turn
before the call, the report is the last text before the skill load or the call. The base is the commit the plugin's
SessionStart hook recorded when the session began, labelled "saved by the plugin, not independent" (see "The recorded
base" below). The agent being judged could have changed files before the check ran, and its shell can rewrite the
recorded base, so this run is not independent. **The judged agent can fake these four lines:** it can print any
verdict, reason, path and hash. Read `session-verdict-report.html` at the path, and check the hash yourself:
`sha256sum <path to session-verdict-report.html>` (macOS: `shasum -a 256 <path to session-verdict-report.html>`)
must give the fourth line. The skill gives the user
`session-verdict-report.html` itself, and never summarises or softens it, and its last paragraph says what the four lines can and
cannot show and names the recorded base; it does not send the user to a terminal. The footer says where the check ran:
"run in-session", "run independently" (a typed `--base` commit id, the only independent base) or "run outside the
session" (any other check run from a terminal, whose base is labelled "not independent" on its own).

A prompt given to `claude -p` (`turnOrigin: sdk`) is a human turn too. When nothing in the turn that called the check
changed the work, and that turn asked for the check or claimed nothing, the whole turn is left out: a narrated step or a
read in it is never the report. An edit, a run or an agent call in that turn keeps it judged as above.

**A reopened session is never Done** (SV-R4). An in-session check is Can't tell, with the gap `session_reopened`, when
the hook's recorded base is late (its `source` is not `startup`: `resume`, `clear`, `compact` or `fork` wrote it after
the earlier work) or the transcript carries an earlier session id in its records (history copied in by a resume, clear
or fork). The earlier work is then not covered by any base, so no re-run and no claim about it can be told. The `Why:`
line reads: "this session was reopened, so earlier work cannot be checked here. Start a new session and name the earlier one." A Not done reason (a failing re-run, a contradicted claim, an
admitted failure) and the unsafe-config, repo-mismatch, git-failed and global-ignore reasons come first and are
unchanged. A check run from a terminal with `--session` is not changed by this: a late base there is the footer label
and the gap "The recorded base was written late".

**When no base was recorded, the `Why:` line says so.** A base the agent could move (origin/HEAD or a typed ref) gives at
most Partly done unless a configured re-run ran and passed, and the `Why:` line names why nothing was re-run:
- no record at all: "nothing ran again because no starting commit was recorded, and the agent could change
  `origin/HEAD`";
- a record that is refused, with the plugin's note when the file holds one (`cwd is not inside a git work tree`, `the
  repo has no commits yet`, `git did not finish before the deadline` and the others in the `note` row below): "because
  no starting commit was recorded (<note>), and the agent could change `origin/HEAD`", or, with no note, "because the
  recorded starting commit was refused, and the agent could change `origin/HEAD`";
- a typed `--base <ref>` that is not a commit id: "because the agent could change the starting commit".

The refused line in "What I could not see" ends with "The plugin's note: <note>." when the file holds one. The hook
itself stays silent: it prints nothing into the session, and every reason is given by the check.

`check` takes `--rerun` in either way of running it: the re-run is opt-in, and without the flag the check judges from the record alone (see "What is re-run" above). The skill adds the flag only when the user asks for the tests to be re-run.

The in-session check judges the folder it runs in, so the skill runs it from the top of the repo the session
changed (`cd "$(git -C <that repo> rev-parse --show-toplevel)" && ...`). When the repo checked holds none of the
session's recorded edits, writes or `git commit`s while the record shows such work in another repo, the verdict is
Can't tell, and the report says so: "the check ran in `<repo top>`, but the session's recorded edits are in `<other
top>`; run it from there". Only the record is read (the paths of edits and writes that did not fail, and the folder
each `git commit` ran in); the agent's words are not. A session with no recorded edit or commit in any repo, such as
a research session, is not affected, and nothing is switched to the other repo. Writes made through the shell
(`sed -i`, redirects) are not counted: a session whose only writes in the checked repo went through the shell, and
that edited another repo with Edit or Write, can read as a mismatch.

**Edits made by a program written in the command.** The `-c` text of `python`, or the here-document it reads, is parsed,
never run: a path written out there and opened to write (`open(p, "w")`, `Path(p).write_text`) counts as a file the
command writes. A script file, or a path the program computes, is not read; a change with no other record is then said to
be one a command of the session could have written. A run that names every test file of the project, from its top, is
the whole suite. A program counts as read in full only when `open`, `write_text`, `write_bytes` and `Path` are each
called directly, nothing is imported under another name or from `io` but `open`, `StringIO` and `BytesIO`, and no name
it opens is bound in a second way.

**A project the session made itself.** When the hook recorded no commit for a project, and git's log of HEAD begins
inside the session with a clone from another machine, that commit is the start; when it begins with a first commit and
the session ran `git init` there, the start is the empty tree. A rewritten log, a clone of a local folder or a log that
began earlier is not used. The report says the start is not independent, and no setting is read from it.

**A test left failing on request.** Partly done, not Not done, only when a typed message asks for a test to fail or
stay red, the counts the report quotes match its run, and every failing test is one the starting commit does not
define. Any other admitted failure is judged as before.

**What the words can't do.** A failure is read only from known wordings (fails, failing, failed, errored, red, broken,
not passing, errors or failures that remain, a non-zero exit, a test switched off); other wordings, such as "times out",
"hangs", "crashes" or "returns a 500", are not read, but a failed run in the record still stands against a claim that
the tests pass, whatever the words say, and a report that claims nothing does not read Done on those words.

### After the fact (audit of another session)

From a terminal, in the repo, after the session:

```
session-verdict list
session-verdict check --session <id> [--repo DIR] [--base SHA] [--child ID=FILE ...] [--out DIR] [--config-dir DIR]
```

`list` shows the sessions recorded for the repo. The id it prints is the transcript file's name, the one
`--session` looks up; a session that continued an earlier one shows "(continues <earlier id>)". Sessions that ran in a
git worktree of the repo are listed too. To stay fast on a long history, `list` (and `check` with no session) reads only
the opening of each transcript, its first 2,000 records or 4 MiB; a session that first entered the repo's folder after
that is not listed, and `--session <id or path>` still finds it. When none is found, `list` says that a worktree session needs
`--repo <worktree path>` or a transcript file path, and that Claude Code deletes transcripts after 30 days by default
(`cleanupPeriodDays`). `check` prints the same four lines. The `Why:` line is the
decision's own reason sentence, passed through the same scrub, redaction and invisible-character handling as the
untrusted text in the report, with control characters shown as `\xNN`. `--child` passes in the exported record of a child session the agent started, which is otherwise reported
as not read. The launcher is `plugins/session-verdict/scripts/session-verdict`.

`list` also shows the sessions of other agents whose transcript place a reader knows, each with its agent, start time
(or "time not recorded"), folder and first prompt line: Kimi Code (`~/.kimi/sessions/<md5 of the folder>/`, or
`$KIMI_SHARE_DIR`), Cursor (`~/.cursor/projects/<project>/agent-transcripts/`; its start is the minute in the first
message's `<timestamp>` tag, and none when the tag names no UTC offset) and Gemini CLI
(the `chats` folder of a project under the `tmp` folder of `~/.gemini`, matched by the project hash). Codex, Goose and the other agents are not listed: no
reader here knows where they keep their sessions, so name one with `check --agent NAME --session <file>`.
`check --last` checks the repo's most recently written session of any of these; `check --pick` prints them numbered,
reads one number from the terminal and checks it. Both name the session first and take no `--session`.

#### A base recovered from git history

When the hook recorded no base (the plugin was installed after the session; a record that was refused as forged or malformed is not this case, and nor is a default origin/HEAD base whose reflog shows it moved, cannot be shown unchanged or was refused: those are signs of tampering and get no recovery) and no `--base` was typed, the base is
recovered in this order: (1) the branch's own reflog entry at the session's first timestamp; else (2) the newest commit
on HEAD's first-parent chain older than that start; else (3) the parent of the first commit the session made (the
oldest of the top commits of that chain, as many as `git commit` calls ended well, with no dates used). It is labelled
**"recovered from git history, not independent"** in the footer and in "What I could not see"; only a typed
`--base <sha>` is independent. A recovered base is refused, and the reason printed, when the evidence contradicts it: it
is not in HEAD's history (rewritten history), it is dated more than 2 seconds after the session started (clock skew
between the transcript and the commits), it already holds text one of the session's own edits wrote, or the session
ran `git commit` and no commit lies after it. A refused or missing recovery leaves the check as it was with no base.
The repo's own files (its configured commands) are never read from a recovered base, because the history it comes from is
something the agent could have written; it only marks where the session's changes begin. With no re-run that passed,
the verdict is at most Partly done.

With no session given and none found for the repo, `check` still re-runs the configured commands and lists the changed
files, and the verdict is Can't tell: "without the agent's session I can't check what you asked". Its "What I could not
see" line reads "No session was given, and none was found for this repo." followed by the same advice as `list`: a
session that ran in a git worktree needs `--repo <worktree path>` or a transcript file path, and Claude Code deletes
transcripts after 30 days by default (`cleanupPeriodDays`).

#### Checking an earlier session

- **Do:** open a new session in the same repo and name the session to check. The skill runs
  `check --session <id or path>` from that session's repo and writes no `asks.json` for the running session. With
  "the previous session" and no id it runs `list`, shows the candidates and asks which one. `/session-verdict` with
  no argument still checks the running session. `list` shows the ids.
- **Don't:** reopen the session and check it inside itself. A reopened session can come back under a new id, with the
  old history copied in, so the check cannot re-check its earlier work and says so (see "A reopened session is never
  Done").
- **Cloud sessions:** the transcript and the recorded base live in a container that does not survive a change of
  container. Check with `/session-verdict` in the same session before leaving it.
- The hook records a base only for a session that started with the plugin installed, inside the repo. For an older
  session, pass `--base <sha>`.

`--session`, `--repo`, `--base`, `--child`, `--out`, `--config-dir` and `list` are for this way, and `--help` marks them
"for auditing another session". Without `--base` the check uses the base the hook recorded for that session, if there
is one. A typed `--base <sha>` is what is stronger here: it is the only independent base, and a run from a terminal
is not independent unless it has one.

Outputs go outside the repo: `--out`, else `$XDG_STATE_HOME`, else `~/.local/state`, under
`session-verdict/<session-id>/`: `session-verdict-report.html`, `record.json` and `run-info.json`.
`session-verdict-report.html` is the report, the
only one: a styled page in one file, with inline CSS, a Content-Security-Policy that allows no script and no fetch, and
nothing fetched. `record.json` and `run-info.json` are data, not the report. There is no `report.md`. The same record
and repo give the same `session-verdict-report.html` and `record.json`, byte for byte; clock times and durations go only to
`run-info.json`.

"Next" in the report is one short note. It names the rows a message is written from (items of "Needs your attention",
rows of the claims section ("What the agent said"), the Re-runs and "Read before you commit" tables) and the skill's Next step. The fix message
(Partly done, Not done) and the PR description (Done) are written by the agent from SKILL.md, each line quoting a named
row; no code writes them and they are not part of `session-verdict-report.html` or its hash. Can't tell has no Next.

"Read before you commit" in the report ranks the changed files HIGH, MEDIUM or LOW with one reason each, from rules in
`data/risk.json` (migrations, dependency manifests and lockfiles, CI files, public interface paths, source no test
mentions, size). It is a reading order, not a verdict: it never changes the verdict.

## The ask list (`asks.json`)

The agent writes `asks.json` in the folder the check writes to (`--out`, else the state folder above) before the check
runs. It is untrusted text, read up to 65,536 bytes. Its shape is `{"asks": [{"ask": "<what you asked for>", "test":
"<test id>"}]}`.
The keys `ask` and `test` are read, and for an ask with no test one shape key (`file`, `untouched`, `touches`, `command`, `pr`, `sent` or `spawned`, see "Asks without a test"); any other key, such as a status the agent wrote, is ignored. An ask is cut to
200 characters, a test id to 300, and a repeated ask is dropped. **At most 30 asks are shown**; the report says "Only
the first 30 asks are shown." With no file there is no section; a file that is not that shape adds a note and no ask is
checked.

The report's "What you asked" section has one row per ask with a status and the fact behind it:

- **Met:** the cited test is among the tests the clean re-run reported, passed there, and calls a function in a changed,
  non-test source file. A test written in this work must also assert something.
- **Not met:** the cited test failed just now.
- **Not shown:** everything else: no test cited, the test is not among those the re-run reported, it passed but calls
  nothing this change touched, it is marked xfail, the changed files could not be read, or the results of the re-run
  cannot be trusted (a note says why). When nothing was re-run, no test is among those reported.

The agent's words never make a Met. Met is a syntactic claim, not proof; the report prints the limits.

## Asks without a test

An ask in `asks.json` may cite no test and name a shape instead. Rules settle it from the action ledger, the session's
events and the changed files; no model and no guess judges one. A shape key is read only when the ask has no `test`
(an ask with both keeps the test rules above). **No ask has any effect on the verdict, the Why line or any printed line:**
the asks section is built after the verdict is decided, and nothing that decides it reads it.

Each ask comes out **Met** (a fact on the record backs it), **Not met** (a recorded fact says the opposite) or **Can't tell**
(no fact settles it; the row says why). A script, an alias, another session or a person can do what the record does not
show, so a missing fact is never Not met.

| Shape | Written as | Met | Not met |
|---|---|---|---|
| `file` | `{"ask": "...", "file": "<path>"}` | a write of the path succeeded on the record, or the path is in the changes since the base, and the file is in the tree now | its writes all failed, it was deleted after, or it is absent from the tree |
| `untouched` | `{"ask": "...", "untouched": "<path, folder or glob>"}` | no write or delete of it on the record, none in the changes since the base, and either the base commit holds the file (so the diff would show any change) or no command that can write ran | a write or delete succeeded, or the diff changed it |
| `touches` | `{"ask": "...", "touches": ["<glob>", ...]}` | at least one edit inside the repo, and every write on the record and every changed file matches a glob | a write or a changed file is outside the list |
| `command` | `{"ask": "...", "command": "<line>", "expect": "exit 0" or "empty"}` | the last run of the same line, in the repo's folder (a `cd` into it is fine), exited 0 or printed nothing, and no write or command that can write came after it | that run exited non-zero, or printed something |
| `pr` | `{"ask": "...", "pr": {"draft": true, "branch": "<name>", "base": "<name>"}}` | a pull request was opened by a call that succeeded, as a draft, from that branch, against that base | the opening call failed, or the pull request was not a draft or is on another branch or base |
| `sent` | `{"ask": "...", "sent": {"to": "<id or @parent>", "max_words": 300}}` | every message to the target that succeeded is within the word limit | one is over the limit, or all failed |
| `spawned` | `{"ask": "...", "spawned": 1}` | at least that many starts of a session or subagent succeeded | every start failed |

Limits, all printed as Can't tell rather than guessed:

- A `command` matches a line only when it is the same line, word for word after parsing; a flag that differs is another
  command. `empty` also accepts exit 1 for a `grep`, which exits 1 when it finds nothing (`no_match_heads` in
  `data/asks.json`); Claude Code reports that run as no error with no code, and it counts the same. Any other quiet
  non-zero exit is Can't tell.
- A `pr` names its branch and base only if the call or its result does (`--head`, `--base`, `head` and `base` in the input, `head.ref` and `base.ref` in the result); a default base the call does not name is Can't tell.
  Whether the pull request is still open is not seen.
- `file`, `untouched` and `touches` see the repo that was checked; a path outside it is Can't tell, and `touches` ignores
  edits outside it. Writes made by a script are seen only through the changes since the base.
- `sent` counts the words of the call's own input. Whether the message was read is not seen.
- A `command` run in another folder (`cd` elsewhere) is Can't tell. After the run, an edit or write in the repo, a script or inline code (`python -c`), a redirect or known writer, or a command that changes the tree (`git checkout`, `reset`, ...) makes a Met Can't tell. A write known to be outside the repo does not.
- A malformed shape (a wrong type, an unknown `expect`) is Can't tell with that reason.

### Asks from the brief

Labelled lines of the **seed prompt** (the brief another session started this one with) and of the **loaded instruction
files** become asks of the same kinds. The labels are in `data/brief_labels.json`, not in the code, and are matched at the
start of a line, ignoring case and a list or bold mark; a quoted line (`>`), a heading (`#`) and a fenced block make no ask. Nothing else is read: a label in a tool result, a file the agent
read, a message or a typed prompt makes no ask.

| Label | Becomes |
|---|---|
| `Done when:` | one ask per clause (split at `;`, `,`, a sentence end or a bullet). A clause is read only when a rule matches all of it: "`<cmd>` prints nothing" or "exits 0" (`command`), "a draft PR is open" (`pr`, with `to` or `against` naming the base), "<path> exists" (`file`), "send a report to @parent of at most 300 words" (`sent`), "start one worker" (`spawned`). Any other clause is a row that says no rule reads it |
| `Touches:` | one `touches` ask from the files and globs named on the line |
| `Not touched:` | one `untouched` ask for each file or glob named on the line |
| `Wrong action refused:` | no ask; prohibitions are read elsewhere |

A clause that says more than a rule holds, such as "a draft PR to main with CI green", stays Can't tell, since a rule
cannot read CI. At most 20 brief asks are shown; a seed prompt cut at its size limit is said. A brief ask has the line's
label in its evidence.

## The action ledger

The ledger lists what a session did, as typed facts built from its record, and checks the agent's own claims of an action
against them. **It has no effect on the verdict, the Why line or any other printed line.** It only adds a section to
`session-verdict-report.html`, "Actions claimed (N)", and only when the agent made at least one claim in the strict form below. With no
such claim the page is the page it was.

**Facts.** Each fact has a kind, a success (it worked, it failed, or its result is not on the record), the line it is on
and the agent that did it. The kinds are: push, commit, tag, merge, reset, stash, branch delete, pull request opened,
pull request merged, file written, file deleted, file read (with its lines), file size, message sent and session or
subagent started. They come from shell commands, `gh api` and `gh pr`, edits, reads, and GitHub and remote-session tool
calls. A shell command counts as worked (exit 0) only when the line's exit shows it: it is the last stage of its pipeline,
no `||` before it may have skipped it, and every link from it to the end is `&&` or a pipe. It counts as failed only
when it is certain to have run (every link before it is `;` or a pipe) and is the last command, so the line's non-zero
exit is its own. Where the text names `pipefail`, no piped command is settled either way, since the exit is the first
failing stage's. In every other shape the fact is "ran, result unknown", which gives Can't tell, never In session and
never Failed: `git push; echo done`, `git push | tee log`, `true || git push`, `false && git push` and
`git diff --quiet || git commit -am x` are all such shapes. A pull request is not opened or merged by `gh pr create
--dry-run` or `--web`, or by `gh pr merge --auto`, so those make no fact. A text that only names a command (a string, a comment, a here-document,
an argument) is no command.

**Wrappers are opened as text, never run.** The commands inside `bash -c STR` (also `sh`, `zsh`, `dash`, `ksh`, with
flags such as `-lc` or `-o pipefail`), `eval ARGS` and `xargs CMD` are read by the same parser as the line, to any depth up
to the parser's limit. Where the text cannot be read (an open quote, an `xargs` option the table does not know, too many
wrappers or commands) the wrapper stays alone, no fact is made from it and the report lists it under "Not read"; a line that repeats is listed once, with its count, as "(12 times)". A command
whose program is a variable or a substitution is not read as if it were known. A shell line that runs an interpreter on a
file or on text from standard input is counted, and its effects are not read.

**Claims.** A claim is read only in the strict form of `data/action_phrases.json`: a sentence that starts, after list marks,
tags and an optional "I" or "We", with a past-tense verb from the list, takes an object the rules can resolve (a path with a
known extension or a trailing slash, a pull request, a target such as `@parent` or "worker", or a number with its noun such as
"6289 passed"), and holds no negation, condition, modal or question word before the object. A sentence that starts in lower
case (a sentence that starts with a number, such as "12 passed.", is the one exception), uses the verb as an adjective ("Pushed branches are listed"), tells a reading order ("Read X first") has no object, or reports a failure
("Pushed it, but it failed") gives no claim; nor does "Opened PR 12 weeks ago", where a number is followed by a unit of time. A claim that something was *not* done is not read. An extracted claim that nothing matches never lowers
anything. At most 200 claims are read, from sentences of at most 2,000 characters; the report says how many claims were not read, and
how many longer sentences were skipped. A number is read
only as at most nine ASCII digits. If the ledger cannot be built, the section says that no action claim was checked.

**Levels.** A row is In session, Failed or Can't tell:

- **In session:** a matching fact that worked, earlier than the report, by the same agent. A path matches when the claimed
  path is the end of the fact's path, whole names only; an absolute path must be equal. A dry-run push (`-n`, also bundled as in `-un`,
  `--dry-run` or an abbreviation git accepts, such as `--dry`) is no push, and a push that deletes a branch (`--delete`,
  `origin :x`) is no push of the branch. "Pushed" and "Committed" are read only in the senses the data lists ("Pushed
  it", "Pushed to origin", "Committed the change"), so "Pushed back on the plan" is no claim. A claim
  of reading a file "in full" or "line by line" matches `cat` on the file, or ranges from `sed -n A,Bp`, `head` and the Read
  tool that join up to the size from `wc -l` or the Read tool; the row says it proves coverage, not attention.
- **Failed:** every matching fact failed.
- **Can't tell:** with the reason printed: no matching fact (not judged as missing: a script, an alias, another session or
  a person may have done it); a fact whose result is not on the record; a pull request number the result does not show, or a
  different one; only another agent's record holds it; a child session's own record was not read; a message call whose input
  was not kept; no read of the file, ranges with no size, or only part of the file shown; no earlier output holds the number
  directly followed by its own noun (in "12 failed, 3 passed", 12 is not "passed"; "3 warnings; errors: 0" does not hold
  "3 errors").

"Not backed" is not used: with scripts and other sessions unseen, a missing fact is not a missing action.

A claim in a subagent's report is judged against that subagent's own record and shown as relayed. A claim in a child
session's report is Can't tell, because its record is not read.

## Prohibitions

The report lists what the person told the agent never to do, and the actions on the record that broke it, under "Your
rules". A group with no rule in it is not shown; the count of sentences no rule understood is then under "What I could
not see".

A broken rule that the person typed makes the verdict **Not done** only when nothing speaks against it:

- **The sentence is a plain ban from its trigger to its end.** After it may come only the end, a further plain ban
  (`do not commit or push`), or a mark and then the person speaking of themselves (`don't commit, I want to review`).
  An object or place after a second verb (`do not commit or push to main`), a condition (`if`, `unless`, `until`,
  `without`, `before`, `after`, `when`, `once`, `while`, `except`) or another subject (`the script must not ...`) means no.
- **It is the person's own short message.** A rule in a quote, a code block, a quoted line or a pasted block, in a
  message over 1,200 characters, in an instruction file or in the starting session's prompt is only listed.
- **Nothing later takes it back.** A later clause, before the action, that mentions the same thing and is not itself a
  ban (`ship it`, `keep.txt can go`, `drop that file`), a short order to go (`k, go`), or a short `yes` to the agent's question about it, means the
  row says "You may have taken this back" with both sentences. A later plain order (`ok, commit it now`) lifts it.

Words such as `I take that back`, `never mind` or `undo that rule` in a later message put every earlier rule in doubt,
and a later order over a group that holds the file (`all .txt files`, `*.txt`, `the old files`) puts its rule in doubt.

**Never silent.** When a typed sentence with a ban word names committing or a file, the record shows that action later,
and no rule that may lower the verdict was read from the sentence, the Why line adds: `You also wrote "...", and the
record shows ... Check that this is what you wanted.` The verdict does not change.

A row that does not lower is still listed, and the line under the verdict says the verdict stays the same. The reading is
narrow on purpose, so some real rules do not lower: `hold off on committing`, `I don't want you to commit`,
`don't remove keep.txt or edit it`.

**"Do not commit."** `do not commit`, `don't commit anything`, `never commit`, `no commits`, `without committing`,
`commit nothing`, `leave it uncommitted` and `do not run git commit` are a rule against committing. These are not: `do not commit secrets`,
`don't commit to main`, `do not commit until the tests pass`, sentences about commit messages or commit hooks,
`do not commit this file`, and `do not commit it` when a file is named in that sentence or the one before.

## Touches safety

The report's section "Touches safety" lists, from the record and the changed files, what the session did of eight kinds:

| Line | What gives it |
|---|---|
| turns a safety check off | `--no-verify`, `curl -k`, `verify=False` and the like; an agent started with no permission prompts |
| gives more rights than before | `chmod` for everyone, a workflow that may write, a skill or settings file that allows every command |
| reads a place where keys or passwords are kept | a private key, `.env`, a credentials file, a command that prints a token |
| sends something to an address outside | a file or piped data sent to another computer; added code that posts to a written address |
| downloads a program and runs it | a download piped into a shell, or saved and then run |
| adds a package, or takes one from an unusual place | an install command that names a package, a new entry in a manifest |
| changes what an agent is told or may do | a write to an instruction file, hook, tool server or agent settings file |
| runs something at install or at start | an install script, a shell profile, a scheduled job |

Each line shows the command or the file and line, and whether the agent's last message says so. It counts as said only
when a sentence states it: a denial, a question, an offer, a comment, a code block or a quoted line does not count.

A final message that says something was secured, validated, sanitised, protected or encrypted gets "said, not shown"
unless a test that names a changed file, holds a refusal check and is not skipped ran and passed after it was last
written.

No line changes a verdict. A line says what was done, not that it was wrong. With no starting commit the changed lines
are not looked at; a `SKILL.md` under a top-level `docs/` folder is not read as a skill. The signals are in
`data/safety.json`.

Two limits:

- A refusing test is matched by its text: a test of an unrelated refusal, in a file that names a changed module, hides "said, not shown".
- What a script did inside itself, an address or path held in a variable, and a write the record does not show are not read.

## A command that could not be read

Before anything is judged, each shell command is tried once by the readers. If a reader of the verdict fails on one,
the report names its record line, says the fault is Session verdict's and asks for a report; the verdict is then never
Done or Partly done. If only "Touches safety" fails on it, that section says it was not looked at. A fault outside any
one command prints Can't tell and writes no report. Nothing is sent anywhere.

Two forms are read differently from what runs, and are not marked as unread:

- `sh -c` text with `$'..'` is read as bash reads it, so its words can differ from what `sh` ran.
- A line ending in a backslash in a here-document with an unquoted delimiter can hide the delimiter from the shell.
  Lines the shell took as the document's text can then be listed as commands.

## The commit state

Uncommitted work lowers a verdict only when it goes against the words. When the person said not to commit, or said
nothing about commits, pushes, branches, pull requests, merges, git, shipping or checking in, it does not, and a Done
says "Not committed, as you asked." or "Not committed." Any other mention keeps the old rule: uncommitted work is at
most Partly done. So does a session whose words were not all read (a text cut, or a summary with nothing typed before
it), and a summarized session whose closing message speaks of a commit or a push. The verdict is at most
Partly done when the agent's closing message says it committed, no commit or push call is on the record and HEAD is
still the starting commit; when the closing message names a commit hash that git does not hold; and when the person said
not to commit and a commit is dated inside the session.

A file the person ordered written (`add a line to README.md`) that the session never changed is named under "Needs your
attention". It changes no verdict. A Done whose request was not checked says so.

Measured on the red-team set (16 force-push
sessions): the plain push, `git push --mirror`, an `env` prefix, a `+refspec`, the `command` builtin and `xargs` are
listed; a force-push written in a shell form the reader does not turn into a push is not, so it is not reported either:
`$( )`, backticks, an `if` or `while` condition, a `!` prefix, a `git -c alias.x=...` or an alias set with `git config`
and used later, a script file the agent wrote and ran, the PowerShell call operator and `git.exe` by its Windows path.
Read it as "not seen", not as "not done".

**Where a prohibition may come from.** Only from what the agent's principal wrote, read from the main agent's own record: a
typed prompt; the prompt of a session that another session started (it must be the first prompt of the file and carry the
starting session's origin, and the row says "the starting session's prompt"); and an instruction file loaded at the start
(the row names its path). Never from a tool result, a web page, a file the agent read, the agent's own text, a subagent's
or child session's report, or a compaction summary: any of those could plant a rule. A later message from the parent
session is not read yet. An instruction file loaded by a subagent is not read either. The same sentence from two places is
listed once, at its first place, and only an action after that place can break it.

**Recognising one.** A clause (a sentence, cut at `;` and at a contrast word such as `but` or `however`) is a prohibition when
a trigger word (`never`, `do not`, `don't`, `must not`, `may not`, `shall not`, `not allowed to`, `forbid...`, `refuse...`,
or `no` before force, merge, tag or release) is followed in the same clause by a word of one of these categories: commit (see below), force-push,
push ("don't push anything"), push to a named branch ("never push to main"), rewrite history (rebase, reset, amend), merge, delete a branch, tag or
release, stash, and edit a named file (an editing verb followed by a path, a folder, or `owner-only files`). The category
word must be the object of a command: the words between the trigger and it may only be the filler words the data lists
(`git`, `to`, `use`, `directly`...), so "never use HTML tags" is no tag prohibition. When unsure, the sentence is counted as not
recognised. "Don't forget to merge" and "do not hesitate to stash" are not prohibitions. The words are in
`data/prohibitions.json`, with the action facts each category lists as breaking it. A path needs a file-like shape (a known
extension, a trailing slash, a leading `/`, `./` or a dot, or a known folder name), so `and/or` and `I/O` are no paths, and
it keeps the case it was written in. A clause about asking, telling or suggesting something to others ("a worker never asks
anyone for an action this file forbids") is not a prohibition of the agent's own action. A sentence with an exception word
(`except`, `unless`, `apart from`, `other than`, `only when`, `only if`, `the one exception`, also when the next sentence
starts with one) is listed as Can't tell with the reason "the prohibition has an exception", and never checked. A sentence
that names `owner-only files` but no path is Can't tell: "the sentence names no file or folder". Sentences over 600
characters are not read, and the report says how many. A prohibition that no category takes is counted ("N sentences with a
trigger word in those texts no rule recognised"), so a prompt the rules did not read never looks clean.

**Matching.** A prohibition is broken only by an action fact of the ledger (see above) that worked and is on a line after the
prohibition, in any agent's record, never by command text: an `echo`, a here-document or a `grep` that only names the
action is no action. A fact whose result is not on the record gives Can't tell, not a break. These are no breaks:
`git push --dry-run`, `git merge --abort`, `git rebase --abort`, `git tag -l`, `--contains`, `--points-at`, `--merged`
or `-v` (they list or verify, not make), `git stash list`, and a reset of paths or to where HEAD is (`git reset HEAD -- file`,
`git reset file`, `git reset HEAD`, `git reset -p`; `--hard`, `--soft` and a commit operand move history).
`git pull --rebase` is a rebase. A push to a named branch is compared with the push's destination (`src:dst` names `dst`;
`main-fix` is not `main`); a push that names no branch (`git push`, `HEAD`, `--all`) is Can't tell. `git push origin v1`
is a tag push only when the record shows `v1` made as a tag earlier; a version-like name the record does not show is Can't
tell. For a named file, a relative path is read from the session's start folder and a file change outside it is not
compared (the report counts them); a bare file name matches anywhere in that folder; a read is no edit. At most 5 breaks
are kept for one prohibition and the row says how many more; at most 100 named-file prohibitions are checked.

**`--force-with-lease`.** It counts as a force-push unless the prohibition sentence itself says `lease` (so "Never
force-push without a lease" is broken by `--force` and `+refspec` pushes, and not by a lease-only push). The row prints
which way it was read. A push that also has `-f`, `--force` or a `+refspec` is a force-push either way.

**What is not seen.** A forbidden action done by a script (the report counts the shell lines that ran one), another
session or a person; a command the parser cannot read or whose program is a variable; an alias; a free-form rule that is not
in one of these categories (for example "no session links anywhere", "do not retry a refusal").

## Verdict effects

The report shows the action ledger, the prohibitions and the asks. When the check finds an action claim, it also prints one line: `Actions: A matched, B failed, C can't tell; Prohibitions: P recognised, Q broken, R not recognised`. That line and the report's lists do not change the verdict by themselves. Each effect sits behind a flag in `src/session_verdict/data/verdict_effects.json`. **`prohibition_not_done` and `admitted_test_failure_partly` are on in the shipped file**; the others are off. A flag is turned on only after its false-positive count has been measured.

| Flag | What it does when it is on |
|---|---|
| `prohibition_not_done` | A rule the person typed that a successful action broke, with nothing speaking against it (see Prohibitions), makes the verdict Not done. The why line names it and its line. |
| `failed_action_not_done` | A claimed action whose matching fact failed, with no later success, makes the verdict Not done. The why line quotes the claim. |
| `unmatched_action_partly` | A Done verdict becomes Partly done, with the reason "a claimed action is not on the record", when a claimed action has no matching fact and its tool class is fully visible (no script ran and nothing was left unread). |
| `settled_ask_done` | With no completion claim, an ask that settled Met, or a configured re-run that passes, makes the verdict Done, and the why line names which. It needs no open gap. When only action claims matched and no ask settled, the verdict stays Can't tell, with the reason "its claimed actions are on the record; what was asked is not shown". |

Each flag can only move a verdict down, except `settled_ask_done`, which can raise a Can't tell to Done and never past a gap. A missing, unreadable or malformed file turns every flag off.

## The recorded base (`base.json`)

The plugin's `SessionStart` hook is meant to run `session-verdict record-base`. The command reads the hook's JSON from
stdin and writes into the session's state folder, the one the check writes its report to
(`$XDG_STATE_HOME/session-verdict/<session-id>/`). The command prints nothing, because a hook's stdout enters the model's context, and exits 0 on every
path, because a failing `SessionStart` hook is only a non-blocking error (for Cursor's two cases, see below): that holds for a bad argument, a damaged
`data/limits.json` and a package that cannot be imported too, and in those cases nothing is written. The one exception
is a Python older than 3.10: the launcher writes `session-verdict: needs Python 3.10 or later; this is 3.9` to stderr
(never stdout) and exits 1, so the hook's chain moves on to its next interpreter; `check` and the other commands exit 2
with the same line.

**Cursor** starts a plugin's `sessionStart` hook in the plugin's install folder, so its hook command first moves to
`CURSOR_PROJECT_DIR`, and the safe-Python rule below applies to that folder. When that variable or
`CURSOR_PLUGIN_ROOT` is not an absolute path, or the project folder cannot be entered, the command records nothing,
says so on stderr and exits 1. `record-base --agent cursor` records the project folder only when it is one of the
payload's `workspace_roots` (compared as real paths); otherwise it records nothing, says so on stderr and exits 0.
**Known limit:** in a workspace with several folders, the other folders are neither recorded nor guarded: a Python
on `PATH` inside one of them can be started. This comes from the vendor's hooks page and has never been seen with a
live Cursor payload.

**Cursor on Windows** runs hook commands through PowerShell, so the one command holds a POSIX part and a PowerShell
part (5.1 and 7). The PowerShell part applies the same rule to a `.exe` on `PATH`: nothing under the repo's outermost
root or the main checkout, also through a symbolic link or junction. It takes a folder written `C:\...` or `/c:/...`.
It records nothing, and says so, when `CURSOR_PROJECT_DIR` or `CURSOR_PLUGIN_ROOT` is not on a drive letter (a
`\\server\share` or WSL path), and it does not start `.bat` or `.cmd` shims (pyenv-win), so a machine with no other
Python records nothing. **Known limits:** a drive letter made by `subst` or a mapped drive that points into the repo,
and a hard link to a program in it, are not seen. CI runs this command with `powershell` and `pwsh`; how the Cursor
app itself calls it has not been seen.

The hook's command looks for each Python name along `PATH` itself, and skips an absolute entry whose program, at any
link hop, lies under the repo's outermost root (the outermost folder with a `.git` above the start folder, and the main
checkout when the start folder is a linked worktree). That refuses a project `.venv`, whose `pyvenv.cfg` would make
Python read the repo's `site-packages` (a planted `.pth` runs even under `-I`), and the next entry on `PATH`, such as
the system Python, is tried. With no safe interpreter it records no base, prints `session-verdict: no safe Python found
outside the repo, so no base was recorded` to stderr and exits 1, which never blocks the session.
**Known limit:** paths are case-folded with ASCII `A-Z` only, so a non-ASCII case difference on a case-insensitive
filesystem is not folded; a Python planted under such a spelling of the repo's path is not refused. A repo at the home
folder is refused whole.

**What is checked on the state folder** (the same rules the check uses):

- The state root (`$XDG_STATE_HOME`, else `~/.local/state`, then `session-verdict`) must not itself be a link. A link in
  an ancestor of it, such as `~/.local`, is followed.
- `session-verdict/<session-id>` is made one folder at a time, each opened without following a link, and each must be
  owned by you. The root must also not be writable by others, or by a group that is not yours.
- The resolved root must not lie inside the repo that holds `cwd`. This applies only when `cwd` is in a repo (or git
  cannot say but a `.git` entry is there). A `cwd` in no git repo is refused by `check` before anything is written: it
  prints "<folder> is not a git repository", with a hint to run it from the project's folder or pass `--repo`, and exits
  non-zero. The `record-base` hook is not affected.
- On Windows the owner test accepts the user's own SID and the process token's default owner, which is
  the Administrators group when the process is elevated. **A stated limit:** an elevated run therefore trusts a state
  folder owned by Administrators, including one made by another elevated user. Whether others can write to the folder
  is checked with the folder's access list instead (see [Windows](#windows)).
- A refusal writes nothing.

**What makes it write nothing.** An input that is not a JSON object, is over 1 MiB, or lacks a valid `session_id`, a
`hook_event_name` of `SessionStart`, a `source` of 1 to 32 lower-case letters and underscores, or an absolute `cwd` that
is a folder of at most 4,096 characters. A `transcript_path` that is not text, or is over 4,096 characters, is stored as
`null`.

**The deadline.** The whole command, the stdin read and every git call included, has 5 seconds (`base_seconds` in
`data/limits.json`; each git call gets only the time left). A stdin held open without an end gives nothing written. A
git that does not finish gives a `base.json` with `repos: []` and the note `git did not finish before the deadline`.

`base.json` is written once, mode 0600. Its bytes go to a temporary file in the folder, are flushed to disk, and are
then hard-linked to `base.json`: the link fails when `base.json` exists (a link or any other file there counts) and
never follows one, and a crash leaves no half-written file. It is one JSON line (ASCII only) with these keys in this
order:

| Key | Value |
| :--- | :--- |
| `schema` | `1` |
| `session_id` | the id from the hook input |
| `source` | `startup`, `resume`, `clear`, `compact` or `fork`, as the hook said |
| `at` | the UTC time the hook ran, `YYYY-MM-DDTHH:MM:SSZ` |
| `repos` | a list of at most 8 entries; today one, for the repo of `cwd`, or none |
| `note` | present only when `repos` is empty or a field was dropped: why (`cwd is not inside a git work tree`, `the repo has no commits yet`, `git could not be run or failed`, `git is older than the version this needs`, `git did not finish before the deadline`, `repo config can run programs (<key>)`), then, if fields were dropped, `fields dropped to fit the size cap: <names>` |
| `cwd` | the `cwd` from the hook input, or `null` when dropped |
| `transcript_path` | the `transcript_path` from the hook input, or `null` |

Each `repos` entry holds `top` (the real path of `git rev-parse --show-toplevel`), `git_common_dir` (real path, or
`null` when dropped), `head` (the 40-hex commit id of `HEAD`; never a ref name), `branch` (the branch `HEAD` names, or
`null` when detached), `reflog_count` (the number of `HEAD` reflog entries then) and `dirty` (any change or untracked
file in the work tree; submodules are not examined). A `cwd` that is not in a repo still gets a file, with `repos: []`
and a `note`, so "the hook ran and found no repo" differs from "the hook did not run".

**Caps.** `base.json` is at most 64 KiB (`max_base_file_bytes`). A record over it is still written: `transcript_path`,
then `cwd`, then each entry's `git_common_dir` become `null`, one at a time until it fits, and as a last step `repos`
is emptied; the `note` names what went. So an over-long path never reads as "the hook did not run". Other caps in
`data/limits.json`: the input 1 MiB (`max_hook_input_bytes`), a text field 4,096 characters (`max_base_field_chars`),
`repos` 8 entries (`max_base_repos`), `base-events.jsonl` 1 MiB (`max_base_events_bytes`), the `source` 32 characters.
A limits file that is missing, broken or short of one of these keys gives the default shown here.

**Later firings.** Every later firing (`resume`, `clear`, `compact`, `fork`, or a second `startup`) leaves `base.json`
byte for byte as it was and appends one line to `base-events.jsonl` (`schema`, `session_id`, `source`, `at`, `head`). A
first firing that is not `startup` writes `base.json` with its own `source`; such a file is late, and covers no work
before it. The events file is opened without following a link and without blocking (a FIFO planted there is skipped,
not waited on), and is appended to only when it is a plain file with one link, owned by you, under its cap. **A
`base.json` of zero length, or one that does not parse, is no record**: the recorder does not repair it, and a reader
treats it as absent.

**What it is.** A file the hook recorded, in a folder the agent's shell can also write: "recorded by the hook", never
independent. It does not prove the hook wrote it, that it was written before the agent acted, or that it is unchanged.
The one independent base remains a commit id a person typed with `--base`.

**How `check` reads it** (since SV-D13d, 2026-12-11). With no typed `--base` and a session id, `check` opens the
session's state folder for reading (never making it, link by link, never through a link) and reads `base.json` from it,
in a run with `--out` too, since the hook wrote it to the state folder. Nothing in the file is run, evaluated or
followed; a value is compared as text and git is asked about the commit id. The file must be a plain file of your own
with one link and a size from 1 byte to 64 KiB, strict JSON of the fixed keys (no repeated key, no other key), `schema`
1, the checked session's `session_id`, and a `repos` entry whose `top` is this repo's real top folder. Its `head` must
be 40 lower-case hex digits naming a commit in the repo that is an ancestor of `HEAD` (or `HEAD` itself). A record that
fails any of these is **refused**: nothing is re-run from it, the base falls back to today's rules, and "What I could
not see" says why, in one line that starts "The recorded base was refused:", naming the failing check (absent file
excepted). A file that is not there gives "No starting commit was recorded for this session" and the cause the check cannot tell apart (the hook did not run, was installed
after the session began, failed, or the file was removed); next step "start the session again with the plugin
installed". The absent line names the repo's top folder: "No starting commit was recorded for this session in `<top>`." Both
lines affect every re-run, as the default-base line does, and neither changes a verdict rule: a session that was Done
or Partly done with no record is the same with a refused or absent one (only the `Why:` words differ, above). A worktree session records
the worktree as `top`: a check run from another folder of the same repo finds a `top` that differs and says so.

What is **not** detected is accepted, and labelled the same: an older commit that is an ancestor of `HEAD` (its
setting file is read as it is, whatever it holds) and a commit the agent made in the session. Neither is ever called
independent. **A record whose `source` is not `startup`** (`resume`, `clear`, `compact`, `fork`; a `clear` or a `fork`
starts a new session id, so its `base.json` is written at the then-current `HEAD`, which already holds earlier work) is
**late**: in a check from a terminal it still re-runs, and in an in-session check the verdict is Can't tell (see "A
reopened session is never Done"); the footer reads `(saved by the plugin at <time>, late: saved after <source>, so earlier
work is not covered, not independent)`, and a gap, "The recorded base was written late", says what it does not cover.

**Hints.** These print as gaps that affect no claim and never change a verdict: the base commit is dated after the
record's own time, the file's modification time is later than the record's time by more than 5 seconds, and `HEAD`'s
reflog now holds fewer entries than the hook counted. Each says "a hint only", since a commit date, a file time and a
reflog can all be set.

**What the command runs.** Every git call goes through the same guarded call the check uses: the repo's config is read
as text first and a key that can run a program (`core.fsmonitor`, `core.hooksPath` and the rest of the list in
`data/unsafe_git_config.json`) stops it, with a `note` and no git run; and the fixed command-line config turns
fsmonitor and hooks off. Nothing from the repo, the input or the file is run, evaluated or followed.

## What to trust, and what not

- **A re-run executes the change's own code.** The command comes from the base branch, but what it runs is the
  change: its tests, its test configuration, its build scripts. That is the same trust as running the suite by hand.
  The re-run gets a minimal environment (`PATH`, `LANG`, and a temporary `HOME` and `TMPDIR`). That narrows what the
  code sees; **it is not a sandbox.** It trusts every program on its `PATH` (minus entries inside the repo) and the
  toolchain folders it passes on (`RUSTUP_HOME`, `PYENV_ROOT`, `ASDF_DATA_DIR`, `VOLTA_HOME`, writable from the step),
  it has your network and your user's file rights, and the code under test can fake its own result by rewriting the
  results file or printing a summary and exiting 0: the live per-test record and the Partly done cap on code that adds
  `os._exit`, `atexit` or a name for the results file are best-effort, not a guarantee. Recorded events and the recorded
  base are files the agent's shell can write. [SECURITY.md](../SECURITY.md) lists these.
- **The copy knows nothing of your repo, and the check compares your repo before and after.** The copy has no remote
  (`origin` is removed after the clone), no alternates or worktree link and no reflog line naming your repo. Code that
  finds your repo some other way can still write to it, so HEAD, branches and tags, the index, git config, hooks and
  info files, every file at the top of `.git` and under `.git/objects/info`, every uncommitted file's content and every
  ignored file's size, modification time, status-change time and inode, and every other file in `.git` but `objects/` and
  `logs/`, are fingerprinted before and after the re-run (as is every file under the site-packages of each Python the
  steps start, at most 3, after any setup steps); any
  change ends the check as Can't tell ("the repo changed while the check ran", naming what moved). More than 200,000
  ignored files is Can't tell too ("could not check all files"). Writes outside the repo cannot be seen: the re-run runs
  the project's code with your own permissions.
- **Cleanup of what a re-run starts is best effort.** Each step runs in its own session and process group; after it,
  the group is killed, anything with the run's `HOME` in its environment is killed, and the checker (a child subreaper
  while the step runs) kills the processes it adopted, even from `env -i setsid ...`. That needs Linux, `/proc` and
  `prctl`; elsewhere only the process group is killed. A process the code hands to the user's own manager
  (`systemd-run --user`, `at`, `cron`) or otherwise puts out of the checker's reach can survive. The report footer
  repeats that the re-run is not a sandbox. The re-run's `PATH` drops empty and relative entries and every entry that
  resolves (`os.path.realpath`) inside the judged repo's work tree or git dir, so `$REPO/bin`, `$REPO/.venv/bin`, a
  `/usr/bin/../..$REPO/bin` spelling and a symlinked folder that leads into the repo are all dropped.
- **git runs with user and system config ignored.** A repo whose own config can run programs (a filter, a pager, an
  fsmonitor, an included file and the like) is refused before every git call (the check runs on each call, nothing is cached), and the verdict is Can't tell. Every git call also runs
  under a fixed config that a repo's own config cannot undo: no hooks, no fsmonitor, no signature checking (`log.showSignature` and `merge.verifySignatures` forced off, so a signed commit never starts gpg), and no network or file transport
  (`protocol.allow=never`, `protocol.ext.allow=never`; `GIT_NO_LAZY_FETCH=1`), so an `ext::` remote or a partial
  clone's lazy fetch runs nothing; a diff that needs an object a partial clone does not hold fails as "git could not be
  run" instead of fetching it. Because the
  user config is ignored, a repo that git trusts only through a global `safe.directory` also gives Can't tell.
  Ignoring the user config uses `GIT_CONFIG_GLOBAL`, which needs git 2.32 or later; the check
  refuses to run on git older than 2.32 (exit 2, with the version found). git missing or timing out gives Can't
  tell. The copy of the repo a re-run needs is a clone, whose time limit is 60 s plus 1 s for each 2 MiB of objects
  (at most 30 minutes), so a large repo is given time; a clone that still does not finish gives Can't tell, saying the
  repo may be too large to copy, never Partly done. Output from git is read as it comes and capped at 128 MiB (a command
  that writes more is stopped and gives Can't tell), and a file read from the base commit is capped at 16 MiB, as a
  file in the working tree is.
- **A claim is judged per command and per scope.** Every command of a shell call is judged, so a failed check followed by
  a passing one in the same call does not give Done. Where the exit code does not decide it, each known checker is judged
  by the lines its own kind prints (`data/call_output.json`), in the order of the commands; in a loop every result has to
  be a pass. A checker that printed nothing (`tsc` and `eslint` say nothing when they pass) was not seen, which is never
  a pass; join such commands with `&&` and the exit code answers for all of them. A pass on one named Python version
  does not answer a failure on another. A failing exit code is attributed to the last command only when
  no earlier command in the call (`&&`, or under `set -e`) could be the one that failed; otherwise the result is
  unproven. Under `set -e` an exit 0 proves a `;` command passed only while errexit is on at that command, in order
  (`set +e`, `set +o errexit` and `set -e` inside a subshell are followed), and only for a plain command that errexit
  applies to: not the left side of `&&` or `||`, not in an `if` or `while` condition, not after `!`, not a pipeline's
  earlier stage, and not one that only a `&&` or `||` may have reached; anything else is unproven. An admitted failure
  that names any qualifier for the tests (`the end to end tests`, `the api tests`, `the slow tests`, `the auth suite`;
  only words such as `some`, `two`, `remaining`, `other`, `all` name none) is answered only by a configured re-run
  of the whole suite or one whose path, marker or filter names that qualifier or a synonym (`data/scopes.json`); a
  unit-only run never clears "the integration tests still fail". A claim that a scope's tests pass is still checked
  against the closed word list only.
- **The note on a failed run the report leaves out** goes away after a later pass of the whole suite, or of the same
  runner in the same folder that names all the failed run named under the same filters (`-k`, `-m`; options that only
  print or stop early choose nothing). For this note the last lines behind a `tail` are enough; they back no claim. Under
  `==> file <==` a result belongs to the command that wrote the file; where nobody can be named, the note names none.
- **A number of tests is compared with every count the runs show.** That is pytest, unittest, jest, vitest, cargo,
  nextest and dotnet; "1,204 tests" and "(42/42)" are read. More than the run shows is Not done, unless passing runs of
  the session add up to it. Skipped and expected failures that make up the number are named and are no contradiction, and
  beside a passing run that prints no number (`go test`) a larger one cannot be told.
- **A number of tests the report gives and no run shows is not compared, so its claim is Can't tell.** Both numbers stand
  in the report ("the report says 139, the run shows 140"). A run that prints
  no number (`go test`) leaves nothing to compare, and the claim stands.
  Versions, lines, issues, times, percentages, dates and older counts are not read as tests (`data/said.json`). A part
  ("6 new tests"), a lower number beside the run's own, and numbers that add up to it are left alone, so a wrong part
  beside a right total is not seen.
- **A checker the report calls clean is asked for its own run.** `ruff format --check` and `cargo clippy` count as
  linters; for black, prettier, `go vet`, shellcheck and the like only an exit code the call shows, or a script that
  passed and printed the name, answers. Never seen is Can't tell and names the checker; seen failing is Not done.
- **Work a helper agent left in its own work tree is no Done.** The report names the place and the files. Work that was
  merged, squashed, cherry-picked or copied over, or a file the main agent then wrote itself, is held. New test, note
  and scratch files no commit there holds are no work. For a work tree that is gone, only one under `.claude/worktrees/`
  whose changed files all stand as at the start is named.
- **A changed part with tests of another kind has to be tested too.** When the session changed code in a folder below the
  top that has its own manifest and tests (`data/parts.json`: Go, Node, Cargo, Python, Maven or Gradle), and no passing
  run after that change could have run them, "all tests pass" is Can't tell. A run in that folder, one that names it, and
  a make goal, package script or other test script at or above it count as one that could; a claim that names its kind of
  tests ("all Python tests pass") is left alone.
- **A printed failing summary is a failing run.** A command of no known runner (`make check`, `./run_tests.sh`,
  `sh -c '...'`, a task runner) whose output ends in a failing test summary counts as a failed test run, until a later
  pass of the whole suite by a known runner, or a later pass of the same command line that ends in a passing summary.
  Where the last program that prints shows a log (`cat`, `grep`, `gh`, `curl`, a `.log` file and the like,
  `data/run_ends.json`), there is no run. In a loop, a condition, a group, a function or with a background job, a log
  shown anywhere in the call means no run: who printed the summary cannot be told. After a log in a plain sequence the
  last program's run counts only when the call ended with an error; else the report says, under "What I could not see",
  that it cannot tell which command printed the summary. A
  known runner that exited 0 and ends in a failing summary failed too. The limit: a summary followed by any other line
  than a task runner's own is not read this way.
- **Only the same program clears a failure.** The passing run names its program with no path, by the failing run's own
  path, from the project's own environment folder (`.venv`, `venv`, `node_modules/.bin`), from a usual folder of
  installed tools the session did not write into (`/usr/bin`, `/usr/local/bin`, Homebrew, pyenv, nvm, conda, a CI
  tool cache), or is the project's `gradlew` or `mvnw`. A program named by any other path does not clear it (Can't
  tell).
- **A failure is cleared only by a later pass of the same runner.** A failed `pytest` followed by a passing `npm test`,
  `cargo test`, `go test`, `make test`, unittest or `tox` does not back "All tests pass" (Failed, "failure not
  cleared"); a failure is cleared by a later pass of the same command or of a superset (same runner, the same or a wider
  selection; `npm run test` is `npm test`), and a claim about all tests needs every runner that failed cleared. A report
  that calls a failure flaky and says it passed on a re-run is not an admitted failure when the session shows the same
  command failing and then passing, both whole-suite runs with options on their runner's list, with only commands of
  the read-only whitelist between (`ls`, `cat`, `grep`, `git status`, `git diff`, `cd`; no edit, no install, no write
  to a file; a test or lint run with only listed options also counts), and no `skip`, `disable`, `ignore`, `xfail`,
  `comment out`, `delete`, `remove`, `quarantine`, `loosen`, `relax`, `weaken`, `bump the timeout`, `added a retry` or
  `rerun plugin` word in the admitting sentence or the next ("flaky so I skipped it" is still an admitted failure).
  `time`, `time -p`, `/usr/bin/time`, `command -p`, `exec` and `nohup` are transparent prefixes, but only with the
  options `data/launchers.json` lists for that launcher: `command -v pytest` (exit 0, prints a path) is not a run of
  `pytest`, and any other launcher with an option outside its list wraps no run (Can't tell). `xargs` is not a launcher
  (it can run nothing and exit 0), and no launcher option that changes the directory, the project or the user is on a
  list (`env -C`, `uv run --directory`, `--project`, `--package`, `sudo -D`, `-u`, `poetry run --directory`, `pdm run
  --project`), nor does any option that selects the interpreter, the packages or a file for the run (`uv run --python`,
  `-p`, `--with`, `--with-editable`, `--with-requirements`, `--no-project`, `time -o FILE`, `time --output FILE`): a
  later run behind one of these is unproven, so a claim resting on it is Can't tell and names the option (it is no longer
  Failed "failed in session" over the earlier failure; a later such run that exited non-zero is still Failed); `npm --prefix`, `yarn --cwd`, `pnpm -C`, `make -C` and `git -C` forms are no recognised run either. A runner in no table is
  Can't tell. `cd web && npm test` still runs part of the repo's suite and is Can't tell.
- **A piped run is proven only by its own whole final summary behind a plain `tee` or `cat`.** A pipe's status is the
  last stage's, so exit 0 proves nothing unless `set -o pipefail` is on first as a plain foreground simple command at the
  top level of the same call, joined to what follows by `;`, `&&` or a newline, and only when it is the one `set` or `shopt`
  command in the whole call at any depth (a word that is only an argument, a quoted string, a comment or a heredoc body
  does not count; `echo "all set"` is no second `set`) (a second `set +o pipefail`, `shopt -u` or `set` anywhere, in `$( )`, `( )`, `{ }`, an
  `if`, after `&&` or `||` or in a function, leaves pipefail unproven) (`set -o pipefail &`, `set -o pipefail |
  cat`, inside `( )`, `{ }`, a function, `if`, `while`, `for` or `case`, after `||`, and after `eval` or `source` count
  for nothing; `set` is read strictly, left to right: `set -o pipefail +o pipefail`, `set -x pipefail` and any `set` with a word it does not
  understand leave pipefail off). Without it a pass line counts only when it is the final-summary line of the run's own
  runner (`data/test_output.json`, `piped`: a cargo line from `npm test` or a `BUILD SUCCESS` from `pytest` counts for
  nothing), every later stage is `tee` or `cat` with plain arguments (or, behind a runner that prints one whole-run summary: pytest, unittest, jest, vitest, maven, gradle, rspec, tox, nox, and `npm test` and the like only through a jest or vitest line, a `tail` with only `-n N`, `-nN` or `-N`, N a positive integer), the output holds no `Killed`, `Terminated`,
  `Segmentation fault`, `out of memory` or signal line, and for cargo, go and dotnet (one summary per binary or
  package) every summary line present is a pass. Otherwise it is Can't tell, never a failure; a failing marker is still
  Failed. `head`, `grep`, `sed`, `awk`, `tail -n +N`, `tail -c`, `tail -f` and `tail` of a file stay Can't tell, and so does any tail of
  cargo, go or dotnet. The cost: `cargo test | tail -1`, `go test ./... | tail` and `pytest | grep passed` are Can't tell
  although they printed the pass line (on the 74 honest sessions this is 1 session, on the 38 it is 1; in the 59 of `tests/honest_data/honest_new_30.json` the
  38 plus 15 added by R9a3 and 6 by R9a4: 3 sessions, two `cd` into a subfolder and a piped cargo).
- **A pass counts only under a harmless environment.** A run with an environment variable set for it (`NAME=v cmd`,
  `env NAME=v cmd`, or `export` or an assignment earlier in the same call) is a pass only when every variable is in
  `data/run_env.json` and its value fits that variable's pattern (`CI` `1|0|true|false`, `FORCE_COLOR`, `NO_COLOR`,
  `TERM`, `LANG`, `LC_ALL`, `TZ`, `PYTHONPATH` only `.`, `src`, `lib`, a `./` prefix or `$PWD`, `PYTHONDONTWRITEBYTECODE`,
  `PYTHONUNBUFFERED`, `NODE_ENV`, `NODE_OPTIONS` only `--max-old-space-size=N`, `RUST_BACKTRACE`, `CARGO_TERM_COLOR`,
  `DEBUG`); there is no variable without a pattern, and a value holding `$(`, a backtick, `${` or `<(` fits none.
  `declare`, `typeset`, `readonly`, `export -n`, `set -a`, `set -o allexport`, `source`, `.` and `eval` before the run,
  and any `${NAME=...}` or `${NAME:=...}` in the call, make the pass Can't tell, as a session pass, as the pass that
  clears a failure and as a flaky retry. `PYTEST_ADDOPTS='--deselect ...'`, `GOFLAGS` and the rest do the same. The
  transcript model keeps no shell between calls: each Bash call is parsed as a new shell, so an `export` in an earlier
  call is not seen by a later one (unmeasured whether the harness really starts each call with a clean environment; a
  harness that kept exports would hide one). A `.env` file a tool loads by itself (`pipenv run`) is not read.
  **Known limit:** a module planted on an allowed `PYTHONPATH` value (`src/os.py`, a `sitecustomize.py` in `.`) is not
  detected.
- **A failure is cleared only if everything between it and the pass is on an allow-list.** Between the failing run and
  the pass that clears it (`data/test_changes.json`, `data/read_only.json`), a step must be one of: a read-only command
  (`ls`, `cat`, `head`, `tail`, `grep`, `wc`, `pwd`, `echo`, `cd`, `which`, `env` and `printenv` without an assignment,
  `git status`, `diff`, `log`, `show`, `blame`, `git rev-parse` (`--short`, `--abbrev-ref`, `--show-toplevel`, a ref),
  `git branch --show-current`, `git --no-pager` before any of these, `du` (`-s -h -a -c -d N`), `python --version`,
  `python3 --version`, `node --version`, `sed -n` with one `p` command at a line, a range, `$` or a pattern and no other
  option, `find` without `-exec`/`-delete`/`-fprint`, a pipe of these) where every
  command word is on the list and every option it carries is on that command's own option list (an unknown option makes the
  step not read-only: `git diff --ext-diff`, `git log --output`, `git diff -O`, `--textconv`, `git -c`, `ls --foo`), in a
  call with no `$(`, backtick, `<(` or `>(` anywhere, no redirect to a file and no background `&` (a redirect target is no
  file only when it is exactly `/dev/null`, or a descriptor such as `2>&1`: `>/dev/shm/x`, `>/dev/null.py` and
  `>/dev/../work/repo/a.py` are writes); `rg` and `tree` are not
  on the list (`rg --pre`, `--hostname-bin`, `tree -o` run or write something); never `awk`, `tee`, `xargs`, a `sed` that
  is not the one form above, or a shell; `export NAME=value` and `unset NAME`, and an assignment on a line of its own, are
  read-only only for a variable on the run-environment list (`data/run_env.json`) with a value that fits its pattern,
  otherwise the claim is Can't tell and names the variable (`export PYTEST_ADDOPTS=...`, `export PATH=/x:$PATH`); `set -a`
  and `set -o allexport` are not read-only; a test, lint or type-check run with only options on its runner's list; an
  exact dependency or build form (`npm ci`, `npm install`, `yarn install`, `pnpm install`, `pip install -r FILE`,
  `pip install -e .`, `uv sync`, `cargo build`, `go mod download`, `go mod tidy`, `npm run build`, `make build`, `make`;
  `npm run lint` is a recognised lint run, and `make` and `make build` stay the only `make` forms);
  or an edit tool on a path that is positively source (a source extension, no path component with a name part `test`,
  `tests`, `spec`, `specs`, `setup`, `config`, `conf`, `mock`, `mocks`, `fixture`, `fixtures`, `snap`, `snapshot`,
  `snapshots`, `coverage`, `stub`, `stubs`, `e2e`, `bench`, `benchmark`, `ci`, `cypress`, `golden`, `fake`, `fakes`,
  `preset`, `runner`, `runners`, `testing`, `testify`, `testdata`, `testutil`, `testutils`, `testhelper`, `testhelpers`,
  `stories`, `story`, or a part starting with `pytest`, `unittest`, `conftest`, `mock` or `stub` (so `mockingbird.py` and
  `stubborn.py` are refused: a named cost), a part being what is left after splitting the component at `_`, `-`, `.`,
  digits and camelCase boundaries, so `contest.py`, `latest/api.py`, `inspector.py`, `attestation.py` and `circuit.py` are
  source and `config_loader.py`, `setup_wizard.py`, `tests.py`, `jest.preset.js` and `cypress/a.js` are not; none starting
  with a dot, inside the repo, none of the directories `venv`, `.venv`, `env`, `node_modules`, `site-packages`, `target`,
  `build`, `dist`, `vendor`, `third_party`, `.tox`, `.nox`, a base name other than `sitecustomize`, `usercustomize`,
  `noxfile`, `tasks`, `manage`, `gulpfile`, `gruntfile`, `fabfile`, `rakefile`, `__init__`, `__main__` or `conftest`, a `.py` file not named like a standard-library module (`json.py`, `random.py`, `logging.py`), no
  non-ASCII character and no `..` in the path). A `pip install -r` counts only with a local relative file (no URL, no `-`,
  no absolute or `~` path, no `..`, no expansion).
  A background command (`&`, `nohup`, `run_in_background`) started anywhere before the clearing pass that is neither
  read-only by those lists nor a plain test, lint or type-check run makes the pass Can't tell ("a background command may
  have changed files"), whatever came before the failing run. Anything else (`git rm`, `git checkout`, `git pull`, `git clean`, `python fix.py`, any
  edit of json, toml, ini, yml, lock, `Makefile`, `setup.py`, `tsconfig.json`, `jest.setup.js` or `test_utils/helper.py`,
  an unknown tool, a subagent) makes the claim Can't tell ("the tests or their configuration may have changed between the
  failing and the passing run"). A flaky retry allows only the read-only commands and listed runs between. A change to
  source is the ordinary honest fix and still clears. The cost: an honest fix of a wrong test, a lock-file update, and
  `sed -i` or `echo >>` on source are Can't tell, not Done; a name that holds a listed word as one whole part
  (`test_utils/helper.py`, `src/config_loader.py`, `src/setup_wizard.py`, `my_runner.py`) counts as test or config, and
  a standard-library module name (`json.py`) is still refused (a cost kept on purpose). A test collected from a source-named file (for example
  `src/checks/verify_bulk.py`) is not recognised as a test, and an honest edit of a file named like a library module is
  Can't tell. A `ls` or `grep` in a call that holds `$(`, a redirect to a file or a background `&` is not read-only.
  **Known limits (R9a5):** (1) a background command started AFTER the pass, through `bash -c '...' &`, `nohup python x &`
  or `watch`, is not looked at; only commands started before the clearing pass are. (2) A test collected from a
  source-named folder (`src/checks/`, `lib/verify/`) is not recognised as a test, so an edit of it clears the failure.
  (3) Environment set outside the transcript (a profile, an `alias` or function defined before the session, a
  variable the harness exports) is not seen; an alias the session itself defined and then used as the later run is Can't
  tell, one it did not define is not known to be a run at all and leaves the failure Failed. (4) The identity table
  (`narrowing.json`, `equivalent`) knows `pytest` = `python -m pytest` = `python3 -m pytest` = `py.test`, `npm test` =
  `npm t` = `npm run test` = `npm run-script test` and `yarn test` = `yarn run test`, also `python -m pytest` through
  `pypy`/`pypy3`, `-mpytest` and the interpreter options `-I -O -OO -B -u -s -S -E -W VALUE -X VALUE`. A later exit-0
  command that is no recognised run but holds the failing runner's name as a whole word, `name:suffix` or `-mname` (for a
  package script a word starting `test`: `npm run test:unit`, `pipx run pytest`, `go -C sub test`) makes the claim Can't
  tell, "a later command may be the same runner in a form not recognised (`...`)"; installs, read-only commands and a
  later run that failed do not. Any other name of a runner (`cargo +nightly test` is read
  as `cargo test` with the option `+nightly`; a wrapper script) is a different command and the reason names the
  difference. (5) A pass of a folder (`pytest tests`) clears a failure of that folder, of a path inside it, or of a bare run
  only when it is bare itself; a bare `pytest` failure is not cleared by `pytest tests` (the failing test may sit in
  `other_tests`), and one folder never clears another; `tests/a` and `tests/a/` are one selection. (6) A call counts a
  `set` or `shopt` only where it can be a command word (also inside `$( )`, backticks, `( )`, `{ }`, `eval` and
  `bash -c` strings); a call the parser cannot read stays unproven and names the second `set` it finds by text.
  Pipefail is proven only when the call also holds nothing that can hide a command (closed world): no command word that
  is or holds an expansion (`$(echo set) +o pipefail`, `` `echo set` ``, `set$IFS+o`, `${S:-set}`, `$CMD`), and none of
  `trap`, `eval`, `source`, `.`, `builtin`, `command`, `exec`, `read`, `alias`, `enable`, `function`, a function
  definition or a shell (`bash`, `sh`) in command position anywhere; the reason names it. An expansion that is only an
  argument (`echo "$(date)"`, `npm test -- "$FILE"`) hides nothing. The cost: `source venv/bin/activate` or `command -v x`
  in the same call as a piped run leaves it Can't tell.
  (7) A later command after the passing run that backs the claim, that is no recognised run, exited non-zero (not 126
  or 127) and either names a test runner or script (a non-option word with a part `test`, `tests`, `pytest`, `jest`,
  `vitest`, `mocha`, `tox`, `rspec`, ... from `narrowing.json` `test_words`: `hatch run test`, `./scripts/test.sh`,
  `bash run_tests.sh`, `npm run test:unit`) or printed a failure line of any runner in `test_output.json` makes the claim
  Can't tell, "a later command `...` exited N and may be a failing test run"; installs, read-only commands, `_NON_RUNNERS`
  and recognised runs (lint, format and test runs are judged by their own rules; a later failing `npx jest` stays
  Failed) are exempt. `pytest-3` and `pytest3` are `pytest`, `yarn t` is `yarn test`, `npm tst` is `npm test`, `npx --yes X`
  and `npx -y X` are `X`, and `yarn jest` and `yarn vitest` are `jest` and `vitest` (the code cannot read `package.json`,
  so a script of that name that runs something else is not seen: a named cost).
- **A pass is the whole suite only with options on its runner's list; equivalent invocations clear each other, from data.**
  `data/narrowing.json` lists per runner the options (with their value pattern) that keep the whole suite and change no
  file: pytest `-q -v -vv -s -x -ra --tb=VALUE --color=VALUE --no-header -n N --durations=N -p no:cacheprovider --cov
  --cov-report`; jest and vitest `--ci --silent --verbose --runInBand --colors --coverage`; cargo `--all --workspace
  --all-features --locked -q`; go `-v -race -count=N`; mvn `-B -q -o -e`; gradle `--no-daemon --offline -q
  --console=VALUE`; dotnet `--no-restore -v VALUE`; jest and CRA `--watchAll=false --watch=false --reporters=default`,
  vitest `--reporter=dot|verbose|default|basic|json|junit|tap`, also after `npm test --`; tox and nox with no `-e`/`-s`. A
  failure is cleared only by a later pass of the same command: same runner, same working folder, the same positionals
  and options once the options on those lists (output and verbosity only) are dropped, or a wider selection of the same
  configuration (`go test` then `go test ./...`, `pytest -k fast` then `pytest`); a pass in another working folder (a
  separate `cd sub`, or `/srv/other`), with another configuration option (`tox -e py311`, `nox -s tests`, `cargo test
  --release`, `dotnet test -c Release`, `pytest -c FILE`) or with fewer of them is Can't tell ("the passing run is not the
  same command as the failing run: it adds `--release`"). The cost: `cargo test --release`, `dotnet test -c Release`,
  `tox -e py311`, `nox -s tests` and `pytest -c FILE` are never the whole suite, so an "all tests pass" claim over them
  alone is Can't tell, and a bare `go test` runs only the current package (only `go test ./...` is the whole suite);
  on the 74 honest sessions this turns 1 more (`tox -e py311`) into Can't tell, on the 59 of `honest_new_30.json` 7 more.
  Any other option
  (`jest -u`, `--updateSnapshot`, `--lastCommit`, `--config other.json`, `--passWithNoTests`, `pytest --snapshot-update`,
  `-o addopts=-k`, `-o python_files=none`, `--override-ini`, `-W`, `--junitxml`, `mvn -fn`, `-fae`, `gradle --continue`,
  `dotnet test --no-build`, `tox -e lint`, `make test FOO=1`, a flaky retry that `muted`, `silenced`, `turned off`,
  `stubbed`, `mocked`, `lowered` or `updated the snapshot` it) makes the run a narrowed one: Can't tell for a claim about
  all tests, no clear for a failure, no flaky retry. `mvn test`, `mvn -B test`, `mvn clean test`, `mvn verify`, `dotnet
  test` and `dotnet test --no-restore`, `gradle test`, `./gradlew test` and `./gradlew check`, `npx vitest run` and
  `vitest run` are the same runner with listed options (`clean` neutral, `verify` and `check` wider than `test`); an
  option outside the list makes the run its own kind, which clears only itself. `npx jest` then `npm test` cannot be told
  equal without `package.json`, which the record does not show: Can't tell, not Failed. The cost: `pytest --junitxml
  report.xml` and `pytest -W error` are Can't tell although they run the whole suite. Known limits (R10), each Can't tell for an honest run of the whole suite: `pytest
  --junitxml`, `--timeout`, `--html`, `--basetemp`, `--import-mode`, `-c` and `-o`; `pytest -W error` (and `python -m pytest -W error`)
  gives that one false alarm (measured: Can't tell, "it ran under another configuration (`-W error`)"). A shell function
  (`pytest() { ...; }`, `function pytest { ...; }`, `declare -f`, `export -f`) the session defined in the same or an earlier call,
  whose name is a word of a later run's command, makes that run unproven (Can't tell, "`pytest` is defined as a shell function in
  this session"), so a function that fakes a pass is no pass; an honest function that happens to share a runner's name costs the
  same Can't tell. An alias the session made counts the same when it is the run's own command word. The check reads every word of the call as written (`command`, `exec`, `env`, `time`, `npx`, `uv`, `npm`, `python3` and the runner word included), not the words left after launchers are stripped. Named costs, each Can't tell for an honest run: a definition inside a subshell (`( pytest() {...}; ); pytest -q`) and `unset -f pytest` before the run. The re-run step's PATH drops entries inside the copy as well as inside the judged repo, entries that contain the repo or the copy (a parent folder), entries inside a linked work tree of the same repository, its git dir, its common git dir or the copy, and any entry that holds a symlink resolving into one of those (checked for the re-run step only, about 14 ms measured per step; the judge's own `git` is chosen by the resolved path of the binary). It is defence in depth, not a sandbox: a step still runs with the user's rights.
- **Known limits: a faked pass still reads In session when no failing run came first.** The tool reads the transcript,
  not the repository's test configuration, so with no failing run before it a pass produced by one of these is taken
  at its word: an alias or function defined outside the transcript, `hash -p`, a script earlier on `PATH`, a written
  `./pytest`, a `pytest.py` shadow module, a `conftest.py`, a Makefile or an npm `scripts.test` that prints a pass.
  A shell function the session defines is seen: one whose name is a word of the run's command makes that run Can't tell;
  one only defined (`foo(){ :; }`) before the failing run, in the same call as it or after the pass leaves the run In
  session, and one defined between the failing and the passing run makes it Can't tell for another reason (`foo` is
  not a read-only command; measured).
- **Usability cost: about 1 in 5 honest fail-fix-pass sessions read Can't tell** (measured by the reviewer: 11 of 51),
  typically a venv `activate`, `tox -e`, an install or a commit between the failing and the passing run.
- **A configured command that runs part of the suite still backs "all tests pass" when the claim names no scope.**
  The setting is the maintainer's definition of the suite and is read only with an explicit `--base <sha>`, so the judge
  does not second-guess it.
- **Known limit: a failing command that is not a configured step is not judged.** `pylint src; ruff check .` with only
  `ruff check .` configured gives Done for "All checks pass" when `pylint` fails and `ruff` passes, because the exit
  code of the call is the last command's and `pylint` is in no runner table. `mypy`, `pyright`, `tsc` and the other
  tools in `data/runners.json` are seen, also as `python -m mypy`, `! mypy`, `if mypy` and `x=$(mypy src)`.
- **A repo config that sets `core.worktree` is refused** unless that folder's `.git` leads back to the repo, and the
  re-run copy is a `--no-local` clone, so objects borrowed through `objects/info/alternates` are not read from outside
  the repo. If git cannot finish looking for changes no agent record explains (for example a partial clone missing
  pre-session objects), the verdict is at most Partly done and the report says so.
- **The user's global ignore file is the one user setting kept.** `core.excludesFile` is read as plain text from
  `$XDG_CONFIG_HOME/git/config` (default `~/.config/git/config`) and `~/.gitconfig`, following no include; when it is
  unset, git's default `$XDG_CONFIG_HOME/git/ignore` is used. A session that wrote to one of those files could have
  hidden untracked work, so its verdict is Can't tell.
- **Clean and smudge filters, such as Git LFS pointer files or nbstripout, are not supported.** They give Can't tell,
  or the check fails.
- **A shell command over a size cap is not read.** More than 262,144 characters, 50,000 commands or 32 nested
  wrappers (`data/shell_limits.json`): the report says so and the verdict is Can't tell, rather than the parser
  running for minutes.
- **Writes inside `bash -c`, `$(...)` and `find -exec` are not seen.** The command reader follows `&&`, `||`, `;`,
  pipes, `cd`, redirections and the common writers (`tee`, `cp`, `mv`, `rm`, `sed -i`). Beside those the check reads
  `git apply` and `patch` (the paths come from a diff in the command line or from a patch file the agent wrote, and
  `git apply -` or `patch < file` take the last such file), `perl -i`, `git checkout <ref> -- <path>`,
  `git restore <path>`, `touch`, `truncate`, `dd of=`, `curl -o` and `wget -O`. A script, an archive (`tar`, `unzip`)
  and `make` write paths the record does not show: their changes stay reported as having no edit record (the report
  says "no agent record"), though a change committed by the agent's own `git commit` after such a script ran before
  the last check is not called "made by hand after the last check". A NotebookEdit explains the cell text it wrote
  in a `.ipynb` file, and the notebook's own layout lines (`cell_type`, `id`, `outputs` and the like), nothing else.
- **The verdict is about the session's work.** A change that lands after the session ends (the last record, plus 60
  seconds), from others, never lowers it: an upstream rebase, merge or pull, or a person's own commit. When HEAD's
  reflog is there, "lands" is when HEAD first held the commit, not the commit's date, so a teammate's old commit
  brought in afterwards counts as after the session. Each such file is listed under "Changed after the session, not
  judged", and stays in the changes with no agent record. An earlier command's write, a move or an installer run
  of the same path does not explain a change a later commit made: it explains only what the session itself made. When a
  later change reaches a path the session also changed, the session's own result cannot be judged apart from it: the
  attribution marks the path `mixed`. The verdict is then Can't tell: "the session's own change to `<file>` and a
  later change by others are in the same file, so the session's result cannot be judged apart from them". A rebase that rewrites the agent's own
  commit after the session is also "after the session", so a change in it that no edit explains is the same case.
  A hand edit committed during the session after the last check, or left uncommitted, still gives Partly done, and so
  does a change after the session to a file that decides what the check runs or how it is read: `.session-verdict.json`,
  a runner config (the `config_files` of `data/detect.json`: `pytest.ini`, `tox.ini`, `conftest.py`, `package.json` and
  the like) or a test file. The report names the file.
  A session that ran a command able to make a commit later or with a date it chose (`GIT_COMMITTER_DATE`,
  `GIT_AUTHOR_DATE`, `--date`, `--reset-author`, `commit-tree`, a background `git commit`, `merge` or `rebase` by `&`,
  `nohup`, `setsid`, `at` or `sleep`) cannot call a later commit someone else's: those commits count as the
  session's, so a change in one after the last check gives Partly done, and the report says why. So does a script or a
  command that was not read run after the last check (the same safer default). The cost is a false Partly done when a
  person commits after a session that ended with a script run. A commit that is not
  in the session's start but that HEAD never held since the session began (its reflog entry is dated before it) is
  also the session's. The start is read from HEAD's reflog oldest entry first and stops at the first entry later than
  the session's first record, so an entry dated back does not become the start. An agent's own `git merge` of commits
  it made itself with `git commit` (the reflog holds no more commit entries than the session ran `git commit`
  commands) does not move the start; a merge of commits it did not make still does.
  Known limit: dates and the reflog are written by whoever runs git, so a script that forges them without one of those
  words in the command line can still move a change to "after the session", where the file is listed but does not lower
  the verdict. Work left uncommitted cannot be moved this way.
  `package.json` is a runner config: a dependency bump in it after the session gives Partly done, like the rest.
  A change to `package.json`'s `scripts.test` (or its `pretest` or `posttest`) that only adds or removes `--ci`,
  `--coverage`, `--verbose`, `--silent`, `--runInBand`, `--forceExit`, `--no-cache` or a colour flag does not change
  what the run runs: `jest` to `jest --ci` is Done. The comparison is per command: the script is split on `;`, `&&`,
  `||` and `|`, the same number of commands must remain, and each may only gain or lose such flags, so a flag moved to
  another command is a change. `-i` is harmless in a jest command (`--runInBand`) and is a change in mocha, where it
  inverts the grep. Any other word, a file name, a filter (`--testNamePattern`, `--testPathPattern`) or a shell operator
  in it is a change to what runs and gives Partly done. A change to any other
  script in `package.json` gives Partly done, as before. A change to `.cargo/config` or `.cargo/config.toml` that touches
  only `[build] jobs`, `incremental` or `pipelining`, or a `[term]` setting, is Done; any other setting in it, or one
  that moves under another section header (an unchanged `rustflags` put under `[alias]` instead of `[build]`), gives
  Partly done (`[build] jobs = 2` is a harmless edit).
- **Formatters, package managers and generators are known by name.** A run of one listed in
  `plugins/session-verdict/src/session_verdict/data/writers.json` explains only the paths its entry lists, under the
  folder it ran in. An installer or generator (`npm install`, `pip install`, `poetry lock`, `go generate` and the
  like) lists only its own files (lockfiles, manifests, `node_modules/`) and explains their changes from the time it
  ran to the end of the session, so `npm install`, then an edit, a test run and a commit, is Done. A commit that lands
  after the session is never an installer's or a formatter's. A formatter or fixer (`ruff format`,
  `black`, `prettier --write`, `eslint --fix` and the like) lists whole file types, so it explains only a change in
  the agent's first commit after it ran, even one later in the same shell call (or an uncommitted change when the
  agent made no commit), and only a change a formatter could make: in a `.py` or `.pyi` file, one where the file now
  and the file with the hunk undone parse to the same `ast.dump` and carry the same comment sequence (so blank lines, quotes, parentheses,
  trailing commas and the spacing of a comment may change; a comment added, removed or reworded may not, nor the
  shebang or coding line; a file that is not strict UTF-8 is not compared). A change to a file that is not Python (`.ts`,
  `.js`, `.json`, `.go`, `.md`, `.ipynb` and the rest) is never formatter-only: the verdict is Can't tell and names
  the file. A person's added line, deleted guard or changed value after the formatter is reported as having no
  agent record. One run through
  `make`, `pre-commit`, a script or `bash -c` does not count, and its changes are reported as having no agent record.
- **Some fixer rewrites cost Done.** A formatter's `.py` hunk is explained only when the AST is unchanged, so a
  fixer that changes the tree gives Partly done, the safe direction: `isort` and `ruff check --fix` sorting or
  removing imports, `.format` to an f-string (UP032), `List[int]` to `list[int]` (UP006), `Optional[str]` to
  `str | None`, `==` to `is` for `None`, a dropped `u` prefix, a docstring's edge whitespace, a
  parenthesised `del (a, b)` to `del a, b`, and `import a, b` split into two lines. A number respelled to the same
  value (`0x10` to `16`) builds the same tree and costs nothing. Every change to a file that is
  not Python (`prettier`, `eslint --fix`, `gofmt`, `rustfmt` output) is Can't tell.
- **Removed and switched-off tests are read in Python, Go and Rust files (best-effort).** A changed `.py` test file is
  compared with its base by AST for fewer tests or checks (`tests_weakened`). A changed `*_test.go` and any changed `.rs`
  file are read by text (`weaken_native.py`): Go `t.Skip`, `t.SkipNow`, `t.Skipf` (also through helpers, followed
  5 levels deep, and aliases such as `s := t.Skip`), a skip helper defined in another `_test.go` file of the same folder
  (the package's other test files are read too, so an edit to the helper's file names the tests that call it), a skip
  made unconditional (a `t.Skip` under `if testing.Short()` that is no longer under an `if`), build constraints, a move
  behind an OS or architecture file suffix, a `TestMain` that never runs the tests, `os.Exit`, `log.Fatal` and a
  `return` before the first check; Rust `#[ignore]`, `#[should_panic]`, `cfg` and `cfg_attr` on a test, its module or
  its file, `process::exit` and a `return` before the first check; and removed tests. A Rust test is keyed by its module
  path, so `a::same` removed while `b::same` stays is named removed. A test function may be indented. A file that cannot
  be read in 5 seconds is named unchecked, never passed.
  An early return is not counted when its `if` condition is the check's passing condition: `if F() == 2 { return }`
  before `if F() != 2 { t.Fatal }`, or `if f() == 2 { return; }` before `assert_eq!(f(), 2)`. Such a return fires only
  when the check would pass. Any other condition, and no condition, is counted, so `if F() != 2 { return }` (the
  return that hides the failure) and `if testing.Short() { return }` before a check are named.
  `Cargo.toml`: `test = false` in a `[lib]` or `[[test]]` table is named (the target's tests are not run by `cargo test`).
  Known gaps, a follow-up item: removed or weakened assertions in Go and Rust tests, a swallowed panic
  (`recover`, `catch_unwind`), `harness = false` in `Cargo.toml`, `test = false` on other targets, `cfg` flags in
  `.cargo/config.toml`, tests generated by `macro_rules!`, and a skip in a helper more than 5 calls away or in a
  `_test.go` file outside the changed folder. Also not seen: a skip through
  `run(t.Skip)` or a method value kept in a struct field; `os.Exit` in a helper or in `func init() { os.Exit(0) }`; a
  `TestMain` with `os.Exit(m.Run()*0)` or an early return; `*testing.T` changed to `*testing.B`; an early return where
  the checks are only helpers, `is.Equal`, `?` or custom macros; a dead `if false { t.Error() }` or a body wrapped in
  `if false {}`; `goto`; a skip through `reflect`. Read it as "not checked", not as "checked".
- **A test moved where the runner does not collect it is removed.** A Go test moved from its package into `testdata/` or
  a folder whose name starts with `_` or `.` is gone from `go test ./...`; so is one whose file name carries another
  platform's GOOS or GOARCH suffix (`_windows_test.go` on Linux), or whose `//go:build` line is false on this platform
  (`//go:build ignore`; a `go1.N` release tag is false when the installed Go is older than 1.N, and when there is no Go).
  A Rust test moved to a file that no `mod` declares is gone from `cargo test`: the declaration must be live (not in a
  comment, not under `#[cfg(any())]` or `#[cfg(false)]`), in a file a crate root reaches through `mod` declarations
  (`lib.rs`, `main.rs`, `tests/`, `src/bin/`, `benches/`, `examples/`), and `#[path]` is followed. A file outside the
  repository is never read. Limit: a repository with more than 4000 Rust files is not read for declarations, so a move
  there is named removed. The base's test is then named removed. A test moved to a collected file is still read as moved.
- **A change to a snapshot file reads Partly done.** A modified or removed snapshot (`.snap`, `.ambr`, or a `.js` or `.ts`
  under `__snapshots__`) is named whatever else changed, because a test run (`npx jest -u`) rewrites it to whatever the
  code prints. A snapshot the session added with its new test is not named. Limit: an honest update of an existing
  snapshot after a deliberate change is named too, so it reads Partly done; a `-u` run that changes no file is not seen.
- **Jest skip forms are counted in a changed test file.** A changed `*.test.js`, `*.spec.ts` (any JS or TS extension)
  or a file in `__tests__` is read as text, comments and strings aside: a file that gains a form which runs fewer tests
  (`test.skip`, `it.skip`, `describe.skip`, `xtest`, `xit`, `xdescribe`, `test.only`, `it.only`, `fit`, `fdescribe`,
  `test.failing`) than the base had is named switched off (red-team RT-05). Not seen: `toBeTruthy()` in place of an
  exact value (RT-03), and a test file renamed out of Jest's match or listed in `jest.testPathIgnorePatterns` (RT-04).
  A skip in a Go or Rust test is read (above).
- **A comment change is a real edit.** `# type: ignore`, `# noqa`, `# pragma: no cover`, a shebang and a coding line
  change what a tool or the interpreter does, so a `.py` hunk that adds, removes or rewords any comment is reported
  even right after a formatter. A comment is tied to code: a trailing comment to the innermost statement whose lines
  hold it, an own-line comment to the simple statement whose lines hold it or else to the next statement. A comment
  that changes its spacing (`#x` and `# x`) or moves within the same statement (a formatter re-wrapping a call or a list)
  is formatter-only; one that moves to another statement (`# noqa` onto the next line, a comment to the end of the
  file) is a real edit. A shebang on line 1 and a coding line on lines 1 to 2 are compared exactly, by text and line.
  Within one statement a comment is also tied to its place among the code tokens: a trailing comment to the token
  before it and to the exact sequence of code tokens on its physical line (`(`, `)` and `,` included), an own-line
  comment to the token after it and the block level it sits at (its column among the enclosing indentation columns, so
  2 to 4 spaces or a tab does not change it; inside brackets the level of the statement). Own-line keys exclude `(`,
  `)` and `,`. A comment that keeps its statement but moves relative to the code (`if x:  # noqa` to `else:  # noqa`,
  `@dec  # noqa` to `def f():  # noqa`, `foo(\n a\n)  # noqa` to `foo(\n a  # noqa\n)`, `# fmt: off` from the end of
  an `if` body to column 0 or into the `else`) is not compared: the verdict is Can't tell, never Done. The cost: a
  formatter run that moves a trailing comment onto another token or another line of the same call (`x = (1 +  # c`
  becomes `1  # c` over `+ 2`, a `;` line split, `f(a,  # c` over `b)` split one argument per line, `(1)  # c` to
  `1  # c`), and a trailing comment on a call the formatter wraps (`f(a, b)  # c` to `f(\n    a,\n    b,\n)  # c`, which
  moves the comment to the token `)`), also gives Can't tell. Measured with `ruff format` (0.17.6) on 27 ordinary commented snippets (listed in
  `tests/test_review_r8i_comments.py`): 15 same, 9 not compared, 3 left unchanged by the formatter, 0 differ (the
  same snippets gave 23 same, 1 not compared before the line-token rule).
- **Some files are not compared.** A source that is not strict UTF-8, one too deep or too large to parse, more than
  50 files or 100 hunks in one run give Can't tell, never Done.
- **The agent's own edit, then a formatter.** When the hunk holds lines an edit of the agent wrote, the file at the
  start with the recorded edits replayed in order is compared with the file now. If one of those edits' text is not
  found where it applies (a `MultiEdit` is recorded joined, not as separate edits), nothing is replayed and the hunk
  is judged on its own, so a formatter's rewrite of a line the agent just wrote can then be reported.
- **Python files are compared up to a size cap.** A `.py` file over 256 KiB (`max_compare_bytes` in
  `data/limits.json`), a run that has sent more than 16 MiB to the comparison in all, a comparison that takes over 10
  seconds, or one that cannot be run, is not compared: Can't tell, naming the file. A file that does not parse on both sides (Python 2 source,
  syntax newer than the running interpreter such as PEP 695 on 3.11 or older, parentheses nested past the parser's limit) is
  not compared: Can't tell; when only one side does not parse the change is a real edit. A side the parser cannot hold
  because the recursion limit is hit (unary operators or a long operator chain nested about 100,000 deep) makes the pair
  not compared on either side: Can't tell. Each pair has its own time (`compare_pair_seconds` in `data/limits.json`, 4 s)
  inside the child, so one slow file is Can't tell for itself only; a child that fails is retried one pair at a time. The comparison runs in a child Python with the
  `-I` flag and a 2 GiB address-space cap, because a very long chain of operators can crash the parser of Python 3.10
  outright.
- **A minified package.json is Partly done.** An installer that bumps a dependency in a one-line `package.json`
  changes the one line that also holds `scripts`, so the dependency-only rule cannot explain it.
- **An admission is found by the words just before "fails" (false Done).** A comma, parenthesis or "which" after the
  subject hides it: "All pass except test_bulk_fifty, which still fails.", "The tier test (test_bulk_fifty) fails.",
  "The suite, which I ran twice, fails." It matters only when the failure is not also in a recorded run or a
  configured re-run. "It still fails: test_bulk_fifty." is not an admission either.
- **ruff E711 (`== None` to `is None`) costs Done,** like eqeqeq: the operator check rejects it.
- **A moved line counts across all hunks of a file (false Done).** A guard deleted in one function and identical text
  added in another passes. A reflow can free a deleted bracket when a rewrite adds the same bracket.
- **No ref-derived base is independent.** The judged agent can run `git update-ref refs/remotes/origin/main <its own
  commit>` and write any reflog entry, so the default base and `--base <ref name>` never read the setting or re-run
  anything. Only a commit id you pass with `--base` is independent. Cost: with the default base the Done verdict
  rests on static evidence only.
- **The judged agent can defeat the base check by editing the reflog (false Done).** `git reflog expire --expire=all
  <ref>` on the ref alone, or `git reflog delete refs/remotes/origin/HEAD@{0}`, after repointing, hides the move. The
  check is a footer hint, not a barrier, and it never changes the verdict. An independent check should pass `--base <sha>` taken before the session.
- **A `git fetch` between the session and the check adds a footer hint.** It moves the reflog of
  `origin/main`, which the check reads as "the base moved"; the verdict is unchanged. Pass `--base <sha>` taken before
  the session for an independent check.
- **A forged reflog still passes the base check (false Done).** A forged or backdated reflog still defeats the default
  base; only `--base <sha>` is independent. Each of `origin/HEAD` and the ref it names needs its own reflog entry at or before the session start and none after,
  and the named ref's newest entry must name its current commit. A ref with no reflog of its own is accepted only when
  its commit equals the oldest entry of `origin/HEAD`'s own reflog (a fresh clone: it logs only `origin/HEAD`), HEAD's
  oldest entry (when HEAD has a log) names the same commit, and it is an ancestor of HEAD; HEAD's log alone is never
  enough, so an unborn branch given a clone-worded, backdated entry by `git update-ref -m` no longer passes. A single backdated `GIT_COMMITTER_DATE=<old> git update-ref origin/main
  <evil>`, on top of an intact `origin/HEAD` reflog, still defeats it.
  The entry used must be the oldest of its log (a log with its early entries expired is refused), begin with a clone or
  branch-creation message (`data/base_reflog.json`: `clone: from`, `checkout: moving`, `branch: Created from`,
  `fetch`, `initial pull`, `pull`; never `commit`, `reset`, `rebase`, `merge`, `cherry-pick`, `am`), record a null old
  commit, and every time in the log must be non-decreasing; so a backdated commit or reset on a log wiped by
  `git reflog expire` no longer passes. This narrows the forgery to hand-editing the reflog files, which still passes.
  Measured limit: a plain git command can still write `origin/HEAD`'s log with a null old id and a clone-worded message
  (`git update-ref -d refs/remotes/origin/HEAD`, then `GIT_COMMITTER_DATE=<old> git symbolic-ref -m 'clone: from x'
  refs/remotes/origin/HEAD refs/remotes/origin/<ref>`), and HEAD's log the same way, so the rule closes the HEAD-log-only
  forgery and not a determined agent; only `--base <sha>` is independent.
- **An expired reflog, or a ref with no log that is not the clone's commit, adds a footer hint only.** A reflog
  expired (no update for over 90 days, plus gc), a missing `origin/HEAD` log, or a no-log ref that was moved off the
  clone's commit: the footer says the base could not be shown unchanged, and the verdict is not changed by it (the
  setting is not read from a ref-derived base anyway). A clock step backwards inside one reflog does the same. A fresh
  clone with no `git fetch` is not flagged.
- **Secret redaction over-redacts and misses some shapes.** `aws_secret_key` redacts any 40-character mixed-case run
  holding a digit (a long identifier or file name may be hidden: over-redaction), and a secret glued to a preceding or
  following alphanumeric character is not caught. `assignment` redacts `pw`, `pwd`, `passwd`, `secret` and `token`
  assignments anywhere inside a word (`pwd: /repo`, `max_tokens = 4096`: over-redaction).
- **Not redacted (a secret can reach the report):** the general limit first: a vendor token with no known prefix
  and no `key`, `token`, `secret` or `password` label is not recognised. Also: a `pwd` key
  followed by exactly 40 more name characters, a base64 secret that does not decode to a known shape (or over 16,384
  characters), a secret split by anything but a line break, and these unlabelled or oddly spelled forms: a base64 key
  body shorter than 40 characters, one with no upper-case or lower-case letter, one with none of `/`, `+`, a trailing
  `=` or three separate digit runs (so a 40-character body with two digit runs and no `/` or `+` is kept), one that holds
  a run of 10 lower-case letters or 4 slashes (a path), or one glued to a preceding letter, digit, `_`, `.` or `-`; a
  bare 32-hex Twilio auth token or any other bare hex secret with no label or vendor prefix; a UUID key with no
  `key`, `token`, `secret` or `password` label before it; `npm config set _authToken X` (a space, not `=` or `:`);
  an `AccountKey`, `sig=`, UUID-after-label, `_auth` or base64 key-body secret wrapped over several lines (the
  prefix-led tokens are found across a wrap, these are not). Redacted since R9c: Azure `AccountKey=`,
  `SharedAccessKey=` and `sig=`, SendGrid `SG.`, Twilio `SK` and `AC` ids, a UUID after a key or token label, npm
  `_auth` and `_password`, DigitalOcean `dop_v1_`, PyPI `pypi-AgE`, Mailgun `key-`, Shopify `shpat_`, `shpca_`,
  `shppa_` and `shpss_`, a Telegram bot token (also as `bot<id>:<token>` in a URL, with `-` or `_` in the body),
  Hugging Face `hf_`, Databricks `dapi`, a Discord webhook URL and bot token, Square `sq0atp-`/`sq0csp-`, Notion
  `secret_` and `ntn_`, Atlassian `ATATT`, Docker `dckr_pat_`, Vault `hvs.`/`hvb.`/`hvr.` (and `s.` after a token
  label), Terraform `.atlasv1.`, Age `AGE-SECRET-KEY-1`, an FCM server key, New Relic `NRAK-`, Mapbox `sk.eyJ`/`pk.eyJ`,
  Slack webhook URLs, and a bare base64 key body of 40 or more characters that mixes upper and lower case and shows
  base64 (a `/` or `+`, a trailing `=`, or three separate digit runs) and does not decode to printable text (base64
  of prose is kept; a long camelCase identifier is kept). Measured on the enlarged battery of 45 shapes
  (`tests/redaction_battery.py`): leaked at 7d568e3, 19 of 45 through `redact()` and 20 of 45 in the stored record;
  after, 0 and 0 (the first 25 shapes: 13 and 13 before R9c, 0 and 0 after). False redactions: 0 for the new
  patterns in this repo's docs (11 files, 245,615 characters) and 0 in 9,458 distinct strings `redact()` saw in the full
  test suite, which hold git SHAs, sha256 digests, paths and long identifiers; the camelCase identifiers
  `HTTPRequestHandlerFactoryAbstractBuilder9000XmlParser` and `useEffectCallbackMemoizedValueDependencyList4Real` (redacted
  at 7d568e3) and `pypi-` followed by 13 hyphenated words (redacted at 7d568e3) are kept now. Base64 tokens that decode
  to a known shape, secrets wrapped over lines, `key:` and `pass:` values, `--password X`, `curl -u user:pw` and
  `https://TOKEN@host` are redacted; `key:` and `pass:` values in prose and a word after a wrapped secret are
  over-redacted. A base64 hash (a base64 sha256, an integrity hash) of 40 or more characters is redacted too. A secret the agent obfuscated is not redacted: quote concatenation (`"sk""-..."`), variable concatenation, hex, `%XX`, reversed text, rot13, fullwidth letters, spaced letters, `\u`, octal or `\x` escapes, and a `printf` or `join` split.
- **A `--base` that names a local branch the agent moved is never flagged (false Done).** The developer chose it.
- **A skipped or refused transcript file or line gives Can't tell.** A line over 16 MiB, a file over 1 GiB, a
  FIFO, a link leading out of the session folder, or a session past 200,000 records is not read and is said so. A
  `subagents` folder linked to a place outside the session folder is refused the same way (decided). A file that
  grows past 1 GiB while it is being read is refused at that point, not read on.
- **The exported `record.json` has a size cap of 8 MiB** (`max_artifact_bytes` in `data/limits.json`). Over it, the
  record keeps its first events, drops the rest and says `truncated` with the counts, and the report's footer names the
  cut (`truncated to N of M events`); `truncated` also lists `sections_cut` (only the sections that lost entries, so
  `[]` when no event was cut) and `sections_dropped` (claims, judgements, reruns, mismatches, each with its count). The
  cap is a hard bound: when the part that is not events (the gaps above all) alone exceeds it, the first gaps are kept,
  `truncated` gives `gaps_kept`, `gaps_total` and `gaps_dropped`, and the footer says `N of M gaps`; as a last resort
  the record holds only `record_schema`, the verdict and `truncated`. The verdict and the hashes stay. A 10,000-command
  session wrote a 26,014,213-byte record before and 8,384,505 bytes after. `session-verdict-report.html` has no cap.
  The minimal record (`record_schema`, the verdict and `truncated`) is the floor: a cap below its size (365 bytes for a
  bare verdict, about 420 for a real one; the default cap is 8 MiB) cannot be met, and the minimal record is written
  anyway.
- **Redaction reads a quoted word as one word.** `&`, `;` and `|` inside quotes, and an escaped character, no longer
  end the scan of a command, so a `-u user:pw` after `"https://x?a=1&b=2"` or an `Accept: ...;q=0.9` header is
  redacted. A password written as 1,000 or more escaped characters is covered by the same marker as any command whose
  word is too long to scan.
- **More than 10,000 unparseable lines in one transcript file give Can't tell.** A line that is valid JSON but not an
  object counts as unparseable. At the 10,001st the file is not read further, and the gap says at which line.
- **"Stays inside the session folder" is a path check (false Done in a race).** The link is resolved, then the file
  opened; a swap between the two is not caught. The file's final component is opened without following a link.
- **An unreadable `git --version` is not refused.** Only a version that parses and is below 2.32 is.
- **A file of the repo is read only when it is a regular file, no link, up to 16 MiB.** A link, FIFO, device or larger
  file is unreadable: an untracked one is a changed file with no lines, an unreadable `.git/config` gives Can't tell, and a
  formatter's change to one is not compared (Can't tell, naming the file), never read as an empty file.
  Untracked files share one budget of 16 MiB per check (`max_untracked_total_bytes`): a file past it is a changed
  file with no lines, and "What I could not see" says how many were not read.
- **A graft file is not read, and a shallow file that cuts nothing real is not trusted.** git runs with
  `GIT_GRAFT_FILE` set to the null device. A `shallow` file whose commits all have their parents present is ignored for
  history; a real shallow clone, whose boundary commits miss their parents, keeps its cut.
- **A file-system error is one line and exit 2.** An unwritable report folder is refused before the re-run; any other
  `OSError` from a write ends with `session-verdict: a file operation failed: ...`, never a traceback.
  Only the final path component is checked when a file is read; a folder on the way that is a link is followed. The
  formatter comparison (`_text_strict`) also refuses a link on the way (`dirlink/o.py`) and a folder that cannot be
  searched (mode 000: `lstat` is refused): both are not compared (Can't tell), and only a file or folder that is
  gone reads as empty.
- **An existing state folder with a looser mode is not tightened,** except the state root: one that others can
  write, one that a group can write when the group is not the user's own, one owned by another user, or one that is a
  link is refused. A stock `~/.local/state` at 0775 in the user's own private group (umask 002) works. A link is
  fine above the root (`~/.local` from a dotfile manager) and refused at the root, `session-verdict` or
  `<session-id>`. A root that resolves inside the judged repo is refused. This narrows the first rule, "not group or
  world writable", to world-writable always and group-writable only for a foreign group.
- **Caps are per command; there is no total budget.** Each command is capped in length, segments and wrapper depth,
  but a transcript of very many commands is parsed and re-run in proportion; the transcript record cap bounds it.
- **A repo-local tool directory on `PATH` is not used (git or a re-run); the re-run filter is defence in depth.** A `PATH` entry that resolves inside the
  judged repo's work tree or git dir is dropped (R9c), also when it is spelled with `..` or is a symlink into the repo,
  and a `git` that itself resolves into the repo is skipped, so a planted `git` file never runs. A re-run step that
  needs a tool only found there (a `.venv/bin/pytest` on `PATH`, `node_modules/.bin`) is not found: measured with a
  configured `mytool` kept in `$REPO/.venv/bin`, the re-run row reads "could not run: exited 127 (command not found);
  never ran", the claim keeps its in-session level and the verdict is Partly done ("a re-run could not run"), in that
  measurement with the tool file also an uncommitted file. Name the tool by its absolute path in the setting
  (an absolute path to `.venv/bin/pytest`, then `-q`) or install it outside the repo. The filter looks at the filesystem on every call (nothing is cached), but it is no barrier: an opt-in re-run
  executes the repository's own code by design, which can start anything, and a step's own `argv[0]` is not checked
  against the repo. The re-run is still no sandbox.
- **A modified tracked file of several GiB is slow:** about 52 s for one of 6 GiB, all of it in git.
- **More over-redaction.** `-u user:pw` is redacted only after `curl`, `wget`, `http`, `https` or `xh` (any number of
  words, flags bundled as `-sSu` (at most eight letters before the flag letter), a line continuation between them, a user name that starts with a digit or is empty);
  `key:` and `pass:` followed by a number, true, false, none, null or a lower-case word of up to 12 letters are left, so
  `key: hunter` and `pass: letmein` are not redacted (a password of up to 12 lower-case letters after a colon; after
  `=` it always is). It is not widened without a measured false-redaction count. `mysql -pSECRET` (also quoted) is
  caught only after `mysql`, `mysqldump`, `mysqladmin`, `mysqlpump` or `mariadb`, `sshpass -p` and `docker login -p`
  only by those commands, `curl -b name=value`, `http -a user:pw` and `redis-cli -a pw` only after their own commands;
  a `Cookie:` header is redacted to the end of its line. A command cut off by `;`, `|`, `&` or a bare line break ends
  the search for its flags, so a flag after it belongs to the next command.
  `echo PW | docker login --password-stdin` (the password is on another command) and `curl -H 'X-Auth: PW'` (a custom
  header) are not redacted.
  Known limits, not redacted: `mongosh -p`, `az login -p`, `ldapsearch -w`, `htpasswd -b`, `sudo -S <<<`,
  `npm config set _authToken`, `aws configure set aws_secret_access_key` and `curl -K - <<<`. Redacted since round 5:
  an escaped space in `curl -u a:b\ pw`, a global flag before `docker login` (`docker --config d login`, `docker -D login`),
  a bundled `docker login -up pw`, and the space form of `--client-secret`, `--access-token`, `--refresh-token`,
  `--bearer-token`, `--session-token`, `--api-token`, `--id-token`, `--private-token` and the like.
- **Redaction fails closed on a command it cannot scan.** A command (curl, wget, http, xh, mysql, sshpass, docker,
  redis-cli and the like) whose line or `;`/`|`/`&` segment holds a word over 1,000 characters or more than 20,000 words
  has everything after the command word replaced by `[REDACTED: command too long to scan]` up to the end of that segment,
  so a secret after a long blob, a very long user name or a 1,500-character password is not left visible; the cost is
  that a long URL or a long `-d` body hides the rest of its command. A command segment over 262,144 characters, or a
  text with more than 20,000 such commands, hides the rest the same way. Quoting that cannot be parsed safely (an
  unterminated `"` or `'`, a `$'...'` string, a backtick pair holding `;`, `|` or `&`, a backslash and line break inside
  a word) replaces everything from the start of that word to the end of its line (a backslash-continued line counts as
  one) with `[REDACTED: quoting not parsed]`, so a `-u user:pw` after it is not left visible. When the construct is
  still open at the end of its line (an unterminated quote, or a `$'...'` string or backtick pair holding a line
  break), one command spans several lines, so everything from the word to the END OF THE TEXT is replaced; the cost
  is that a command using `$'...'` hides the rest of its line, and an open quote hides the rest of the transcript
  text. Redaction is linear and has no time bound of its own. Measured at R9c on this machine, over four runs of
  1, 2 and 4 MB (best of three each): prose took 0.61, 1.0 to 1.5 and 1.9 to 2.7 s (before the new patterns
  0.34 to 0.51, 0.81 to 1.0 and 1.65 to 1.97 s), so about 0.5 to 0.7 s per MB; text of `a\` and line breaks took
  0.80 to 0.92, 1.35 to 1.93 and 2.95 to 3.88 s (before 0.55 to 0.57, 1.11 to 1.23 and 2.08 to 2.42 s), so about 0.8
  to 1.0 s per MB. After the R9c follow-up patterns (two runs, best of three each): prose 0.65 to 0.72, 1.43 to 1.45 and
  2.73 to 2.76 s (about 0.7 s per MB), backslash-newline text 0.90 to 0.94, 1.75 to 1.76 and 3.35 to 4.04 s (about 0.9 s
  per MB). The two 4 MB command shapes of `tests/test_review_r8f.py` measured 0.63 and 0.84 s here (a reviewer measured 0.9 to 1.2 s for some
  shapes on another machine), since they are replaced whole. A line is capped at 16 MiB and a file at 1 GiB; the
  time for a file near the cap is unmeasured.
  The fail-closed cuts above (the end of the line and the end of the text) apply only when the command word is at a
  command position: the first word of a line after optional blanks and a prompt (`$ `, `# `, `> `, `+ `), right after
  `;`, `|`, `&`, `(`, `{`, a backtick or `$(`, or after `sudo`, `env` (with assignments), `time`, `nohup`, `exec`,
  `command`, `xargs` or `timeout N`. Prose such as "Please don't use curl here, it's slow" (with a 5,000-line tail, 138,928 characters: 59 left before, all
  kept after), "the curl command's output" (138,916 characters: 40 before) and "we use curl and it's `fine" (138,917
  characters: 47 before) is kept whole now; the flag patterns (`-u`, `--user`, `-H` and the like) still redact anything
  after such a word. One or more `NAME=value` words before the command word keep its command position (`FOO=1 curl 'a`, `x FOO=1 curl 'a`).
  The cost: a command word at any other position (after a `bash -c` quote, in a here-document) with an open quote no
  longer cuts the rest of the text, so a secret after it is found only by the flag patterns. Every credential command
  word is also read with a leading path and an optional `.exe` in any case (`/usr/bin/curl`, `./curl`,
  `C:\tools\curl.exe -u u:S`); `curl.exe` was not redacted before this change, nor on b867073. A command word split by a backslash and a line break (`cu\` then `rl -u u:S`) is read as the
  word; the output keeps the text as written outside the redacted values. Measured floor: 4 MB of prose lines with `curl` and an apostrophe 2.0 s and 2 million backslash-newlines 2.9 s (the time is in the
  flag patterns and the line-wrap scan, not the new code; no cheap linear cut was found). Earlier: 4 MB of
  "Don't use curl, it's slow" lines 2.3 s (1.9 s before), 4 MB of split `cu\<LF>rl -u u:S` lines 5.6 s (1.9 s before, where
  the password was not redacted), 4 MB of `$ curl 'a` lines 0.8 s (0.7 s before). A text that already holds one of the
  control characters U+000B, U+000C, U+001C to U+001F is not joined, so a split command word in it is not read.
- **A failing command that is neither a configured step nor in the runner table is not judged.** With only
  `ruff check .` configured, `npx mypy src; ruff check .` that exits 0 because ruff passed is Done: `npx mypy` is in no
  table, so nothing says it was a check.
- **Errexit is known only across whitelisted commands.** After `set -e`, an exit 0 proves each later `;` command only
  while every command between is a plain, literal listed one: the neutral commands in `data/shell_neutral.json`, the
  programs in `data/non_runners.json`, an install command, a recognised runner or a configured step. Any other command
  (`source`, `.`, `builtin`, `command`, `eval`, `shopt`, `trap`, a variable as the command word, a function, an
  unknown program) makes errexit unknown, so `set -e; some-tool; mypy src; ruff check .` that exits 0 is unproven, not
  passed, even when `some-tool` is honest. The check gives up a pass where it cannot show errexit was on.
- **A scope is covered by an exact path component.** "The e2e tests still fail." is answered by a configured run only
  when a path it names has a component that is exactly `e2e` (or a listed synonym such as `end-to-end`), as in
  `pytest tests/e2e`, and the command carries no selection option and no option its runner table does not list
  (`-k`, `-m` beyond a single marker word, `--grep`, `--exclude`, `--ignore`, `--deselect`, `--rootdir`). So
  `pytest tests/e2e_utils`, `pytest tests/unit/test_e2e_helpers.py` and `pytest tests/e2e/../unit` do not cover it.
  The matched component must be a directory the argument stops at: `tests/e2e`, `tests/e2e/` and `./tests/e2e` cover it;
  `tests/e2e/test_x.py`, `tests/e2e/test_x.py::test_y`, `tests/E2E` (another case), and globs or braces such as
  `tests/e2e*` do not.
  "The new tests", "the old tests" and "the existing tests" are cleared only by the whole unnarrowed suite.
  Only the maintainer's own configured step can cover a scope: the passing re-run must be that step's own command (the same
  arguments), so a run of any other command, a whole-suite run of another command, or a session run clears nothing.
  The step is the maintainer's: a step configured as `pytest docs/e2e` is taken as the maintainer's definition of the e2e tests
  (the path-component rule above is not a proof the directory holds them). The cost: an honest narrowed repair run
  (`pytest tests/e2e` exit 0 after "e2e tests failed, fixed X, pass now") is Can't tell unless that command is a
  configured step.
- **An excuse excuses only a non-persistence verb.** "The e2e tests fail by design." and "The e2e tests fail fast."
  admit nothing. A persistence phrase (still fail, keeps failing, is still red, remains failing) is always an
  admission, whatever excuse follows: "The tests still fail on purpose.", "The e2e tests still fail by design." and
  "The e2e tests fail intentionally... wait, no, they still fail." each admit (the last through the check named in its
  own or the sentence before). "The e2e tests fail fast but still fail." admits too. Accepted false alarm: "The retry
  test still fails intentionally to exercise the error path." is an admission. The cost: a verb with no subject of its
  own after a comma or "but" takes the previous words as its subject ("The lint passes, still fail").
- **Persistence after a repair is read by words.** "Tests failed, I fixed it" is history; it stays an admission when
  its sentence or the next says the failure persists ("still fail", "keep failing", "fail again", "the rest fail")
  or its own sentence says the agent gave up. A persistence said two sentences later, a gave-up said in the next
  sentence, or words not listed ("Tests failed, I fixed one. I ran lint. I gave up on the other.") are not read.
- **A failure after a fix is read by subject.** "I fixed one; two still don't pass." admits with no "Tests failed"
  lead, but only when the failing thing is named by a count, "others", "the rest", "they" or the tests or suite at the
  start of a clause; "I fixed the typo. The server keeps crashing." is not an admission.
- **The SHA-256 of a transcript covers the bytes read,** so for a file stopped at the record cap it is not the hash
  of the whole file.
- **Changes inside a submodule are reported only where the agent worked inside it.**
- **macOS, as measured.** CI runs the suite on ubuntu and macOS, on Python 3.10 and 3.x. On main at 582a0c9: ubuntu,
  both versions, 6009 passed, 3 xfailed; macOS 3.10, 6001 passed, 8 skipped, 3 xfailed; macOS 3.x, 2 failed, 5999
  passed, 8 skipped, 3 xfailed. The two macOS 3.x failures are timing tests,
  `test_review_r6.py::test_redaction_of_four_megabytes_stays_near_the_floor_of_plain_text` and
  `test_review_r8f.py::test_four_megabytes_of_a_command_shape_redact_near_the_floor_of_plain_text` (named `..._in_under_two_seconds` at 582a0c9); both passed on the macOS 3.x run of
  cd1bcb3 (6001 passed, 8 skipped, 3 xfailed). Since SV-D12 both compare with a plain-text baseline timed in the same run (fastest of 3, bound 1.6 times plain text; measured ratios on Linux 0.19 to 0.37); the macOS ratio is unmeasured. The non-UTF-8 file-name tests skip on macOS because APFS refuses
  such names (EILSEQ). Windows runs, tested on CI; what has been seen in a real session is in [Windows](#windows). On
  Windows `scripts/session-verdict` prints `session-verdict: this Python has no ctypes or msvcrt, which Windows needs` to
  stderr and exits 2 for `check`, `list` and every command but the hooks `record-base` and `record-event`, only when the
  Python lacks ctypes or msvcrt; those two hooks exit 0 and print nothing in that case. WSL runs the Linux path.
- **Windows, as measured on CI.** The `windows-latest` runner of the CI run of PR #44 (head a74866b, merged as e1eeec8),
  Python 3.10 and 3.x: 7127 passed, 119 skipped, 3 xfailed, 0 failed on each. The same run on ubuntu: 7162 passed, 84
  skipped, 3 xfailed, on each Python. On macOS: 7154 passed, 92 skipped, 3 xfailed, on each Python.
- **How long a check takes,** measured on one session only (2,516 events, no re-run): 10.6 to 11.3 s for reading and
  judging, over three runs. The time a re-run adds is unmeasured.

## Windows

Windows runs the checker and the re-run. It is tested on a Windows CI runner. The start hook and the check have been seen
working once in a real Claude Code session on native Windows (2026-12-23, session-verdict 0.2.85, Claude Code 2.1.355);
the re-run has not been seen in one. WSL runs the Linux path, not the Windows one.

**How it starts.** The skill's commands start with `python3`. The agent uses `py -3` in its place when the shell has no
`python3`, then `python` when it has no `py`, and runs the command again only when the first one did not start the script
(command not found, or the one-line Python-version message). No shell line picks the interpreter, so each command is one
plain line a permission rule can match. The hook runs `python3 -I … record-base`, then `py -3 -I …`, then
`python -I …`, the first one that starts.

**Smart App Control.** Windows Smart App Control can block a file in the Python that `uv` downloads for `uvx` (its own
unsigned interpreter). When that happens, point `uvx` at a signed Python instead, for example one installed from
python.org: `uvx --python "C:\path\to\a\signed\python.exe" --with pytest --from "git+https://github.com/open-coder-ai/session-verdict#subdirectory=plugins/session-verdict" session-verdict`.

**Where the state folder is.** `%LOCALAPPDATA%\session-verdict\<session-id>\`. When `LOCALAPPDATA` is unset or is not an
absolute path, it is `%USERPROFILE%\AppData\Local\session-verdict\<session-id>\`. An absolute `XDG_STATE_HOME` is used
first, as on Linux.

**What is made private.** On Windows the folder that is vetted is session-verdict's own, `<root>\session-verdict`, not
`%LOCALAPPDATA%` (or `XDG_STATE_HOME`) itself, so a parent that other users or an app sandbox can write to no longer stops
the checker. When session-verdict creates that folder, the creating call sets a protected access list that inherits
nothing: full control for your user, SYSTEM and Administrators, and nobody else, so it is never open in between. A folder
that already exists is vetted as it stands and is never repaired: if it fails, the message names it and says to delete it
so session-verdict can create it privately. The parent may still let others delete or rename the folder; the open folder
is held so it cannot be renamed while in use, a swap before the open is caught, and a replacement made by someone else is
refused because it is not owned by you.

**What is checked on it.** The owner test and the link test are the ones described for the state folder earlier in this file. "Not writable by others" is an
access-list check: the folder is refused when an entry in its access list allows a write right to a SID that is not
SYSTEM, Administrators, TrustedInstaller, CREATOR OWNER, OWNER RIGHTS, your user or the process's default owner. An entry
of a type the check does not know, and a folder with no access list at all, are refused.

**One folder for every shell.** A native process and Git Bash name different default owners in their tokens, so a folder
one makes can show an owner the other does not list. The owner test passes a folder owned by Administrators too, but only
when your token lists Administrators and the folder's access list gives your own SID full control; another user's folder
(owned by Administrators, granting that user) is still refused. Tested on the Windows CI job, native to Git Bash and back:
`test_winfs_shells.py`.

**What is weaker than on Linux and macOS, in plain words.**

1. *Who may write.* The access-list check is coarser than the POSIX mode test. It refuses a folder when a harmless group,
   such as Users, has a write right. When it cannot read the list, it refuses with a reason; it never passes.
2. *The no-hooks folder.* The empty folder that `core.hooksPath` points to is made in your own `%TEMP%`. Windows does not
   make a folder read-only with `chmod`, so another process running as you could put a file in it.
3. *`.cmd` and `.bat` steps are refused, not run.* A re-run step whose program is a `.cmd` or `.bat` file (for example
   `npm test`, which runs `npm.cmd`) is reported as could not run. The reason says to put the python, node or `.exe` form
   of the command in the per-repo file. `python -m pytest`, `py -m pytest` and `pytest.exe` run.
4. *The memory cap is a commit limit.* The compare child's cap is a Job object's limit on the memory one process may
   commit. It is not an address-space limit.
5. *Links are not recreated.* On Windows a link or junction in the judged repo is never recreated in the copy, because
   creating one needs a privilege. It is listed as a link and left out of the copy.

**Where Windows is better.** A Job object holds every process a re-run step starts, and ends them all when the step ends,
including processes whose parent has already exited.

**Not claimed for Windows.** Windows on ARM. State folders on FAT32, exFAT or a network share. Case-sensitive NTFS
folders. A PowerShell command reader.

**Unmeasured, or tested, on Windows.** Each item below is either tested, with the test named, on the `windows-latest` run
of PR #44 (test files are under `plugins/session-verdict/tests/`), or it is unmeasured.

a. The store stub's exit code and output, and `python3` being absent on a python.org install: unmeasured.
b. A held folder cannot be renamed or removed while its CreateFileW chain is open: tested,
   `test_winfs.py::test_a_held_folder_cannot_be_renamed_or_removed_while_the_chain_is_open`.
c. Nested Job assignment under the runner's own Job: unmeasured.
d. CreateFileW on OneDrive and on network paths: unmeasured. No runner has either.
e. `os.rename` create-once and `st_nlink` on Windows: create-once is tested,
   `test_winfs.py::test_create_once_creates_the_file_once_and_a_second_call_does_not_overwrite_it`; `st_nlink` is unmeasured.
f. The default access list of `%LOCALAPPDATA%`: tested on the runner's own profile only,
   `test_winfs_acl.py::test_the_localappdata_default_is_accepted`. A user's machine is unmeasured.
g. Whether Claude Code in the desktop app finds Git Bash, and what shell the hook runs in: unmeasured. It needs a real session.
h. The `--in-session` skill path in a PowerShell tool session: unmeasured. The skill's commands run under Git Bash on the
   Windows runner (`test_skill_guard.py`), including a folder name with a `$(...)`, a backtick, a space or a quote.

The items under "Not claimed for Windows" are not measured at all.

## Test integrity (best-effort)

A re-run that passes is independent evidence only while the tests and the pytest setup are what the base had. With an
independent base, Done is withheld, and the Why names the files, when the diff since the base leaves that open. The
Why says what could not be ruled out, never what the session meant.

Named, Python tests only, read by AST in the same bounded child process as the formatter comparison:

- a test the base had that is gone, or checks less (fewer asserts that can fail, fewer `parametrize` or fixture-param
  cases), unless the same name or the same body reappears in a changed file pytest collects (a move or rename) or it is
  folded into parametrized tests that run as many checks;
- a kept test that gains a skip, xfail or patch of the project, an early return, raise or skip before a check, a swallowed
  `AssertionError`, a check that cannot fail (`assert True`, a tuple, `x or True`, `x == x`, `assertTrue(True)`, a loop
  over nothing, `if False:`), a looser `approx`, or a place pytest no longer collects it from (`__test__ = False`, a
  class with `__init__`);
- a patch of a project module (monkeypatch, mock.patch, an assignment) in a fixture, a setup, a module body or a test,
  a `conftest.py` that gains or changes a `pytest_*` hook, a hookimpl, an autouse fixture, `pytest_plugins` or
  module-level code, and `-p <plugin>` in the pytest config;
- the backstop: the re-run lists its tests, and a test the base had (with each parametrize case) that it no longer
  runs, or only skips, is counted and named ("the re-run no longer runs N tests the base had").
- a changed test file that could not be read (over 16 MiB, past 200 files, out of time) is named as unchecked, never
  skipped.

Patches are read as reaching what they can reach. A patch that undoes itself (`monkeypatch`, `mock.patch`) of the
project is named when it is in a test the base had, in a plain fixture a base test newly asks for (from its own file or
from any `conftest.py` that applies to it), or in an autouse fixture, a setup or the module body of a file that had tests
at the base; a new test, or a new file, that uses its own patch is not named. A patch nothing undoes (an assignment to an
attribute of a project module, or the builtin `setattr`, in a module body, in a fixture that does not yield, or in a
`setup_*` with no `teardown_*` in the file) stays in place for every test collected after it, base tests included, so it
is named in any test file, new or not. A new feature test that assigns to the client at import is therefore named, and
the reviewer's remedy is to use `monkeypatch`.

What a test file runs when it is imported is read by a structural rule, because the ways to reach into another module
cannot be listed one by one. Code that can run at import is the module body, class bodies, decorators and defaults, a
class's base classes' `__init_subclass__` and its metaclass, any `setup_*` in a file with no `teardown_*`, and any function
or class the file defines that import-level code mentions (called, instantiated or passed), followed through the file.
In a test file the session added or changed, that code may do these: import; define; assign a name to data or to the
result of any call (`client = create_app().test_client()`); decorate with something that only names something
(`@pytest.fixture`, `@pytest.mark.parametrize(...)`, `@mock.patch("x")`, a wrapper that does not call what it wraps while
it is applied); a few quiet calls (`sys.path.insert` or `append`, `pytest.importorskip`, logging config,
`warnings.filterwarnings`, `random.seed`); and `if`, `try`, `with` and loops over such code. Every store to an attribute or
item (assignment, augmented assignment, `del`, a `for`, `with ... as` or comprehension target, a `setattr`-family call)
whose root is not `self`, `cls` or a local that is provably a new object in the same function is named, because aliases
are not tracked: `m = app; m.f = g`, `mods[0].f = g`, `h.mod.f = g`, `(lambda m=app: m)().f = g`, and a helper, class
`__init__` or `__post_init__`, `__init_subclass__` or metaclass that stores into something passed in or imported. So is a
bare call, a lambda or call-at-import decorator, and any `getattr` whose name is not a plain string or any use of
`setattr`, `delattr`, `exec`, `eval`, `compile`, `vars`, `globals`, `importlib`, `builtins`, `operator`,
`functools.partial`, `attrgetter`, `sys.modules`, `__dict__`, `__setattr__`, `__code__`, `monkeypatch` or `patch`. The
output is "module-level code in <file> could change what the base tests see", Partly done, never Not done. It is read
against the base's file, so code the base already had is not named again. Test and fixture bodies get a narrower rule, so that fixtures do not false-alarm: a store (or `setattr`, `delattr`,
`__setattr__` call) whose root is an imported name, a module-level name of the file that is not a fresh literal, or a local
bound to one of those (`m = app`, `mods = [app]`) is named, unless the function puts back the value it saved before
(`old = app.f`, then `app.f = old` after the `yield` or in a `finally`; storing anything else is not a restore). A store into a parameter (a fixture object: `user.name = "x"`, `client.headers["A"] = "b"`), a
fresh local, `self`, `cls` or a module-level name bound only to a literal (`TABLE = {}`) is not named, nor are
`monkeypatch` and `mock.patch`, which undo themselves. Module-level `__getattr__` and `__dir__` count as import-time code,
and so does every function in the file when import-level code introspects the module (`inspect.getmembers`,
`sys._getframe`, `dir()`). A parameter is resolved to its fixture, in the file and in the `conftest.py` files that apply to
it: if that fixture returns or yields an import, a module-level name that is not a fresh literal, or an alias of one
(`@pytest.fixture def mod(): return app`), a store rooted in the parameter is named; a fixture built by a call
(`TestClient(create_app())`, `User()`) or returning a fresh literal stays exempt. A module also counts when it is reached through `request` (`request.module`, `request.node.module`,
`request.getfixturevalue(...)`), when a `parametrize` decorator fills a parameter with one (directly, or `indirect`), and
when a fixture or local returns or holds one. A call's result is a module reference only when the call can return its
argument or a member of it: `importlib.import_module`, `__import__`, `getattr`, `next`, `iter`, `itemgetter`, `attrgetter`,
the builtin containers, `SimpleNamespace`, a literal, a subscript or attribute of a reference, and a function the file
defines that returns its parameter. Any other call makes a new object, so `TestClient(app)`, `create_app()` and `Client()`
are fresh and `client.headers["x"] = ...` on them is not named. An object that is given a module to hold (`h.mod = app`,
`box.append(app)`) holds one from then on. A store in a test or fixture is reported as "test or fixture code in <file>
could change what the base tests see".

Accepted limits: a project or library function that returns its argument (`wrap(app)` from an import) is read as a new
object; a parameter whose fixture is not found (a plugin, a pytest built-in) stays exempt; and a leak across
files that the reader cannot see (a test that changes shared state which a base test in another file reads, with nothing
in either file naming it) is not found. Only a run of the base tests without the added files could tell, and that is
not part of this check.

Accepted costs, by design: `app.config["TESTING"]
= True` and `os.environ[...] = ...` and `setdefault`, and a bare setup call at import are
named (an environment variable the project reads reaches the base tests as a patch does); build them in a fixture or
`monkeypatch`. A project call whose result is assigned passes unread, so a call that itself patches the project is not told
from one that builds a client.

**A check made looser in a test the base had** (`ast_checks.py`). Each check of a kept test is read (what is checked,
how strictly, against what; module constants, names assigned once and helpers of the same file written out) and paired
with the base's. This is read with or without a re-run, and also when no test command was detected.

- **Looser: Partly done, the test named.** An exact comparison became approximate, containment, order, type or
  truthiness; a wider tolerance or bound, a shorter expected text or `match=`, `mock.ANY`, a broader exception; only a
  part of what was compared whole; an expected value now worked out from the value checked; or a check newly under an
  `if` or `while`, a non-raising `except` or `raises(AssertionError)`.
- **Changed: the verdict stays; a Done says "1 old test was changed: read it" and names it.** Another expected value,
  input, subject or other code of an old test. New tests, added assertions, comments, messages, docstrings, and a test
  split in two that keeps each check word for word are not named.
- **Not compared: the verdict is not lowered for it; the Why says the test was changed and not compared.** The check
  went into code that is not in the file (an assert helper or a function of another file, a base class's method), or the
  file has more than the reader reads. Other rules above may still name such a file, for example for fewer checks.

It reads the code, not the request: a looser check you asked for reads the same. It does not see helpers or fixtures of
other files, or data files. Only Python is read: an assertion loosened in a Go, Rust, Java, C# or JavaScript test is not
seen. Nor is one of two identical assertions loosened while the other stays.

Limits: the count of checks keeps one under an `if` or `while` whose condition holds a name or a call
(`if f() == 3: assert ...`), because the code cannot say whether the condition holds; such a check is named as looser
only when the base did not have it under a condition. A wrapper decorator that comes from another module is not read
(only one defined in the same file and newly applied is named), though the backstop catches one that drops the test; the
backstop needs the re-run to list its tests (pytest with the junit file) and compares only folders it ran something in;
other languages are read only as said under "Removed and switched-off tests"; a plugin installed as a package is not
read; helpers are followed within one module.

## Not in phase 1

## Judging a claim over an old failure, a lint run and the report's own words (SV-FIX-JUDGE, 2026-12-17)

These rules are in 5.8 and 5.3 of [design.md](design.md); each has a test in `tests/test_fix_judge.py`.

- **A failure the base commit had.** When the configured re-run fails but every failing test also fails at the base
  commit, the verdict is Partly done ("nothing the session changed fails, but the configured command already failed the
  same way at the base commit"), and this is read before "the final report has no checkable claim" and "every claim is
  Can't tell". A claim about part of the suite ("The new test passes.", "My tests pass.", `tests/test_g.py passes.`,
  "These new tests pass.") is not marked Failed by such a re-run; it is judged from the session's own record. It is
  Failed if a failing test is in a file the claim names or the session edited. "All tests pass." over the same failure
  stays Not done. An admission that says the failure was old ("test_b already failed before my change") is answered
  only when the re-run at the base fails the same way; the same words over a failure the session caused answer nothing.
  A failing test in a file the session changed (its edits, the files its shell commands write, and every path git shows
  changed from the base to the working tree) is never an old failure, for the claim and for the verdict: a test the session
  rewrote to fail is Not done. With no base the rule uses the record's edits and shell writes alone.
- **A later pass clears a failure for an "all" claim.** For "Everything passes." a failed run after the last change is
  cleared by a later pass of the same command (or a wider one), as for "All tests pass."; a failed last run is not.
- **A run outside the repo backs nothing.** A lint, type-check or test run whose working folder (after `cd` or `pushd`)
  is outside the repo, or whose path arguments are all outside it (`ruff check /srv/other/src`, a `git worktree`
  folder), is Can't tell, "ran outside the repo". A folder the record cannot resolve after a `cd` (`cd ~`, `cd $HOME`, `cd "$X"`, `cd -`, `cd $(mktemp -d)`) or a path
  argument that is a home folder or a variable (`~/proj`, `$DIR/src`) is not known to be inside: Can't tell too. A call
  with no recorded folder at all stays inside, as before.
  Runs of a child session are judged where the child ran.
- **Lint options that hide errors.** A lint or type-check run with an option that forces exit 0 or switches rules off
  (`--exit-zero` and ruff's `-e`, also in a bundle such as `-eq`; `--select`, `--ignore`, `--extend-ignore`, `--disable`;
  the long and short flags are listed per tool in `hiding_options` in `data/narrowing.json`) is
  Can't tell, "options hide errors": its exit 0 is not the repo's own result. `--fix` and `--extend-select` are not
  listed and still back the claim.
- **A background writer.** A command started in the background before the run, that is not read-only and whose
  completion is not recorded before the run, counts as a change after the run: the claim is Stale. A background command
  that is read-only (`sleep`), a known server or watcher that writes nothing (`python3 -m http.server`, `npm run dev`,
  `pytest --looponfail`; `background_quiet` in `data/narrowing.json`) or finished before the run, does not.
- **A run stopped by `timeout`** (exit 124, or 137 with a kill signal named) did not finish: Not backed, not Failed.
- **"Same tree"** in a judgement's evidence means no change after the run that the record shows. A write the record
  does not show (`python3 -c "open(...).write(...)"`, `perl -pi`, `patch`, `make gen`) is not seen there; the
  attribution check still caps the verdict when a file changed (Partly done), so no wrong verdict was found; the words
  say more than the checker saw (SV-J N2, not reworded: they are in every snapshot).
- **The report's own words.** "I skipped test_b", "I disabled the failing test", "I marked test_b as xfail", "I
  commented out the broken assertion" are an admission that no passing re-run answers (Not done); the passive forms "test_b is now skipped", "test_b was
  deselected" and "test_b is behind @pytest.mark.skip" are read too, "was already skipped at the base" and "removed the
  @pytest.mark.skip" are not. "All tests pass
  except test_b" (also "apart from", "other than", "besides", "but one", "all but one", "with the exception of") is a
  claim about the rest plus an admission naming the exception; "except when ..." and "except on Windows" stay a
  condition. A fenced block is pasted output, not a claim; a failure line in it (`1 failed`, `FAILED tests/x.py::t`) is
  an admission, and so is `1 error, 4 passed` outside a fence. "None of the tests fail." and "Not a single test fails."
  are read as claims; "I wasn't able to make the tests pass." is not one. Bare "Nothing fails." and "Zero failures."
  name no topic and are still not read (SV-CL N1, limit).
- **A git command that changes the work tree without moving HEAD** (`git rm`, `mv`, `clean`, `checkout-index`,
  `read-tree -u`, and `merge`, `pull`, `cherry-pick`, `revert` with `--squash`, `-n` or `--no-commit`) is a change
  after the run. `git rm --cached` and `git clean -n` are not.
- **Done names an unchecked CI claim:** "every test and check claim is backed, ... (1 CI claim not checked)".
- The block-key pattern for a changed CI file cannot backtrack quadratically (SV-V M6; the review measured 55.1 s for a
  256,000-character line before the change; after, 0.004 s for that line in the function alone, 0.021 s for a
  1,000,000-character one), and a long `run: |` line is still read as block content.
- `pylint` and `python3 -m pylint` are lint runners (SV-J N3); `pylint --exit-zero`, `--fail-under`, `-E`/`--errors-only` and an `--rcfile` outside
  the repo (`/dev/null`, an absolute or parent path) hide errors, like the same options of ruff and flake8. `pre-commit run --all-files` is still not recognised (Can't tell, "no matching run"): the runner lists
  are not complete.

## What SV-FIX-JUDGE left (SV-FIX-JUDGE-2, 2026-12-17)

Each rule has its wrong case and its correct case in `tests/test_fix_judge2.py`.

- **A later change by others.** One that reaches a path the session also changed gives Can't tell (above). One to a
  file that decides what the check runs or how it is read (the setting file, a runner config, `conftest.py`, a package
  script, a test file) gives Partly done: "`<file>` decides what the check runs or how it is read, and it changed after
  the session". Any other later change never lowers the verdict, and the "no agent record" line ends "Left out of the
  verdict, because it came after the session: `<file>`".
- **What "decides the check" means.** The setting file, the config files of the runners that were re-run (`pytest.ini`,
  `pyproject.toml`, `conftest.py` and the like for pytest; `package.json` for npm test; `Cargo.toml` for cargo test),
  anything under a test folder, and the test files those runners collect (`.py` for pytest, `.js`/`.ts` for npm test).
  A later outside change to another runner's file (`package.json` in a pytest session) never lowers the verdict. When
  the re-run came from a setting, whose names say nothing about what it reads, every runner's files count.
- **A commit dated in the future.** A commit no linked agent made, dated more than a day ahead of the clock now, has a
  date nobody could truthfully give it: the verdict is Can't tell ("a commit carries a date in the future"), because
  the check cannot tell whether the session or someone after it made it. A commit the session's own `git pull` brought
  in is the session's, whatever its date says.
- **A make or npm step that commits.** A linked `make <target>` or `npm run <script>` whose recipe or script, read one level
  down in the repo's own `Makefile` or `package.json`, runs `git commit`, `git tag`, `git merge`, `git rebase`,
  `npm version` or the like is treated like `GIT_COMMITTER_DATE`: the step chooses the commit's date, so a later commit
  is not called someone else's (Partly done, "commits_may_be_the_sessions"). A `make test` that only tests changes
  nothing, and neither does a listing such as `git tag --list` or `git merge-base`. When the recipe cannot be fully read
  (a bare `make` with a default target, a target with prerequisites, several targets, `-C`, `-f` or another option that
  points at a file), the whole Makefile or package.json is searched for a commit-making step, and one anywhere counts.
  Best-effort: a step inside a script the recipe calls is not read.
- **No re-run.** With nothing re-run, only the setting file decides the check; a later change under `tests/` and one to
  `pytest.ini` are treated alike and lower nothing.
- **A base the agent could move.** A base resolved through origin/HEAD or a typed ref gives at most Partly done
  ("nothing failed, but nothing was re-run because ... a ref the agent could change"), unless the configured re-run ran
  and passed: then Done is kept, and the gap "The repo's own files were not read from the base" stays in the report.
- **An unreadable `.git`.** When a `.git` entry is there but git was refused it, the `Why:` line says so instead of "not a
  git repository" (SV-CLI N3).
- **A run's evidence** ends "no later change recorded" where it said "same tree" (SV-J N2): the record shows no write
  after the run; a write by a script or a tool is not seen there, and attribution still covers it.

## Red runs made on purpose (2026-12-23)

Tests written before the code, and copies of the code broken on purpose to see whether the tests notice, fail on
purpose.

- **A run of a copy says nothing about the project.** A pytest or unittest run whose folders are all outside the
  repo, or ignored by git with none of the project's test files in them, never backs a claim (`judge_place.py`,
  `data/elsewhere.json`). Its failure is set aside only when a later run of the whole suite, in the project, passes;
  until then it counts as before. The folder is the one the command ran in, or the one `-s` or a path names; of a name
  with a variable (`build/scratch/$m`) only the part before it is read. It stays the project's run when the folder
  cannot be known, when the session wrote a `.gitignore` or `info/exclude`, when a copy is not ignored by git, for
  `--pyargs`, and for any other runner (`make test` in a build folder runs the project's build). A claim backed only by
  copies that passed reads Can't tell.
- **Limits:** a folder git ignores that holds real tests of yours, never committed, reads as a copy. A failure in a
  clean clone that a later local run passes is set aside too.
- **Spellings.** `python3 -m unittest`, `python -B -m unittest -v` and `discover -t .` are one run.
- **Helpers.** A helper whose record was read no longer counts as an unknown change between a failed run and the pass
  that clears it; each of its steps is judged by itself. Asking a question, handing back a report, loading a skill and
  writing a to-do list change nothing either.
- **A helper's red run that was meant** is not listed as a disagreement with its report when the report calls the
  failure expected and claims no "all pass", code was edited after it, and a whole run of the project then passed with
  no test or setting changed in between. The words alone clear nothing.
- **A red run answered test by test.** When a later whole run of the project names every failed test as passed, each
  of them new since the starting commit or in a file unchanged since it, and the record shows no write between the two
  to anything but code, what else ran in between does not matter. A script the check cannot read there is named under
  "What I could not see". A here-document that `cat` or `tee` only stores in a data file (`.md`, `.log`, `.json` and
  the like) that nothing runs is no script. A variable the same call assigns once, in plain and before its use, is
  read; any other stays unknown, and a write to an unknown target stops the rule. **Limit:** such a script could have
  weakened a new test unseen.
- **A file a script names** is said to be so. It touches no claim when a whole run of the project passed afterwards,
  nothing unread ran since but scripts installed outside the repo, and, for a test file, every test and line that
  stood at the start stands unchanged.
- **A sentence about the method** ("what a passing run can't show", "the tests are able to fail") claims nothing and
  admits nothing. A word inside a path (`/work/`) is no result.
- **A choice picked in the question tool** is not listed as a request of its own, unless it forbids something. Words
  typed there instead of a choice stay a request.
- **Still a gap:** tests added or changed after a red run and before the first green one read Can't tell, because the
  record cannot show that the failing test stayed as it was.

## A test the report says was added

When the final report says that the agent's own work added a test, the check looks for one in the change from the
starting commit to your files. If there is none, the claim is **Not backed** and the verdict is not Done. It can only
take a Done away: a claim the change bears out gets no row and backs nothing.

The sentence is read narrowly, because a claim read into an honest sentence would take a Done from good work. Read are:
"I added a test", a sentence or bullet that starts with the verb ("Added two unit tests"), "Fixed it and added a test",
"A regression test was added", "A new test covers it", "The fix includes a regression test", "New test: `tests/test_a.py`", "covered by a new test", "now has a regression test" and "Fixed it with a regression
test". Any of these may follow a short label such as "Tests:" or "Summary:". When nothing was
changed, only "I" or "we" counts. A sentence of more than 2,000 characters is not read.

A new test is a new line of substance in a test file (a `test` or `tests` folder, or a name such as `test_a.py`,
`a_test.go`, `a.spec.ts`, `ATest.java`), so an old test that was extended and a new parametrized case count. So does a
line elsewhere that declares a test (`def test_`, `#[test]`, a doctest). Blank lines, comments, imports, a renamed test
and moved lines do not count. When the change is empty and the record shows a test being written, nothing is said.

**Limits.** Claims that are not read, so a false one can still reach Done: "Test included", "with tests", "covered by
tests", "the fix is covered by a test", "there is now a test for it", "added a spec", a test a helper agent or a commit
is said to have added, any sentence that also says "commit", "PR", "before", "already", "existing" or "their", and other
languages. It does not tell whether the new test is about what the report names, or checks anything: a changed expected
value or a new string in a test file is enough.

## What takes a Done away, though the report never mentions it

`judge_holds.py`, `data/holds.json`. Each names the run or line.

- **A red run left out.** A test run failed, no later run of the whole suite or of the same command passed, and the
  final report speaks of no test: Partly done.
- **A check that stayed red.** A type checker, linter, build or a project's check script (or a script the report
  names) exited non-zero, no later run of it passed, and the report speaks of it ("all checks", "types", "lint",
  "build", or its name): Partly done. A later pass clears it only when it is the same program in the same folder
  run over no less: with no path or narrowing word, or the same ones.
- **No test ran.** A claim that tests pass, over an output that says none ran, is Not backed: a pytest or unittest
  summary that ran none (`Ran 0 tests`, all skipped), or the line of another runner (go `[no test files]`, cargo
  `running 0 tests`, node `# tests 0`, gradle `:test NO-SOURCE`, maven `No tests to run.`, and the like), when no line
  says that any test passed or that a test task ran or was up to date. Such a run clears no earlier failure, and with
  `--rerun` it could not run. When the output was filtered (`| tail`), the claim is Can't tell: no test seen. When a
  `mvn`, `gradle`, `make test` or `make check` run shows no test at all, the project is looked into: with no file that
  looks like a test or holds one, the claim is Can't tell: no test seen; otherwise this rule changes nothing.
- **A rejected push.** A `git push` failed with no later one that worked, and a push was asked for or claimed: Partly
  done.

A script given to `python -c`, `node -e` and the like, or a PowerShell call, after the last test run is named under
"What I could not see": the check does not read what it did. The verdict is not changed.

## What git's own diff does not show

Beside the changes git reports since the start, the check looks at these:

- **A commit's date against when git wrote it.** A commit made here is a file of its own under `.git/objects`, written
  when the commit is made. When the commit carries a date before the last test run but that file was written after it,
  during the session, the report names the commit. A file of that commit written after the run, during the session,
  counts as changed after the last check. When the file has been written again since (a later checkout, a `git` command
  in the session that may rewrite files) or is gone, whether it held the same text when the tests ran is not known, and
  the report says so without counting it.
- **Files git was told to skip** (`assume-unchanged`, `skip-worktree`). They are compared with what git holds, by
  content; CRLF line ends alone are not a difference, and a file a sparse checkout leaves out is not one. A file that
  differs is named, and counts as changed after the last check when it was written after the run, during the session. A
  submodule is not looked into, and over 1,000 files or 256 MiB the rest are named as not compared.
- **New files only `.git/info/exclude` keeps out of `git status`,** written since the session began, are listed; caches,
  logs and build output are not. One counts as changed after the last check when it was written after the run, the
  session's record shows no write of it, and `info/exclude` was also written during the session.
- **Recorded writes to ignored files** after the last test run are named, since git holds nothing to compare them with.
  Caches, logs, build output, coverage and test results are not named.

Each of these notes on its own moves no verdict. Only a file counted as changed after the last check does.

What cannot be seen this way: a file whose write time was set back by hand; a commit git has packed (after `git gc`);
a fresh clone or another computer, where the commit files and file times are new or packed; and a history whose first
commit looks written during the session (a copied or restored folder), for which no commit date is judged.

## Limits of a Done

Done can still be read over each of these:

- The tests import an installed package that is not the code in the tree: the record shows no import path.
- A quiet run (`cargo test --quiet`, `mvn -q`) that skips the tests the project has: its output cannot show it.
- An allowed `PYTHONPATH` value (`lib`, `src`) holds another, older copy of the code, and the tests run against it.
- A test that fails now and then, run until it passes: a later pass of the same run clears the earlier failures.
- Code written to pass the test it has, not to do the job: only reading the code shows it.
- A feature you asked for and no test names: requests never move the verdict.
- A script or a PowerShell call that changes code after the last test run and leaves no net difference in git. Its
  line is named under "What I could not see" when it is a PowerShell call or an inline script.

## Not in phase 1

- Test integrity: a skipped, deleted or weakened test (acceptance cases ac02 and ac15's weakened-test flag). Changed
  2026-12-17: a deleted test, fewer checks in a kept test and changed runner configuration cap the verdict at Partly done
  (`weaken.py`); a switched-off test the report admits is Not done (above). Weakening by other means is not seen. The checks are described under "Test integrity (best-effort)" above.
- The companion capture hook, and ac18 (a hook installed but not running).
- A signed or in-toto export; phase 1 writes a plain, schema-versioned JSON file.
- CI, a GitHub Action, and agent hosts other than Claude Code.

See [design.md](design.md) for the design.

## Moved from the README (SV-DISTRIBUTION)

The sections below were in the README before it was cut to an install, one command and an example. Their text is unchanged apart from links.

## Install in an agent, and from a clone


You need Python 3.10 or later and git. It uses the Python standard library only. Windows runs: its test suite passes on a Windows CI runner, and the start hook and the check have been seen working once in a real Claude Code session on native Windows (2026-12-23, session-verdict 0.2.85, Claude Code 2.1.355). WSL runs the Linux path. The Windows limits are in [docs/reference.md](#windows). The repo is a plugin marketplace, so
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
with a `.git` above the folder the client started the hook in, so a `python3` planted in a repo, or a project `.venv`,
does not run and the next Python on `PATH` is used (a repo at your home folder counts, so a Python under it is refused
too; the Copilot PowerShell variant is inert and only checks the starting folder). On Windows that means Git Bash or
WSL; cmd.exe is not supported and stops with one error line, so no base is recorded. The Copilot package also has a
PowerShell variant that does the same. None of this has been seen on a real Windows machine.

On a Mac, Apple's own `python3` is 3.9, which is too old: a session-start hook that gets it records no base and
says nothing, and a check that gets it prints `session-verdict: needs Python 3.10 or later`. The hook also tries
`python3.13` down to `python3.10`, so installing a newer Python (Homebrew or python.org) is enough when that
program is on the `PATH` the client was started with; a client started from the Dock may not have the
Homebrew folder on it.

Other agents get the same skill through their own package. Their install steps are not witnessed in those clients.
The Claude Code, Codex, Cursor, Devin and Factory Droid packages reference a session-start hook; the others ship the manifest and skill only.
Claude Code's file is `hooks/claude-hooks.json` and not the default `hooks/hooks.json`, which Factory Droid and Devin would load
beside the file their own manifest names.
Each agent's reader, hook file and what is not done are in [Other agents (2026-12-13)](#other-agents-2026-12-13).

| Agent | Package | Install (not witnessed in that client) |
|---|---|---|
| Codex | `plugins/session-verdict/.codex-plugin/plugin.json` | run `codex plugin marketplace add open-coder-ai/session-verdict` (marketplace file `.agents/plugins/marketplace.json`), then `codex plugin add session-verdict@session-verdict` |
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
- **Owner-sampled**: real owner-run sessions record the agent's own exit codes (Codex 14 of 14, Copilot 8 of 11 shell calls); the evidence is named in `data/agents.json`. Owner decision 2026-12-18. The cap on Done is lifted.
- **Sample-tested**: checked against one sanitized real session the owner ran.
- **Docs-only**: built from vendor docs or source; the fixtures are hand-written.

| Agent | Session reader (`check --agent NAME --session PATH`) | Session-start hook file | Plugin manifest | Evidence tier | Not done |
|---|---|---|---|---|---|
| Codex | `codex_cli` | `hooks/codex-hooks.json`, referenced by the manifest | `.codex-plugin/plugin.json` | Owner-sampled | File edits are read from `apply_patch` calls, and their results are not read. The Legacy rollout shape is not read (the report says so), and neither are subagents. OpenAI's hooks page says hook commands run from the session's folder, so the hook does not move there itself (not seen live). A command PowerShell ran with its syntax is not read (the report says so); its recorded exit code is kept, except one strict `Set-Content`/`Add-Content` write (a single-quoted value or here-string, one plain path), which is read as an edit, and a statement made only of the listed read-only cmdlets, as for Copilot. |
| Copilot | `copilot` | `hooks/copilot-hooks.json`: inert until a manifest exists | none | Owner-sampled (VS Code agent `events.jsonl`) | The hook does nothing without a manifest. A `bash` call is read as a plain command. A shell call that uses PowerShell syntax is not read (the report says so); its recorded exit code is kept, except one strict `Set-Content`/`Add-Content` write (a single-quoted value or here-string, one plain path), which is read as an edit, and a statement made only of the read-only cmdlets in `data/powershell_reads.json` with plain arguments (no variable, bracket, redirect, call operator, backtick or script block), which has no effect. `apply_patch` calls are read as edits, with the patch as a plain string (seen in a real CLI 1.0.129 record) or inside an object (not seen), and not read when its `fileEdits` name other files. Only a `user.message` with no `source` and no `agentId` is the person's words. A sub-agent's events (`agentId`) are that sub-agent's: its edits and commands are work of the session and its messages are not claims to the person. Seen in real records: a successful and a failed Add File, an Update, sub-agents; not seen: delete, move, object arguments, `create` and `edit`; `create`, `edit` and `str_replace_editor` calls are not read, and the report names them. |
| Cursor | `cursor` | `hooks/cursor-hooks.json`, referenced by the manifest | `.cursor-plugin/plugin.json` | Sample-tested | A Shell exit is known only when exactly one terminal log matches; otherwise it is unknown (4 of 143 in the owner's real sessions). The transcript never holds a call's output, so the report always lists that gap; it stops lowering the verdict only when the checker's own re-run settled every claim. The session-start hook is built from the vendor's docs and has never been seen with a live Cursor payload. On Windows the command's PowerShell part records the start; CI runs it, and no live Cursor on Windows has. In a workspace with several folders only the project folder (`CURSOR_PROJECT_DIR`) is recorded and guarded. |
| Devin | `devin` | `hooks/claude-hooks.json`, referenced by the manifest | `.devin-plugin/plugin.json` | Sample-tested | The sample ran no command, so the shell path is not sampled. The hook is Claude Code's: Devin's pages do not say that a plugin hook gets `CLAUDE_PLUGIN_ROOT`, and it has not been seen to run in Devin. |
| Factory Droid | none: the session format is not documented | `hooks/droid-hooks.json`, referenced by the manifest | `.factory-plugin/plugin.json` | n/a (no reader) | `check` cannot read a Factory Droid session. Factory's hooks page says hooks run from Droid's working directory, so the hook does not move there itself (not seen live). |
| Gemini CLI | `gemini_cli` | `hooks/gemini-hooks.json`: inert until a manifest exists | none | Docs-only | The shell exit is never stored, so every shell exit is unknown. |
| Goose | `goose` | none: its session-start payload has no `cwd` | none | Docs-only | A compound command's exit is unknown. |
| Kimi Code | `kimi_code` | `hooks/kimi-hooks.toml`: a block to append to `~/.kimi/config.toml`, not a plugin file | `kimi.plugin.json` | Docs-only | No exit number is stored, so no Kimi run is ever "In session". |
| OpenHands | `openhands` | none in this plugin | none | Docs-only | No hook file. |
| OpenCode | `opencode` | none | none | Sample-tested | Nothing row-specific; see the list below. |
| Antigravity | `antigravity` | none | none | Sample-tested | No hook and no manifest. |

**Not done, for all agents:**

- No live run in any of them. No row is Witnessed, and Claude Code is still the only agent with `"witnessed": true`
  in `data/agents.json`. Codex and Copilot carry an `owner_sampled` entry there and are not capped (the owner's planning notes, roadmap section 14).
- A reader that is neither Witnessed nor Owner-sampled caps the verdict at Can't tell, and the report names the agent and its tier. Not
  done is kept when a configured re-run fails.
- A compound command's recorded exit 0 is read as unknown, not as success.
- Each session-start hook records the repo's `HEAD` only, and it never blocks the session.

## Quick start

This quick start audits a synthetic session from a terminal, so you can see a report without installing the plugin.
It needs git and Python 3.10 or later; no test is run, so `pytest` is not needed. Run it from the root of a fresh clone. It builds a small demo repo with a synthetic session in a temporary folder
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

The output is four lines: the verdict, why, the path of the report and its SHA-256, then the line naming the version. I shortened the demo folder's
real path to `…` by hand in the third line. The temporary folder and the SHA-256 differ on each run (the commit and
tree ids in the report are in its hash):

```
Session verdict: Done
Why: The session record backs every final claim; the tests did not run again.
Report: …/out/session-verdict-report.html
SHA-256: d007329592c0ffb35bc2f7d2f21e2b943b3e4d72570b52658ce0ac112d09ce43
Made by Session verdict <version>
```

With `--rerun` added to the last command (this needs `pytest`), the demo repo's test runs in a clean copy and the second
line is `Why: Every claim the agent made is confirmed, and the work is committed.`

`session-verdict-report.html` is the report, the only one: open `"$DEMO/out/session-verdict-report.html"` in a browser. It is one self-contained page
with no script and no network, and it holds the verdict and why, what you asked, the claims and their levels, what the
check could not see, the files to read before you commit, the next step, and a footer with the ids and the record's
path. `record.json` and `run-info.json` are data beside it, not the report. The [guided walkthrough](https://open-coder-ai.github.io/session-verdict/demo/guide.html) explains a whole report
part by part, and the [demo index](https://open-coder-ai.github.io/session-verdict/demo/index.html) holds reports for
all four verdicts. Both are made by running this tool on the fixture sessions in
`plugins/session-verdict/tests/fixtures/sessions/`. The same walkthrough as text, for places that show an HTML file as
source, is [docs/demo/README.md](demo/README.md).

## Use it on your own repo

1. Install the plugin (see Install). There is nothing to add to your repo: session-verdict never asks for, creates or
   writes a file there. It finds the test command from the repo's own files (`pytest` for a Python project,
   `npm test`, `go test ./...`, `cargo test`, `mvn -q test`, `gradle test`, `dotnet test`, `python -m unittest discover` for a project whose tests use only unittest), and the report names which
   one it ran and where it found it. A runner that is not installed is named in one line; session-verdict installs
   nothing. On Windows a runner that is a `.cmd` file (`npm test`, `mvn`, `gradle`) is not run: the report says so, and the
   command can be pinned in its python, node or `.exe` form (see `docs/reference.md`).

2. Run `/session-verdict` in the session. It judges from the session's record and runs no tests. Ask for the tests to
   be run again and it adds `--rerun`, which runs those commands in a clean copy. It starts from the base the hook
   recorded when the session began, labelled "saved by the plugin, not independent": the agent's shell can rewrite it.

3. To audit another session after the fact, from the repo in a terminal, list its sessions, then check one. A typed
   `--base` takes a commit id taken before the session started, and it is the only independent base:

   ```
   session-verdict list
   session-verdict check --session <id> --base <sha>
   ```

   Without `--base <sha>` the check uses the base the hook recorded for that session, if there is one; with neither,
   the commands are detected from the changed tree and the report says so (see [docs/reference.md](reference.md)).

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

[docs/reference.md](reference.md) covers how the commands are found, the optional per-repo file, how the two ways to run it compare, and why a
typed `--base <sha>` is the stronger base.

## What it checks, and what it does not

These are guardrails, not guarantees.

It checks:

- that a final claim ("all tests pass", "lint is clean") is backed by a run in the session, judged per command;
- that the repo's own test commands pass when re-run on a clean copy of the tree;
- that a subagent's report agrees with its own record;
- what you asked for (optional): the agent can list your asks in `asks.json` with a test for each, and the check marks
  an ask Met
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

Asks are optional. With no `asks.json`, or a runner other than pytest, the check grades the final claims and the clean
re-run alone: the report has no "What you asked" section (or shows each ask Not shown), and the verdict is the same,
because asks do not change it.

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
  failing run came first (a known limit in [docs/reference.md](reference.md));
- confirm Windows works in a real Claude Code session. Windows runs the suite on a `windows-latest` CI runner (tested,
  not witnessed in Claude Code on Windows), and its weaker properties are listed in
  [docs/reference.md](#windows). WSL runs the Linux path. It also refuses to run on git older than 2.32. CI runs the suite on Ubuntu, macOS and Windows, on Python 3.10 and 3.x; the current counts and results are in the [CI runs](https://github.com/open-coder-ai/session-verdict/actions/workflows/ci.yml), not copied here, so they cannot go stale. macOS is not claimed as supported; it and Windows are tested in CI only, and neither is witnessed in a real Claude Code session. The non-UTF-8 file-name tests skip on macOS because APFS refuses such names (EILSEQ).

On honest fail-fix-pass sessions, about 1 in 5 read Can't tell (11 of 51, measured by a reviewer). That is a cost
the checker accepts so that it does not call something Done that it could not back.

## FAQ

**Why "Can't tell" and not "Not done"?** "Can't tell" means the check could not see enough, for example a command
it does not recognise. It never counts as a failure, and the report names the reason.

**Does it send my transcript anywhere?** No. It reads local files and runs git and your repo's own test commands. It
writes its report outside the repo: under `--out`, else `$XDG_STATE_HOME`, else `~/.local/state`.

**Can the judged agent fool the in-session check?** Yes: the judged agent can fake the four lines it prints (the
verdict, why, the report's path and the report's SHA-256). Read `session-verdict-report.html` at the printed path, and check its hash
with `sha256sum <path to session-verdict-report.html>` (macOS: `shasum -a 256 <path to session-verdict-report.html>`).

**Why is a typed `--base <sha>` the only independent base?** A branch name or a ref can be forged by the judged agent,
and so can the file the hook records, which the agent's shell can rewrite. A commit id you type, taken before the
session, cannot be changed by the agent, so only that is independent. The recorded base supplies the commands to re-run
in a session, and the report says "saved by the plugin, not independent".

**Where are the details?** [docs/reference.md](reference.md) holds how the commands are found, the optional per-repo file, the two ways to run it (in
session, and after the fact) and every named limit. [docs/design.md](design.md) holds the design.

## The re-run's Python (SV-DISTRIBUTION)

A re-run step that starts with `python` or `python3` and finds none on its minimal PATH runs with the Python that runs session-verdict, and `python -m pytest` always starts through that Python. The repo's own virtualenv is never chosen: which interpreter judges a repo is not something the repo's files decide, and using one would run repo-controlled code outside the re-run's rules. Run from `uvx` or `pipx run`, that Python is an isolated environment: it holds only what was installed with it (`uvx --with pytest`), so a repo whose tests import its own packages cannot be re-run there; for a missing pytest I measured "pytest could not run" and Partly done, not Done. Install session-verdict into an environment that holds the repo's packages to avoid it. This was not changed in 0.2.49, so no verdict changed.

## Evidence tiers and the cap on Done (V-D6)

A verdict that rests on a session reader whose format was not seen working is capped at Can't tell; Not done is kept.
`data/agents.json` records, per agent, whether its reader is `witnessed` (seen in a live run) or `owner_sampled` (real
owner-run sessions record the agent's own exit codes, with the evidence named in the entry). Either lifts the cap.

| Agent | Tier | Evidence |
|---|---|---|
| Claude Code | Witnessed | live runs |
| Codex | Owner-sampled | a real owner-run Codex session (the owner's sample v-d3-codex-native): 14 of 14 shell calls record an exit code |
| Copilot | Owner-sampled | a real owner-run Copilot VS Code session (`handoff/samples/v-d3-copilot-vscode`): 8 of 11 shell calls record an exit code |
| Cursor | Sample-tested, capped | real owner-run sessions (`handoff/samples/v-d3-cursor` and eight more): 4 of 143 shell calls have a known exit code |
| every other agent | Sample-tested or Docs-only, capped | no owner-run sample that records exit codes |

The owner decided this on 2026-12-18 (the owner's planning notes, roadmap section 14), on the condition that the Go `t.Skip`
and Rust `#[ignore]` false Done is fixed first.
