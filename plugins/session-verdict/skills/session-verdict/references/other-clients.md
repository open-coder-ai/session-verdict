# Clients other than Claude Code

**The agent flag.** Pass the flag in the row for your client
on every command that has `<agent>`. Claude Code is the default: pass nothing there.

| You are running in | Pass |
|---|---|
| Claude Code | nothing |
| Codex | `--agent codex_cli` |
| Cursor | `--agent cursor` |
| Devin | `--agent devin` |
| Factory Droid | `--agent factory_droid` |
| Kimi Code | `--agent kimi_code` |

For any other client, pass `--agent` with its name from the `agents.json` file in the plugin's `data` folder. Never
guess one.

**What the in-session check can do outside Claude Code.** Only Claude Code gets a verdict on the running session from
`--in-session`: it is the one client whose session the check reads. In every other client in the table, `--in-session`
does not read the session (not even Kimi Code's, when the session-id variable its check names is set). It re-runs the
repo's own tests and prints `Can't tell`, because it has no record of what the agent asked or said. The report and the
`asks.json` you wrote are in the session's own folder, but the asks are not judged. For those clients the check also has
to find the running session among the bases recorded for this repo: it takes only one written by that same client, and
never one another client recorded. When it cannot find exactly one, it prints one `session-verdict:` line and checks
nothing. Either way, say plainly that the in-session check cannot judge this client's session. A verdict on it needs the
terminal command, which works in every client that has a reader:
`check --agent <agent> --session <the session's id or its file>`.
