# Re-running the tests (`--rerun`)

**`--rerun`.** By default the check judges from the session's own record and runs nothing. Add `--rerun` when the user
asks for the tests to be re-run: the configured commands then run once in a clean copy of the tree, and what they show
is independent of what the agent saw — the cost is the time the tests take, the environment they need, and that the
clean copy executes the repository's own code.

**Time.** With `--rerun` the check also runs the repo's own tests in
a clean copy, so it lasts as long as they do: run it with the Bash tool's timeout set to
the most that tool allows (Claude Code: 600000 ms). When the tests may take longer than that, or you do not know,
start it in the background with the tool's background option, wait until it has ended, then read its output. Never stop
it early and never start it a second time while it runs.
