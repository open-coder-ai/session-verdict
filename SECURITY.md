# Security

## Reporting a vulnerability

Please do not open a public issue for a vulnerability. Use GitHub's private vulnerability reporting for this
repository (the Security tab, "Report a vulnerability"). Include the version, the command you ran and a minimal
transcript or repo that shows the problem. A report is read as soon as a maintainer can; no response time is promised.

## What the checker trusts

- A re-run executes the change's own code (its tests, test configuration and build scripts). It gets a minimal
  environment, which narrows what that code sees. **It is not a sandbox.**
- The commands to re-run are read from a base commit when there is one to trust (`--base <sha>`, else the one the hook
  recorded), never from a ref name. With none, or when that commit holds no test setup, they are detected from your
  changed files, which the agent could have edited, and the report says so. A `.session-verdict.json` in the changed
  files is never read. A settings file of yours in session-verdict's state folder is used first when present, except with
  a typed `--base <sha>`. `--base <sha>` is the only independent base.
  The recorded one is a file the judged agent's shell can rewrite: an agent can forge it
  and get a weak command re-run, and the check cannot detect that, so the report calls it "saved by the plugin, not
  independent". A check run
  in the session is not independent either: the agent can fake the four printed lines, so read `session-verdict-report.html` and check
  its SHA-256.
- **The code under test can fake its own result.** The re-run runs the change's code in the same process as the test
  runner, so that code can rewrite pytest's results file, print a runner's summary and exit 0. The re-run makes this
  harder, not impossible: pytest and unittest start through a launcher the repo cannot shadow (the repo's folder joins
  `sys.path` only after pytest has loaded its plugins, so a repo-local `*.dist-info` or `*.egg-info` entry point is not
  loaded), and write each test result to a pipe as it happens, so a failure the runner reported stays on record even if
  the code later rewrites the results file; a pass the output claims but the record does not show is not a pass. A
  record that agrees with a pass is not confirmation: the per-test record came from the same process and can be forged
  too. A changed source file that adds
  `os._exit`, `atexit` or a name for the results file caps the verdict at Partly done with the file named
  (best-effort: it does not look for every way). Treat a green re-run of code the agent wrote as evidence, not proof.
- **The re-run trusts what is outside the repo.** Every program on its `PATH` (minus entries inside the repo) runs as
  you, so a `python`, `pytest`, `npm` or `cargo` that the judged agent placed in a `PATH` folder under your home, or a
  toolchain it changed under `~/.rustup`, `~/.pyenv`, `~/.asdf` or `~/.volta`, is what the "independent" re-run uses.
  The step has your network (it is not restricted) and your user's file rights, and the toolchain folders are writable
  from it. Recorded events (`events.jsonl` in the state folder) that a session not run by Claude Code is judged from
  are a file the agent's shell can write, like the recorded base: a recording is as forgeable as the recorded base,
  and the report says so.
- **The re-run works in a copy that knows nothing of your repo.** The copy has no `origin` or other remote, no
  alternates, no worktree link and no reflog line naming your repo, so code in it cannot push to, fetch from or
  commit in your repo by way of the copy. Code running as you can still find the repo by other means (the checker's
  own command line, or `/proc/<ancestor>/cwd`), so the check records your repo's HEAD, branches, index, git config, every
  file at the top of `.git` and under `.git/hooks`, `.git/info` and `.git/objects/info`, the content of every uncommitted
  file, every other file in `.git` except `objects/` and `logs/` (`rebase-merge/`, `sequencer/`, `modules/`,
  `worktrees/`, `refs/`), and the size, modification time, status-change time and inode of every ignored file
  (`.venv/`, build output) before the re-run and again after it. Any difference ends the check as Can't tell, naming what moved ("the repo changed while the check ran");
  more than 200,000 ignored files is also Can't tell ("could not check all files"). A change you make yourself during
  a check reads the same way. **Writes outside the repo cannot be seen** (`../outside.txt`, your home, `/tmp`): the
  re-run runs the project's code with your own permissions, and that is the trust you give it.
- **The Python's site-packages and the toolchain folders are shared.** Before and after any setup steps and again after
  the re-run, the checker records the path, size, modification time and status-change time of every file under the
  site-packages of each Python the steps start (at most 3; `.pyc` files included; about 0.3 s each time for 30,000
  files, measured). A new, edited or removed file (a `.pth`, `sitecustomize.py`, an installed package's `runner.py`, a
  `.pyc` that was there before) is Can't tell, naming it. The one exception is a new `.pyc` in `__pycache__` that
  Python writes itself: named `<module>.<tag>.pyc`, beside a `.py` that did not change, with a timestamp header of that
  Python's magic and the source's mtime and size. **A forged `.pyc` with such a header, for a module that had none, is
  not seen.** Setup steps may install into site-packages, so the end is compared with the look taken after them; but
  when setup changed anything there, the run at the base (which starts with the same files) is not made, no row says
  "fails at the base", and the failed row says why. The base run's folder has a random name with no fixed prefix. **It
  does not see:** a 4th
  Python and up; Pythons the tests start themselves; writes outside the repo and these folders; `RUSTUP_HOME`,
  `PYENV_ROOT`, `ASDF_DATA_DIR` and `VOLTA_HOME` (a planted shim or toolchain there is used by the base run too);
  anything else on your `PATH`; and the forged result of R2 above.
- Cleanup of processes a re-run starts is best effort; see [docs/reference.md](docs/reference.md).
- The checker clones and checks out the repo it judges, which git itself must handle safely. Use a git that carries
  the fixes for clone and checkout vulnerabilities (the maintained 2.39.4 or later, or your distribution's patched
  package); the checker's own floor (2.32, for `GIT_CONFIG_GLOBAL`) only says the git is new enough to run it.
- The transcript a check reads (Claude Code's under `~/.claude/projects`, and Cursor's and Antigravity's stores) is
  the judged agent's own record, in a file its shell can rewrite. It is read as written: the checks on its id chain
  and timestamps do not survive an in-place rewrite that keeps them. Only the re-run is independent of it. The readers
  take an exit code only from where the harness writes it: a typed field, the end of a notification's summary, the
  tool's fixed header lines, or the final block of a finished command's terminal log. Text the agent wrote elsewhere
  (a Bash description, a subagent's report, a command's output) never supplies one. That holds for the formats the
  readers were built on; no reader but Claude Code's has been seen in a live run, so a format that differs from them
  is not covered, and the verdict of such a reader is capped (README, "Not done, for all agents").
- What the hooks record (`record-event`, `--raw` included) has secret-shaped text replaced before it is written. That
  is best effort, as in the report; old session folders under the state folder are not deleted for you. The `n` of a
  recorded line is not unique when hooks run at the same moment.

These are guardrails, not guarantees. Behaviour that contradicts this list is in scope for a report.
