# Changes

## 0.2.87

- Every report says which version of Session verdict made it: in its foot, in `record.json`, and as the last line the
  check prints.
- The report has a name of its own, `session-verdict-report.html`, so it is not taken for another tool's report. An
  older `report.html` is left where it is.
- A test that the agent says it added, and that the change does not hold, is Not backed, so the verdict is not Done.
- An old test that now checks less is Partly done, and the test is named. An old test that only changed keeps Done and
  is named, to be read. Python only.
- The skill loads its longer parts only when a step needs them.
