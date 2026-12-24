# session-verdict demo

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/guide-dark.png">
  <img alt="The guide page: a whole report with a numbered note beside each part" src="img/guide-light.png">
</picture>

The picture is the styled guide page (`guide.html`). GitHub shows an HTML file as source code, so this page tells the
same walkthrough in Markdown. The styled pages are published on GitHub Pages:
[the guide](https://open-coder-ai.github.io/session-verdict/demo/guide.html) and
[all demo reports](https://open-coder-ai.github.io/session-verdict/demo/index.html).

## What a report from a real session looks like

After a coding session, `session-verdict` writes one report that says whether the agent's work was really done: the
page `session-verdict-report.html` (the styled page in the picture). It prints four lines (one more when the session claimed an action, the Actions line, and one more when something touched safety): the verdict, why, the report's path and its
SHA-256; a last line names the version. This walkthrough shows one whole report as text and explains every part of it: what it shows, where its
evidence comes from, and what you do with it.

> **This is a fixture, not your session.** It is a small recorded-shape session built for this demo (`partial-rerun-fails`),
> checked by the real tool. Your own report has the same parts, with your session's rows.

## The report, part by part

### 1. The verdict and its line

**Session verdict: Not done**

**Why:** Your `test` command fails on a fresh copy of your code.

> **Shows.** One of four words (Done, Partly done, Not done, Can't tell) and the one rule that decided it. Here the configured `test` command fails in a clean copy, so the verdict is Not done.
>
> **Evidence.** Checked by the tool now, and read from the session. A failing re-run is the first rule, so it decides before anything the agent wrote is looked at; nothing the agent wrote can lift the verdict.
>
> **You.** Read this first. Done means every final claim is backed, the re-runs pass and the work is committed. It does not mean the work is right. Anything else, read the sections below.

### 2. Do this next

Ask the agent to fix the failing `test` command.

Copy this message to the agent:

Fix these. Then run the checks again and report the exact result: (1) test fails now. It passed in the session (record line 8) but fails on a fresh copy: exit 1. It may have needed something outside the project.

> **Shows.** The one next step, as something to do, at the top of Start here. The item it answers is under it, then the message to copy to the agent when there is one. When there are more steps, "and N more" opens them, at most three in all. A Done with nothing to fix has none.
>
> **Evidence.** Taken from Needs your attention and from the next step of each gap. It adds no fact.
>
> **You.** Do it, or send the message to the agent. Then check again.

### 3. In short

yes Followed your instructions: nothing you typed was broken or left open.

no Did what it said: your `test` command fails on a fresh copy of your code.

> **Shows.** Followed your instructions, and Did what it said: each yes, no or not sure, with the reason. On Start here, under the next step.
>
> **Evidence.** Your rules, what you asked and the claims, as judged elsewhere on the page. Yes is said only when something was checked and nothing speaks against it.
>
> **You.** Read no and not sure first. They do not change the verdict by themselves.

### 4. What you asked

You asked: "Add CSV export to the invoices table. Include the tax column, and export only the rows that match the filters the user has set."

| Status | Ask | Evidence |
| --- | --- | --- |
| Not shown | CSV export of the invoices table | `tests/test_export.py::test_downloads_a_csv` is not among the tests that ran again |
| Not shown | Include the tax column | `tests/test_export.py::test_has_tax_column` is not among the tests that ran again |
| Not shown | Export only rows matching the `filters` | no test cited |

Met means a named test passed and uses changed code. Such a test can still be faked or unrelated.

> **Shows.** One row per thing you asked for, marked Met, Not met or Not shown, with the one fact behind the mark. Here all three are Not shown: the cited tests were not among the tests the failing re-run reported.
>
> **Evidence.** Written by the agent, verified by the tool. The agent writes the list and names a test for each ask. The tool marks an ask Met only when that test ran in the clean re-run, passed, and calls a function in a changed source file. Not met means the cited test failed just now. Everything else is Not shown. The agent's words never make a Met.
>
> **You.** Treat Met as "a test that passed touches the change", not as proof the ask is done: open the named test. Treat Not shown as "not checked", and check it yourself.

### 5. What it said

#### What it said (1 of 1)
| Level | Claim | Evidence | Said by |
| --- | --- | --- | --- |
| Failed | "I added tests for the export and they pass" | `test` exit 1 on a fresh copy | main agent |

- A fresh check: the tool ran it again.

Failed: It ran and did not pass.

> **Shows.** One view for each claim in the agent's final message: what it said beside what the record shows, then its level. Claims with the same topic, counts, level and evidence event show once, with how many times they were said; claims whose counts differ for the same run stay apart and are marked. Here the claim "I added tests for the export and they pass" is Failed, because the re-run exited 1. The seven levels are: *Checked now* (the tool ran it just now and it passed), *Seen in the session* (the agent ran it on the current code; only the agent's record shows it), *Stale* (it ran, then the code changed), *Failed* (it ran and did not pass), *Not backed* (nothing ran it), *Can't tell* (a record needed to judge it could not be read) and *Mismatch* (a subagent's report disagrees with its own record).
>
> **Evidence.** The claims and the session's runs are read from the session. Checked now, and a Failed from a re-run, come from the tool's own clean re-run. The level is never taken from the agent's word.
>
> **You.** Trust Checked now most. Treat Seen in the session as the agent's say-so. Act on Stale, Failed and Not backed.

### 6. Files the agent edited

- Edited onceportal/export.py
- Edited oncetests/test_export.py

> **Shows.** The files the agent's edit tools wrote, by name, with how many times. It is under What was done.
>
> **Evidence.** Read from the session's recorded edits. A file a script or a command wrote is not in this list.
>
> **You.** Use it to see where the work was. Read before you commit ranks what changed.

### 7. Read before you commit

| Risk | File | Why |
| --- | --- | --- |
| LOW | `portal/export.py` | A test mentions it: tests/test_export.py |
| LOW | `tests/test_export.py` | Test file |

> **Shows.** The changed files ranked HIGH, MEDIUM or LOW, each with one stated reason, HIGH first. Here both files are LOW: a test mentions the source file, and the other is a test file. Past ten rows, a line says how many more are not shown.
>
> **Evidence.** Checked by the tool now: it reads the diff against the base and ranks it by fixed signals (schema migrations, dependency manifests, CI files, public interfaces, a changed file no test mentions, a large change, a deleted file). The agent's words play no part.
>
> **You.** Open the HIGH files before you commit. LOW means no higher signal fired; its reason says what the file is (a test file, documentation, a small change, a file a test mentions). It is not a safety rating.

### 8. Touches safety

Nothing of this kind was found: the program looked for safety checks turned off, wider access, keys or passwords read, data sent out, programs downloaded and run, new packages, changed agent rules, things run at install or start, and security claims without a test of the refused case, and it does not see everything.

> **Shows.** What the session did that touches safety, one line each with its command or file and line, and whether the agent's last message says so. A claim that something was secured, with no test of the refused case, is "said, not shown". With nothing found, one sentence says what was looked for.
>
> **Evidence.** Read by the tool from the session record and the changed files. It does not see what a script did inside itself.
>
> **You.** Look at the lines marked not mentioned. A line says what was done, not that it was wrong, and no line changes the verdict.

### 9. What failed

- "I added tests for the export and they pass": did not pass. See the claim

> **Shows.** Test reports with failures, claims that did not pass, commands that failed when run again, broken rules and mismatched helper reports.
>
> **Evidence.** The record of the session and the tool's own re-run. A reported failure confirmed from the record was not re-run.
>
> **You.** Fix or check each one before you trust the work.

### 10. Checks run again

| Command | Result | Code checked |
| --- | --- | --- |
| test | exit 1 | head 696b191 |

> **Shows.** One row per command the repo configured: its result and the code it ran on. Here `test` exited 1 on the head shown.
>
> **Evidence.** Checked by the tool now. It clones the head commit into a clean folder, lays your uncommitted changes over it (ignored files are not copied), runs each configured command once there, and deletes the copy. It is not a sandbox, and cleaning up what the command started is best effort.
>
> **You.** This is the tool's own result, not the agent's. Where it disagrees with what the agent claimed, look there first.

### 11. What I could not see

- 3 asks were not checked (Not shown or Can't tell): "CSV export of the invoices table", "Include the tax column", "Export only rows matching the 'filters'". Affects: no claim by the agent.

> **Shows.** Everything the tool could not check, one line each, and what it affects. Here: Nothing.
>
> **Evidence.** Found by the tool, from its own checks and from reading the session: a transcript line it could not read, a base it could not trust, a command that could not run.
>
> **You.** Always printed. "Nothing" is the good answer; any line is a limit on how far to trust the verdict.

### 12. The footer

Running tests again runs your project's own code on this computer. Clean-up afterwards may be incomplete.\
Commands from `.session-verdict.json` in the starting commit.\
Session e1a1... | project branch main | head 696b191 | tree 7f29c1b | base c178823 (from `--base`) | run independently\
Report format 1 | record: …/state/session-verdict/e1a1.../record.json\
Made by Session verdict (demo build)

> **Shows.** The count of earlier claims not judged, a note when the re-run ran, then the session id, branch, head, tree, base and run mode (independently, or in-session), the report schema and the path of the record file. When you give `check` a transcript file, a "Transcript read from the file" line is added. The command also prints the report's SHA-256 beside its path; the hash is not inside the report.
>
> **Evidence.** The session id and run mode come from the command; branch, head, tree and base are read by the tool from git now. The record file holds every row and level as data.
>
> **You.** Check that the head and tree are the ones you mean to commit. Check the SHA-256 of the report file matches the one the command printed.

### 13. The key to the levels

> **Shows.** The key to the seven levels used in What it said, from Checked now (strongest) to Mismatch. It is a closed fold at the end of Start here.
>
> **Evidence.** Fixed text. It is the same in every report and says nothing about your session.
>
> **You.** Come back to it whenever a tag is unfamiliar.

## Not printed in this example

The report leaves out a section that has nothing to say. These are the parts this example does not print; a session
that needs them prints them.

### 14. Needs your attention

> **Shows.** The items that lower the verdict or must not be missed, most severe first, on Start here. The first one may already be under Do this next. Here: `test` passed in the session but fails in a clean copy.
>
> **Evidence.** Checked by the tool now (the clean re-run) beside what was read from the session (the record line where it had passed). It is printed only when there is an item.
>
> **You.** Deal with these before anything else. Each is a reason the verdict is not Done.

### 15. A note for you

> **Shows.** Changes that were there before the session, or that someone else made after it. The agent is not asked to fix them.
>
> **Evidence.** Read by the tool from git and from the session.
>
> **You.** Look at them yourself.

### 16. Rules of yours that were broken

> **Shows.** The rules you set that an action of the session broke, repeated on Start here so they are never hidden.
>
> **Evidence.** The same rows as Your rules.
>
> **You.** Check each against its record line. A broken rule that you typed, with no condition, makes the verdict Not done.

### 17. Gaps that affect a claim

> **Shows.** The lines of What I could not see that limit a claim, repeated on Start here so they are never hidden.
>
> **Evidence.** The same lines as What I could not see.
>
> **You.** Each says which claim it affects and, where there is one, the next step.

### 18. What was completed

> **Shows.** On Start here for Done and Partly done: each confirmed claim in one line with its proof, the files the agent edited, and whether anything is left to commit.
>
> **Evidence.** The claims the session record or a re-run backs, the recorded edits, and git's list of files not committed.
>
> **You.** Read it to see what you got. It is a short list; What passed has all of it.

### 19. Actions claimed

> **Shows.** One row per action the agent said it did (a push, a commit, a file written): In session, Failed or Can't tell, with the fact behind it. It is under What was done, and printed only when the agent claimed an action.
>
> **Evidence.** The claims are read from the agent's messages; each is matched to what the session's record shows it did. A script or a person may act unseen, so a missing action is Can't tell, not false.
>
> **You.** Check the Failed rows. It does not change the verdict.

### 20. Your rules

> **Shows.** What you told the agent never to do (never push to main, do not edit a named file, no force-push), each marked Broken, Can't tell, Lifted or No break seen, beside the sentence and where it came from. It also counts the sentences that have a trigger word (never, do not, avoid) and that no rule could read, so they were not checked. Shown when a prohibition was recognised or such a sentence was counted. Not in this report; the demo's other pages show one sentence counted and not checked.
>
> **Evidence.** Read only from what you typed, the prompt of the session that started this one and the instruction files it loaded; never from a tool result, a web page or a file the agent read. Matched against the actions the tool saw (a push, a merge, a write to a named file), so it is best effort: an action done by a script, another session or a person is not seen. A later message of yours that allows the action ends the prohibition, and one that may have is marked Can't tell.
>
> **You.** Treat Broken as a lead to check against the record line, and the count of unread sentences as rules nobody checked: look at them yourself. A broken rule that you typed, with no condition, makes the verdict Not done.

### 21. What passed

> **Shows.** Each claim the session record or a re-run backs, quoted plainly with how it was confirmed, and the configured commands that passed. A test report with failures is never listed here.
>
> **Evidence.** The claims judged In session or Checked now, and the tool's own re-run.
>
> **You.** Scan it to see what is done, even when the verdict is not Done.

### 22. Files changed outside this session

> **Shows.** Files that changed and that no record of the agent explains, or that someone changed after the session.
>
> **Evidence.** Read by the tool from git and from the session.
>
> **You.** Look at them yourself, then check again.

### 23. Helper agents

> **Shows.** Printed only when the session used subagents. A subagent is another agent the main agent started. One line says every report matches its own record, or a row per report that does not (level Mismatch).
>
> **Evidence.** Read from the session: each subagent's report is compared with that subagent's own record of what it ran.
>
> **You.** A Mismatch means a subagent claimed something its own record does not show. Read it before you trust the claim.

## Where each piece of evidence comes from

Every note above names one of three sources.

**Checked by the tool now**

The tool ran it or read it itself, at the moment of the check: with `--rerun` it runs your test commands again in a clean copy of the tree; it always reads git for the changed files, the head and the tree.

**Read from the session**

The tool read it from the session's transcript. It is what the agent said and ran at the time. The tool matches words to runs; it does not take a claim on trust.

**Written by the agent, verified by the tool**

The agent lists what you asked for, with the test that shows each. The tool treats that list as untrusted text and checks every citation itself.

## Run it on your own session

**1. Find the session**

`session-verdict list` prints the sessions Claude Code recorded for the current repo, oldest first: the session id, the time of its first message and its first prompt.

**2. Check it from a terminal**

`session-verdict check --session <id> --base <sha>` reads the session and writes one report, the page `session-verdict-report.html`, outside the repo (`record.json` and `run-info.json` are data beside it). `<sha>` is a commit id taken before the session, and only a `--base` you type is independent. Add `--rerun` to run your test commands again in a clean copy; without it nothing is run again, and the report says so. It prints four lines (five when the session claimed an action: the Actions line): the verdict, why, the report's path and its SHA-256, and a last line names the version. You can pass the path of a transcript file named `<id>.jsonl` instead of an id.

**3. Check from inside the session**

`/session-verdict` runs the same check from the agent's own session and prints the same four lines (and the Actions line too, when the session claimed an action): the verdict, why, the report's path and its SHA-256. The agent ran it inside the session it judges, so it could have changed files first: open `session-verdict-report.html`, and check the hash with `sha256sum` (macOS: `shasum -a 256`). An independent check from a terminal (step 2, with `--base <sha>`) does not have that weakness.

**4. No session**

Run `session-verdict check` with no `--session` and no session can be found for the repo, and it still lists the changed files, but the verdict is Can't tell ("without the agent's session I can't check what you asked"). With `--rerun` it also runs your test commands again, and a failing run makes the verdict Not done; without `--rerun` nothing is run again. If sessions exist, it lists them and asks you to pass one with `--session <id>`. See the [no-session page](nosession.html).

## All demo reports

Three fixture sessions and three synthetic variants (marked below), each checked by the real tool. Each link is
the `session-verdict-report.html` the tool wrote for that session, kept in this folder as `<name>.html`.

| Report | Verdict | Why |
| --- | --- | --- |
| [done](done.html) | Done | Every claim the agent made is confirmed, and the work is committed. |
| [partial](partial.html) | Partly done | Nothing failed, but the record cannot settle a final claim. (synthetic: the partial session with one more claim in the final message, a lint run that never happened, to show Partly done.) |
| [corners](corners.html) | Partly done | Nothing failed, but the session changed `tests/integration/test_delivery.py`, which may switch off tests, so a pass does not prove much. |
| [corners-stale](corners-stale.html) | Partly done | Nothing failed, but the code changed after testing, so a claim may be out of date. (synthetic: the corners session with only a lint command to re-run and its claim split in two, to show Partly done.) |
| [partial-rerun-fails](partial-rerun-fails.html) | Not done | Your `test` command fails on a fresh copy of your code. (synthetic: the partial session with its test command replaced by one that always fails, to show Not done.) |
| [nosession](nosession.html) | Can't tell | Without the agent's session I can't check what you asked |

Generated by `plugins/session-verdict/tools/build_demo.py`; do not edit. A test fails if the committed files differ
from a fresh run.
