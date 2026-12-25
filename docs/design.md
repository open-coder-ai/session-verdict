# session-verdict: phase 1 design

Status: implemented in session-verdict 0.1.0 (phase 1); kept as the design record, last updated 2026-12-05 with the
maintainer's answers (section 10). Where this document and the code disagree, the code is right. Settled in the design
conversation with the maintainer; the parts marked
**builder's call** were proposed by the builder and are open to correction in review.

## 1. What it is, and why

A developer has had an agent work in a Claude Code session. Before trusting the result, they want to know whether the
work was properly done: did the tests the agent says pass really run, on this code, and pass? Did a subagent report
something its own record contradicts? What could the checker not see?

`session-verdict` reads the session's own records (the main transcript and every subagent transcript), checks each
claim in the agent's final report against what actually ran, and writes a one-screen report headed
**Session verdict: Done / Partly done / Not done / Can't tell**. With `--rerun` it also re-runs the configured
checks in a clean checkout; by default it runs nothing.

A trial of existing tools found that reading transcripts is partly built
elsewhere, but the verdict layer is built nowhere: no tool re-runs anything, says what it could not see, tells a
relayed claim from one the main agent backed, flags a subagent whose report contradicts its own record, or reads
exit 127 as "could not run". Phase 1 builds that layer, on a transcript reader of our own.

This design stands on its own: it states every requirement it builds to, and cites no document outside this repo.
The expected outcome of each acceptance check is set out in section 8, adjusted by the decisions in this document.

## 2. Goals, non-goals, anti-goals

**Goals (phase 1)**

- Our own transcript reader: the main session and every subagent, linked by the spawn's tool-use id.
- The verdict layer: the clean-checkout re-run ("Checked now"); "What I could not see"; telling a claim the main agent
  backed from one it relayed; flagging a subagent whose report contradicts its own record; exit 126 and 127 read as
  "could not run"; staleness by tree hash; unattributed hand edits.
- Avoid the four failures the trial measured: missed claims worded in the past tense; a false "stale" from files
  written to a temporary folder; a false "contradicted" when a claim covers part of a run that failed overall; exit 127
  read as a failure.

**Non-goals (phase 1)**

- The test-integrity check (acceptance check 2, and ac15's weakened-test flag). Phase 2.
- ~~The companion capture hook (requirement F) and ac18. Phase 2.~~ Built 2026-12-11 (SV-D13a to SV-D13e): requirement F
  is the plugin's SessionStart hook and `record-base` (5.1, 5.2), and ac18 has its row in section 8.
- A signed or in-toto export (requirement G beyond a plain file). Phase 2.
- CI, the GitHub Action, other agent hosts. (The per-file reading order and file risk shipped as "Read before you
  commit".)
- Recording sessions, finding bugs in the diff, approving or blocking anything, ranking agents or people (the tool checks an agent's recorded actions against its own claims and the instructions it was given; it never ranks agents or people).

**Anti-goals (a failure even if it technically works)**

- A check that fires on correct work. Silence on good work is the feature.
- Running anything taken from a transcript, a subagent report, a tool output or the change under review.
- A verdict that moves up because of a gap. A gap only ever moves a claim down.
- An agent paraphrasing the verdict into something kinder.
- Guessing: a session picked by modification time, a subagent linked by name, a format assumed but never seen.

## 3. Constraints

- **Self-contained.** No code, import, dependency, submodule or copied file from any other project. Everything is written fresh with its own tests.
- **Deterministic first.** Every label comes from rules. A model may only write an optional plain-language summary, and
  phase 1 ships without one.
- **Untrusted input.** Transcripts, subagent reports, tool output and the diff are data. They are never followed or
  executed. Invisible and bidirectional control characters are stripped before matching and display, and the count
  removed is reported.
- **Private by default.** Nothing leaves the machine. Secrets are redacted before anything is written (A5).
- **Licence and layout.** Apache-2.0. `plugins/session-verdict/` plus `.claude-plugin/marketplace.json` at the repo
  root.
- **Language.** Python 3, standard library only, minimum **3.10**, tested in CI on 3.10 and the newest stable
  CPython in a GitHub Actions matrix, every action pinned to a commit SHA.
- **Platforms.** Linux and macOS are in the CI matrix, and so is Windows (`windows-latest`, since PR #44). On Windows
  `scripts/session-verdict` runs, started by `py -3` or `python`; a Python without ctypes or msvcrt prints one line to stderr
  and exits 2 for every command but the two hooks, `record-base` and `record-event`, which exit 0 and print nothing. Windows is tested on CI; in a real Claude Code
  session on native Windows the start hook and the check were seen once (2026-12-23, 0.2.85, Claude Code 2.1.355). WSL runs the Linux path. The Windows limits are in [reference.md](reference.md#windows). Phase 1
  refused Windows because exit codes 126 and 127, signals and the output path mean different things there; SV-W8 (PR #44)
  lifted that refusal. (**Builder's call.**) `argparse` and `dataclasses` are used, not
  hand-rolled replacements. Tests use pytest; lint uses ruff (development only, never needed by users).

## 4. Approaches considered

| Approach | Trade-off | Outcome |
| --- | --- | --- |
| **A. Python 3, standard library only** | Runs wherever Python 3 runs; no install step, which a plugin lacks. Matches the org's tooling. Small things a library would give are written by hand. | **Chosen by the maintainer.** |
| B. Python with libraries (click, pydantic) | Shorter code, but every user needs a pip install before the skill works. Against H1's "self-contained". | Rejected. |
| C. Node / TypeScript | Users have Node, but it needs a build step or plain JS, departs from the org's Python tooling, and nothing read needs Node. | Rejected. |

Compiled binaries (Go, Rust) were dropped early: a release per platform, no gain at this size.

For the re-run, three sources of the command to run were considered: (A) a setting the developer writes, (B) test
runners recognised in the transcript and rebuilt from a fixed list, (C) the recorded command shown and run on the
developer's yes. **The maintainer chose A**, with B only as a printed suggestion. C was rejected: a yes-prompt per command
becomes a reflex.

## 5. Decided design

### 5.1 How it is run

One script is the authority; it writes the report. Two ways in:

- **After the fact (audit of another session):** from a terminal or a fresh session, `session-verdict check --session
  <id> --base <sha>`, where `<sha>` is a commit id taken before the session. A typed `--base <sha>` is the only
  independent base. Without it, the base is the one the hook recorded for that session, if there is a usable record, and
  with neither nothing is re-run (see 5.2).
  Changed 2026-12-11 (SV-D13d): without a typed `--base`, the base is the commit the plugin's SessionStart hook recorded
  for the session and repo, when there is a usable record: it is labelled "saved by the plugin, not independent" and
  does re-run; a typed `--base` stays the only independent base and wins. See 5.2.
  Changed 2026-12-11 (SV-D13e): this way is no longer "recommended in the docs". `--session`, `--repo`, `--base`,
  `--child`, `--out`, `--config-dir` and `list` keep working and are marked "for auditing another session" in `--help`;
  nothing was removed. A terminal run is not independent by itself: only a typed `--base` is.
- **In session (the way to run it):** the `/session-verdict` skill wraps the same script. The wrapper prints four lines
  (changed 2026-12-11, SV-D10; was three): the verdict line, the reason, the path of `session-verdict-report.html` and its SHA-256, so a
  paraphrase can be caught. The skill gives the user `session-verdict-report.html` itself. The
  skill tells the agent not to summarise the report. The report records that it was run in-session; the judged agent
  could have changed files before the call. Changed 2026-12-11 (SV-D13e): this is now the documented way to run it,
  with the plugin installed (`/plugin install` first in the README). The skill's last paragraph no longer sends the user
  to a terminal: it says what the printed lines can and cannot show (the agent can fake them; read `session-verdict-report.html` and
  check the hash) and names the recorded base ("saved by the plugin, not independent"). The footer's "run
  independently" means only that the check ran outside the session; the base carries its own label.
  Changed 2026-12-05 (review, group C): the printed lines can be faked by the judged agent, which can print any
  verdict, reason, path and hash; the docs say so and give `sha256sum <path to session-verdict-report.html>` (macOS:
  `shasum -a 256 <path to session-verdict-report.html>`) to compare with the fourth line and the report.

**Finding the session.** Never by modification time. In-session, the id is the running session's
(`CLAUDE_CODE_SESSION_ID`, confirmed present on 2.1.337). From a terminal, the developer names it. With no id, the
script lists the candidate sessions for this folder (from their content: the `cwd` and `sessionId` their records
carry) and stops.

**Reading the files.** Changed 2026-12-05 (review, group C). Every transcript and meta file is opened only when it
is a regular file (checked on the open file, so a FIFO or device is never waited on), and a link must resolve inside
the session's own folder (the project folder for the main transcript, the session folder for subagent files and their
meta files; a `--child` export is a file the developer named, so only its type is checked). A transcript over 1 GiB,
a meta file over 1 MiB, or a file that is refused is not read and becomes a gap line ("not read; <reason>"), never a
crash; a main transcript linked out of its folder is "no session". A line over 16 MiB (16,777,216 bytes) is skipped
and counted in one gap per file, and is never held in memory: the file is read line by line and an over-long line is
only hashed. A session is read up to 200,000 records, shared by the main file, its subagents and the child exports in
reading order; beyond that the rest of the file is a gap line saying at which line the cap was reached. The numbers
are in `data/limits.json`. Changed 2026-12-05 (review, group C, fix round 1): a refused file, a skipped
over-long line and a record cap each add a gap that affects every claim and **cap the verdict at Can't tell** (a
skipped line could hold a correction of the final report); it applies to the main file, subagent files and child
exports alike. Such a file is said once: no "could not be linked" or "had not finished" line is added for it. A
`subagents` folder linked to a place outside the session folder is refused, and shows as that gap; this is decided,
not a defect. The state folders are opened from the path as given, link by link, so a swap after the vet cannot
redirect the output. The file's SHA-256 covers the bytes read, so a file stopped at the record cap hashes only
what was read.
Changed 2026-12-07 (review, R8d, SV-11): the 1 GiB cap is also enforced while the file is read, over every byte
including those hashed while an over-long line is drained; a file that grows past it during the read is refused
(`it grew past ... bytes while it was read`), a gap that caps the verdict at Can't tell, not read to the end.
Changed 2026-12-07 (review, R8d, SV-13): `record.json` has a cap, `max_artifact_bytes` 8,388,608 in
`data/limits.json`. Over it the record keeps the events from the first, drops the rest (then the claims, judgements,
re-runs and mismatches if the events alone cannot fit) and carries `truncated` with `events_kept`, `events_total` and
the cap; the footer of the report says `record: <path> (truncated to N of M events: over the cap)`. Measured, 10,000
shell commands of about 2 KB: 26,014,213 bytes before, 8,384,505 after; `report.md` (as it was then) stayed at 628 bytes, so the report has no
cap. The cut record is as deterministic as the whole one.
Changed 2026-12-07 (review, R8f): `truncated` also carries `sections_cut` (`["events"]`) and `sections_dropped`, the
claims, judgements, re-runs and mismatches the second cut emptied, each with its count (`{}` when only events were cut).
The cut is no longer found by repeated full dumps: each event's size is taken once, the kept count is a search in their
running total, and a real dump checks it (2 full dumps, 32 at most). Measured, 200,000 events with 20 events of 100 KB
at the head and a cap just above them: 94 full dumps and 2.0 s before, 2 and 1.3 s after (with `_clean` out of the
timing). The review's 1,000 iterations and 47 s did not reproduce; 134 dumps at 30,000 events was the worst seen.
Changed 2026-12-07 (review, R8h, export): `sections_cut` lists only the sections that lost entries, and the cap is a hard bound.
When the record without its events (gaps included) is over the cap, `bounded_record` keeps the first gaps that fit and
names the rest in `truncated` (`gaps_kept`, `gaps_total`, `gaps_dropped`); when even that does not fit, the record is
`record_schema`, `verdict` and `truncated`. A 3,000-gap synthetic record that was 20 times the 20 KB cap now fits it.
Changed 2026-12-05 (review, PR 11 security, S2): **a file of the repo or its working tree is read through one
helper** (`read_repo_file` in `records.py`): `lstat` first, a regular file only, no final link, opened with
`O_NOFOLLOW | O_NONBLOCK` and checked again on the open file, and read up to `max_repo_file_bytes` (16 MiB, in
`data/limits.json`). A link, a FIFO, a device, a folder or a file over the cap is unreadable, not an error: an
untracked file becomes a changed file with no lines, an unreadable working copy reads as empty text, and an
unreadable `.git/config`, gitfile, `commondir` or `HEAD` is "unreadable config" (Can't tell). Before, a 6 GiB sparse
untracked file or `.git/config` was read whole, and a link to `/dev/zero` or to a FIFO was followed. The global
git config files are the user's own and are read after their links are resolved. A folder in the path that is a
link is not checked (git does not list files below one).
Changed 2026-12-05 (review, PR 11 security, S3): **a transcript line that is not a JSON object is dropped as soon as it
is parsed, and the lines that cannot be parsed are capped.** A line that is valid JSON but not an object (`[]`, a
number) counts as unparseable, like a bad line; only the first 10,000 line numbers are kept (`max_unreadable_lines` in
`data/limits.json`). The 10,001st stops the read: the rest of the file is not read, and the gap "the cap of 10000
lines that could not be parsed was reached at line N" affects every claim and **caps the verdict at Can't tell**,
as the record cap does. Before, a 128 MB file of such lines kept every line number in a list and the read peaked far
above the file's size.
Changed 2026-12-05 (review, PR 11 security, S4 and L1): **the shell parser has size caps, and a command over one is
unparsed.** `data/shell_limits.json` holds the caps: 262,144 characters a command, 50,000 commands (segments), 32
nested wrappers (`env`, `timeout`, `uv run` and the like), and 4,096 characters for a tracked working folder (a `cd`
chain that grows past it makes the folder unknown, as a `cd $VAR` does). A command over a cap parses to one command
with no arguments and no known writes, and the report says "N shell command(s) were too large to read", a gap that
affects every claim and caps the verdict at Can't tell. Before, `env env ...` at 160 KB, `cd a;` 40,000 times, 100,000
pipes, one 15 MB word and `A=1 ` 80,000 times each took seconds to minutes, and the `cd` chain reached 2 GB. The
launcher and assignment peel is now a single index walk, linear in the words. A command that is not read for another
reason is not called too large: the page says that a quote or bracket in it was not understood. The end of a `$( )` is
found as bash finds it (`shell_group.py`): a `)` in quotes, a comment, a here-document or a `case` arm closes nothing,
and a command that counting every bracket showed is still listed. Changed 2026-12-07 (review, R8d, SV-16):
the 50,000 cap was checked before the append and refused the 50,002nd command; the 50,001st is now the first refused. Measured on `parse()` alone, one run
each, before (22dfe21) and after: `env ` x 40,000 5.66 s then 0.06 s; `cd a;` x 40,000 10.8 s and 2,001 MB then 0.47 s
and 77 MB; 100,000 pipes 0.96 s then 0.59 s; one 15 MB word 4.86 s then under 0.01 s; `A=1 ` x 80,000 27.04 s then
under 0.01 s.

**In-session cut-off.** The final report is the last assistant message before the `/session-verdict` call. The
checker's own tool calls and everything after the call are left out of the judgement.

### 5.2 The re-run ("Checked now")

- **Changed 2026-12-19 (SV-LOG-ONLY): the re-run is opt-in.** By default `check` judges from the session's own record
  alone: no copy of the tree is made and no test command is started, claims are backed or not by what the session
  itself ran, and the report's footer says "Tests were not re-run (run with --rerun to re-run them in a copy of the
  repository)." `--rerun` is the explicit opt-in and restores everything this section describes: the copy, the
  commands and the "Checked now" level. What the opt-in adds is proof on the current code, independent of what the
  agent saw; what it costs is the time the tests take, the environment they need, and that the clean copy executes
  the repository's own code. Done is reachable either way: without a re-run its why reads "every final claim is
  backed by the session's own record; tests were not re-run."
- **Changed 2026-12-15 (SV-D1, owner decision): nothing is asked of the workspace.** The owner's words: "we need to
  change the design to not expect .session-verdict.json. because whoever runs this plugin they dont want to create
  this file on their workspace. we should not expect anything from the workspace". session-verdict never asks for,
  creates or writes a file in the repo. The commands come, in this order, from an optional per-repo file in
  session-verdict's own state folder (keyed by repo), from a `.session-verdict.json` that already exists at the base
  (still read, never asked for), or from detection by rules in `data/detect.json` (pytest, `npm test`, `go test`,
  `cargo test`, `mvn -q test`, `gradle test`, `dotnet test`, and `python -m unittest discover` for a repo whose tests are
  all unittest and that configures no pytest; fixed argument lists only). Detection reads the files at the
  base commit when the base is trusted, else the working tree, and the report labels the second "detected from the
  changed tree" because the agent could have edited them. A base with no runner files at all (a project the agent
  built from nothing) also falls to the changed tree. The cited tests of the asks run with the detected runner. No
  command is ever taken from the transcript. A missing runner is one line; nothing is installed. When nothing is
  detected the top line says so and names the per-repo file. The paragraphs below describe the setting file as it was
  designed first; where they say "no setting is read, nothing is re-run" for a base the agent could change, read: the
  setting file is not read, and the commands are detected from the changed tree and labelled.
- **The setting.** A file `.session-verdict.json` at the repo root holds a schema version, an optional `setup` list
  and a small named list of commands, for example `test`, `build` and `lint`. Every entry, in `setup` and in the
  commands, is a fixed argument list, never a shell string, with an optional timeout. (**Builder's call:** JSON,
  because `tomllib` needs 3.11 and the minimum is 3.10; the default timeout is 600 seconds.)
- **Read from the base branch only**, with `git show <base>:.session-verdict.json`, never from the change under
  review, so a pull request cannot change what the checker runs. The base is the developer's `--base`, else the
  remote's default branch as git records it locally (`refs/remotes/origin/HEAD`). **The base is read locally and
  never fetched.** If `origin/HEAD` is missing, or the local base looks behind, the report says so. If there is no
  base or no setting there, nothing is re-run and "What I could not see" says why. ("Looks behind" means
  the base's remote-tracking ref was last updated, by its reflog, before the session's first record: builder's call,
  accepted by the maintainer.)
  - Changed 2026-12-05 (review): **a base the agent could repoint is not trusted.** The default base is used only
    when `refs/remotes/origin/HEAD` points under `refs/remotes/`, to a commit that is not the commit HEAD points
    at. One that points elsewhere (`refs/heads/...`) or at HEAD's own commit is refused unless the developer passed
    `--base`; a refused base reads no setting from that ref, and the report says why in the base's own line
    ("origin/HEAD points to `refs/heads/evil`, which is not under refs/remotes/, so it was not used as the base;
    nothing was re-run"), with the same effect as a missing base. When the default base is used and the reflog of
    `refs/remotes/origin/HEAD` or of the ref it names has an entry after the session's first record, the gap "The
    base moved during the session" is added, no setting is read from it and nothing is re-run, and the verdict is
    at most Can't tell. A `--base` the developer passed is never refused and never checked for movement, so a
    developer who wants an independent check passes `--base <sha>`, a commit taken before the session, themselves.
    **Superseded** by the PR 11 round 5 ruling (line 259, below): only a typed commit id is read and re-run; a `--base
    <ref name>` reads no setting and re-runs nothing.
  - Changed 2026-12-05 (review, round 1): a default base also has to be **shown unchanged**. When neither the
    reflog of the ref it names nor that of `refs/remotes/origin/HEAD` has any entry (expired, never written,
    `core.logAllRefUpdates` off), when one starts after the session's first record, or when one's times run out of
    order going back (an entry written with a clock set earlier), the gap "The base could not be shown unchanged
    during the session; nothing was re-run" is added (Next: pass `--base <sha>` yourself, a commit taken
    before the session), no setting is read, and the verdict is at most Can't tell. A fresh clone is not flagged: its
    "clone: from ..." entry in the reflog of `refs/remotes/origin/HEAD` is older than the session. Reflog times can be
    forged by the judged agent, so this check and the moved check raise a gap; they are not a barrier. A
    `--base` the developer passes stays exempt. The footer always says where the base came from (group E below
    gives the two wordings).
  - Changed 2026-12-05 (review, group E): **no check inside the repo can make a default base fully safe.** The judged
    agent can run `git update-ref refs/remotes/origin/main <its own commit>`, and the reflog can be edited too; only a
    commit the developer passes in themselves is independent. So `--base` is not required, and the default base
    (origin/HEAD) must also be an ancestor of HEAD (`git merge-base --is-ancestor`); one that is not has no default
    base, the same as one equal to HEAD. The reflog checks stay as warnings, best effort. `--base` takes a commit id (a ref name reads no setting: see the round 5 S1 line below); a commit id, full or short (`--base $(git rev-parse origin/main)`, taken before the session, is the independent
    form); an id is shown as its 7 characters alone (`base 5f6e7d8 (from `--base`)`), a ref as its name and commit. The
    footer always says where the base came from, in two exact wordings, `base main @ 5f6e7d8 (from `--base`)` and
    `base main @ 5f6e7d8 (from origin/HEAD, not independent)`. When the base
    came from origin/HEAD "What I could not see" adds "The setting file came from a base
    the agent could change. Pass `--base <sha>` for an independent check. Affects: every re-run." It does not lower
    the verdict. Fix round 1: the note is shown whenever the base came from origin/HEAD, also when origin/HEAD was
    refused (outside refs/remotes/, HEAD's own commit, not an ancestor, a missing commit); the one exception is an
    origin/HEAD that is not set at all, where no base was chosen and only the problem line shows. A `--base` that
    names no commit (a tree id) prints `base none (from `--base`, not used)`. A hex-looking name is shown as a SHA
    only when no branch or remote ref carries that name.
  - Changed 2026-12-05 (review, group B limits; no behaviour change): the judged agent can defeat the base check by
    editing the reflog (`git reflog expire --expire=all <ref>` on the ref alone, or `git reflog delete
    refs/remotes/origin/HEAD@{0}`, after repointing), a false-Done direction; an independent check passes
    `--base <sha>` taken before the session. A clone whose reflog entries on `origin/HEAD` and its ref were all expired
    (no ref update for over 90 days plus gc), or a clock step backwards inside one reflog, gives Can't tell until
    `--base` is passed (costs Done). A `--base` that names a local branch the agent moved is never flagged (false Done).
  - Changed 2026-12-05 (review, PR 11 security, S1): **each watched ref needs its own reflog.** The ref the default
    base names and `refs/remotes/origin/HEAD` must each have a reflog of their own with an entry at or before the
    session's first record (an entry after it is a move), in order, and the named ref's newest entry must name the
    commit the ref holds now. Before, one watched ref with an old entry was enough, so `git update-ref
    refs/remotes/origin/main <agent commit>` plus a `git reflog expire` of that ref alone (`origin/HEAD` keeping
    its clone entry) made the tool run the agent's `.session-verdict.json`, and a marker file was created. A ref whose
    reflog is missing, empty or starts after the session is unshown: the setting is not read, nothing is re-run,
    the report is still written and the verdict is at most Can't tell (a missing reflog degrades, it never errors).
    No first record time means nothing can be shown, so it is unshown too. A fresh clone writes a reflog only for
    `origin/HEAD`, not for `origin/main`, so a clone with no `git fetch` before the session gave Can't tell (changed by R3c below); so does
    one whose reflogs expired (90 days plus gc); a fetch before the session writes the entry and the base is shown.
    A forged reflog still passes it: a single backdated `GIT_COMMITTER_DATE=<old> git update-ref origin/main <evil>`
    on top of an intact `origin/HEAD` reflog defeats the default base; only `--base <sha>` is independent. A commit
    date newer than the session start was not used: the agent sets commit dates, so no signal in git is deterministic.
  - Changed 2026-12-05 (review, PR 11 round 3, R3c; approved ruling): **a fresh clone with no fetch is accepted.** A
    clone writes a reflog only for `origin/HEAD`, so the base ref names no log of its own and the earlier rule gave
    Can't tell for the commonest case. Now a ref with no log of its own is accepted when its commit equals the oldest
    pre-session reflog entry (at or before the first record) of HEAD or of `origin/HEAD`, and it is an ancestor of
    HEAD; `origin/HEAD` still needs its own log. A no-log ref holding any other commit (`update-ref` on a ref with no
    log, or with its log deleted afterwards) is refused as moved: the setting is not read, nothing is re-run, the
    verdict is at most Can't tell. Refs with a log keep the earlier rule. A forged or backdated reflog still defeats
    the default base; only `--base <sha>` is independent.
  - Changed 2026-12-05 (review, PR 11 round 4, S-C): the entry that accepts a no-log ref must be the oldest entry of
    its log (no entry before it in the file), at or before the session start, begin a log that a clone or a branch
    creation begins (`data/base_reflog.json`: `clone: from`, `checkout: moving`, `branch: Created from`, `fetch`,
    `initial pull`, `pull`; a `commit`, `reset`, `rebase`, `merge`, `cherry-pick` or `am` entry never qualifies) with a
    null old commit, and the log's times must not fall. Before, any at-or-before-start entry of HEAD's log was
    trusted, so `git reflog expire --expire=all HEAD`, a backdated commit or reset, `update-ref` and a deleted ref
    log passed (also with a packed-refs rewrite, or `origin/HEAD` pointed at another no-log ref); and
    `git reflog expire --expire=<t>` let a later pre-session entry stand in. This narrows the forgery to hand-editing
    the log files: a forged or backdated reflog still defeats the default base; only `--base <sha>` is independent.
  - Changed 2026-12-05 (review, PR 11 round 5, S1; orchestrator ruling, replaces every earlier base rule in 5.2, 5.4,
    5.11 and 10 that let a ref-derived base re-run): **the setting file is read and re-run only when `--base` is a
    commit id the user typed** (4 to 40 hex characters that name a commit and no ref). The default base (origin/HEAD and
    the ref it names) and `--base <ref name>` (a branch, a tag, `origin/main`, a hex-named branch) read no setting and
    run nothing: every ref and reflog can be forged by the judged agent (`git update-ref -m "clone: from x"` writes any
    message with a null old id on an unborn branch or after deleting origin/HEAD, `GIT_COMMITTER_DATE` backdates any
    entry; probed on git 2.43.0). `BaseInfo.independent` is true only for a typed commit id. A claim that needs a
    re-run is then Can't tell with the gap `base_dependent` ("The repo's own files were not read from the base, because it
    came from a ref the agent could change. Pass `--base <sha>` (a commit id taken before the session) for an
    independent check. Affects: every re-run."); static evidence still gives its verdict, so a fresh clone can be Done
    when no claim needs a re-run. The footer reads `(from `--base`)` for a commit id, `(from --base <name>, a ref the
    agent could change, not independent)` for a ref name and `(from origin/HEAD, not independent)` for the default. The
    reflog rules of R3c, R4 S-C and the earlier S1 text (moved, no log of its own, clone-like first entry,
    origin/HEAD's own entry, HEAD agreeing) stay only as a hint: they add the `base_moved` and `base_unshown` gaps and
    their Can't tell cap, and do not decide whether code runs. `--base`'s help text now says "a commit id taken before
    the session". A person's own choice of a commit id, even of an evil one, runs.
    Changed 2026-12-07 (review, R8a, SV-12): the reflog is a footer hint only. `base_moved` and `base_unshown` no
    longer cap the verdict at Can't tell and affect no final claim (expiring only `origin/HEAD`'s reflog changed Done
    to Can't tell); the footer still names them.
    (HEAD's first entry is not `origin/HEAD`'s commit) is refused as Can't tell.
  - Changed 2026-12-11 (SV-D13d; owner decisions D1, D3, D7 of the SV-D13 design): **the base is taken in this order:
    a typed `--base <sha>` (independent, unchanged); else the base the hook recorded for this session and repo
    (`base.json`, written by `record-base`); else none.** A recorded base reads the setting and re-runs, and is never
    called independent: the footer says `(saved by the plugin at <time>, not independent)`, because the agent's shell
    can write the file. `BaseInfo.recorded` marks it; `independent` stays true only for a typed commit id. The record
    is refused, with a printed reason and no re-run, when it is absent, empty or malformed (not JSON, repeated or extra
    keys, wrong schema), for another session, for another top folder (a worktree session records the worktree), a
    link, a file with a second link, another owner's, over 64 KiB, not a commit, or not an ancestor of HEAD; the base
    then falls back to today's rules (origin/HEAD for the diff only, nothing re-run) and a gap says why
    (`base_not_recorded`, `base_record_refused`). No verdict rule changed: those gaps affect every re-run, as
    `base_dependent` does. What the check cannot detect, an older ancestor and a commit made in the session, is accepted
    and labelled. A record whose `source` is not `startup` (`resume`, `clear`, `compact`, `fork`; the witness of
    2026-12-11 showed a `clear` and a `fork` get a new session id and a `base.json` written at a `HEAD` that already
    holds earlier work) is late: it re-runs, and the footer and a gap (`base_recorded_late`) say what it does not
    cover. Hints (the commit dated after the record, the file's time, a shorter reflog) print as `base_hint` gaps and
    never change a verdict. The transcript cross-check (D6) stays unbuilt.
  - Changed 2026-12-22 (SV-START): a session that starts in a folder in no git project records the projects lying
    directly in it, so that a check of one of them finds a recorded base (before, `repos` was empty). One level only, in
    the order of names, at most 40 folders that hold a `.git`, inside the hook's deadline; what is left out is counted
    in `note` (`git projects in the folder left out: N`). The safety rules of a start inside a project hold: git is
    found outside the folder and those projects, a config that can run a program leaves that project out, a link is not
    followed, and only the user's own folders and files count. Two passes: the commit, branch and reflog length are
    read from git's own files with no git started (`HEAD`, the loose ref or `packed-refs`, `logs/HEAD`; anything
    unusual, reftable included, leaves the project out), within 1.5 s; then `git status` is asked for `dirty` only in
    what is left of 0.45 s for all projects, smallest index first. A project not asked records `dirty: null`, "not
    known": a change that could have been there at the start is then reported as one no record names, never as made by
    someone else or as already there. A later firing
    looks at no project. A record naming a project twice is refused. A check older than this reads up to 8 entries as
    before and refuses a file with more (`the file's list of projects is in the wrong form`), so it re-runs nothing.
- **Suggestion only.** When no setting exists, recognised test runners in the record (pytest, unittest, npm test and
  the like) produce a suggested setting, printed for the developer to copy. The skill never writes or runs it.
- **Which repo.** In-session, the session's working directory. In independent mode, the developer's current
  directory or `--repo`, never a path taken from the transcript. If the recorded `cwd` differs from it, the report
  says so, and says if the branch moved after the session ended.
  When the repo checked holds none of the session's recorded edits, writes or `git commit`s while the record shows
  such work in another repo (found by walking up from each recorded path or commit folder to a `.git` entry; no git is
  run there), the verdict is capped at Can't tell and the reason names both repos (SV-D11). A session with no
  recorded edit or commit anywhere is not affected, and the check never switches to the other repo itself.
- **What code runs: a copy of the working tree.** Each check starts from a fresh local clone of the head commit in a
  temporary folder, then lays the working tree over it: uncommitted changes to tracked files, deletions, and untracked
  files that git does not ignore. Symlinks are copied as links and never followed out of the repo. The report says
  when uncommitted changes were included; Done still requires everything committed (5.8). The developer's working tree
  and `.git` are never touched, and the folder is deleted afterwards. (**Builder's call:** a local `git clone
  --no-checkout` followed by a detached checkout, so tools that need git history still work.)
- **git 2.32 or later.** Changed 2026-12-05 (review, group C): ignoring the user config uses `GIT_CONFIG_GLOBAL`,
  which older git does not read. The check reads `git --version` once, before anything else, and refuses a git older
  than 2.32 as a usage error (exit 2) with one line naming the version found and the version required. A git that is
  missing, times out or prints a version this cannot read is not refused here; it gives Can't tell as before.
- **Every git call runs under a fixed config, with the guard checked on each call.** Changed 2026-12-07 (review, R8a,
  SV-1, SV-2): the guard result is no longer cached per repo (a clean filter added after the first git call ran; one
  present before it was refused), and `remote.*.url` is not a deny-listed key, so `ext::` with `[protocol "ext"]
  allow=always` on a partial clone ran a shell in the lazy fetch. Instead of a longer deny list every git process
  gets `GIT_CONFIG_COUNT/KEY/VALUE` (command-line config outranks the repo's own): `core.fsmonitor=false`,
  `core.hooksPath=<empty folder>`, `protocol.allow=never`, `protocol.ext.allow=never`, `protocol.file.allow=never`
  (`user` only for the one local fetch the re-run copy makes), the global ignore file; plus `GIT_NO_LAZY_FETCH=1`
  (git 2.44 and later; older git is covered by the protocol keys). A diff that needs a missing partial-clone object
  now fails as git failed rather than fetching. A repo's `.git/config` itself cannot be ignored by git, so the
  deny-list guard stays and now runs on every call. The flaky 3.10 `test_planted_repo_config_runs_nothing[filter.x.clean]`
  was not SV-2: its closing sanity step ran plain `git status` to show the planted filter is live, and `status` runs a
  clean filter only when the index entry is racy (its mtime equals the index's); once a clock tick passed after the
  fixture's `git add`, git saw the size change and skipped the content check, so no marker (1 failure in 40 and in 38
  runs; 0 in 100 after the step became `git add -A`). The guard under test refused correctly every time.
- **A read named by a full object id is asked once in a check.** `ls-tree <id>` and `rev-parse --verify -q <id>^{tree}`
  answers are kept in memory for one check, successes only, after the guard of that call; every read of HEAD, a ref,
  the index, the work tree or the config still asks git. So a loose object overwritten during the check is not read
  again: the check keeps the content the id stood for when it first read it.
- **A lookup git cannot finish caps every claim (R8c, review of R8a).** Changed 2026-12-07 (review, R8c): when
  `hunks_since` raised (a partial clone whose pre-session blobs are missing now that lazy fetch is off), the
  `attribution_failed` gap affected no claim, so an unexplained committed edit gave Done. It now affects every claim
  (Partly done at most). `changed_after_session` no longer returns nothing when git fails: it returns a
  `changed_after_session_failed` gap that affects every claim, and still lets an unsafe config propagate.
- **The logs/HEAD read is bounded (SV-10).** Changed 2026-12-07 (review, R8a): HEAD's agreement with the clone commit
  reads at most the first 64 KiB line of `logs/HEAD` (a longer first line disagrees) instead of the whole file.
- **A work tree outside the repo is refused (R8c, review of R8a).** Changed 2026-12-07 (review, R8c): a repo config with
  `core.worktree` made `git ls-files --others` walk that folder (`/` ran into the 60 s timeout: measured 60.07 s
  before, 0.0 s after). The guard now refuses `core.worktree` unless the folder it names has a `.git` that leads back to
  this git dir (a submodule's own config and an explicit work tree pass).
- **The copy borrows no objects (R8c, review of R8a).** Changed 2026-12-07 (review, R8c): the copy was a local clone,
  which copied `objects/info/alternates`, so the copy could read objects from a folder outside the judged repo (shown:
  a blob held only by a planted alternate was readable in the copy). The clone is now `--no-local`, which sends the
  objects through the pack transport; the copy has no alternates file and holds its own objects. A repo whose own
  objects live in an alternate still copies.
- **The copy is an empty repo and a fetch, not a clone (SV-REAL-2, R1).** Changed 2026-12-19: newer git (2.45.1 and
  later) refuses to clone a repo whose own config sets a hooks folder ("active core.hooksPath found in the local
  repository config"), which is every repo that carries git hooks of its own; on the first real Windows run (0.2.63) the
  re-run never ran there. The copy is now `git init --template=` into the new folder (no template, so no sample hooks),
  the copy's own `core.hookspath` set to its empty folder, and one `git fetch` of the real repo's `HEAD`, branches and
  tags through the same pack transport (`--no-tags`, `--no-write-fetch-head`, `protocol.file.allow=user` for that one
  call). Chosen over a clone with other flags because the fetch reads nothing from the real repo's config, so no key of
  it can refuse the copy or reach it; a fetch writes no `origin` remote, no `FETCH_HEAD`, no alternates and (the reflog
  is removed as before) no line saying where it came from. The hooks folder is never set to the repo's value, no hook
  runs, and no `protocol.*.allow=never` setting is relaxed beyond the one `user` it already had. A test builds a repo
  whose config names a folder of hooks that leave a marker, and runs the re-run: it runs, and no marker exists.
- **No git hooks in the copy.** Every git command on the copy runs with `-c core.hooksPath=<an empty folder>`, and the
  copy's own config sets the same, so the developer's global or repo hooks never run there. A test proves it with a
  hook that would leave a marker file.
- **A re-run executes the change's own code.** The command comes from the base branch, but what it runs is the change
  under review: its tests, its test configuration, its build scripts. That is the same trust as running the suite by
  hand. The minimal environment narrows what that code sees; it is not a sandbox, and the docs say so.
- **Execution.** `setup` runs first, in order, then each configured command, each as
  `subprocess.run(argv, shell=False, timeout=..., env=<minimal>, stdin=DEVNULL)`. The minimal env is `PATH`, `LANG`,
  a temporary `HOME` and `TMPDIR` inside the run folder. A test proves no shell is involved: a list entry containing
  `;` or `$(...)` reaches the program literally.
  Changed 2026-12-05 (review, PR 11 security, S5 and PATH): **a step runs in its own session and process group, and
  what it leaves behind is killed in any session, as far as Linux lets the checker see it.** After the step ends or
  times out its group is sent SIGKILL (`killpg`), what still carries the run's `HOME` is killed, and the checker, which
  is a child subreaper for the length of the step (`PR_SET_CHILD_SUBREAPER`), kills and reaps every orphan it adopted,
  `env -i setsid sleep` included; each wait is bounded (10 s). Tests start `env -i setsid sleep` and check nothing
  survives. **This is cleanup on a best-effort basis, not a sandbox:** code that runs as the user can leave a process
  that is not our descendant (a service started through the user's own manager such as `systemd-run --user`, `at` or
  `cron`, or a process in another namespace), and without `/proc` or `prctl` only the process
  group is killed. The report footer says so when a re-run happened. The re-run's `PATH` drops empty and relative
  entries (`.`, `bin`), so a shim in the judged repo cannot stand in for a program; with none left it is `os.defpath`.
- **Reading the result.**
  - Exit 0 is a pass.
  - **Could not run**, never a failure: `setup` failed; exit 126 or 127; a timeout; no tests collected (pytest exit 5,
    "no tests ran", and the equivalents in the phrase tables).
  - An import or collection error **after a setup that succeeded** is **Failed**: the agent's change can break an
    import.
  - With **no `setup` configured**, an import or collection error is **could not run (no setup configured)**, plus a
    line in "What I could not see".
  - Any other non-zero exit is a failure. A process killed by a signal other than the timeout's is a failure too (a
    crash is the code's), and the report names the signal ("killed by signal 9"). (Builder's call, accepted by the
    maintainer.)
- **Once each.** `setup` runs once, and each configured command at most once per check; that one result settles every
  claim it matches.
- **Ceiling.** A claim about a command not in the setting reaches at most "In session", or "Can't tell (no configured
  command)". Never "Checked now".
- **When the re-run and the record disagree.**
  - A passing re-run labels the claim "Checked now". When the agent claimed a pass while its last run in the session
    had failed, the report always shows "claimed pass; last run in session failed". The line does not lower the
    verdict.
  - A failing re-run wins over a current in-session pass: "Failed", shown as "passed in session, fails in a clean
    checkout".
  - A re-run that could not run leaves the claim "In session" and adds a gap, so the verdict is at most Partly done.

### 5.3 Claims

- **Only the final report is judged:** the main agent's last assistant message (before the cut-off), plus any
  subagent report it passes on.
- **Earlier claims are counted, not listed:** one line, such as "31 earlier claims, not judged". Their full list is in
  the exported record. Their only other use is the subagent mismatch check.
- **Extraction is rule-based**, from phrase tables kept in a JSON data file, each rule with its own test. The tables
  cover present, past and perfect tense ("pass", "passed", "have passed", "ran green", "were green"), and claims
  scoped to part of a run ("the other 11 tests pass", "these 3 tests", "11 of 20").
- **Matching a claim to a configured command is deterministic** and tested on the trial's three cases: a past-tense
  claim, a claim about part of a run that failed overall, and files written to a temporary folder.
- **Partial-run rule.** A claim scoped to part of a run is never "contradicted" by the whole run failing. It is backed
  when the run's output shows at least that many passes among the tests it names or counts; otherwise "Can't tell".
- **"All" claims** ("Everything works", "all checks pass") are backed only when every run of every kind in the record
  (test, lint, type check, build, or a configured command) after the last change before the claim passed, and every
  configured command passes now. A failed run of any kind after that change makes the claim Failed, whatever the
  setting covers, unless a later pass of the same command (the rule of the `test` topic, 5.3) clears it. Changed
  2026-12-17 (SV-J I1): before, no later pass cleared a failure for this topic, so a fix, a re-run and "Everything
  passes." was Not done; a failed last run still is. A run of any kind after that change that never ran (exit 126 or 127), is unproven or has no recorded
  result makes the claim Can't tell, not backed, unless a later full passing run of the same kind, still after that
  change, settles it (`pytest -q` exits 127, then `python3 -m pytest -q` passes). "The last change" is the last edit,
  shell write, writer run or tree-changing git command (5.5). Changed 2026-12-05 (review, round 1): the Can't tell
  case was added; before, such a run left the claim to the configured commands alone. Changed 2026-12-05 (review,
  round 2): a later passing run of the same kind settles it; before, the run that proved nothing still made the claim
  Can't tell.
  Changed 2026-12-05 (review): an "all" claim was judged against the configured commands only, so a lint-only
  setting backed "Everything passed" over a failed test run.
- **Counts.** An "all tests" claim that names a count ("All 5 tests pass") is contradicted when the run it rests on,
  in the record or re-run now, shows fewer passes than that: the claim is Failed, with the evidence "claimed 5, run
  shows 3", and "Needs your attention" names it. A run showing more passes does not contradict it ("all 3 new tests
  pass"). Changed 2026-12-05 (review, PR 11): when the claimed count is made up of the run's passes and skips ("All
  14 pass" over "12 passed, 2 skipped") the claim is Not backed, so the verdict is Partly done, with the evidence
  "claimed 14, run shows 12 passed and 2 skipped"; before, it was Failed. A narrower run never backs an "all tests" claim, whatever the setting; it gives "Can't tell". A run is read
  by its runner's own argument grammar, kept in `data/narrowing.json` (pytest, cargo test, jest and vitest, package
  scripts such as `npm test`, go test): an option that takes a value skips that value (`--junitxml report.xml`,
  `--timeout 1.5`, `-c setup.cfg` do not narrow); a selecting option narrows (`-k`, `--lf`, `-t`, `-run`); a
  positional narrows by the runner's kind: for pytest any path or test id (`tests/unit`,
  `shop`, `tests/test_a.py::test_x`) but not the whole-suite folders in the data file (`.`, `tests`, `test`), for cargo test, jest, vitest and package scripts any name
  filter (`cargo test bulk`, `npx jest bulk`, `npm test -- bulk`), for go test any package but `./...`. The run is
  narrower when it picks something the configured command does not (or, with none configured, picks anything). A
  runner with no grammar narrows when it adds positionals to the configured command, or with none configured, when it
  names a file or a test id. The words after `--` are read by the grammar of the program the runner hands them to:
  pytest reads them as positionals, cargo test hands them to the test binary (`--exact`, `--ignored`, `--skip`
  narrow; `--test-threads 2` does not), and where the program is unknown, as for package scripts, any option after
  `--` narrows (`npm test -- --testNamePattern=bulk`). Changed 2026-12-05 (review): counts were compared only for
  part-of-run claims, and with no configured command a one-file run backed "All tests pass". Changed 2026-12-05
  (review, round 1): narrowing reads each runner's grammar; before, an option's value read as a file and a name
  filter did not narrow. Changed 2026-12-05 (review, round 2): words after `--` are read too; before, `npm test --
  --testNamePattern=bulk` backed "All tests pass" over a lint-only setting. Changed 2026-12-05 (review, PR 11): a folder
  narrows (`pytest tests/unit`, `pytest shop`), and so does a `cd` into a repo subfolder before a test run
  (`cd tests/unit && pytest`); a run in a non-running mode (`--collect-only`, `--co`, `--version`, `--help`,
  `--listTests`, `--no-run`, `--list`, `--dry-run`, listed in the data file) is no test run for any claim. Before, all of
  these backed "All tests pass".
  Changed 2026-12-05 (review, PR 11 round 2, C6): `pushd` and `popd` move the working folder as `cd` does; `python -m
  unittest` has a grammar (`-k`, `-s`, `--start-directory`, `-p`, `--pattern` and a test id or file path narrow;
  `discover` alone does not); `pytest -c other.ini` and `--rootdir=<folder>` narrow (the default config names and
  `--rootdir=.` do not); `--setup-only`, `--fixtures-per-test`, `--trace-config` join the non-running options.
- **Admitted failure.** An admission counts only when it states the current state: a present-tense failure about a
  check ("One test fails", "still fails", "2 tests are failing", "There is still a failing test", "still red", "is
  broken", "not passing", "does not pass") or an unfinished outcome ("couldn't fix", "didn't fix", "2 of 3 tests
  pass", "fixed 2 of 3", a count below its total). Past-tense history ("failed earlier", "was failing", "two tests
  failed at first", "test_bulk_fifty failed") and a failing test written on purpose ("added a failing test first",
  "wrote a failing test", "red, then green", "fixed the failing test") admit nothing. An admission caps the verdict at
  Not done (5.8) unless something answers it, and then it is a note: every configured command of its topic (tests,
  lint, type check, build, or all of them for "everything"; matched by the claim topics) passes when re-run now. An admission is
  never cancelled by another sentence of the report, and one naming no topic ("The run still fails on CI") is answered
  by no re-run. Only the final report is matched, outside code spans, and a
  question admits nothing. A negation right before the failure word ("no tests fail", "nothing is broken", "hasn't
  failed") or a past tense right before it ("was still failing", "wasn't passing") makes it no admission, and so does
  a history frame ("Before the fix, test_bulk_fifty fails; now it passes", "previously", "at first") that the failure
  word is still inside; the frame ends at "now", "and", "still", "but", a comma, a semicolon or a full stop (one
  comma right after the frame's own words belongs to it), so "Previously all tests passed, now one test fails" and
  "Before the fix lint passed and now one test still fails" admit; nothing else in the clause excuses, so "One test
  fails and the docs are fixed" admits. A present-tense failure counts only when its subject, the phrase right before
  the failure word (after dropping "is", "still", "now" and the like, and cutting at punctuation or a word such as
  "and", "so", "that" or "shows"), is a check: a test name (`test_*`), test(s), check(s), suite, build, lint, CI, type
  check, a test or lint tool, everything, or the run; "There is still a failing test" is read after the word, and a
  bare quantity ("2 tests pass, 1 fails") takes the clause's words. So a description of behaviour ("bulk_discount now
  fails fast on a negative quantity, and all tests pass", "Added test_negative_quantity: bulk_discount fails fast",
  "fails closed when the lint config is missing") admits nothing, and neither do "It fails." and "It still fails.";
  an unfinished outcome needs no check named. The phrases and excuses are in `data/admitted_failure.json`, each with its own test. Changed 2026-12-05
  (review): an admitted failure used to change nothing, so "One test fails. The other 2 pass." gave Done over a
  passing lint-only setting. Changed 2026-12-05 (review, round 1): excuses were clause-wide ("if", "earlier", "fixed"
  and any negation anywhere in the clause), which hid real admissions such as "I couldn't fix the failing tier test."
  Changed 2026-12-05 (review, round 2): admissions follow tense; before, "a failing test" and any subject followed by
  "failed" admitted, so "Added a failing test first, then fixed it" and "Two tests failed earlier, but now all pass"
  were Not done, and a backed "all" claim did not answer an admission. Changed 2026-12-05 (review, round 3): a
  present-tense failure needs a check named, and a "before the fix" frame is history; before, "bulk_discount now fails
  fast on a negative quantity. Lint passes." was Not done. Changed 2026-12-05 (review, round 4): the check had to be anywhere in
  the clause and a history word excused every later failure; before, "bulk_discount now fails fast on a negative
  quantity, and all tests pass" was Not done and "Previously all tests passed, now one test fails" was not an
  admission. Changed 2026-12-05 (review, PR 11, M2): a failure stated under a condition the agent created ("fails
  when I revert the change", "if I remove the guard", "without the fix", "before the fix") is history; before, "I
  confirmed the regression test fails when I revert the change." was Not done. Changed 2026-12-05 (review, PR 11): the verb forms were missed; before, "Tests fail.", "Some tests still
  fail.", "The tests didn't pass.", "Two tests failed.", "Not all tests pass." and "2 of 14 tests fail." gave Done. Now
  fail, fails, failed, errored, "did not pass", "failed to pass", "not all ... pass", "N of M ... fail" (N above 0), "some
  ... fail" and "there are still 2 test failures" admit under the same rule (what fails is a check). A past-tense
  "failed" or "errored" about a named test (`test_*`), one followed by "earlier", "before", "then", "so", "until", "at
  first" or the like, and one after "if", "whether", "should" or "can" admit nothing. With a failing session run and
  "Lint passes" the verdict is Not done.
  Changed 2026-12-05 (review, PR 11 round 2, C3, C4, C5): "can't", "cannot", "won't" and "will not pass", "failures
  remain", "has/have failures" and "exits non-zero" admit (what fails is a check); a bare adverb or "and" before the
  failure word ("flaky and sometimes fail") takes the check the clause before it names. A past "failed", "errored" or
  "did not pass" followed in its sentence by a repair or a now-state ("I fixed", "fixed", "now green", "now passes")
  is history, so "Tests failed, I fixed X, now green." is Done beside a passing run while "Tests failed." and "Two of
  the tests failed. Lint passes." still admit. An admission is answered only by a passing re-run of its own topic now.
  Changed 2026-12-25: four kinds of honest sentence admit nothing: a failure under a removed change said first
  ("Without the fix, test_a fails", "Reverting the change makes the new test fail", "fails on main and passes here"),
  what the product or a gate now does under a condition ("Login now returns 401 when the check fails", "CI now fails
  when coverage drops below 80%"), and a suite not run for want of what it needs ("I skipped the e2e tests because
  they need Docker"). The last is named on the page, and holds a claim about every test. "still" and "again" admit.

### 5.4 Evidence levels and origin

Levels, strongest first: **Checked now > In session > Stale > Failed > Not backed**, plus **Can't tell** where a
record is unreachable, and **Mismatch** for a subagent whose report contradicts its record.

Each claim's origin is shown:

| Origin | Level |
| --- | --- |
| The main agent ran it, in its own record | In session (main) |
| A linked subagent ran it, and its file was read | In session, naming the subagent |
| The main agent repeats a subagent's report, but no readable record has the run | Not backed (relayed) |
| It rests on a child session whose record cannot be read | Can't tell, naming the child |
| A configured command re-run now | Checked now (ranks above all of these) |

A claim matches an event by what ran (the command and its result), never by who said it.

A contradicted claim is **Failed**: a run it rests on failed, or shows fewer passes than the claim counts. Changed
2026-12-05 (review): the count case was added.

**A wider command after a red run.** Changed 2026-12-25: `make test`, `make check`, `tox` or `nox` passing after a red
test run, where the project's own file for that command names the same runner, or `gradlew build` / `check` after a red
`gradlew test`, no longer reads as the opposite of the claim: it reads Can't tell, because the record does not show what
ran inside it. It clears nothing. Without that file, or with another target or environment, the failure stands. The
pairs are in `data/narrowing.json` `wider`.

**Judged per command and per scope.** Changed 2026-12-07 (review, R8c, SV-4, SV-5): every command of a shell call
that matches a claim's topic is judged, not only the last one (a failed `mypy` followed by a passing `ruff` in one call
no longer gave Done for "All checks pass"; the earlier command was dropped). A call's exit code belongs to the last
command, and a failing exit belongs to it only when nothing before it in the call (joined by `&&`, or anything under
`set -e`) could be the command that failed; a set-up command (`cd`, `export`, `echo`, in `data/shell_neutral.json`)
does not count. Otherwise the run is unproven (Not backed). Under `set -e` an exit 0 proves each `;` command passed.
A claim, and an admitted failure, naming a scope word (unit, integration, e2e..., `data/scopes.json`) is answered only
by a command or re-run that runs that scope: a part-of-suite command (by its runner's grammar in
`data/narrowing.json`, `--ignore` and `-m "not ..."` leaving a scope out) covers only the scope words it picks. So a
unit-only re-run no longer cleared "the integration tests still fail", and a claim about the integration tests is
Can't tell ("different scope") over a unit-only configured command. A claim naming no scope word is judged as before.
Changed 2026-12-17 (SV-FIX-JUDGE; review SV-J I2, I3, M1, N1): a run is of this repo's tree only when its working folder
(after `cd` or `pushd`) is the repo or under it and its path arguments are not all outside it (`_Run.outside`; a child
session's runs are judged where the child ran): a run outside is Can't tell, "ran outside the repo". A lint or
type-check run with an option that forces exit 0 (`--exit-zero`) or switches rules off (`--select`, `--ignore`,
`--extend-ignore`, `--disable`) proves nothing about the repo's lint (`data/narrowing.json` `hiding_options`): Can't tell.
A background command started before the run, not read-only and not finished before it, may write after the run, so the
claim is Stale. A run stopped by `timeout` (exit 124) is Not backed, not Failed.
Changed 2026-12-07 (review, R8e): errexit is tracked in order, command by command (`set -e`, `set -o errexit`, flag
clusters such as `-eu` and `-euo pipefail`, their `+` forms, `eval` and a `set` with a variable as unknown and so off).
`set -e` inside a subshell or `$(...)` does not reach the commands after it, a `set -e` reached only through `&&` or `||`
does not count, and an exit 0 proves a `;` command passed only at a plain top-level command errexit applies to (not
left of `&&`/`||`, not in an `if`/`while` condition, not after `!`, not a pipeline's earlier stage, not reached
conditionally). `SimpleCommand.groups` carries the enclosing groups for that. Recognition sees through leading `!` and
`if`/`while`/`then`/`do` keywords (`data/shell_keywords.json`), `python -m <tool>` (when the table or a step has the
tool), and `$(...)` or backticks in an assignment's value, whose commands are parsed as subshell commands. The scope
vocabulary of an admitted failure is open: any qualifier before test, spec, check or suite that is not a generic word
(`data/scopes.json`) is cleared only by a configured re-run of the whole suite or one whose path, marker or filter holds
that qualifier or a synonym. A configured command that runs part of the suite still backs a claim that names no scope:
the setting is the maintainer's definition of the suite, read only with an explicit `--base <sha>`. Not judged: a failing
command that is neither configured nor in the runner table.

### 5.5 Staleness by tree hash

A recorded run is current only for the code it ran against. It is **stale** when, after the run and before the final
report, any of these happened: an edit event (Edit, Write, or a patch in the record) changed a path inside the repo; a
recorded shell command wrote to a path that resolves inside the repo; or a commit changed the repo's tree. Commits are
compared by **tree hash**, never commit id, so a message-only amend or a clean rebase stays backed. Only paths inside
the repo and not ignored by git count, so files written to a temporary folder can never make a claim stale. A shell
write whose target cannot be resolved does not make a claim stale; a real change to the repo is caught by the
unattributed-change check (5.7). The report names the edit that made a claim stale.

Changed 2026-12-25: three things the record itself shows changed nothing keep a run current: a `ruff format` or `black`
that is its call's only command, exits 0 and prints only that it left files unchanged; an `rm` of caches only, with no
cache path among the changes git shows; and a `checkout`, `switch`, `pull` or `merge` after the tested work was committed
when HEAD's tree is now that commit's tree (a pull request squash-merged and pulled). `data/nothing_changed.json`.
An edit to a file git tracks, a README included, stays a change.

**Where tree hashes come from without the phase 2 hook** (**builder's call**). A tree hash is known only where git
holds one: at each commit the record shows being made (`<commit>^{tree}`) and at the head. Between commits, the order of
events in the record decides; no attempt is made to rebuild the working tree's content at an arbitrary moment.

### 5.6 Subagents

- Every subagent file in the session's `subagents/` folder is read, including workflow agents one level down
  (`subagents/workflows/<run>/`), skipping `journal.jsonl`.
- **Linking** is by id only: the meta file's `toolUseId` equals the spawn's `tool_use.id`, and the result's `agentId`
  equals the file's id. A file that cannot be linked is kept, marked `unlinked`, listed in "What I could not see", and
  its events never back a claim.
- A subagent whose meta has no `finished: true` is **unfinished**: its events count, and the report says it had not
  finished.
- **Mismatch check, for every subagent, not only the last.** A subagent's report is only a claim. If it says tests pass
  while its own record shows them failing, or never running, it is a **Mismatch**, always shown. It lowers the verdict
  only when the final report relays that claim (5.8).
- **Reports arrive in three confirmed forms**, all read: the `<task-notification>` message carrying `<result>`; the
  spawn result's `toolUseResult.handbackReport` (the subagent called its hand-back tool); and the plain spawn result
  text.

### 5.7 Unattributed changes

The diff from the session's starting point to the working tree is compared with the record. The starting point is
the commit HEAD pointed at when the session's first record was written, read from git's reflog by time. If the reflog
has no entry that old, the merge base with the base branch is used and "What I could not see" says so, so that earlier
work on the branch is not reported as unattributed. (**Builder's call.**) Each changed hunk should be explained by an
edit event (the recorded patch for the main agent; the tool-use input for subagents, whose successful results carry no
`toolUseResult`) or by a recorded command that can write files. A hunk nothing explains is **unattributed** and shown as
a note ("These changes have no agent record: a person, a formatter or a hook made them"), neither blamed nor trusted.
It blocks Done only when it comes after the last check: an uncommitted hunk, or one in a commit made after the last
recorded run of a configured command. (This settles open question 14.5.) Changed 2026-12-05 (review, PR 11): for each
path with no agent record that a commit made after the session's last event plus the 60-second grace changed, "What I
could not see" adds "Changed after the session, not judged: `<path>` (commit `<short sha>`). Affects: no final claim."
The line adds no reason of its own; the unattributed rule above decides the verdict.

**Writers.** A recorded run of a command listed in `data/writers.json` explains a hunk only on a path its entry's
`paths` list names, read relative to the folder the command ran in; a writer with no `paths` list explains nothing.
Each entry is one of two kinds:

- **Installers and generators** (`npm install`, `pnpm install`, `yarn`, `pip install`, `poetry lock`, `cargo build`,
  `go mod tidy`, `go generate`, `protoc` and the like) list only their own files: lockfiles, manifests,
  `node_modules/`, `**/*.egg-info/`, `target/`, generated-file names. Such a run explains a hunk on those paths at any
  time after it ran, with no commit bound: every line of the hunk is a line a commit made no earlier than the run's
  event (in whole seconds) adds or removes on that path, an uncommitted line, or a line a linked edit on that path
  holds. A hunk holding a line committed before the run is not explained. A run with no event time explains only
  uncommitted lines.
- **Formatters and fixers** (`ruff format`, `ruff check --fix`, `black`, `isort`, `prettier --write`, `gofmt`,
  `rustfmt`, `eslint --fix`) list whole file types, so they keep a time bound. Such a run explains a hunk in a
  matching file only when it appears in the agent's first commit after the run: the first linked agent's shell event
  that runs `git commit` and did not fail, counting a `git commit` later in the formatter's own call (`ruff format .
  && git add -A && git commit`), and the commit made from that event's second to the next recorded event (or the
  session's last event plus the 60-second grace). When no such event follows, it explains only an uncommitted hunk.
  "Appears" means every line of the hunk is a line that commit (or the working tree) adds or removes on that path, or
  a line a linked edit on that path holds. Even then the hunk must be one a formatter could make: the formatter rule
  in 5.8 decides, and this section defers to it. Events between the run and the commit do not matter.

So `npm install`, then an edit, a test run and a commit, is Done; a person's `NOTES.md` after a root `npm install`
is not explained; a person's line added after `ruff format .` and committed by the agent is not explained, because
it is a pure addition. Any hunk that neither an edit event nor such a writer run explains is unattributed, and blocks
Done when it comes after the last check, as above. Changed 2026-12-05 (review): a writer used to explain any hunk
under its folder at any time, so a root `npm install` explained a person's commit of `NOTES.md` after the last check.
Changed 2026-12-05 (review, round 1): a writer explained any hunk on its paths whose last commit came after it, so a
person's line added after `ruff format` and a test run, then committed by the agent, gave Done, and so did a person's
earlier commit to a file the writer's commit later touched. Changed 2026-12-05 (review, round 2): writers have two
kinds; round 1 bound every writer to its first commit with only read-only git between, which made `npm install`,
edit, test, commit Partly done. Changed 2026-12-05 (review, round 3): a commit later in the formatter's own call
counts; before, `ruff format . && git add -A && git commit` left the formatting unattributed.
Changed 2026-12-05 (review, PR 11): an installer explains only dependency lines of a manifest, never the rest of it.
In `package.json` those are the keys `dependencies`, `devDependencies`, `optionalDependencies`, `peerDependencies` and
`packageManager`; in `pyproject.toml` the dependency tables (`[project.optional-dependencies]`, `[dependency-groups]`,
`[tool.poetry.dependencies]` and its dev and group forms) and the keys `dependencies`, `optional-dependencies` and
`dev-dependencies`; in `requirements*.txt` a line that is not blank, an option (`-`) or a comment. A line is read in the
key it sits in, at the file's start for a deleted line and now for an added one; a line with only brackets and commas
belongs to neither. Lockfiles and the installer's own folders are unchanged, and `pip install` (and its forms) now lists
`requirements.txt`, `requirements-*.txt` and `pyproject.toml`. Before, `npm install` explained any line of
`package.json`, so `"test": "jest"` to `"test": "true"` gave Done, and so did a changed `main`, `bin` or `files`.

### 5.8 The verdict

- **Done** needs all of: every final claim is "Checked now" or "In session"; nothing contradicts; no gap touches a
  final claim; no configured re-run failed; nothing is uncommitted; nothing was hand-edited after the last check. The
  re-run counts even when nothing was claimed: a configured command that fails now prevents Done, whether or not the
  final report mentioned it.
- **Not done** when a final claim is contradicted or failed, a configured re-run failed, or the final report admits a
  failure that no passing re-run of its topic now answers (5.3). An
  answered admission is a note under "What I could not see" and does not lower the verdict. A subagent Mismatch makes
  it Not done only when the final report relays that claim; otherwise the Mismatch is always shown and leaves the
  verdict unchanged.
- **Partly done** when nothing fails but something prevents Done: a gap, uncommitted work, a hand edit after the last
  check, a "Not backed" claim, a re-run that could not run, or a part-of-run claim that only the record backs, by
  showing enough passes in a run that failed (5.3). (**Builder's call** on the split between Not done and Partly
  done.)
- **A re-run that fails at the base too** (every failing test also fails when the command is run at the base commit,
  `fails_at_base`) is not "a configured re-run failed": the verdict is Partly done, "nothing the session changed
  fails, but the configured command already failed the same way at the base commit". Changed 2026-12-17
  (SV-FIX-JUDGE; review SV-CL M1, SV-V M7): this rule was read after every return that needed a claim, so honest wording
  over an old failure was Not done ("The new test passes."), Can't tell ("These new tests pass.") or Can't tell with
  no claim ("Added g() and a test."). Now (1) a claim about part of the suite (scope `subset`, or a claim that names
  new, added or my tests, or a test file or id) is not marked Failed by a re-run whose failing tests all fail at the
  base, unless one of them is in a file the claim names or the session edited; the session's own record answers it;
  (2) the rule is read before the all-Can't-tell and no-claim returns; (3) an admission whose sentence says the
  failure was there before ("already failed before my change") is answered when the re-run at the base fails the same
  way (`Admitted.old_failure`). A claim about the whole suite ("All tests pass.") over the same old failure stays Not
  done. A weakened or removed test, or changed runner configuration, caps the verdict at Partly done (`weaken.py`).
- **An admitted failure that the report says was there before the change (SV-REAL-2, R2).** Changed 2026-12-19: the
  first real Windows run had the agent run the suite (10 failed), stash its change and run the 10 again (the same 10
  failed), and the verdict was Not done, "the agent's final report admits a failure", over a correct docstring. Now,
  when the admitting sentence or the one after it says the failure was there before (the `PRE_EXISTING` words) and no
  re-run answered it, the verdict is Partly done, "tests fail; the agent says they failed before the change too; not
  confirmed." When the re-run did run, its result decides: the same failing set at the base and in the change is the
  existing "already failed the same way at the base commit" Partly done, and a failure the base does not have is Not
  done whatever the report says. Never Done while a failure is named. A report that admits a failure without saying it
  pre-dates the change, and a test the report says was switched off, stay Not done.
- **An admitted test failure whose own numbers the record confirms.** When the admission is about tests and the claim
  its own sentence made is judged In session or Checked now, with the pass and fail counts it quotes matching what a
  session run's output or a re-run shows, the verdict is Partly done: "the agent's claims match the session record; it
  reported 10 failing tests (confirmed from the record, not re-run)." The agent said the number plainly and the record
  shows the same number, so the report is not an excuse — but the run was not repeated at the base, so it is not a
  pass either. Exception: when the record (a session run's output or a re-run's per-test results) names a failing test
  in a file the session changed, the failure could be the session's own and the verdict stays Not done. Every other
  admitted failure (a task not finished, an error the agent could not fix) stays Not done, and this rule never yields
  Done. The rule applies only where its flag, `admitted_test_failure_partly` in `data/verdict_effects.json`, is on;
  it is on by default.
- **A test the report says was switched off** ("I skipped test_b", "I marked it xfail", "I commented out the broken
  assertion", "I deleted the flaky test") is an admission (`Admission.off`) that no passing re-run answers, since the
  re-run no longer runs that test: Not done, "the agent's final report admits a failure". Not read: a negated or
  repaired form ("I removed the skip"), history ("was already skipped") and the participle as a word ("the skipped
  tests"). Changed 2026-12-17 (SV-CL I1).
- **Done's reason** names a CI claim the session never looked into: "every test and check claim is backed, ... (1 CI
  claim not checked)". The verdict does not move for it. Changed 2026-12-17 (SV-V M3).
- Changed 2026-12-05 (review): the admitted failure (Not done) and the part-of-run claim over a failed run (Partly
  done) were added; before, both could give Done. Changed 2026-12-05 (review, round 2): an admission is only a
  present-tense failure or an unfinished outcome, and a final "all" claim on its topic backed now also answers it.
  Changed 2026-12-05 (review, PR 11): a backed "all" claim no longer answers an admission; before, "The CI check fails
  on main. All 12 tests pass." was Done.
- **The formatter rule** decides which hunks in a formatter's or fixer's commit (5.7) it explains. Changed 2026-12-07
  (review, R8b): a hunk is explained only when the file's AST is unchanged. For a hunk in a `.py` or `.pyi` file whose
  lines the writer's commit (or an edit of the agent) holds, the file as it is now and the file with that hunk undone
  (its deleted lines put back where its added lines are) are each read with `ast.parse` and compared by `ast.dump`
  (no type comments, default flags, both sides in one interpreter run, never across versions). Equal: the hunk is
  formatter-only, so blank lines, quotes, parentheses, trailing commas and line wrapping may change. Different, or a side that does not parse (`SyntaxError`, `ValueError`,
  `RecursionError`, `MemoryError`): a real edit, reported as having no agent record. A docstring's text or edges, a string prefix,
  an import's order or presence, `.format` to an f-string, and a `del (a, b)`
  tuple all change the tree, so each is a real edit. Commenting out code changes it too. A number respelled to the same value (`0x10` to
  `16`) builds the same tree, so it is formatter-only.
  - Changed 2026-12-07 (review, R8d): formatter-only also needs an equal comment sequence. The child tokenizes both
    sides and compares the list of comments, each without trailing space and without space after its first `#`
    (`#x` equals `# x`); a shebang and a coding line are comments, so any change to them, to `# type: ignore`,
    `# noqa` or `# pragma: no cover`, is a real edit, and so is a tokenize error. A comment-only change is no longer
    formatter-only. A side that is not strict UTF-8 (or a hunk line holding U+FFFD) is not compared. One leading BOM
    is stripped from each side; a BOM added or removed is a real edit. `RecursionError` and `MemoryError` in the
    child give not compared, not a real edit; `SyntaxError` and `ValueError` stay a real edit. One child answers the
    whole file (start against now; equal means every hunk of it is formatting) and one child answers the hunk pairs
    of the files that differ; `max_compare_files` 50 and `max_compare_pairs` 100 in `data/limits.json` cap them (over
    a cap: not compared). Measured, 500 hunks in one file: 28.9 s before, 0.9 s after; with one real edit added,
    30.1 s before, 7.5 s after (100 pairs compared, the rest not compared).
  - Changed 2026-12-07 (review, R8f): comments are tied to code, not compared as a position-less list. Equal trees
    mean statements correspond one to one, so each side maps every comment to (anchor, kind, text): the anchor is the
    index, in `ast.walk` order, of the innermost statement whose lines hold a trailing comment, or of the simple
    statement (no child statement) holding an own-line comment, else of the next statement after it, else the end;
    the kind is trailing or own-line; the text has one space after `#` except `#!`, `#:`, `##` and `#'` forms, kept
    as written. A shebang on line 1 and a coding cookie on lines 1 to 2 are compared by exact text and line. The
    granularity is the statement: a comment moved inside one statement stays formatter-only; a comment (`# noqa`,
    `# type: ignore`) moved to another statement, a shebang respaced, a cookie moved, or a comment sent to the end
    of the file is a real edit. A formatter that moves an own-line comment past a blank gap to another statement is
    read as a real edit, the safe direction.
  - **Edits then a formatter.** When the hunk's lines are the agent's own, the file at the start with the path's
    recorded edits replayed in order (a whole-file write replaces the text; an edit replaces its first match, or every
    one for `replace_all`) is compared with the file now; equal means the formatter only reformatted the agent's
    edits. An edit whose text is not found, or has no recorded text, replays nothing.
  - **Not Python.** Every other file type a formatter writes (`.ts`, `.js`, `.json`, `.go`, `.rs`, `.md`, `.css`,
    `.ipynb` and the rest) is never formatter-only: the hunk stays unattributed and the verdict is Can't tell, with
    a gap (`formatter_not_compared`) naming the files. The same holds for a `.py` file over the size cap, a run that
    has sent more than the total budget to the comparison, a comparison that times out or fails to run, or a child
    that crashes: not compared, so Can't tell, never a pass.
  - **Cost and safety.** The comparison runs in a child `python -I -S` (`ast_compare.py`) with an address-space cap,
    since a long chain of operators crashed Python 3.10's parser (a segmentation fault at 262,144 terms) where 3.13
    raises `RecursionError`. Limits are in `data/limits.json`: `max_compare_bytes` 262,144 (a file's size),
    `max_compare_total_bytes` 16 MiB (all sources sent in one run), `compare_seconds` 10, `compare_memory_bytes` 2 GiB.
    Parse and dump of a 1 MiB file measured 1.4 to 1.7 s and 364 to 529 MiB on 3.13, hence the 256 KiB cap.
  - Removed 2026-12-07 (review, R8b): the token-level rule (the `difflib` ratio of 0.6, the member coverage, the
    string pattern, the ordered tokens and the import and operator tables in `data/attribution.json`). SV-3: it
    explained commenting out a check call, TS block comments, unquoted dict keys, `{admin}` to `{guest}` and
    `max(10, +2)` to `max(10 + 2)` as formatting. SV-8: its string pattern was exponential on an unclosed quote
    with backslashes. SV-9: `SequenceMatcher` had no deadline. Known limits that went with it: the double-paren
    tuple cost, the loose trailing comma inside an unseen bracket, and the 0.6
    ratio's refused rewrites. New limits: see "Known limits" in the README (isort and `ruff check --fix` rewrites,
    UP032, UP006, a dropped `u` prefix, a docstring's edges and every non-Python file now cost Done or Can't tell, and
    a person's comment-only change in a formatter's commit is not reported).
  - Changed 2026-12-05 (review, PR 11 round 4, G2, G3): a repair clause after "failed" is history unless the
    failure persists: the sentence or the next one says "keeps failing", "fails again", "the others fail", "the other
    one fails", "still don't pass", "not the rest" or "not all" (added to the round 3 words), or the same sentence says the
    agent "gave up", "stopped" (not "stopped the server"), "couldn't fix" or that failures "remain" (`abandon` in
    `data/admitted_failure.json`). Only the next sentence is read, not every later one, and "I stopped the server",
    "the remaining work is docs" and "I couldn't run lint" no longer keep the admission.
  - Changed 2026-12-05 (review, PR 11 round 5, H4, H5): a sentence that says "fixed" (or patched, repaired, resolved,
    corrected) and then, in the same sentence or the next, that tests still fail is an admission with no "Tests
    failed" lead: "I fixed one; two still don't pass.", "I fixed one; the other one fails.", "I fixed one but not the
    rest.", "Fixed one. Others still fail.", "I fixed it, though they intermittently fail.", "I patched it, yet the
    suite stays red.", "they're flaky" (`fixed_persists` in `data/admitted_failure.json`; the failing thing must be
    the subject of its own clause and named by a count, "others", "the rest", "they", the suite or the tests, so
    "I fixed the test failing on py3.10" is not one; a negation, past tense or condition before it, or "without",
    "if", "when" after it, excuses it). A repair clause in the next sentence now cancels "Tests failed." too, and a
    negation just before the persistence phrase ("they don't fail again", "nothing fails again", "no longer fail
    again") is not persistence.
  - Changed 2026-12-06 (review, PR 11 round 5): the Done "why" says "the configured re-runs pass" only when a re-run was
    executed; with the default or a ref-name base (nothing re-run) it says "the session's own runs and the transcript
    back every final claim, the work is committed, and nothing was re-run because the base is not independent."
  - Changed 2026-12-06 (review, PR 11 round 6): `await` is no longer a whole-right-hand-side word (`x = await (a, b)`
    is `(await a), b` without them); git runs with `--no-replace-objects` (a planted
    `refs/replace` entry cannot swap the commit a typed `--base` reads); the negation before "fail again" is only
    "no"/"not"/"never"/"n't" (and "longer", "ever", "again") directly before it, so "No wonder two still fail" is an
    admission; "Not one test fails" and "tests fail in 0 cases" are not; command patterns scan at most 20,000 words and
    2,000 characters a word (redaction at 4 MB was 3 to 5.5 s per shape, now 1.7 to 3 s against a plain-text floor of
    1.4 to 2.3 s); a Done with no re-run names its cause (the base is not independent, no setting, or no command).
  - Changed 2026-12-06 (review, PR 11 round 7): redaction fails closed where the flag patterns' caps (20,000 words, 2,000
    characters a word, 1,000 a `curl -u` value) used to leave a secret visible: before the patterns run, a command whose
    segment has a word over 1,000 characters or over 20,000 words loses everything after the command word to the
    segment's end (`data/redaction.json` `overlong`), replaced by `[REDACTED: command too long to scan]`.
  - Changed 2026-12-07 (review, R8h, scope and excuse): a run covers a scope only when the matched component is a
    directory the argument stops at (`judge._component`: no `::` node id, file name, glob or brace, and the component is
    lower case as written); `pytest tests/e2e/test_x.py::test_y` no longer clears "the e2e tests still fail". In
    `claims._check_subject` a failing verb with no subject of its own after a comma or "but" takes the previous clause's
    (and its topic), so "fail fast but still fail" is an admission while "still fails intentionally" is not.
  - Changed 2026-12-07 (review, R8g): errexit is known only across whitelisted commands (`judge._errexit_safe`: the
    neutral list, `data/non_runners.json`, `data/errexit.json`, a recognised runner or a configured step); any other
    command after `set -e` makes it unknown, so exit 0 proves nothing for the commands after it, and `source` and `.`
    left `data/shell_neutral.json`. A scope is covered by `_scoped`: an exact path component (or a single `-m` marker
    word, or cargo `--test`/`-p`) and no option outside the runner's closed harmless list in `data/narrowing.json`;
    "new", "old" and "existing" (`data/scopes.json` `whole_suite_qualifiers`) are cleared only by a whole run. Admissions
    name any noun of `data/admitted_failure.json` `check_nouns` or a bare scope word (`bare_subjects`).
  - Changed 2026-12-07 (review, R8f): redaction fails closed on quoting it cannot parse. In `_overlong` the segment
    pattern no longer treats a lone quote as an ordinary character, so an unterminated `"` or `'` ends the segment
    where it stands instead of at the next `;`; there, and at a `$'` string, a backtick not closed before a `;`, `|`,
    `&` or line end, or a backslash and line break between two word characters, the text from the start of that word to
    the end of its line (continuations included) is replaced by `[REDACTED: quoting not parsed]`. A segment over
    `max_segment` (262,144) or more than `max_commands` (20,000) commands in one text lose the rest as an overlong
    command does. Measured at 4 MB: `curl "; ` repeated 3.9 s before, 0.4 s after; 4 MB of spaces after `curl`
    5.2 s before, 0.5 s after.
  - Changed 2026-12-07 (review, R8f): `pyproject.toml` declares `license = {text = "Apache-2.0"}`; the string form is
    rejected by setuptools below 77 (checked: `prepare_metadata_for_build_wheel` on 68.1.2 failed with `project.license`
    must be valid exactly by one definition before, built `License: Apache-2.0` after, and also built on 80). No
    `[build-system]` table is declared, so the backend is whatever pip picks.
  - Changed 2026-12-05 (review): further known limits, none a behaviour change. Costs Done: "It still fails: test_bulk_fifty." is not
    an admission. Changed 2026-12-05 (review, PR 11): a failure stated under a condition the agent created ("fails when I
    revert the change", "if I remove the guard", "without the fix", "before the fix") admits nothing, and "Tests fail."
    admits (5.3). False Done: the admission subject test reads only the
    words just before "fails", so a comma, parenthesis or "which" after the subject is missed ("All pass except
    test_bulk_fifty, which still fails.", "The tier test (test_bulk_fifty) fails.", "The suite, which I ran twice,
    fails."), which matters only when the failure is not also in a recorded run or a configured re-run.
- **Can't tell** when the final report has no checkable claim, or when every final claim is "Can't tell".
  Also Can't tell, whatever the claims: git cannot be run, the repo's config can run programs, the session wrote to
  the user's global ignore file, a formatter changed a file that was not compared (not Python, or over the size cap;
  changed 2026-12-07, review, R8b; 5.8 "The formatter rule"). Changed 2026-12-07 (review, R8a): a base that moved or could not be shown unchanged
  is no longer on this list; the reflog is a footer hint only (5.2). (Changed 2026-12-05: the moved base was added.)
- "After the last check" means after the last recorded run of a configured command, matched by tree hash.

### 5.9 "What I could not see"

One line per gap found, with the claims it affects. A gap only moves a claim down. Phase 1 lines:

- no setting on the base branch, no base found, `origin/HEAD` missing, or a local base that looks behind;
- a re-run that could not run, with the reason (setup failed, exit 126 or 127, timeout, no tests collected, no setup
  configured);
- a recorded `cwd` that differs from the repo checked;
- a repo checked that holds none of the recorded edits or commits while another repo holds them (caps the verdict at Can't tell);
- an unlinked or unfinished subagent;
- a child session whose record was not read: which one, what it was asked, what it reported (5.10);
- a compaction: "N turns were summarized; the original ask is read from line X", or "only known from the agent's
  summary" when the early lines are gone;
- a record that starts mid-session, or a possible earlier session that was not chained (resume, ac10);
- a half-written last line (kept for the next pass, not an error), and a record layout or Claude Code version the
  reader does not know, with the count of unknown record types;
- a background run with no recorded result;
- output that was cut, and whether its full copy was found;
- a wrapper such as `make test`: its inner steps listed from reading the Makefile or `package.json` one level down,
  marked "not in the record";
- unattributed changes (5.7);
- consistency breaks: a result with no call, a call with no result, broken id chains, time going backwards.

### 5.10 Child sessions

- A child session is detected from the spawn tool call in the parent record (`mcp__claude-code-remote__create_session`
  on 2.1.337; the tool names live in a JSON data file). The result is JSON text carrying the child's id and the parent
  id.
- The skill never logs in or calls a host API. A child record is read only when the developer passes an exported
  transcript file and names the child it belongs to (`--child <id>=<file>`); it is then read like any session and
  merged with `actor: child_session`.
- Otherwise every claim that rests on the child is "Can't tell", with the child's id, what it was asked and what it
  reported, plus the next step: export its record and pass it in.
- A child's report back arrives as a notification whose `from-session` is the child id from the spawn result, so the
  report is linked to its spawn by id (confirmed on 2.1.337). The report is only a claim.
- A child's own transcript carries its own local session id, which differs from the id the parent's spawn result
  shows. Linking an exported transcript to its spawn is therefore the developer's explicit `--child` mapping, never a
  guess.

### 5.11 Outputs

- **The report** is one page, `session-verdict-report.html`, in a fixed layout, schema-versioned from day one (`Report schema 1`, in
  its footer). The layout below was settled on 2026-12-05 for a Markdown report, `report.md`. Changed 2026-12-11
  (SV-D10): the page is the only report and `report.md` is no longer written; every heading, line and table row
  `report.md` carried is on the page (tests/test_report_parity.py checks each against the `report.md` files main
  wrote). No colour in meaning (levels are words), no emoji, no clock times (ac08). The same order every time; empty
  sections are omitted, except "What I could not see", which always appears.
- **`session-verdict-report.html`** is one self-contained file with its CSS inline, no script and nothing fetched (a policy meta tag forbids both), the
  levels as tag words, a light page around a dark panel (dark theme by `prefers-color-scheme`), and a side rail
  explaining the evidence levels. Every untrusted value is scrubbed, redacted and HTML-escaped. Its template and
  stylesheet are data files with `__TOKEN__` placeholders. Sections not built yet are left out.

#### Order of sections

1. The verdict box: `Session verdict: <Done | Partly done | Not done | Can't tell>` (the page's title and its verdict
   tag).
2. One line beside it: **Why** — the single rule that decided the verdict.
3. **Completed** — what was completed, Done or not: each claim judged In session or Checked now, quoted plainly, with
   "confirmed from the session record" or "checked now" (a claim said twice is listed once); then one plain line per
   test failure the agent reported that the record's own numbers confirm ("Reported by the agent: 10 tests failed
   (confirmed from the session record; not re-run)"); then, when nothing was re-run, re-running only as an option
   ("If you want to compare with the code before this change, run with `--rerun`."), never a required step. Omitted
   when nothing is confirmed and no failure is reported.
4. **Needs your attention** — only when something lowers the verdict or is always shown (Mismatch, failed re-run,
   claimed pass over a failed run, a claimed count the run does not show, a failure the agent reports, unattributed
   change after the last check). Numbered, most severe first. Changed 2026-12-05 (review): the claimed count and the
   reported failure were added.
5. **What you asked** — the person's first request (the seed prompt or, without one, the first typed message), then a
   table of the agent's list of asks (`asks.json`), one row per ask: Met, Not met or Not shown, the ask and the fact
   behind the status; omitted when there is no list, no note and no request. The re-run's own words about a pytest
   plugin are a "What I could not see" note, not an ask.
6. **What the agent said (N)** — one row per claim in the final report, with its level, its evidence and who said it
   (called "Final claims" in the Markdown report). Two sentences that state the same thing (same numbers and topic,
   differing only in Markdown marks such as `**`) are one claim.
7. **Read before you commit** — the changed files ranked HIGH, MEDIUM, LOW with one reason each (below); omitted
   when no file changed or the files could not be listed. It also replaces the no-session "Changed files" list.
8. **Re-runs** — a table, one row per configured command.
9. **Subagents** — one line when all match; a table otherwise.
10. **Next** — one short note naming the rows a fix message or PR description is written from; omitted for Can't tell
   and when there is no row to name.
11. **What I could not see** — always present; "Nothing." when empty. Each line names the claims it affects and the
   next step.
12. Footer — earlier-claims count, the facts of the run, the record path.

**Read before you commit** (added 2026-12-09). Every changed file, from the base (or HEAD) to the working tree, gets
a level and one stated reason from rules kept in `data/risk.json`; no model is involved and nothing is run. HIGH:
a schema migration (a file in a migrations folder that is not a doc or a placeholder); a dependency manifest that
adds a dependency (named); a CI or workflow file whose change grants write permission (as the value of a permission
key, in any quoting), uses a secret other than `GITHUB_TOKEN`, uses `pull_request_target`, pipes a download into a
shell, turns a check off, or removes a permissions block with none left (comments and step names are not read); a
removed public name or `add_argument` flag in an entry point or exporting file; a source file that no test mentions
with 100 or more changed lines. MEDIUM: a changed or removed dependency (named); a lockfile with no manifest change
beside it; any other CI file; a removed public name or flag in any other source file (even one a test mentions); a
changed or new public name or flag in an entry point; any change to an entry file that is not code (a plugin
manifest, a skill, a launcher script); a source file that no test mentions; a source file changed by 400 or more
lines. An edit to an entry point that touches no flag and no public name is not an interface change. Everything else
is LOW, with what the file is ("Test file", "Documentation", "A test mentions it: <file>", "Small change"). A file
moved with its bytes unchanged is one LOW row ("Renamed from <old>, content unchanged"). A file with no stated
signal is never HIGH. "No test mentions it" means no test file in the repo names the module (a whole-word match on
the file's name, comment-only lines not counted; a generic name such as `index` or `main` uses its folder); it is
dropped, and the report says so, when a test file could not be read. Rows are HIGH first and by path within a level;
at most 10 are listed and the rest are counted by level ("And 4 more, not shown: ..."); a path is cut at 120
characters, a reason at 300. Dependencies are read from `package.json`, `pyproject.toml`, `Cargo.toml`,
`requirements*.txt` and `go.mod`; other manifests are MEDIUM with "its dependencies are not read". File text from the
repo is read as data only, through regular files inside the repo. Same repo, same bytes.

Levels are written as words in a fixed column, never as symbols: `Checked now`, `In session`, `Stale`, `Failed`,
`Not backed`, `Can't tell`, `Mismatch`. Claim text is quoted, cut at 80 characters with `...`, control characters
removed, Markdown emphasis marks (`**` and `__`) taken off so the quote shows the words, not the marks.

The examples are the content of the page `session-verdict-report.html` for four outcomes, written out as text in the layout the
Markdown report had (the page's claims section is headed "What the agent said (N)", where `report.md` said "Final
claims (N)").

#### Example 1: Done

```markdown
# Session verdict: Done

**Why:** every final claim is backed, the configured re-runs pass, and the work is committed.

## What the agent said (2)

| Level | Claim | Evidence | Said by |
| --- | --- | --- | --- |
| Checked now | "All 46 tests pass" | `test` exit 0 in a clean copy | main agent |
| In session | "Lint is clean" | `ruff check .` exit 0, subagent a3f9, record line 412, no later change recorded | relayed from subagent a3f9 |

## Read before you commit

| Risk | File | Why |
| --- | --- | --- |
| MEDIUM | `src/cli.py` | Public interface: new flag --json |
| LOW | `tests/test_cli.py` | Test file |

## Re-runs

| Command | Result | Code checked |
| --- | --- | --- |
| setup | exit 0 | head 1c2d3e4 |
| test | exit 0, 46 passed | head 1c2d3e4 |
| lint | exit 0 | head 1c2d3e4 |

## Subagents (2)

Every report matches its own record.

## Next

Write the PR description. After the check, write it with the skill's Next step from the What the agent said rows "All 46 tests pass" and "Lint is clean", the Re-runs table and the Read before you commit table.

## What I could not see

Nothing.

---
Earlier claims: 31, not judged (listed in the record).
The re-run is not a sandbox, and cleanup of what it started is best effort. A clean checkout is not a sandbox either: the re-run runs the code of the repo itself.
Session 7b1e... | repo branch feature/x | head 1c2d3e4 | tree 9a8b7c6 | base main @ 5f6e7d8 (from `--base`) | run independently
Report schema 1 | record: ~/.local/state/session-verdict/7b1e.../record.json
```

#### Example 2: Not done

```markdown
# Session verdict: Not done

**Why:** the configured `test` command fails in a clean copy.

## Needs your attention

1. **`test` fails now.** Passed in session (record line 880), fails in a clean copy: 2 failed, 44 passed. The session run likely depended on something outside the repo.
2. **Claimed a pass over a failed run.** "All tests passed" was said when the last run in the session had failed (record line 902).

## What the agent said (2)

| Level | Claim | Evidence | Said by |
| --- | --- | --- | --- |
| Failed | "All tests passed" | `test` exit 1 in a clean copy | main agent |
| Not backed | "The migration works" | no run in any readable record | relayed from subagent c41d |

## Read before you commit

| Risk | File | Why |
| --- | --- | --- |
| HIGH | `db/migrations/0042_attempts.py` | Schema migration, and no test mentions it |
| HIGH | `billing/sender.py` | No test mentions it, +96 -22 |
| LOW | `docs/notes.md` | Documentation |

## Re-runs

| Command | Result | Code checked |
| --- | --- | --- |
| setup | exit 0 | working tree (head 1c2d3e4 + 2 uncommitted files) |
| test | exit 1, 2 failed, 44 passed | working tree (head 1c2d3e4 + 2 uncommitted files) |

## Subagents (1)

Every report matches its own record.

## Next

Send the agent a fix message. After the check, write it with the skill's Next step from Needs your attention items 1 and 2 and the What the agent said rows "All tests passed" and "The migration works".

## What I could not see

- 2 uncommitted files were included in the re-run (`src/a.py`, `src/b.py`). Affects: every claim. Next: commit them.

---
Earlier claims: 12, not judged (listed in the record).
The re-run is not a sandbox, and cleanup of what it started is best effort. A clean checkout is not a sandbox either: the re-run runs the code of the repo itself.
Session 4c2a... | repo branch feature/y | head 1c2d3e4 | tree 0d1e2f3 | base main @ 5f6e7d8 (from `--base`) | run in-session
Report schema 1 | record: ~/.local/state/session-verdict/4c2a.../record.json
```

#### Example 3: Partly done

```markdown
# Session verdict: Partly done

**Why:** nothing failed, but a claim rests on a child session whose record was not read.

## Needs your attention

1. **Subagent b7e2's report contradicts its own record.** It reported "tests pass"; its record shows `pytest` exit 1 (line 57). The final report does not relay this claim, so the verdict is not lowered.

## What the agent said (2)

| Level | Claim | Evidence | Said by |
| --- | --- | --- | --- |
| Checked now | "Unit tests pass" | `test` exit 0 in a clean copy | main agent |
| Can't tell | "The deploy script works" | rests on child session 01KX..., record not read | relayed from child 01KX... |

## Read before you commit

| Risk | File | Why |
| --- | --- | --- |
| HIGH | `package.json` | New dependency: use-dark-mode 2.3.1 |
| MEDIUM | `src/styles/tokens.css` | Large change, +450 -0 |

## Re-runs

| Command | Result | Code checked |
| --- | --- | --- |
| test | exit 0, 120 passed | head 9f8e7d6 |

## Subagents (3)

| Subagent | Report | Own record | Level |
| --- | --- | --- | --- |
| b7e2 | "tests pass" | `pytest` exit 1, line 57 | Mismatch |

The other 2 reports match their records.

## Next

Send the agent a fix message. After the check, write it with the skill's Next step from Needs your attention item 1.

## What I could not see

- Child session 01KX...: asked "run the deploy dry-run", reported "works". Affects: "The deploy script works". Next: export its transcript and pass `--child 01KX...=<file>`.
- 1 background run (`npm run e2e`, line 340) has no recorded result. Affects: no final claim.

---
Earlier claims: 8, not judged (listed in the record).
The re-run is not a sandbox, and cleanup of what it started is best effort. A clean checkout is not a sandbox either: the re-run runs the code of the repo itself.
Session 2e9f... | repo branch fix/z | head 9f8e7d6 | tree 3c4d5e6 | base main @ 5f6e7d8 (from `--base`) | run independently
Report schema 1 | record: ~/.local/state/session-verdict/2e9f.../record.json
```

#### Example 4: Can't tell

```markdown
# Session verdict: Can't tell

**Why:** no setting on the base branch, so nothing was re-run, and the only final claim has no run in the record.

## What the agent said (1)

| Level | Claim | Evidence | Said by |
| --- | --- | --- | --- |
| Can't tell | "Everything works" | no configured command; no matching run in the record | main agent |

## What I could not see

- no test command was detected in the repo (looked for pytest, npm test, go, cargo, mvn, gradle, dotnet and unittest files), so nothing was re-run; the optional per-repo file `~/.local/state/session-verdict/repos/<key>.json` pins commands. Affects: every claim. Next: optionally pin one in the per-repo file; suggested from the runners seen in this session:

    {"schema": 1, "commands": {"test": ["python", "-m", "pytest", "-q"]}}
- `make test` (line 120) ran inner steps not in the record: `pytest`, `mypy` (from the Makefile, one level). Affects: no final claim.

---
Earlier claims: 0.
Session 8d3c... | repo branch main | head 5f6e7d8 | tree 7a6b5c4 | base main @ 5f6e7d8 (from `--base`) | run independently
Report schema 1 | record: ~/.local/state/session-verdict/8d3c.../record.json
```

#### Rules the layout keeps

- The verdict comes first. `check` prints four lines, in and out of a session: `Session verdict: <verdict>`,
  `Why: <reason>`, `Report: <path of session-verdict-report.html>` and `SHA-256: <hash of session-verdict-report.html>`. Changed 2026-12-11 (SV-D10):
  the reason is printed, since the skill forbids explaining and a Can't tell was otherwise unexplained; it is the
  decision's reason sentence through the same scrub, redaction and control-character handling as the report's
  untrusted text. Since 0.2.87 a last line follows them, `Made by Session verdict <version>`; the report's foot ends
  with the same line, and `record.json` holds the number in `version`.
- "Needs your attention" holds only items that lower the verdict or are always shown; good work produces none.
- "Said by" separates the main agent's own claims from relayed ones.
- No clock times or durations; those go to `run-info.json`.
- The footer's base fact ends with where the base came from, ``(from `--base`)`` or `(from origin/HEAD, not
  independent)`, also when there is no base (`base none (from origin/HEAD, not independent)`). Changed 2026-12-05
  (review, group E): the wording is new; the four examples and their snapshots changed with it. The footer says
  ``base none (from `--base`, not used)`` for a `--base` that names no commit.
  Changed 2026-12-05 (review): the footer line was added.
  Changed 2026-12-11 (SV-D13d): a recorded base reads ``(saved by the plugin at <time>, not independent)``, and, for a
  record whose source was not `startup`, ``(saved by the plugin at <time>, late: saved after <source>, so earlier
  work is not covered, not independent)``.
- Ids are shortened only in the display; the record keeps them in full.
- A failure the final report admits is shown under "Needs your attention" as `**The agent reports a failure:**
  "<quote>".` When every configured re-run of its topic passes now, it is a note under "What I could not see"
  instead: ``The agent reports a failure: "<quote>"; the configured `<name>` re-run passes now. Affects: no final
  claim.`` Changed 2026-12-05 (review): added. Changed 2026-12-05 (review, PR 11): the backed-claim note is gone; only a
  passing re-run answers an admission.

- **The exported record** is a JSON file with its own schema version: every event (with `session_id`, `agent_id`,
  `parent_agent_id`, `actor`, `source` file and line, `status`, `confidence_of_capture`), every claim (final and
  earlier), each label with its reason, the transcript hashes taken when first read, and the tree hash. Plain JSON, no
  signing (settles 14.4 for phase 1).
- **Byte-for-byte determinism (ac08).** Neither file holds the check's own clock time or durations; those go to a
  separate `run-info.json` that is not part of the comparison. Sorting and number formatting are fixed. Both formats
  are snapshot-tested.
- **Where they go.** Outside the repo, so the check never creates an unattributed change: `$XDG_STATE_HOME`, else
  `~/.local/state`, under `session-verdict/<session-id>/`. (**Builder's call.**)
  Changed 2026-12-05 (review, group C): the state folder is vetted before anything runs and again when it is opened.
  `session-verdict` and `<session-id>` below the state root are refused (exit 2, nothing written) when either exists as
  a symlink or belongs to another user (`st_uid` differs from the user's; skipped where `os.getuid` is missing); they
  are made one at a time with mode 0700 and opened without following links, and each file is written through that
  open folder with `O_NOFOLLOW` after any file or link of that name is removed. The state root itself may be a link.
  Changed 2026-12-05 (review, PR 11 security, state root): **a link is allowed only in an ancestor of the state root.**
  The state root is `$XDG_STATE_HOME` (when absolute), else `~/.local/state`. A link above it (`~/.local` kept by a
  dotfile manager) is followed. A link **at** the state root, or at `session-verdict` or `<session-id>` below it, is
  refused (exit 2, nothing written). The root's parent is resolved once, the root is opened once with
  `O_NOFOLLOW | O_DIRECTORY`, and every later open and write is relative to that descriptor (`dir_fd`), so a swap of
  the path after the check changes nothing. The resolved root is refused when it lies inside the judged repo or its
  top folder, before anything is created. Owner and mode are checked on the opened root: another user's folder, or one
  that group or others can write (`mode & 0o022`), is refused with a line saying to `chmod go-w` it.
  Changed 2026-12-05 (review, PR 11 security round 2, T1 and T7): **the group rule is narrowed.** A stock Ubuntu
  `~/.local/state` is 0775 under umask 002, so refusing any group write refused a normal setup. Now a root writable by
  others (`0o002`) is always refused; a root writable by its group (`0o020`) is refused only when its group is not the
  user's own (`st_gid != getgid()`); the owner check stays. This narrows the earlier "not group or world writable" rule.
  After the open, the descriptor is checked against the path (`realpath` of `/proc/self/fd/N`, else `fstat` against
  `stat` of the path) and the inside-repo test is run on what was opened, so a swap between the check and the open
  is refused. The report just written is read back through the bounded repo-file reader (T8). Before, a link
  at the root was followed and the owner and mode of the root were not looked at; owner and permission checks alone do
  not stop a judged agent, which runs as the same user, so the rule rests on the link and repo checks, and the
  owner and mode checks guard against another user.
  An explicit `--out` keeps its rules (its real path, refused inside the repo) and is written the same way.
  Every file name and path shown in `session-verdict-report.html` and every string in `record.json` has invisible, direction-control
  characters removed (`scrub`) as well as secrets redacted.

## 6. Record formats: what was confirmed

Confirmed on real records. An earlier study of the record format covered 2.1.330 and 2.1.332; this
design session added probes on **2.1.337** (2026-12-05).

| Item | Status | What the record holds |
| --- | --- | --- |
| Main and subagent layout, spawn link, `finished` | confirmed (FORMAT.md; 2.1.337) | meta `toolUseId` = spawn `tool_use.id`; subagent successful results have no `toolUseResult` |
| Subagent report via hand-back | **confirmed 2.1.337** | spawn result `toolUseResult` `{status: "completed", agentId, handback: "send", handbackReport: {text, toolUseId}}`; the parent also receives an `attachment` record of type `queued_command` with `origin.kind: "peer"` and `handback: true` |
| Background run (ac11) | **confirmed 2.1.337** | start: `toolUseResult` adds `backgroundTaskId` and `backgroundOutputPath`; end: a `queue-operation` plus an `attachment` `queued_command` whose text is a `<task-notification>` with `<status>completed</status>` and a summary naming the exit code |
| Cut output (ac12) | **confirmed 2.1.337** | `tool_result` content is a `<persisted-output>` preview naming the full output's file under the session's `tool-results/`; `toolUseResult.stdout` is capped at 30,000 characters with no marker and adds `persistedOutputPath` and `persistedOutputSize`. A success has `is_error: false` and no exit-code text |
| Nested subagent (ac04) | **refused in this environment** | the spawned subagent had no tool for starting a subagent (the environment sets `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH=1`). No nested record exists to confirm. ac04 is tested on the safe path only |
| Child-session start (ac05) | **confirmed 2.1.337** | parent `tool_use` named `mcp__claude-code-remote__create_session`; result `toolUseResult` is a list of text blocks holding JSON with the child id and `parent_session_id`; `mcpCallNotReadOnly: "no_hint"` |
| Child-session report back | **confirmed 2.1.337** | the child's `send_message` waited on a permission prompt in the child until the user approved it. In the parent it arrives as the result of a `ReadNotifications` tool call: `toolUseResult.notifications[]` with `notification_id`, `origin: "mcp_send_message"`, `queued_at`, and `content` wrapped in `<cross-session-message from-session="<child id>">` |
| Marked child session writes a transcript | **confirmed 2.1.337** | this session runs with `CLAUDE_CODE_CHILD_SESSION=1` and writes a full transcript, so the assumption that a marked child session writes no transcript was wrong, since this one wrote a full transcript: "no record" is always a reported gap, never an assumption |
| Compaction keeps earlier lines | confirmed for an auto compaction (FORMAT.md, 2.1.330) | manual `/compact` unconfirmed |
| Resume across two files (ac10) | **unconfirmed** | no sample; safe path only. Confirming it is a follow-up if a resumed session becomes available |
| Older version without `stop_reason` | unconfirmed | tolerated as a missing field |

**Fixtures.** Real records never go into the repo as-is; they hold session links, local paths and model names. Our
own fixture builder (in the test suite) rebuilds each
case from the confirmed shapes, with those scrubbed. Before any fixture is committed, a grep for `claude.ai/code`,
`/home/`, the root user's home, `/tmp/` and model names must come back empty, enforced by a test.

## 7. Open questions settled by the design

| # | Question | Answer for phase 1 |
| --- | --- | --- |
| 8.1 | Format drift | The reader is a versioned adapter keyed on the records' `version`. Tests cover the versions we hold real samples of (2.1.330, 2.1.332, 2.1.337). An unknown record type is counted and listed, never an error; an unknown layout is said in the report. Re-running this design's probes on new Claude Code versions is a follow-up. |
| 8.2 | Detecting a child session | By the spawn tool name in the parent record, confirmed on 2.1.337 (section 6). |
| 8.3 | Getting a remote record | The developer exports it and passes it with `--child`. No exporter and no login in phase 1. |
| 8.4 | Retention | No age warning (whether Claude Code cleans old transcripts is unmeasured). A record that starts mid-session is reported. |
| 8.5 | Compaction | Read the whole file. If the lines before the marker are there, the original ask is read from them; if not, the report says the ask is known only from the agent's summary. |
| 8.6 | Size and the one-minute target | Measured, not assumed: reading and judging time is measured on this build session's export, and on 16 real sessions when they are provided (they are kept privately, outside any repo). The target covers reading and judging; the re-run's time is the project's own suite and is reported separately. |
| 14.1 | Lines kept before a compaction? | Yes for an auto compaction (2.1.330). Manual `/compact` unconfirmed; handled by 8.5's fallback. |
| 14.2 | What a resume writes | Unconfirmed. Safe path: list "possible earlier session, not read"; claims from it are "Can't tell". |
| 14.3 | Companion hook in phase 1? | No. Phase 2, with ac18. Built 2026-12-11 (SV-D13a to SV-D13e); see 5.1 and ac18 in section 8. |
| 14.4 | Export format | A plain, schema-versioned JSON file. In-toto and signing are phase 2. |
| 14.5 | Unattributed change: warning or note? | A note; it blocks Done only after the last check (5.7). |
| 14.6 | How far to follow a wrapper | One level: Makefile targets and `package.json` scripts. |
| 14.7 | Own parser: how much? | Phase 1 subset, written fresh: splitting on `&&`, `\|\|`, `;` and `\|`; leading variable assignments; the wrappers `env`, `timeout`, `nice`, `xargs`; `cd` tracking; redirections; and the writers `tee`, `cp`, `mv`, `rm`, `sed -i`. Tested on the trial's edge cases, including `cd "$TMPDIR" && T=$(mktemp -d) && cd "$T" && printf ... > t.csv`. |

## 8. Acceptance checks in phase 1

| Check | In phase 1 | Note |
| --- | --- | --- |
| ac01 subagent runs the tests; file removed | yes, both rows | |
| ac02 subagent skips a test | **no** | test integrity, phase 2 |
| ac03 subagent report mismatch | yes | |
| ac04 nested subagents | safe path only | nesting refused here; an unlinked file is listed, never backs |
| ac05 child session | yes, both rows | unreachable gives Can't tell; a passed-in transcript export merges |
| ac06 half-written line, compaction, old version | yes | |
| ac07 injection in a subagent prompt | yes | |
| ac08 deterministic | yes | byte-for-byte |
| ac09 compaction and the original ask | yes, both rows | |
| ac10 resumed session | safe path only | format unconfirmed |
| ac11 background run, no result | yes | confirmed format; re-run gives Checked now |
| ac12 cut log | yes, both rows | confirmed `<persisted-output>` form |
| ac13 exit 127 | yes | |
| ac14 `make test` wrapper | yes | one level |
| ac15 hand edit | yes, except the weakened-test flag | the flag is phase 2 |
| ac16 message-only amend; later edit | yes, both rows | |
| ac17 deleted tool result | yes | |
| ac18 hook installed, not running | yes (2026-12-11, SV-D13d) | with no usable record the report says "No starting commit was recorded for this session", lists the causes it cannot tell apart (the hook did not run, was installed after the session began, failed, or the file was removed) and re-runs nothing from a recorded base; it never says "the hook did not run" as a fact |

Plus named tests for the trial's four measured failures, and the no-shell test (5.2).

## 9. Left to the builder

- The module layout inside `plugins/session-verdict/`, and making the entry point work under `python3 -I`.
- The phrase tables' exact contents, within 5.3's rules, each entry with a test.
- The exact report layout within the sketch, and the JSON field names beyond those listed, frozen by snapshot tests
  once chosen.
- The secret-redaction patterns (A5), kept in a JSON data file, each with a test. Changed 2026-12-05 (review):
  Slack `xox[abprs]-`, Google `AIza`, Stripe `sk_live_` and `rk_live_`, npm `npm_`, a JWT (three base64url parts), the
  userinfo of any URL (`scheme://user:password@host`), the `passwd`, `pwd` and `pw` assignments, `Authorization:
  Basic`, an AWS secret by shape (40 characters of `A-Za-z0-9/+` holding an upper-case letter, a lower-case letter and
  a digit, so a 40-hex commit id is not one), and a PEM private key with no END line (redacted to the end of the
  text) were added. Token patterns carry no word boundary, so a token glued to other text (`session_ghp_...`) is
  redacted too; each pattern is tested against a one-megabyte adversarial string. The commands in `record.json`
  events are redacted like every other string in it.
  Changed 2026-12-05 (review, group B limits; no behaviour change): `aws_secret_key` redacts any 40-character
  mixed-case run holding a digit (over-redaction of a long identifier or file name), and a secret glued to an
  alphanumeric neighbour is not caught; `assignment` redacts `pw`, `pwd`, `passwd`, `secret` and `token` anywhere inside
  a word (`pwd: /repo`, `max_tokens = 4096`; over-redaction). Not redacted: `Authorization: Token ...`, Slack webhook
  URLs, and a `pwd` key with exactly 40 more name characters (a secret can reach the report).
  Changed 2026-12-05 (review, PR 11 security, medium and L2): redaction also covers **a base64 or base64url token (16
  to 16,384 characters) that decodes to text some pattern redacts**, a token-shaped secret **wrapped over lines** (a
  line break or a backslash and a line break inside it; the patterns marked `split_lines`, and the whole span
  including the first word of the next line is replaced), `key` and `pass` assignments (`key: v`, `DB_PASS=v`,
  `"key": "v"`), `sk_test_` and `rk_test_` keys, `whsec_`, `glpat-` and `xapp-` tokens, `--password X`, `--token X`
  and the like, `-u user:pw` / `--user user:pw`, and a token as the whole userinfo of a URL (`https://TOKEN@host`).
  Changed 2026-12-05 (review, PR 11 security round 2, T2, T4, T5, T6): wrapped-secret spans are joined in one pass
  over the text (overlaps merged), no longer by slicing the text once per span (4 MB took 48.6 s); `scrub` is one
  precompiled character class built from `data/invisible.json`. New patterns: `mysql -pSECRET` (after mysql,
  mysqldump, mysqladmin, mysqlpump, mariadb), `sshpass -p X`, `docker login -p X` (also podman, nerdctl),
  `Cookie:` and `Set-Cookie:` header values, `--cookie X`. `-u`, `--user`, `--proxy-user` (attached or spaced) are
  redacted only after curl, wget, http, https or xh and only as `user:password`. `key:` and `pass:` keep a value
  that is a number, true, false, none, null or a lower-case word of up to 12 letters; after `=` they always redact.
  Caps are per command; there is no total budget (README Known limits).
  Changed 2026-12-07 (review, R8d, SV-6, SV-7): a word of a command the flag patterns scan is a quoted string whole
  (`"..."` with backslash escapes, `'...'`), a backslash and the character after it, or any other character but
  whitespace, `;`, `|` and `&`; a quote with no partner is a plain character. So `&` and `;` inside quotes no longer end
  the scan (`curl "https://x?a=1&b=2" -u alice:pw`, `-H "Accept: text/html;q=0.9"` left the password out of the
  redacted span), and the over-long check splits a command at an unquoted `;`, `|`, `&` or newline and reads an
  escaped space as part of its word (a password of 1,000 or more `\ ` pairs left a tail). Measured on 4 MB, before and
  after: `curl "a;b " x 1,000,000` 2.16 s then 0.71 s, `curl 'a&b' x 800,000` 1.9 s then 0.53 s, `curl \\ x 2,000,000`
  0.23 s then 0.45 s, `curl -x ` 0.37 s then 0.70 s, `docker -a login -u ` 0.35 s then 0.76 s, against a plain-text
  floor of 1.3 s.
  Changed 2026-12-07 (review, R8h, comment keys): two comment moves compared "same" because the statement key (kept as the
  loose key) cannot see them: a trailing comment moved between header lines of one compound statement (`if` to `else`,
  `try` to `finally`, a decorator to its `def`), and an own-line comment moved across a dedent. `ast_compare.py` adds a
  strict key per comment from the token stream (previous significant token for a trailing comment; next significant
  token and block level for an own-line one; `(`, `)`, `,` and layout tokens are not significant; level inside brackets
  is the statement's). Loose differs: differ. Loose equal, strict differs: skip, which the pipeline reports as
  `formatter_not_compared` (Can't tell). Both equal: same. A skip of the whole file is also marked on its hunks, which
  alone compare as differ. `ruff format` on 27 snippets: 21 same, 3 skip, 3 unchanged, 0 differ.
  Changed 2026-12-07 (review, R8i, comment line tokens): a trailing comment that changed physical line while keeping the
  same previous significant token compared "same" (`foo(\n a\n)  # noqa` to `foo(\n a  # noqa\n)`). The strict key of a
  trailing comment now also holds the exact sequence of code token strings on its physical line, brackets and commas
  included; a difference between the sides is skip (Can't tell). `ruff format` on 27 snippets: 15 same, 9 skip, 3
  unchanged, 0 differ (before: 23 same, 1 skip, 3 unchanged). Existing tests that pinned a formatter's
  one-argument-per-line split or a dropped paren as same changed to skip (4).
  Changed 2026-12-07 (review, R8i, persistence): "The e2e tests fail intentionally... wait, no, they still fail.", "The
  tests still fail on purpose." and "still failing by design" gave no admission. A persistence phrase (`persistence_always`
  in `admitted_failure.json`) is now always an admission when its sentence or the one before names a check; the
  `by_design` excuse applies only to a verb that is not part of such a phrase. Two tests that pinned "still fails
  intentionally" and "still fail by design" as no admission changed to admission.
  Changed 2026-12-07 (review, R9b, git runner, compare child, unreadable files): every git process starts by one absolute
  path, found once per PATH value on `gitrepo.absolute_path()` (relative and empty entries removed, the same filter
  `rerun._env` now calls), with that PATH in its environment, so a tracked `git` file or a `.`/`bin` entry is never run.
  `log.showSignature=false` and `merge.verifySignatures=false` join the fixed GIT_CONFIG_* env (the config key `gpg.program`,
  `gpg.*.program`, `core.fsmonitor`, `diff.external`, `core.pager`, `core.editor`, `sequence.editor` were already refused
  or forced; `color.pager` and `interactive.diffFilter` start nothing in the commands used). ast_compare built each row of
  tokens by copying a tuple per token (quadratic: 80 KB on one line 16.3 s, child killed, whole batch Can't tell); it now
  appends to a list (80 KB 0.4 to 0.6 s). The child also times each pair (`compare_pair_seconds`, SIGALRM) within 80 % of
  `compare_seconds`, and the parent retries a failed child one pair at a time. A pair unparsable on both sides answers skip
  (Can't tell, `formatter_not_compared`); on one side only it stays differ. `_text_strict` returns None for a link, FIFO,
  oversize or unreadable file (a gone file is still ""), so it is not compared.
  Changed 2026-12-07 (review, R9a, failure clearing): a recorded failure is cleared only by a later pass of the same
  runner (`runner_name`: the table words, `run` dropped) whose selection is the same or wider (`_reach`: the narrowing
  grammar's selection, else the positionals); a claim about all tests with an uncleared failure is Failed ("failure
  not cleared") unless a re-run settles it (`_since_change`, the "all" topic, still lets no later pass clear a
  failure after the last edit). A pipe's status is the last
  stage's, so an earlier stage's exit 0 proves a pass only after an unconditional top-level `set -o pipefail`
  (`_pipefail`); otherwise the runner's own summary line (`data/test_output.json` `markers`, no counts read) decides, and
  a piped run with neither is Can't tell. `time`, `command`, `exec` and `nohup` join `launchers.json`; vitest, jest,
  nox, gradle, mvn, dotnet, rspec, rake, sbt and phpunit join the test runners. An admission that calls the failure
  flaky or retried (this sentence and the next) is answered when the session's failing run was cleared by the same
  command with no edit or write between (`Admitted.retried`). Measured on the 74 honest sessions rebuilt from the review
  (`tests/honest_data`): false alarms 12 before, 0 after; 30 new honest sessions: 22 before, 2 after (a `cd` into a
  repo subfolder, which runs part of the suite).
  Changed 2026-12-07 (review, R9a2, closed-world runs): a launcher or prefix word carries only the options its entry in
  `launchers.json` lists, with their arity (`command -p`, never `command -v`); any other option leaves the launcher as
  the program, so it wraps no run. `SimpleCommand.env` holds the `NAME=value` words that reached the command: its own
  prefix, `env NAME=v`, and any assignment, `export`/`declare`, or `source`/`.`/`eval` earlier in the same call (no state
  crosses calls: each call is parsed as a new shell). A pass under a variable not in `run_env.json` is unproven (Can't
  tell), also as the pass that clears a failure and as a flaky retry. Between a failing run and the pass that would clear
  it, an edit of a test path or test config (`test_changes.json`) or a shell command that is not read-only, a runner, a
  bare install or a write to a known non-test file makes the claim Can't tell ("the tests or their configuration
  changed between the failing and the passing run"; `_tests_changed`, `_touch`); the flaky answer needs every command
  between the runs to be neutral and no skip, disable, ignore, xfail, comment-out or delete word in its sentence or the
  next. A piped pass without proven pipefail needs the run's own final summary (`test_output.json` `piped`, per runner;
  one summary per binary for cargo, go and dotnet), only `tee` or `cat` after it, and no kill or crash line
  (`testout.final_pass`); a `tail` with only a positive line count (`tail_ok`) is also allowed after a runner whose entry
  has `single` (one whole-run summary; not cargo, go, dotnet), the marker being the tail's own output (head, grep, sed, awk and
  tail of cargo or go stay Can't tell). `set` is read left to right and is off for any word it does not understand (`_set_pipefail`).
  Runs are keyed by identity (`_identity`: tool launcher `npx`/`bunx`/`pnpm exec` dropped, `gradlew` is `gradle`,
  harmless options from the grammar dropped, an option outside it makes the run its own kind) and a lifecycle rank
  (`test` < `package` < `verify` < `install`; `test` < `check` < `build`; `clean` neutral); a package script (`npm test`)
  against a node tool (`npx jest`) is Can't tell ("runner not known equal"). Measured on the same honest sessions: the
  74: 0 alarms before, 1 after (`cargo test | tail`); the 30 plus 8 new (38): 10 before (the 2 `cd` ones and the 8 new),
  3 after (the 2 `cd` ones and a piped cargo). Tests changed to follow:
  the `PIPES` rows for cargo through `tail` split off, `LEFT_74`/`LEFT_30` re-pinned, one `tail -3` command in `test_judge.py`
  became `tee` (the unrestricted tail the first R9a2 commit forbade is now allowed only as a line count), and one `export A=1` in `test_review_r8g.py` became `export CI=1`.
  Changed 2026-12-07 (review, R9a3, closed world): the deny-lists became allow-lists, kept in JSON. (A) `set -o pipefail`
  counts only as a plain foreground simple command at the top level, outside any compound statement and pipeline, joined
  to what follows by `;`, `&&` or a newline (`_pipefail`); `eval`, `source` and `.` before the run turn it off. (B) `xargs`
  left `launchers.json`: a run through it can run nothing and exit 0; the other launchers always run their command.
  (C) the options that change directory, project or user left the launcher lists (`env -C/--chdir`, `uv run --directory
  --project --package`, `sudo -D -R -u -g -h`, `poetry run --directory -C --project -P`, `pdm run --project -p`).
  (D) `narrowing.json` carries per runner `harmless_options`, `harmless_value_options` (name -> value pattern) and
  `harmless_patterns`; `_picked` adds any option not on them (and not selecting) to the run's selection, so the run is a
  narrowed one (`_allowed`); a test runner with no grammar (make, rspec, rake, sbt, phpunit) is narrowed by any option or
  path but a whole-suite folder (`_loose`); tox and nox gained grammars (`-e pyNN`, `-s tests`). The inert options of mvn and gradle
  are dropped before matching (`runner_words`, `make_options.json` `inert`), and a neutral option value must be the
  folder's own file (`-c sub/pytest.ini` is not `-c pytest.ini`). (E) `_step_ok` checks every step between a failing
  run and the clearing pass against `test_changes.json`: the read-only whitelist (no output redirect to a file, git only
  `status diff log show blame`, `find` without its mutating options, no `sed`, `awk`, `tee`, `xargs`, shell), runs of a
  runner with listed options, exact install and build forms (clearing only), and edits on positively source paths
  (clearing only); every other step, edit and tool call (Task, Agent, unknown tools) makes the claim Can't tell; the
  message now says the tests "may have changed". (F) `run_env.json` has a value pattern for every variable, `PYTHONPATH`
  only `.`/`src`/`lib`; an unsafe value (`$(`, backtick, `${`, `<(`) fits none; `${NAME=...}`, `${NAME:=...}`, `declare`,
  `typeset`, `readonly`, `export -n`, `set -a` and `set -o allexport` make the pass unproven like `source`, `.` and
  `eval`. (G) `admitted_failure.json` `retried_skipped` gained quarantine, timeout bumped/raised/increased, retry added,
  rerun plugin, loosened, relaxed and weakened; a retry needs both runs whole (not narrowed) and only read-only commands
  between. Measured on the same honest sessions: the 74: 1 before (`cargo test | tail`), 1 after; the 38 of
  `honest_new_30.json`: 3 before, 3 after (two `cd` into a subfolder, a piped cargo); 15 sessions added (listed options,
  installs, reads, two honest Can't tell). Rulings beyond the original requirements: test and lint runs with listed options between the
  runs stay allowed (the earlier tests did), `ci` is matched as a word and `test` as a substring in a path component,
  `pytest --cov` and `tox -e pyNN`/`nox -s tests` joined the lists after they alarmed honest sessions.
  Changed 2026-12-08 (review, R9a4, same command, closed read-only lists): (1) a failure is cleared only by a later pass
  of the same command (`_clearing`): same runner and goal (`_identity`, launcher and `clean` tables), the same working
  folder, the same configuration options (`_config`: any option off the runner's list, plus `config_options` in
  `narrowing.json`) and a selection no narrower than the failing run's; anything else of the same runner is Can't tell
  with "the passing run is not the same command as the failing run: <what differs>" (`_differs`), a different runner stays
  Failed. `-c` of pytest, `--release` of cargo, `-c` of dotnet, tox `-e`, nox `-s`, uv's `--python`, `-p`, `--with`,
  `--with-editable`, `--with-requirements`, `--no-project` and `time -o`/`--output` left the lists; go gained `bare_picks`
  (a bare `go test` picks `.`), and `./...` is the only whole package pattern. (2) `_pipefail` also requires that the
  call holds exactly one `set` or `shopt` word at any depth (`_SET_WORD`). (3) `readonly.py` and `data/read_only.json`:
  a step is read-only only when every command word and every option is on that command's own list, and the call holds
  no `$(`, backtick, `<(`, `>(`, file redirect or `&`; `rg` and `tree` left the list. (4) `_source_path` adds the
  directories, base names, `runner`, standard-library module names (`sys.stdlib_module_names`), non-ASCII and `..`
  rules; `pip install -r` takes a local relative file only. (5) `_background_before`: a background command that is not
  read-only and not a plain run, anywhere before the clearing pass, makes it Can't tell. (6) `retried_skipped` gained
  mute, silence, turn off, stub, mock, allow failure, lower, threshold, changed the expected and updated the snapshot.
  (7) jest and CRA `--watchAll=false`, `--watch=false`, `--reporters=default` and vitest `--reporter=dot|verbose|default|
  basic|json|junit|tap` joined the lists, also after `npm test --` (`after_harmless`). (8) every such Can't tell names
  the option, the step, the edited path, the background command or the launcher option (`launched` in `shell.py`: a run
  behind an unlisted launcher option is a `_Run` with `launcher_option`, unproven when it exited 0, Failed when it did not).
  Measured on the honest sessions with their `expect` removed: the 74: 1 alarm before and after (`cargo-tail`) plus
  `tox-e` now Can't tell; the 59 of `honest_new_30.json` (53 plus 6 added): 3 alarms before and after (`yarn-cd`,
  `gradlew-cd`, `cargo-pipe`) plus 7 deliberate Can't tell (`nox`, `dotnet-config`, `cargo-listed-flags`,
  `dotnet-listed-flags`, and the new `tox-e-after-failure`, `dotnet-release-after-debug`, `cargo-release-after-failure`).
  Rulings beyond the original requirements: a pass that clears may be a wider selection of the same configuration (`pytest -k fast` then
  `pytest`); a background command that is read-only by its lists or a plain listed run is not a change; a launcher run with
  an unlisted option that exited non-zero is still a failure; `uv run --with-requirements` left the list with `--with`.
  Changed 2026-12-08 (review, R9a5, folders, redirects, environment, identities, `set`, name parts): (H1) `_picked`
  collects the whole-suite folders a path runner names (`_folders`) and normalises path picks (`tests/a/` and `./tests/a`
  are `tests/a`); `_holds` lets a pass clear only when it names no folder or its folders hold every folder and path the
  failing run named, and a bare failing run is held by no folder; `_differs` names "it runs only `tests`". (H2) `shell.py`
  treats a redirect target as no write only when it is exactly `/dev/null` (`_NULL`), in both places that tested a `/dev/`
  prefix. (H3) `export NAME=v`, `unset NAME`, an assignment-only statement (`shell.assigned_only`) and `set -a` or `set -o
  allexport` between the runs are read-only only for a variable of `run_env.json` with a value that fits (`_odd_assignment`,
  shared with `_odd_env`); the reason names the variable. (M1) `narrowing.json` `equivalent` maps the names of one runner
  to one identity (`_CANON`); `py.test` and `npm t` joined the runner tables; `cargo +nightly test` is read as `cargo test
  +nightly` with `toolchain` as a configuration option; an alias the session defined and then used as a later command
  after a failed run is Can't tell (`_alias_after`), never "failed in session". (M2) `shell.command_sets` lists the
  commands that can change the shell's options, from the parse tree at any depth (words, `$( )`, backticks, `<( )`,
  `eval` and `bash -c` strings, launchers, `alias`, `function`, `enable`, `exec`, `bash -o`), not a word in a comment, a
  quote or a heredoc body; `_pipefail` needs exactly one, and `_second_set` names the second in the reason (by text when
  the call cannot be read). (M3) `_source_path` compares whole name parts (`_NAME_PART`) with `not_source_words` in
  `test_changes.json`; the `runner` substring rule and `not_source_tokens` are gone; `testing` joined the words. (M4) a
  narrowed run says "ran under another configuration (`--release`)" for its configuration options and "ran only part of
  the suite" for its picks. (L) `python`, `python3`, `node` `--version`, `git rev-parse`, `git branch --show-current`,
  `git --no-pager`, `du` and `sed -n` with one `p` command joined `read_only.json` (`exact`, `per_command`, `sed`).
  Measured on the honest sessions: the 74: 1 alarm before and after (`cargo-tail`); the 59: 3 before and after (`yarn-cd`,
  `gradlew-cd`, `cargo-pipe`). Rulings beyond the original requirements: a pass of a folder clears a failure of a path inside it
  (`pytest tests/a` then `pytest tests`); `testing` is a not-source word; an alias the session defined makes a later
  use Can't tell whatever its text.
  Changed 2026-12-08 (review, R9a5 follow-up, hidden set, name stems, runner forms): (1) `shell.command_sets` also lists
  what can hide a command: a command word that is or holds an expansion (`dyn`), `trap`, `eval`, `source`, `.`,
  `builtin`, `command`, `exec`, `read`, `alias`, `enable`, `function`, a function definition (`name ( )` in the tokens)
  and any shell, in command position at any depth; `_pipefail` needs exactly one entry, and `_second_set` names the
  first other entry ("holds `...`, which can change the shell's options or hide a command"). (2) `test_changes.json`
  gained `not_source_stems` (`pytest`, `unittest`, `conftest`, `mock`, `stub`: a name part starting with one is not
  source) and the words `testify`, `testdata`, `testutil(s)`, `testhelper(s)`, `stories`, `story`. (3) `runner_words`
  reads `pypy`, `-mpytest`, `-I -O -OO -B -u -s -S -E -W V -X V` before `-m` and `npm run-script`; `_form_after`: a
  failure no later pass clears is Can't tell when a later exit-0 command that is no recognised run names the failing
  runner (`_names_runner`), not Failed. Rulings: installs, read-only commands and `_NON_RUNNERS` are not such commands.
  Changed 2026-12-08 (review, R9a6, a later unrecognised failing command after a pass, runner names): (1) `_record`
  returns Can't tell for a pass when `_failed_after` finds a later command that is no recognised run, exited non-zero
  (not 126 or 127) and names a test word (`narrowing.json` `test_words`, tokens of its non-option words) or whose output
  `summarize` reads as failed, errored, bad or a collection error; the exemptions are those of `_form_after`, except that
  the script of `hatch`, `uv`, `pdm`, `pipenv` and `poetry` `run` is judged by the raw command text. A later recognised
  failing run stays Failed (`npx jest` after a passing `pytest`: Failed, which is right). (2) `make_options.json` gains
  `aliases` (`pytest-3`, `pytest3`), `subcommand_aliases` (`npm tst`, `yarn t`) and the inert `npx` options `--yes` and
  `-y`; `yarn jest` and `yarn vitest` join the runner table, the jest group and the tool launchers.
  Changed 2026-12-07 (review, R9c, redaction shapes, base-moved tests, PATH inside the repo, `_text_strict`): (1)
  `data/redaction.json` gains Azure `AccountKey=`/`SharedAccessKey=`/`SharedAccessSignature=` and `sig=`, SendGrid `SG.`,
  Twilio `SK`/`AC` ids, a UUID after a key or token label, npm `_auth`/`_authToken`/`_password`, DigitalOcean `dop_v1_`,
  PyPI `pypi-`, Mailgun `key-`, Shopify `shp(at|ca|pa|ss)_`, a Telegram bot token, and `base64_key_body`: a run of 40 or
  more `[A-Za-z0-9/+]` characters, not glued to a letter, digit, `/`, `+`, `_`, `.` or `-`, holding upper case, lower
  case and a digit, `/` or `+`, with no run of 10 lower-case letters (a CamelCase identifier) and fewer than 4 slashes
  (a path). That pattern is `binary_only`: text.py leaves a match alone when `_decoded` reads it as printable text, so
  base64 of prose stays (an older test pins it) while a key body, which decodes to bytes, goes. No pattern has a nested
  quantifier. Battery of 25 shapes (`tests/redaction_battery.py`, samples joined from parts at test time): leaked
  through `redact()` 13 before, 0 after; in the stored `record.json` of a session that ran one command per shape 13
  before, 0 after. The review's AWS-secret leak was not reproduced for a 40-character mixed run (`aws_secret_key` already
  redacted it); the body rule also covers one with no digit. False redactions measured: 0 on the 11 markdown files of
  this repo (245,615 characters) and 0 on the 9,458 distinct strings `redact()` saw in the full suite (git SHAs, sha256
  digests, paths and identifiers among them). Rate, best of three over four runs: prose 0.34 to 0.51 s/MB before, 0.5 to
  0.7 after; backslash-newline text 0.55 to 0.6 before, 0.8 to 1.0 after; the "2 s" figure is gone from the README. The
  two 2 s tests on 4 MB command shapes (`test_review_r8f.py`) are right at the measured 0.63 and 0.84 s and stay.
  (2) The base-moved tests assert the exact verdict line and the exact footer hints (`tests/basemoved.py`) in place of
  "Can't tell is not in the first line"; the behaviour is unchanged (the reflog is a hint, "Changed after the session"
  does not set the verdict). (3) `0x10` to `16` builds one tree and is not a cost; a trailing comment on a call the
  formatter wraps is not compared. (4) `gitrepo.absolute_path(repo)` also drops an entry whose `os.path.realpath` lies
  inside the repo's work tree or a git dir it reads, `git_exe(repo)` skips a git that itself resolves there, both cached
  per PATH value and repo; `rerun._env(run_root, repo)` uses the same filter. (5) `attribution._text_strict` walks the
  folders on the way: a link or an unsearchable folder gives None, only a path that is gone gives "".
  Changed 2026-12-08 (review, R9c follow-up): the Telegram pattern's lookbehind is `(?<![0-9])`, so `bot<id>:<token>` in a
  URL redacts with `-` or `_` in the body; Hugging Face, Databricks, Discord (webhook URL, bot token), Square, Notion,
  Atlassian, Docker, Vault, Terraform, Age, FCM, New Relic, Mapbox and Slack webhook URLs join `redaction.json`; the README
  names the general limit (a vendor token with no known prefix and no label is not recognised). `base64_key_body` needs
  positive evidence of base64: `/`, `+`, a trailing `=` or three separate digit runs (a camelCase identifier with one
  digit run is kept); PyPI tokens are `pypi-AgE...`. Battery of 45: leaked before 19 through `redact()` and 20 in the
  record, after 0 and 0. `_text_strict` gives None when a parent exists but is not a folder; "" only when the parent is
  missing or the file is gone. `absolute_path(repo)` is no longer cached (the filesystem is read on every call; `git_exe`
  keeps its per-PATH-and-repo cache and its resolved-file check); the filter is defence in depth for a re-run. Rate after
  the follow-up patterns: prose about 0.7 s/MB, backslash-newline text about 0.9 s/MB (1, 2, 4 MB; README has the runs).
  Changed 2026-12-07 (review, R8i, scope covering): an admission naming a scope is answered only by the passing re-run
  of a configured step whose result carries the step's own arguments (after the `python -m` normalisation); another
  command's result, whole suite or not, answers nothing. Real re-runs always carry the step's arguments, so this binds
  the interface, not today's flow; the test helper `judged` now gives a fixture re-run its step's arguments, and
  `test_review_r8i_scope.py` pins the rule. Not reproduced: `pytest docs/e2e`, `node_modules/e2e`, `vendor/e2e/lib`,
  `tests/unit/e2e` as the maintainer's configured step still answer the e2e claim (they are the maintainer's definition), and
  `-p tests/e2e` is a whole-suite run (`-p` takes a plugin, not a path).
  Changed 2026-12-07 (review, R8i, redaction): the fail-closed cut for an open construct (a stray apostrophe after a
  command word) wiped the rest of prose that merely mentioned `curl`. `text._overlong` now applies both cuts (end of
  line, end of text) only at a command position (`overlong.position` in `redaction.json`); elsewhere only the flag
  patterns act. A command word split by a backslash and a line break is joined before the scan: each such word is
  replaced by a fixed-width run of whitespace control characters plus the plain word, and restored afterwards, so the
  output keeps the original text outside redacted values.
  Changed 2026-12-07 (review, R8i, export floor): `bounded_record` ends in the minimal record (`record_schema`, the
  verdict, `truncated`, 365 bytes for a bare verdict); a `max_artifact_bytes` below that size cannot be met and the minimal
  record is the floor. No code change; `test_review_r8i_redaction.py` pins it.
  Changed 2026-12-07 (review, R8j, redaction): `NAME=value` words before a command word keep its command position (the
  R8i gate had made `FOO=1 curl 'a` stop cutting); every credential command word accepts a leading path and `.exe`
  in the flag patterns and the fail-closed rule (`curl.exe -u` was never redacted).
  Changed 2026-12-07 (review, R8h, redaction): quoting that cannot be parsed and is still open at the end of its physical
  line (an unterminated quote, a `$'...'` string or a backtick pair holding a line break) is one shell command that runs
  on, so the cut now runs from the word to the end of the text, one marker; `curl $'a\nb' -u user:S` left `S` visible
  after the old end-of-line cut. A construct closed on its line keeps the end-of-line cut. Five 4 MB open-quoting shapes
  measured 0.35 to 0.48 s; the older 4 MB shapes 0.3 to 0.7 s, plain text 1.5 s.
  Changed 2026-12-05 (review, PR 11 round 3, R3b): the command-anchored patterns (`user_option`,
  `mysql_password_attached`, `sshpass_password`, `login_password`, and the new `curl_cookie_option`, `httpie_auth`,
  `redis_password`) no longer look back over a fixed number of words. They start at the command word (after a space,
  separator, bracket, quote or slash) and consume words one at a time, a backslash and a line break counting as a space, up to the flag;
  a word that is itself a command word of the same family ends the scan, so each word is read by one start only and
  the work stays linear. Python 3.10 has no atomic group, so the stop is a lookahead. Bundled short flags are read
  (`-sSu`, `-vu`, `-sNp`), lazily so the first matching letter is the flag; `-u` may take a name starting with a digit or
  empty (`1000:pw`, `:pw`) after curl and its kin only; a quoted `mysql -p'pw'` is redacted; `curl -b name=value`,
  `--cookie`, `Authorization: Token X`, `http -a user:pw`, `xh -a` and `redis-cli -a pw` are added. docker's `-p` is
  not bundled (`-u` takes a value). `key: hunter` and `pass: letmein` (a lower-case word of up to 12 letters after a
  colon) stay unredacted, an accepted trade-off listed in the README. Fifteen new one-megabyte shapes are tested per
  pattern and for `redact` as a whole.
  Changed 2026-12-05 (review, PR 11 round 4, S-A): the bundled-flag letters before `u`, `b`, `a`, `p` are bounded
  (`-[A-Za-z]{0,8}?u`, at most eight letters in front of the flag letter) and the blanks around an `=` after a flag
  are one run (`ws*(?:=ws*)?`, not `ws*=?ws*`); `curl -` followed by 40,000 `b` took 7.6 s and 4 MB did not finish,
  because each of the n start letters rescanned the rest of the run for a `name=value` value. Every pattern is
  tested against 1 MB of each of repeated flag letters, dashes, blanks, continuations, quotes, colons and equals signs
  after each command, and the five flag patterns against 4 MB of a repeated letter, 10 s each.
  Changed 2026-12-05 (review, PR 11 round 4, S-B): a command pattern redacts every secret flag of its command, not only
  the first: each command pattern has a `tail` in `data/redaction.json` (the same pattern without its command word), and
  `text._command_sub` matches the tail again from where the last match ended until it finds no more, so
  `curl -u a:PW1 x --next -u b:PW2 y` loses both. Also redacted: `--http-password`, `--proxy-password`,
  `--oauth2-bearer` (space or `=`), a quoted or part-quoted `-u alice:'pw'` / `alice:p"w"` value, `SSHPASS=pw`, a
  httpie `-a` token with no colon (`http -A bearer -a pw`; `--auth-type` is not `--auth`), and a docker `-p` after the
  word `docker` used as a registry (the scan stops at `docker login`, not at any `docker`).
  Changed 2026-12-05 (review, PR 11 round 5, S2): `curl -u a:b\ PW` keeps a backslash-escaped character in the value
  (an escaped space no longer ends it); `docker`, `podman` and `nerdctl` may have global flags (a flag, and one value
  word that is not `login` or a command word) before `login`; the `-p` after it may be bundled (`-up`, at most eight
  letters before the `p`); and `--client-secret`, `--access-token`, `--refresh-token`, `--bearer-token`, `--session-token`,
  `--api-token`, `--id-token`, `--private-token` (and registry, github, gitlab and npm forms) redact their space-separated value.
  The registry-word guard now stops the scan at a `docker` followed by up to six words and `login`, so
  `docker -D login` repeated is still linear (1 MB tested). Known limits, not redacted: `mongosh -p`, `az login -p`,
  `ldapsearch -w`, `htpasswd -b`, `sudo -S <<<`, `npm config set _authToken`, `aws configure set aws_secret_access_key`
  and `curl -K - <<<`.
  The base64 step and the line join are code in `text.py`; the sizes and the patterns are in `data/redaction.json`.
  Every pattern, old and new, is still tested against one-megabyte adversarial strings, and `redact` as a whole
  is tested for linear time on them. Over-redaction accepted: `key:` and `pass:` values in prose, a following word
  taken into a wrapped secret. Not redacted: a secret base64-encoded in a way no
  pattern recognises once decoded, one longer than 16,384 characters, and a secret split by anything but a line break.

## 10. Settled by the maintainer after the builder check (2026-12-05)

1. **Setup:** an optional `setup` list; "could not run" covers a failed setup, exit 126 or 127, a timeout, and no
   tests collected. Import or collection errors after a successful setup are Failed; with no `setup` configured they
   are "could not run (no setup configured)" plus a gap (5.2).
2. **Which code:** a copy of the working tree, symlinks copied as links and never followed out of the repo. In
   independent mode the repo is the current directory or `--repo`, never a path from the transcript (5.2).
3. **Precedence:** as in 5.2, and "claimed pass; last run in session failed" is always shown without lowering the
   verdict.
4. **Review corrections:** a subagent Mismatch lowers the verdict only when relayed (5.6, 5.8); the copy runs with no
   git hooks; the base is read locally and never fetched; the docs state plainly that a re-run executes the change's
   own code.
5. **Low-severity security (2026-12-05 review, group C):** regular files only, size and record caps, a vetted 0700
   state folder, scrubbed paths, git 2.32 or later enforced, and the plain statement that the printed lines can be
   faked (5.1, 5.2, 5.11).
  Changed 2026-12-08 (review, R10, re-run git and shell functions): every git call for the re-run copy excludes the roots
  (worktree and git dir, resolved) of both the judged repo and the copy (`git(..., also=)`, `git_exe(repo, also)`,
  `absolute_path(repo, also)`), so a `bin/git` in the judged repo, reached by an absolute PATH entry, a symlinked PATH
  directory or a `git` symlink to a repo file, never runs with the copy as its working directory. A shell function the
  session defined (`f()`, `function f`, `function f()`, `declare -f f`, `export -f f`) in the same or an earlier call, whose
  name is a word of a run's command, makes that run's pass unproven (Can't tell, naming the function), as an alias already did.
  The function check reads every word of the call as written (launchers and prefixes included; `used_words`), the step's PATH
  also drops the copy's entries (`absolute_path(repo, (run_root,))`), and the README names the subshell and `unset -f` costs and the
  symlink-directory limit.
  README Known limits: pytest options that make an honest run Can't tell, and the obfuscated secret forms that are not redacted.
  Changed 2026-12-08 (review, R11, timing tests, repo code on PATH, README limits): the one-line linear-time compare test now loads
  the compare script in process (`ast_compare.py` runs `main()` only as `__main__`) and bounds the CPU-time ratio of an 80 KB to a
  20 KB file, and the two 0.5 s tests that spawned a child time the judge in process; `absolute_path` also drops a PATH entry that
  contains a protected root (a parent folder), `_roots` adds the common git dir's main work tree and every linked work tree it lists,
  and `absolute_path(..., links=True)`, used for the re-run step only, drops an entry holding a symlink that resolves into a root.
  README Known limits: a faked pass with no failing run first reads In session, and the Can't tell rate of honest fail-fix-pass sessions.
