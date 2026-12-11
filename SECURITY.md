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

These are guardrails, not guarantees. Behaviour that contradicts this list is in scope for a report.
