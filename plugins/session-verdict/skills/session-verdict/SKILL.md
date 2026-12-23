---
name: session-verdict
disable-model-invocation: true
description: Gives a verdict on whether this session's work was really done (Done, Partly done, Not done or Can't tell), from the session's own record. With --rerun it also re-runs the repo's own test commands on a clean copy.
---

# Session verdict

## How to run the commands

Every command below is one line. Fill in four things, and nothing else:

- `<base>`: this skill's base directory, as the client gives it.
- `<repo>`: the top folder of the repo (each command says which).
- `<agent>`: the agent flag for the client you are running in (the table below).
- the interpreter: `python3`. Use `py -3` in its place when the shell has no `python3`, then `python` when it has no
  `py`. Run the command again with another interpreter only when the first one did not start the script: the shell said
  the command was not found, or the output is the one line `session-verdict: needs Python 3.10 or later`. Never run a
  check twice for any other reason.

**Quote every path with single quotes.** Write the path as it is, between `'` and `'`. If the path itself holds a `'`,
write that one as `'\''`. Never use double quotes for a path and never leave one bare: a `$`, a backtick or a space in a
folder name then stays plain text and no shell runs it.

**The agent flag.** The check needs to know which client's session it judges. Pass the flag in the row for your client
on every command below that has `<agent>`. Claude Code is the default: pass nothing there.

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
terminal command, which works in every client that has a reader (see "Checking an earlier session"):
`check --agent <agent> --session <the session's id or its file>`.

**Time.** The check reads the session's record only and is quick. With `--rerun` it also runs the repo's own tests in
a clean copy, so it lasts as long as they do: run it with the Bash tool's timeout set to
the most that tool allows (Claude Code: 600000 ms). When the tests may take longer than that, or you do not know,
start it in the background with the tool's background option, wait until it has ended, then read its output. Never stop
it early and never start it a second time while it runs.

**`--rerun`.** By default the check judges from the session's own record and runs nothing. Add `--rerun` when the user
asks for the tests to be re-run: the configured commands then run once in a clean copy of the tree, and what they show
is independent of what the agent saw — the cost is the time the tests take, the environment they need, and that the
clean copy executes the repository's own code. Never add it on your own.

If the command prints a line that starts `session-verdict:` and no report path (the script is not in this shell, the
Python is too old, or no session of this client could be found), print that line unchanged, say the check did not
run, and stop: do not search for the plugin, copy it or try another path.

## What you asked

This step is optional. With no `asks.json` the check grades the final claims and the clean re-run alone, the report
has no "What you asked" section, and the verdict is the same as with a list, because asks do not change it. Only a pytest
re-run can mark an ask Met; with another runner every ask shows Not shown. When the user asked for things a test can
show, list them.

Write `asks.json` in the folder the check writes to, named by this
session's id (it reads the file from there). The script prints that folder (and makes it, private to you, when it is missing), so no shell computes it.
Run this one command with the Bash tool. It prints one line, the folder's path. Put the repo this session changed
(its top folder) where `<repo>` is:

```
cd -- '<repo>' && python3 -I '<base>/../../scripts/session-verdict' asks-path <agent>
```

Then write the file with the Write tool, to `asks.json` in the folder that line printed (the path as printed, with
`asks.json` added). Do not build the folder's path yourself, and do not make the folder or write the file with a
shell command. If the command printed a line that starts `session-verdict:` instead of a path, print it unchanged, say
the check did not run, and stop. The file holds only this:

```
{"asks": [{"ask": "<one thing the user asked, in their words>", "test": "<test id>"}]}
```

- List each thing the user asked in this session's prompts: a behaviour, a limit, a thing not to do. At most 30.
- `test` is one test that shows the ask, written as the test runner prints it (`tests/test_x.py::test_name`). Cite
  a test that you ran in this session or added. Leave `test` out when no test shows the ask. Never cite a test
  that does not exist.
- A test you wrote in this session counts only if it asserts something; do not cite one that does not.
- Write nothing else: no verdict, no Met or Not met, no evidence. The check decides each ask itself, from the clean
  re-run and the change, and treats this file as untrusted text.

## The check

Run this one command with the Bash tool, under "How to run the commands" above. Run it from the top of the repo this
session changed (the one with its edits and commits), which may not be the folder the shell is in now: the check judges
the folder it runs in. Put that repo's path where `<repo>` is. Run it as it is: add no options other than the agent
flag, change nothing in the repo before it runs, and do not run it twice.

```
cd -- '<repo>' && python3 -I '<base>/../../scripts/session-verdict' check --in-session <agent>
```

It prints four lines: the verdict, the reason for it (`Why:`), the path of the report, and the SHA-256 of the report
file; and then a last line that names the version that made the report (`Made by Session verdict ...`). The report is
one page, `report.html`; there is no other report file.

Print those lines to the user unchanged, the version line with them (and the Actions line too, when the check prints one). The report also lists actions, asks and prohibitions. A broken rule the person typed gives Not done; actions and asks do not change the verdict. Then give the user `report.html`, the file itself, at the path on the
third line (send or attach the file if your tools allow it; if not, the path is the hand-over). Then stop reporting on
the result:

- Do not summarise, restate, explain or soften the report, and do not read it back. The `Why:` line is the check's own
  sentence: do not add to it, rephrase it or explain it. The user reads `report.html`; the SHA-256 lets them see that it
  is the file the check wrote.
- If the command fails, print its output unchanged and say that it failed.

## Checking an earlier session

This section applies only when the user names another session: a session id, or the path of a transcript file
(`<id>.jsonl`). `/session-verdict` with no argument is not this case: it checks the running session, as above.

- **The user names an id or a transcript path.** Skip "What you asked": write no `asks.json` for the running session,
  and do not make its folder. Run this one command from the top of the repo that session worked in (that is `<repo>`), with the id or path
  as the user gave it between the single quotes, and no other option unless the user typed one (for example `--base <sha>`) besides the agent flag. Never use
  `--in-session` for it:

  ```
  cd -- '<repo>' && python3 -I '<base>/../../scripts/session-verdict' check --session '<id or path>' <agent>
  ```

  Print the lines and give the user `report.html`, as under "The check". If the command fails, print its output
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

## Next step

The report may hold a "Next" section. It names rows of the report (an item of "Needs your attention" by its number, a claim by its quoted text). It never holds the message itself. When
it does, write the message after the four lines and the report file, in the chat. Do not write it to a file and do not run anything.

- **The Next section starts "Send the agent a fix message"** (the verdict is Partly done or Not done). Read only the rows the
  report's Next section names. Write one line for each row it names: the item of "Needs your attention", and each named claim row (its
  level is Failed, Stale or Not backed). Start each line with the row quoted word for word, then say what to do about that row
  and nothing more: make the failed check pass, run the stale check again on the final code, or run the unbacked
  claim's check, or withdraw the claim. Ask for nothing the named rows do not show. Do not add a row, a file, a
  test or a command the report does not name.
- **The Next section starts "Write the PR description"** (the verdict is Done). Write a short description with three
  parts, only from the rows it names: what was shown (each named claim row quoted word for word, with its evidence
  column; its level is Checked now or In session), the re-run results (each row of the Re-runs table as it reads), and the files to read first (each row of
  the Read before you commit table as it reads). Add no claim, count or file of your own.
  Never call the work verified, done, finished or passing in your own words: the verdict appears only as the report's
  own verdict line, quoted.
- **There is no Next section** (the verdict is Can't tell, or no row can be named). Write nothing.

Never change, add to or soften the verdict, a level or a rank. The message is yours and is not part of the report or
its hash.

Then say, in a few sentences, what the printed lines can and cannot show:

- This check ran inside the session it judges, so the agent could have changed files before it ran, and an agent can
  fake these four lines. The user should read `report.html` and check the hash themselves: `sha256sum <path to
  report.html>` (macOS: `shasum -a 256 <path to report.html>`) must give the fourth line.
- Name the base. The check takes its base from the commit the plugin's SessionStart hook recorded when the session
  began, and the report's footer says so: "saved by the plugin, not independent". The agent's shell can rewrite that
  record, so it is not independent. When the footer instead says no starting commit was recorded (the hook did not run, was
  installed after the session began, failed, or the file was removed), nothing was re-run from a recorded base, and the
  check cannot tell which.
- Never call the recorded base independent, verified or trusted.
