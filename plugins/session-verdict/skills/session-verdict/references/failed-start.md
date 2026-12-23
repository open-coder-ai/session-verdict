# The script did not start

The interpreter is `python3`. Use `py -3` in its place when the shell has no `python3`, then `python` when it has no
`py`. Run the command again with another interpreter only when the first one did not start the script: the shell said
the command was not found, or the output is the one line `session-verdict: needs Python 3.10 or later`.

Never run a check twice for any other reason. When no interpreter starts the script, or it still prints a
`session-verdict:` line and no report path, print that line unchanged, say the check did not run, and stop: do not
search for the plugin, copy it or try another path.
