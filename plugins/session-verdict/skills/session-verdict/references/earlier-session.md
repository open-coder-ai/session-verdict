# Checking an earlier session

This applies only when the user names another session: a session id, or the path of a transcript file
(`<id>.jsonl`).

- **The user names an id or a transcript path.** Skip "What you asked" of SKILL.md: write no `asks.json` for the running session,
  and do not make its folder. Run this one command from the top of the repo that session worked in (that is `<repo>`), with the id or path
  as the user gave it between the single quotes, and no other option unless the user typed one (for example `--base <sha>`) besides the agent flag. Never use
  `--in-session` for it:

  ```
  cd -- '<repo>' && python3 -I '<base>/../../scripts/session-verdict' check --session '<id or path>' <agent>
  ```

  Print the four lines and the version line after them, and give the user `session-verdict-report.html`, as under "The check" in SKILL.md. If the command fails, print its output
  unchanged and say that it failed.
- **The user says "the previous session" or "the last session" with no id.** Do not guess which one. Run `list` from the
  top of the repo, show the candidates it prints, and ask the user which one to check. Run `check --session` only after
  the user names one. `list` reads Claude Code's sessions only, and takes no agent flag: in any other client do not run
  it; ask the user for the session's id or the path of its file, and run `check --session` with that.

  ```
  cd -- '<repo>' && python3 -I '<base>/../../scripts/session-verdict' list
  ```

- A reopened cloud session comes back under a new id, and the old session's record may be gone. If the check says it
  cannot find the session or its base, print that and stop; do not pick another session.
