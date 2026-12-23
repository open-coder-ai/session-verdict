---
name: session-verdict
disable-model-invocation: true
description: Gives a verdict on whether this session's work was really done (Done, Partly done, Not done or Can't tell), from the session's own record. With --rerun it also re-runs the repo's own test commands on a clean copy.
---

# Session verdict

Use it when the user asks whether a session's work was really done: this session's, or one they name.
It gives a verdict from the session's own record; it is not a code review and it fixes nothing.

## Always

- Print the check's four lines to the user unchanged, and the line after them that names the version (and the Actions
  line too, when the check prints one).
- Do not summarise, restate, explain or soften the report, and do not read it back. The `Why:` line is the check's own
  sentence: do not add to it, rephrase it or explain it. The user reads `session-verdict-report.html`; the SHA-256 lets them
  see that it is the file the check wrote.
- If the command fails, print its output unchanged and say that it failed.
- If a command did not start the script (the shell said the command was not found, or the output is the one line
  `session-verdict: needs Python 3.10 or later`), then before you run anything again read
  `<base>/references/failed-start.md`. Never run a check twice for any other reason, and never stop it early.
- If the command prints a line that starts `session-verdict:` and no report path (the script is not in this shell, the
  Python is too old, or no session of this client could be found), print that line unchanged, say the check did not
  run, and stop: do not search for the plugin, copy it or try another path.
- The check runs nothing of the repo's unless it has `--rerun`. Add `--rerun` only when the user asks for the tests to
  be re-run, never on your own. Before you run a check with it, read `<base>/references/rerun.md`.
- Never guess which session the user means.

After a shortened conversation, read this file again before you go on; files you had read are gone too.

## Before the first command

1. **Not in Claude Code?** Read `<base>/references/other-clients.md` before you run anything: it gives your `<agent>`
   flag and what the check cannot do there. The in-session check cannot judge any other client's session: say so plainly.
2. **The user names another session** (a session id, the path of a transcript file, "the previous session" or "the last
   session")? Read `<base>/references/earlier-session.md` and follow it in place of "What you asked" and "The check" when so.
   Never use `--in-session` for it. `/session-verdict` with no argument is not this case: it checks the running session.

## How to run the commands

Every command is one line. Fill in four things, and nothing else:

- `<base>`: this skill's base directory, as the client gives it. The `references/` files named here are in it.
- `<repo>`: the top folder of the repo (each command says which).
- `<agent>`: in Claude Code leave it out, no flag; in another client, the flag from step 1 above.
- the interpreter: `python3`.

**Quote every path with single quotes.** Write the path as it is, between `'` and `'`. If the path itself holds a `'`,
write that one as `'\''`. Never use double quotes for a path and never leave one bare.

## What you asked

This step is optional. With no `asks.json` the check grades the final claims and the clean re-run alone, the report
has no "What you asked" section, and the verdict is the same as with a list, because asks do not change it. Only a pytest
re-run can mark an ask Met; with another runner every ask shows Not shown. When the user asked for things a test can
show, list them.

Write `asks.json` in the folder the check writes to, named by this session's
id. The script prints that folder, and makes it when it is missing.
Run this one command with the Bash tool. It prints one line, the folder's path. Put the repo this session changed
(its top folder) where `<repo>` is:

```
cd -- '<repo>' && python3 -I '<base>/../../scripts/session-verdict' asks-path <agent>
```

Then write the file with the Write tool, to `asks.json` in the folder that line printed (the path as printed, with
`asks.json` added). Do not build the folder's path yourself, and do not make the folder or write the file with a
shell command.
The file holds only this:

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
one page, `session-verdict-report.html`; there is no other report file.

Print the lines as under "Always". The report also lists actions, asks and prohibitions. A broken rule the person typed gives Not done; actions and asks do not change the verdict. Then give the user `session-verdict-report.html`, the file itself, at the path on the
third line (send or attach the file if your tools allow it; if not, the path is the hand-over). Then stop reporting on
the result, as under "Always".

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
  fake these four lines. The user should read `session-verdict-report.html` and check the hash themselves:
  `sha256sum <path to session-verdict-report.html>` (macOS: `shasum -a 256 <path to session-verdict-report.html>`) must give the fourth line.
- Name the base. The check takes its base from the commit the plugin's SessionStart hook recorded when the session
  began, and the report's footer says so: "saved by the plugin, not independent". The agent's shell can rewrite that
  record, so it is not independent. When the footer instead says no starting commit was recorded (the hook did not run, was
  installed after the session began, failed, or the file was removed), nothing was re-run from a recorded base, and the
  check cannot tell which.
- Never call the recorded base independent, verified or trusted.
