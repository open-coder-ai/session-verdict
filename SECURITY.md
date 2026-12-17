# Security

## Reporting a vulnerability

Please do not open a public issue for a vulnerability. Use GitHub's private vulnerability reporting for this
repository (the Security tab, "Report a vulnerability"). Include the version, the command you ran and a minimal
transcript or repo that shows the problem. A report is read as soon as a maintainer can; no response time is promised.

## What the checker trusts

- A re-run executes the change's own code (its tests, test configuration and build scripts). It gets a minimal
  environment, which narrows what that code sees. **It is not a sandbox.**
- The commands to re-run are read only from a base commit, never from the change under review and never from a ref
  name: a commit id you pass with `--base <sha>` (the only independent base), else the commit the plugin's SessionStart
  hook recorded for the session. The recorded one is a file the judged agent's shell can rewrite: an agent can forge it
  and get a weak command re-run, and the check cannot detect that, so the report calls it "recorded by the hook, not
  independent". A typed `--base <sha>` is the only independent base. A check run
  in the session is not independent either: the agent can fake the four printed lines, so read `report.html` and check
  its SHA-256.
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
