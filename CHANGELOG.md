# Changes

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
