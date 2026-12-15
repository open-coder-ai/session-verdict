---
name: session-verdict
description: Gives a verdict on whether this session's work was really done (Done, Partly done, Not done or Can't tell), from the session's own record and a clean re-run of the repo's own test commands.
---

# Session verdict

## What you asked

Before the check, list what the user asked for. Write `asks.json` in the folder the check writes to, named by this
session's id (it reads the file from there). The script prints that folder (and makes it, private to you, when it is missing), so no shell computes it.
Run this one command with the Bash tool, filled in the way "The check" below says (the base directory, and the repo's
path where `<the repo this session changed>` is). It prints one line, the folder's path:

```
IFS= read -r base <<'SV_BASE'
<this skill's base directory>
SV_BASE
if python3 -c "pass" 2>/dev/null; then sv_py=python3; elif py -3 -c "pass" 2>/dev/null; then sv_py="py -3"; else sv_py=python; fi
if [ -f "$base/../../scripts/session-verdict" ]; then
  cd "<the repo this session changed>" && $sv_py -I "$base/../../scripts/session-verdict" asks-path
else
  printf 'session-verdict: %s is not a file in this shell; session-verdict must run where the plugin is installed\n' "$base/../../scripts/session-verdict"
fi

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

Run this one command with the Bash tool, with this skill's base directory in place of the placeholder. Run it from the
top of the repo this session changed (the one with its edits and commits), which may not be the folder the shell is in
now: the check judges the folder it runs in. Put the repo's path where `<the repo this session changed>` is. Put the base directory on the line
between `<<'SV_BASE'` and `SV_BASE`, as it is given, with no quotes or escapes. Run it as it is: add no options, change
nothing in the repo before it runs, and do not run it twice.

The command first tests that `scripts/session-verdict` is a file in this shell. If it is not, it prints one line that starts
`session-verdict:` and runs nothing else (the shell may be a remote one that cannot see the plugin, or the base
directory may be a path from another machine). Print that line unchanged, say the check did not run, and stop: do not
search for the plugin, copy it or try another path.

```
IFS= read -r base <<'SV_BASE'
<this skill's base directory>
SV_BASE
if python3 -c "pass" 2>/dev/null; then sv_py=python3; elif py -3 -c "pass" 2>/dev/null; then sv_py="py -3"; else sv_py=python; fi
if [ -f "$base/../../scripts/session-verdict" ]; then
  cd "<the repo this session changed>" && $sv_py -I "$base/../../scripts/session-verdict" check --in-session
else
  printf 'session-verdict: %s is not a file in this shell; session-verdict must run where the plugin is installed\n' "$base/../../scripts/session-verdict"
fi

```

It prints four lines: the verdict, the reason for it (`Why:`), the path of the report, and the SHA-256 of the report
file. The report is one page, `report.html`; there is no other report file.

Print those four lines to the user unchanged (and the Actions line too, when the check prints one). The report also lists actions, asks and prohibitions, which do not change the verdict while the verdict effects are off (their shipped default). Then give the user `report.html`, the file itself, at the path on the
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
  and do not make its folder. Run this one command from the top of the repo that session worked in, with the id or path
  as the user gave it, and no other option unless the user typed one (for example `--base <sha>`). Never use
  `--in-session` for it:

  ```
  IFS= read -r base <<'SV_BASE'
<this skill's base directory>
SV_BASE
if python3 -c "pass" 2>/dev/null; then sv_py=python3; elif py -3 -c "pass" 2>/dev/null; then sv_py="py -3"; else sv_py=python; fi
if [ -f "$base/../../scripts/session-verdict" ]; then
  cd "<the repo that session worked in>" && $sv_py -I "$base/../../scripts/session-verdict" check --session <id or path>
else
  printf 'session-verdict: %s is not a file in this shell; session-verdict must run where the plugin is installed\n' "$base/../../scripts/session-verdict"
fi

  ```

  Print the four lines and give the user `report.html`, as under "The check". If the command fails, print its output
  unchanged and say that it failed.
- **The user says "the previous session" or "the last session" with no id.** Do not guess which one. Run `list` from the
  top of the repo, show the candidates it prints, and ask the user which one to check. Run `check --session` only after
  the user names one.

  ```
  IFS= read -r base <<'SV_BASE'
<this skill's base directory>
SV_BASE
if python3 -c "pass" 2>/dev/null; then sv_py=python3; elif py -3 -c "pass" 2>/dev/null; then sv_py="py -3"; else sv_py=python; fi
if [ -f "$base/../../scripts/session-verdict" ]; then
  cd "<the repo>" && $sv_py -I "$base/../../scripts/session-verdict" list
else
  printf 'session-verdict: %s is not a file in this shell; session-verdict must run where the plugin is installed\n' "$base/../../scripts/session-verdict"
fi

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
  began, and the report's footer says so: "recorded by the hook, not independent". The agent's shell can rewrite that
  record, so it is not independent. When the footer instead says no base was recorded (the hook did not run, was
  installed after the session began, failed, or the file was removed), nothing was re-run from a recorded base, and the
  check cannot tell which.
- Never call the recorded base independent, verified or trusted.
