Synthetic, written by hand from the vendor source (OpenHands/software-agent-sdk@f6981870a2d10487edd3b577fca6a5f3cb69dd5f,
read 2026-12-13); no real OpenHands session was seen. `conversation/` follows the SDK's folder shape: `base_state.json`
and `events/event-<idx>-<id>.json`, one event per file. It holds a failing test run (exit 1), `sys.exit(3)` (exit 3), a
compound command that recorded 0, a command with no recorded exit, a `file_editor` edit, a passing run, a commit and a
`finish` message, plus an event kind the reader does not know (`FutureEvent`).
