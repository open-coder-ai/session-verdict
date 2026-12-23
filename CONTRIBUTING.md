# Contributing

Thanks for helping. The code is in `plugins/session-verdict`; the checker uses the Python standard library only.

## Set up and test

You need Python 3.10 or later and git. From `plugins/session-verdict`:

```
python3 -m pip install pytest ruff
python3 -m ruff check .
python3 -m pytest -q
```

Both commands must pass before you open a pull request. Lines stay within 120 characters (`line-length = 120` in
`pyproject.toml`; `ruff check` does not enforce it, because no rules are selected and so E501 is off).

## Pull requests

- Keep one change per pull request, with a test for any behaviour you change.
- A claim the checker cannot back should give "Can't tell" with a named reason, never a guess.
- Do not lower a check or weaken a test to make a run pass.
- A pull request that changes a shipped file must raise the plugin version above its merge
  base's, in every manifest, `pyproject.toml` and `__version__` together. Shipped files are the ones under
  `plugins/session-verdict/` in `src/`, `skills/`, `hooks/` and `scripts/`, every manifest, and `pyproject.toml`; a
  change only to tests, `tools/` or docs needs no bump. The desktop app caches an installed plugin
  under its version folder, so changed code with an unchanged version can run stale. `tests/test_version_bump.py`
  checks it against the merge base and skips, saying why, when no base is available. A version bump is not a tag or
  a release.
- The pictures in the README are generated: edit `docs/assets/cover.json`, `docs/assets/flow.json` or
  `docs/assets/palette.json`, then run `node docs/assets/render.mjs cover` and `node docs/assets/render.mjs flow`
  (Node only), and commit the new SVGs.
- The report picture and the guide pictures are drawn from the demo pages: after `build_demo.py`, run
  `python3 plugins/session-verdict/tools/report_picture.py` for the report picture (a test fails when it is stale) and
  `python3 plugins/session-verdict/tools/screenshot_demo.py` (needs Playwright) for the guide pictures.

## Reporting a problem

Open an issue with the command you ran, what you expected and what you got. For a security problem, follow
[SECURITY.md](SECURITY.md) instead.
