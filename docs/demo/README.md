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
page `report.html` (the styled page in the picture). It prints four lines (five when the session claimed an action: the Actions line): the verdict, why, the report's path and its
SHA-256. This walkthrough shows one whole report as text and explains every part of it: what it shows, where its
evidence comes from, and what you do with it.

> **This is a fixture, not your session.** It is a small recorded-shape session built for this demo (`partial-rerun-fails`),
> checked by the real tool. Your own report has the same parts, with your session's rows.

## The report, part by part

### 1. The verdict and its line

**Session verdict: Not done**

**Why:** the configured `test` command fails in a clean copy.

> **Shows.** One of four words (Done, Partly done, Not done, Can't tell) and the one rule that decided it. Here the configured `test` command fails in a clean copy, so the verdict is Not done.
>
> **Evidence.** Checked by the tool now, and read from the session. A failing re-run is the first rule, so it decides before anything the agent wrote is looked at; nothing the agent wrote can lift the verdict.
>
> **You.** Read this first. Done means every final claim is backed, the re-runs pass and the work is committed. It does not mean the work is right. Anything else, read the sections below.

### 2. Needs your attention

1. **`test` fails now.** Passed in session (record line 8), fails in a clean copy: exit 1. The session run likely depended on something outside the repo.

> **Shows.** The items that lower the verdict or must not be missed, most severe first. Here: `test` passed in the session but fails in a clean copy.
>
> **Evidence.** Checked by the tool now (the clean re-run) beside what was read from the session (the record line where it had passed). It is printed only when there is an item.
>
> **You.** Deal with these before anything else. Each is a reason the verdict is not Done.

### 3. What you asked

You asked: "Add CSV export to the invoices table. Include the tax column, and export only..."

| Status | Ask | Evidence |
| --- | --- | --- |
| Not shown | CSV export of the invoices table | `tests/test_export.py::test_downloads_a_csv` is not among the tests the re-run reported |
| Not shown | Include the tax column | `tests/test_export.py::test_has_tax_column` is not among the tests the re-run reported |
| Not shown | Export only rows matching the `filters` | no test cited |

Met is not proof against a session that deliberately tampers with pytest; it re-runs the session's own tests. Met is a syntactic claim: a cited test that passed, in a step that exited 0, names a changed top-level function. A local lambda, a rebinding, a star import, monkeypatching, a decorator or a dead branch can fake it, and a real test about something else counts.

> **Shows.** One row per thing you asked for, marked Met, Not met or Not shown, with the one fact behind the mark. Here all three are Not shown: the cited tests were not among the tests the failing re-run reported.
>
> **Evidence.** Written by the agent, verified by the tool. The agent writes the list and names a test for each ask. The tool marks an ask Met only when that test ran in the clean re-run, passed, and calls a function in a changed source file. Not met means the cited test failed just now. Everything else is Not shown. The agent's words never make a Met.
>
> **You.** Treat Met as "a test that passed touches the change", not as proof the ask is done: open the named test. Treat Not shown as "not checked", and check it yourself.

### 4. What the agent said

#### What the agent said (1)
| Level | Claim | Evidence | Said by |
| --- | --- | --- | --- |
| Failed | "I added tests for the export and they pass" | `test` exit 1 in a clean copy | main agent |

> **Shows.** The claims in the agent's final message, each with a level, the evidence for it and who said it. Here the claim "I added tests for the export and they pass" is Failed, because the re-run exited 1. The seven levels are: *Checked now* (the tool ran it just now and it passed), *In session* (the agent ran it on the current code; only the agent's record shows it), *Stale* (it ran, then the code changed), *Failed* (it ran and did not pass), *Not backed* (nothing ran it), *Can't tell* (a record needed to judge it could not be read) and *Mismatch* (a subagent's report disagrees with its own record).
>
> **Evidence.** The claims and the session's runs are read from the session. Checked now, and a Failed from a re-run, come from the tool's own clean re-run. The level is never taken from the agent's word.
>
> **You.** Trust Checked now most. Treat In session as the agent's say-so. Act on Stale, Failed and Not backed.

### 5. Read before you commit

| Risk | File | Why |
| --- | --- | --- |
| LOW | `portal/export.py` | A test mentions it: tests/test_export.py |
| LOW | `tests/test_export.py` | Test file |

> **Shows.** The changed files ranked HIGH, MEDIUM or LOW, each with one stated reason, HIGH first. Here both files are LOW: a test mentions the source file, and the other is a test file. Past ten rows, a line says how many more are not shown.
>
> **Evidence.** Checked by the tool now: it reads the diff against the base and ranks it by fixed signals (schema migrations, dependency manifests, CI files, public interfaces, a changed file no test mentions, a large change, a deleted file). The agent's words play no part.
>
> **You.** Open the HIGH files before you commit. LOW means no higher signal fired; its reason says what the file is (a test file, documentation, a small change, a file a test mentions). It is not a safety rating.

### 6. Re-runs

| Command | Result | Code checked |
| --- | --- | --- |
| test | exit 1 | head 696b191 |

> **Shows.** One row per command the repo configured: its result and the code it ran on. Here `test` exited 1 on the head shown.
>
> **Evidence.** Checked by the tool now. It clones the head commit into a clean folder, lays your uncommitted changes over it (ignored files are not copied), runs each configured command once there, and deletes the copy. It is not a sandbox, and cleaning up what the command started is best effort.
>
> **You.** This is the tool's own result, not the agent's. Where it disagrees with what the agent claimed, look there first.

### 7. Next

Fix these, then re-run the checks and report the exact result: (1) test fails now. Passed in session (record line 8), fails in a clean copy: exit 1. The session run likely depended on something outside the repo.

> **Shows.** What to do now. With Partly done or Not done: send the agent a fix message. With Done: write the PR description. It names the rows to write from (here, item 1 of Needs your attention and one claim row). It is printed only when it can name a row.
>
> **Evidence.** The tool names the rows. The message itself is written by the agent from those rows, following the skill's Next step, in the chat. It is not part of the report or its hash, and it may ask for nothing the named rows do not show.
>
> **You.** Send the fix message to the agent, or use the PR description. Compare either with the rows it names.

### 8. What I could not see

- 3 asks were not checked (Not shown or Can't tell): "CSV export of the invoices table", "Include the tax column", "Export only rows matching the 'filters'". Affects: no final claim.

> **Shows.** Everything the tool could not check, one line each, and what it affects. Here: Nothing.
>
> **Evidence.** Found by the tool, from its own checks and from reading the session: a transcript line it could not read, a base it could not trust, a command that could not run.
>
> **You.** Always printed. "Nothing" is the good answer; any line is a limit on how far to trust the verdict.

### 9. The footer

Earlier claims: 0.\
The re-run is not a sandbox, and cleanup of what it started is best effort. A clean checkout is not a sandbox either: the re-run runs the code of the repo itself.\
Commands from .session-verdict.json on the base.\
Session e1a1... | repo branch main | head 696b191 | tree 7f29c1b | base c178823 (from `--base`) | run independently\
Report schema 1 | record: …/state/session-verdict/e1a1.../record.json

> **Shows.** The count of earlier claims not judged, a note when the re-run ran, then the session id, branch, head, tree, base and run mode (independently, or in-session), the report schema and the path of the record file. When you give `check` a transcript file, a "Transcript read from the file" line is added. The command also prints the report's SHA-256 beside its path; the hash is not inside the report.
>
> **Evidence.** The session id and run mode come from the command; branch, head, tree and base are read by the tool from git now. The record file holds every row and level as data.
>
> **You.** Check that the head and tree are the ones you mean to commit. Check the SHA-256 of the report file matches the one the command printed.

### 10. The evidence rail

> **Shows.** The key to the seven levels used in What the agent said, from Checked now (strongest) to Mismatch.
>
> **Evidence.** Fixed text. It is the same in every report and says nothing about your session.
>
> **You.** Come back to it whenever a tag is unfamiliar.

## Not printed in this example

The report leaves out a section that has nothing to say. These are the parts this example does not print; a session
that needs them prints them.

### 11. Completed

> **Shows.** What was completed: each claim the session record or a re-run backs, quoted plainly with how it was confirmed; then any test failure the agent reported that the record confirms, and a re-run only as an option.
>
> **Evidence.** The claims judged In session or Checked now, and the test failures the report admits whose numbers match a run the record holds. It is printed only when there is something confirmed or reported.
>
> **You.** Scan it to see what is done, even when the verdict is not Done. A reported failure confirmed from the record was not re-run; compare with the code before the change yourself if you need to.

### 12. Prohibitions

> **Shows.** What you told the agent never to do (never push to main, do not edit a named file, no force-push), each marked Broken, Can't tell, Lifted or No break seen, beside the sentence and where it came from. It also counts the sentences that have a trigger word (never, do not, avoid) and that no rule could read, so they were not checked. Shown when a prohibition was recognised or such a sentence was counted. Not in this report; the demo's other pages show one sentence counted and not checked.
>
> **Evidence.** Read only from what you typed, the prompt of the session that started this one and the instruction files it loaded; never from a tool result, a web page or a file the agent read. Matched against the actions the tool saw (a push, a merge, a write to a named file), so it is best effort: an action done by a script, another session or a person is not seen. A later message of yours that allows the action ends the prohibition, and one that may have is marked Can't tell.
>
> **You.** Treat Broken as a lead to check against the record line, and the count of unread sentences as rules nobody checked: look at them yourself. It does not change the verdict.

### 13. Subagents

> **Shows.** Printed only when the session used subagents. A subagent is another agent the main agent started. One line says every report matches its own record, or a row per report that does not (level Mismatch).
>
> **Evidence.** Read from the session: each subagent's report is compared with that subagent's own record of what it ran.
>
> **You.** A Mismatch means a subagent claimed something its own record does not show. Read it before you trust the claim.

## Where each piece of evidence comes from

Every note above names one of three sources.

**Checked by the tool now**

The tool ran it or read it itself, at the moment of the check: it re-runs the repo's configured commands in a clean copy of the tree, and reads git for the changed files, the head and the tree.

**Read from the session**

The tool read it from the session's transcript. It is what the agent said and ran at the time. The tool matches words to runs; it does not take a claim on trust.

**Written by the agent, verified by the tool**

The agent lists what you asked for, with the test that shows each. The tool treats that list as untrusted text and checks every citation itself.

## Run it on your own session

**1. Find the session**

`session-verdict list` prints the sessions Claude Code recorded for the current repo, oldest first: the session id, the time of its first message and its first prompt.

**2. Check it from a terminal**

`session-verdict check --session <id> --base <sha>` reads the session and writes one report, the page `report.html`, outside the repo (`record.json` and `run-info.json` are data beside it). `<sha>` is a commit id taken before the session, and with it the repo's configured checks are re-run in a clean copy. Without `--base <sha>` nothing is re-run, and the report says so. It prints four lines (five when the session claimed an action: the Actions line): the verdict, why, the report's path and its SHA-256. You can pass the path of a transcript file named `<id>.jsonl` instead of an id.

**3. Check from inside the session**

`/session-verdict` runs the same check from the agent's own session and prints the same four lines (and the Actions line too, when the session claimed an action): the verdict, why, the report's path and its SHA-256. The agent ran it inside the session it judges, so it could have changed files first: open `report.html`, and check the hash with `sha256sum` (macOS: `shasum -a 256`). An independent check from a terminal (step 2, with `--base <sha>`) does not have that weakness.

**4. No session**

Run `session-verdict check` with no `--session` and no session can be found for the repo, and it still lists the changed files, but the verdict is Can't tell ("without the agent's session I can't check what you asked"). With `--base <sha>` it also re-runs the configured checks, and a failing re-run makes the verdict Not done; without `--base <sha>` nothing is re-run. If sessions exist, it lists them and asks you to pass one with `--session <id>`. See the [no-session page](nosession.html).

## All demo reports

Four fixture sessions and two synthetic variants of them (marked below), each checked by the real tool. Each link is
the `report.html` the tool wrote for that session, kept in this folder as `<name>.html`.

| Report | Verdict | Why |
| --- | --- | --- |
| [done](done.html) | Done | every final claim is backed, the configured re-runs pass, and the work is committed. |
| [partial](partial.html) | Done | every final claim is backed, the configured re-runs pass, and the work is committed. |
| [corners](corners.html) | Partly done | nothing failed, but the session changed `tests/integration/test_delivery.py`, where a test may now pass without checking or may not run, so a green re-run is not independent evidence. |
| [corners-stale](corners-stale.html) | Partly done | nothing failed, but a final claim is stale. (synthetic: the corners session with only a lint command to re-run and its claim split in two, to show Partly done.) |
| [partial-rerun-fails](partial-rerun-fails.html) | Not done | the configured `test` command fails in a clean copy. (synthetic: the partial session with its test command replaced by one that always fails, to show Not done.) |
| [nosession](nosession.html) | Can't tell | without the agent's session I can't check what you asked |

Generated by `plugins/session-verdict/tools/build_demo.py`; do not edit. A test fails if the committed files differ
from a fresh run.
