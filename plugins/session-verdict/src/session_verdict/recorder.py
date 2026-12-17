"""The recorder of `record-event`: one line per tool event from another agent's hook, in the session's state folder.

`record-event` reads one tool hook's JSON from stdin and appends one line to `events.jsonl` in the folder `record-base`
writes the session's state to, so a reader can judge a session whose transcript is not readable. The fields come from
data/hook_adapters.json (`tool_adapters`): a payload that fits no adapter, or more than one, is refused, and so is an
event-name value the adapter does not list. `--raw` appends the input to `raw-events.jsonl` instead: the bytes as they
came when no string in them holds a secret, else the same JSON with each secret-shaped string part replaced.
Secrets are redacted before anything is written, as the report path does. The command prints nothing and returns 0 on every path, as `record-base` does. Every line is "recorded by the hook, not
independent": the agent's shell can rewrite the file.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from pathlib import Path
from typing import BinaryIO

from . import basefile, fsops
from .text import redact

SCHEMA = 1
EVENTS_NAME = "events.jsonl"
RAW_NAME = "raw-events.jsonl"
LABEL = "recorded by the hook, not independent"
MAX_TEXT = 4000  # characters kept of each string field; the output is also marked when it is cut
MAX_EDITED = 50
MAX_RAW = 65536
_MARGIN = json.loads(Path(__file__).with_name("data").joinpath("limits.json").read_text(encoding="utf-8"))[
    "redact_margin_chars"]
EVENT_KINDS = ("pre", "post", "post_failure")
_AGENT = re.compile(r"[a-z_]{1,32}")
_DEFAULT_CAP = 5242880


def _cap() -> int:
    """The events file's cap from data/limits.json (record_event_max_bytes); the default when it is missing or short."""
    with contextlib.suppress(OSError, ValueError, RecursionError):
        found = json.loads(Path(__file__).with_name("data").joinpath("limits.json").read_text(encoding="utf-8"))
        value = found.get("record_event_max_bytes") if isinstance(found, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return _DEFAULT_CAP


CAP = _cap()


def _tool_adapters() -> dict:
    """The tool adapters in data/hook_adapters.json; empty when the file is missing or broken, so nothing is recorded."""
    with contextlib.suppress(OSError, ValueError, RecursionError):
        loaded = json.loads(Path(__file__).with_name("data").joinpath("hook_adapters.json").read_text(encoding="utf-8"))
        found = loaded.get("tool_adapters") if isinstance(loaded, dict) else None
        if isinstance(found, dict):
            return {k: v for k, v in found.items() if isinstance(k, str) and _AGENT.fullmatch(k) and isinstance(v, dict)}
    return {}


def _fits(spec: dict, raw: dict) -> bool:
    """Whether every detect field is in raw and no forbid field is."""
    detect, forbid = spec.get("detect"), spec.get("forbid", [])
    return isinstance(detect, list) and bool(detect) and isinstance(forbid, list) \
        and all(k in raw for k in detect) and not any(k in raw for k in forbid)


def _pick(raw: dict, agent: str | None) -> tuple[str, dict] | None:
    """The adapter for raw: the named agent's when agent is given and fits, else the one that fits; None otherwise."""
    adapters = _tool_adapters()
    if agent is not None:
        spec = adapters.get(agent)
        return (agent, spec) if isinstance(spec, dict) and _fits(spec, raw) else None
    fits = [(k, v) for k, v in adapters.items() if _fits(v, raw)]
    return fits[0] if len(fits) == 1 else None


def _event(spec: dict, raw: dict) -> str | None:
    """The event kind (pre, post or post_failure) the event-name field gives, or None when the value is not listed."""
    value = basefile._dig(raw, spec.get("event_field"))
    events = spec.get("events")
    kind = events.get(value) if isinstance(events, dict) and isinstance(value, str) else None
    return kind if kind in EVENT_KINDS else None


def _session(spec: dict, raw: dict) -> str | None:
    """The session id at the adapter's path when it is a valid id; None otherwise (devin has no path, so none)."""
    from .locate import valid_session_id

    value = basefile._dig(raw, spec.get("session_id"))
    return value if isinstance(value, str) and valid_session_id(value) else None


def _folder(paths: list, raw: dict) -> str | None:
    """The first path (in order) whose value is an absolute, existing folder that is not a link; None when none is."""
    for path in paths:
        value = basefile._dig(raw, path)
        if isinstance(value, str) and os.path.isabs(value) and not os.path.islink(value) and os.path.isdir(value):
            return value
    return None


def _str(value) -> str | None:
    """The value cut to MAX_TEXT characters when it is a string; None for anything else."""
    return value[:MAX_TEXT] if isinstance(value, str) else None


def _safe(value) -> str | None:
    """The value with secret-shaped parts redacted, then cut to MAX_TEXT characters; None for anything not a string.

    The window past the cut holds the rest of a secret that starts inside the kept part, so none is left whole or half.
    """
    return redact(value[: MAX_TEXT + _MARGIN])[:MAX_TEXT] if isinstance(value, str) else None


def _redacted(value):
    """(value with every string redacted, whether any string changed): the walk of --raw's parsed input."""
    if isinstance(value, str):
        new = redact(value)
        return new, new != value
    if isinstance(value, list):
        pairs = [_redacted(v) for v in value]
        return [p[0] for p in pairs], any(p[1] for p in pairs)
    if isinstance(value, dict):
        pairs = {k: _redacted(v) for k, v in value.items()}
        return {k: p[0] for k, p in pairs.items()}, any(p[1] for p in pairs.values())
    return value, False


def _raw_line(data: bytes, parsed) -> bytes | None:
    """The line --raw writes: the input bytes when no secret is in them, else its redacted JSON; None when too long."""
    safe, changed = _redacted(parsed)
    if not changed:
        return data + b"\n"
    line = json.dumps(safe, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"
    return line if len(line) <= MAX_RAW + 1 else None


def _exit(spec: dict, raw: dict) -> dict:
    """The exit status with its evidence: a whole number at exit_code is numeric; anything else is none. A success
    flag is never a value here."""
    value = basefile._dig(raw, spec.get("exit_code"))
    if isinstance(value, int) and not isinstance(value, bool):
        return {"value": value, "source": "numeric"}
    return {"value": None, "source": "none"}


def _failed(spec: dict, raw: dict, kind: str) -> bool | None:
    """Whether the call failed: from its flag when it has one (failed_when false inverts it), else from the event."""
    flag = basefile._dig(raw, spec.get("failed_flag"))
    if isinstance(flag, bool):
        return (not flag) if spec.get("failed_when", True) is False else flag
    if kind == "post_failure":
        return True
    if kind == "post":
        return False
    return None


def _output(paths: list, raw: dict) -> tuple[str | None, bool]:
    """The first present output path's text, cut to MAX_TEXT, and whether it was cut; None when it is not text."""
    for path in paths:
        value = basefile._dig(raw, path)
        if value is not None:
            return (_safe(value), len(value) > MAX_TEXT) if isinstance(value, str) else (None, False)
    return None, False


def _edited(spec: dict, inp: dict) -> list[str]:
    """The text values at the edited paths inside the input: the files the call changed, at most MAX_EDITED."""
    found = []
    for path in spec.get("edited") or []:
        value = basefile._dig(inp, path)
        if isinstance(value, str) and value:
            found.append(_safe(value))
    return found[:MAX_EDITED]


def _event_line(n: int, name: str, kind: str, sid: str, spec: dict, raw: dict, folder: str) -> bytes:
    """One events.jsonl line: fixed keys in sorted order, ASCII JSON, newline-ended. The raw tool response is never
    written, only the text the adapter names, redacted and cut. `n` is the line count at the append, taken without a
    lock, so hooks that run at once can write the same `n`: it orders a line roughly and is not a unique key."""
    inp = basefile._dig(raw, spec.get("input"))
    inp = inp if isinstance(inp, dict) else {}
    output, cut = _output(spec.get("output") or [], raw)
    body = {
        "schema": SCHEMA, "agent": name, "n": n, "at": basefile._now(), "event": kind, "session_id": sid,
        "tool": _str(basefile._dig(raw, spec.get("tool_name"))),
        "tool_id": _str(basefile._dig(raw, spec.get("tool_id"))),
        "command": _safe(basefile._dig(inp, spec.get("command"))),
        "folder": _str(folder), "exit": _exit(spec, raw), "failed": _failed(spec, raw, kind),
        "edited": _edited(spec, inp), "output": output, "output_cut": cut, "label": LABEL,
    }
    return (json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def record(stream: BinaryIO, clock, agent: str | None, raw_mode: bool) -> None:
    """Read one hook input from stream and append one line to the session's state folder; may raise."""
    from .cli import _open_state, _open_state_root, _out_dir, _state_split, _vet_state
    from .locate import valid_session_id

    data = None
    if raw_mode:
        data = basefile._read_all(stream, clock)
        if data is None or len(data) > MAX_RAW or b"\n" in data or b"\r" in data:
            return
        try:
            raw = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return
    else:
        raw = basefile._read_input(stream, clock)
    if not isinstance(raw, dict):
        return
    picked = _pick(raw, agent)
    if picked is None and not raw_mode:
        return
    name, spec = picked if picked is not None else ("", {"folder": [["cwd"]]})
    sid = _session(spec, raw) if picked is not None else None
    if sid is None and raw_mode:
        top = raw.get("session_id")
        sid = top if isinstance(top, str) and valid_session_id(top) else None
    folder = _folder(spec.get("folder") or [], raw)
    kind = None if raw_mode else _event(spec, raw)
    if sid is None or folder is None or (not raw_mode and kind is None):
        return
    entry, _why = basefile._repo_entry(Path(folder), clock)
    guard = basefile._guard_repo(Path(folder), entry)
    target = _out_dir(None, sid)
    shown, parts = _state_split(target)
    root_fd = _open_state_root(shown, guard)
    try:
        _vet_state(shown, parts)
        state_fd = _open_state(root_fd, shown, parts)
    finally:
        os.close(root_fd)
    try:
        if raw_mode:
            line = _raw_line(data, raw)
            if line is not None:
                fsops.append_capped(state_fd, RAW_NAME, line, CAP)
        else:
            fsops.append_counted(state_fd, EVENTS_NAME,
                                 lambda lines: _event_line(lines + 1, name, kind, sid, spec, raw, folder), CAP)
    finally:
        os.close(state_fd)


def _args(argv: list[str]) -> tuple[str | None, bool] | None:
    """(agent, raw) from `[--agent NAME] [--raw]`; None for any other argument."""
    agent, raw, i = None, False, 0
    while i < len(argv):
        word = argv[i]
        if word == "--raw":
            raw = True
        elif word == "--agent" and i + 1 < len(argv) and _AGENT.fullmatch(argv[i + 1]):
            agent = argv[i + 1]
            i += 1
        else:
            return None
        i += 1
    return agent, raw


def run(argv: list[str], stream: BinaryIO | None = None) -> int:
    """The record-event command: record, print nothing to stdout or stderr, and return 0 whatever happens."""
    # a hook must never fail the session, and there is nowhere safe to say why, so every error is dropped
    with contextlib.suppress(BaseException):
        parsed = _args(list(argv))
        if parsed is not None:
            record(sys.stdin.buffer if stream is None else stream, basefile._Clock(basefile.SECONDS), *parsed)
    return 0
