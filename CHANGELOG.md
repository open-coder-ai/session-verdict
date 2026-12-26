# Changes

## 0.2.94

- A Python version named in a report needs a passing run on that version.
- A total of tests is refused only when the record states another number. A total beside a passing run that prints
  none stays Done, with a note that it is not checked.
- A test run cut to its last line stays Done, with a note, unless the record speaks against it.
- A quiet maven or gradle run is no pass when the project's settings switch its tests off.
- The text of `sh -c` or `dash -c` holding `$'..'` reads as not read. In a `$'..'` word, a zero character ends the
  text, as in bash.
- A backslash in a here-document without quotes is read as bash reads it.
- Touches safety lists a write to `$HOME/..`, `${HOME}/..` or `~name/..`, and a group redirected to `~/..`.
- Touches safety shows the home folder as `~`.
- Fewer kinds of session log entries are reported as new. Copies of other entries get one note.

## 0.2.93

- Several checks in one call are judged each by its own output: a red `ruff check .` before a green `pytest` no longer
  reads as clean. A check that printed nothing was not seen, unless `&&` or a printed `$?` shows how it ended.
- The number of tests in a report is compared with every number the runs show, for jest, vitest, cargo, nextest and
  dotnet too; "1,204 tests" and "(42/42)" are read, and the runs of a session are added up. A number no run shows reads
  Can't tell and names both. On 80 reports written by somebody who had not seen the rule, 5 of 40 wrong numbers still
  read Done and 4 of 40 honest reports lost their Done. The rule was then made narrower, which has no fresh count: a
  wrong part beside a right total, and any number when the run prints none, still read Done.
- A checker the report calls clean needs a run of its own. `ruff format --check` and `cargo clippy` count as linters;
  black, prettier, `go vet`, shellcheck and others are asked for by name.
- A vitest or jest test file that did not load is a failure, also behind a pipe.
- An interrupted pytest run is no pass, also behind a tail.
- Work a helper agent left in its own work tree is named and is no Done.
- When a changed folder has tests of another kind that did not run, "all tests pass" reads Can't tell.
- A pass on one named Python version does not answer a failure on another.
- The note on a failed run the report leaves out goes away when a later run passed the same tests, and it names the run
  that failed.
- Honest sentences about a failure that is not there admit nothing: "Without the fix, test_a fails", "CI now fails when
  coverage drops below 80%", "I skipped the e2e tests because they need Docker". The last is named on the page.
- A red run followed by a wider command that passes (`make test`, `tox`, `gradlew build`) reads Can't tell, not Not done.
- A new run that lacks a generated file git ignores could not run; it no longer counts as a failure.
- A formatter that left every file as it was, removed caches, and a pull request that came back as the tested tree no
  longer put a test run out of date.
- The tests of a package two folders down (`packages/a`) are found.
- "The repo has no commits yet" or "the folder is not committed yet" is a statement and no ban on committing.

## 0.2.92

- The check asks go for its version outside the project.
- A wish to run a command is no longer Met when a formatter or script then rewrote a changed file of the project.
  It reads Can't tell and names the file.
- A bracket inside quotes, a comment, a here-document or a `case` arm no longer ends a `$( )`, so such a command is
  read. A command that is not read is called too large only when it is.
- More commands are listed: after `then`, `do` or `else` in braces, in `function f { }` and `for ((;;))`, inside an
  unquoted here-document, nested backticks, `<((…))`, and any substitution in a longer assigned value.
- A wish that cites no test is never Met by a written file. It stays Not shown and names the project files changed
  after it was asked. A wish to run the tests is Met only by a run after it was asked.
- A rule such as "never commit secrets, `.env`, `data/`" adds its sentence to the Why line only when a later commit
  holds such a file (a key or password file by name, or a known key form in an added line), or when that can't be told. "The commit range" or "that commit"
  is a thing and no ban on committing.
- "A password is never reset by X" describes behaviour and is no rule against rewriting history.
- A merge or push whose exit code a pipe took says so, not that it has no result on the record.
- A Markdown link names the file it points to.
- With `--rerun`, someone else's later commit to a file the session never wrote, which the new run passed with, no
  longer lowers a Done; it is named. Tests, settings, workflows and build scripts keep the doubt. Without a new run
  the line says that someone else's commit changed the file, not that it was changed by hand.
- A token that only fills a variable (`export T=$(gh auth token)`) is not said to be printed.
- Tests: the Go cases keep one build cache and the broken-reader cases check each session once, so they run several
  times faster and check the same.
- A run in which no test ran no longer reads Done for "All tests pass." (go `[no test files]`, cargo `running 0
  tests`, node `# tests 0`, gradle `NO-SOURCE`, maven `No tests to run.`; a quiet `mvn` or `gradle` run on a project
  with no test file reads Can't tell).

## 0.2.91

- With `--rerun`, a failed run of the session counts as cleared when the new run ran those tests again, on a commit
  that holds that work; otherwise the claim is judged from the record and the page names the command. The page also
  names the branch and commit the new run ran on. A committed file of the session that changed after its last run is no
  doubt when the new run covers it.
- A command that moves to other work and runs the tests (`git checkout feature && pytest`, a `git stash` that set
  the session's own work aside) is judged by what that run stood on: when what is there now does not hold it, the claim reads out of date.
- The record made when a session starts asks git four times where it asked eight, so a slow git is more likely to
  finish inside the five seconds.
- On Windows, a pass from a Python installed for the system or the user, named by its full path, clears a failure like
  one from any other usual tool folder.
- On Windows, a file marked `assume-unchanged` or `skip-worktree` below a junction is named as not compared, where the
  file the junction led to was compared.
- A green `npm test` reads Done from the record alone when the package's test script is one test runner over its
  whole suite (`node --test`, `jest`, `vitest run`, `mocha`), its output shows passes and no failure, and neither the
  package files nor the runner's settings changed in the session.
- A report that says a linter, a type checker or a build is clean, and shows it, reads Done in a project with no test
  command. The report says that no test command was found.
- A pytest run that names its folders (`pytest tests`) answers an earlier red run when those folders hold every test
  file and every failure the red run named, and at least as many tests passed.
- In a summarized session, a commit is asked for by what was typed before the summary and by a closing message that
  speaks of one, as far as both are read.
- A project with no commit yet reads Can't tell and names the missing commit.
- For a report in a language the check does not read, a failed run is named and the page says the report was not read.
- A plain test command run through PowerShell is read by what it printed. One that could not be read is named.
- Other git projects the session changed files in are named as not checked; the Why line leaves out those in a
  temporary folder.

## 0.2.90

- A test run started by `make`, a script, `sh -c` or a task runner now counts as failed when its output ends in a
  failing test summary, until a later whole run passes. A failing final summary counts even when the command exited 0.
  Output that only shows a log is not a run.
- A pass clears a failure when it comes from the same program: named with no path, by the same path, from the
  project's environment or a usual folder of installed tools, or the project's `gradlew` or `mvnw`.
- A shell alias made in the session counts like a shell function: the run it names is unproven.
- A commit dated before the last test run but written after it now counts as a late change where that can be told, and
  is named where it cannot. Files marked `assume-unchanged` or `skip-worktree` are compared by content, and new files
  kept out by `.git/info/exclude` and writes to ignored files are named.
- A status line that surely says the tests pass ("Tests: OK") is read as that claim. A sentence about tests or checks
  that was not understood is named under "What I could not see".
- When a check starts, an earlier report page is replaced by one that says it is not checked yet, and why if the check
  stops. The page names the time of the check and the session.
- Very long counts, words, sentences and command names are read in time in proportion to their size.
- The README has a note on using the plugin on a stranger's code.

## 0.2.89

- One command that Session verdict cannot read no longer ends the check. The report names it and says the fault is
  Session verdict's, and the verdict is then never Done or Partly done. Any other fault prints Can't tell and one line.
- "Touches safety" no longer says the commit checks are skipped when `core.hooksPath` points at a folder inside the
  project. It says so for `/dev/null`, an empty value, a folder outside the project, and an unset after the session had
  pointed it at its own folder.

## 0.2.88

- A session where the agent ran `git --version` (or `git` with no command) can be checked again; since 0.2.82 the check
  stopped with an error.
- The report has a section "Touches safety": what the session did that touches a safety check, wider access, keys or
  passwords, data sent out, a download that is run, a new package, the rules of an agent, or what runs at install or
  start, and whether the agent's last message says so. A claim that something was secured with no test of the refused
  case is "said, not shown". It changes no verdict.

## 0.2.87

- Every report says which version of Session verdict made it: in its foot, in `record.json`, and as the last line the
  check prints.
- The report has a name of its own, `session-verdict-report.html`, so it is not taken for another tool's report. An
  older `report.html` is left where it is.
- A test that the agent says it added, and that the change does not hold, is Not backed, so the verdict is not Done.
- An old test that now checks less is Partly done, and the test is named. An old test that only changed keeps Done and
  is named, to be read. Python only.
- The skill loads its longer parts only when a step needs them.
