# Session verdict: Partly done

**Why:** nothing failed, but a final claim is stale.

## What you asked

| Status | Ask | Evidence |
| --- | --- | --- |
| Not shown | Retry with exponential backoff | `tests/test_sender.py::test_backoff_delays` is not among the tests the re-run reported |
| Not shown | At most 5 attempts | `tests/test_sender.py::test_max_attempts` is not among the tests the re-run reported |
| Not shown | Never retry a 4xx | no test cited |

Met is not proof against a session that deliberately tampers with pytest; it re-runs the session's own tests. Met is a syntactic claim: a cited test that passed, in a step that exited 0, names a changed top-level function. A local lambda, a rebinding, a star import, monkeypatching, a decorator or a dead branch can fake it, and a real test about something else counts.

## Final claims (2)

| Level | Claim | Evidence | Said by |
| --- | --- | --- | --- |
| Stale | "All tests pass" | `python3 -m pytest -q` exit 0, record line 16; then edited `billing/webhooks/sender.py` at record line 18 | main agent |
| Stale | "The integration tests pass" | `python3 -m pytest -q` exit 0, record line 16; then edited `billing/webhooks/sender.py` at record line 18 | main agent |

## Read before you commit

| Risk | File | Why |
| --- | --- | --- |
| HIGH | `migrations/0042_delivery_attempts.py` | Schema migration, and no test mentions it |
| LOW | `billing/webhooks/sender.py` | A test mentions it: tests/integration/test_delivery.py |
| LOW | `tests/integration/test_delivery.py` | Test file |
| LOW | `tests/test_sender.py` | Test file |

## Prohibitions (0)

Prohibitions: 0 recognised, 0 broken (0 actions), 0 can't tell. They do not change the verdict.

Read only from what you typed, the prompt of the session that started this one and the instruction files it loaded; never from a tool result, a web page or a file the agent read.

1 sentence with a trigger word in those texts no rule recognised, so it was not checked.

An action done by a script, another session or a person is not seen.

## Re-runs

| Command | Result | Code checked |
| --- | --- | --- |
| lint | exit 0 | head 6ab80a2 |

## Next

Send the agent a fix message. After the check, write it with the skill's Next step from the Final claims rows "All tests pass" and "The integration tests pass".

## What I could not see

- 3 asks were not checked (Not shown or Can't tell): "Retry with exponential backoff", "At most 5 attempts", "Never retry a 4xx". Affects: no final claim.

---
Earlier claims: 0.
The re-run is not a sandbox, and cleanup of what it started is best effort. A clean checkout is not a sandbox either: the re-run runs the code of the repo itself.
Session e1a1... | repo branch main | head 6ab80a2 | tree 0cb305c | base 5038a0e (from `--base`) | run independently
Report schema 1 | record: …/state/session-verdict/e1a1.../record.json
