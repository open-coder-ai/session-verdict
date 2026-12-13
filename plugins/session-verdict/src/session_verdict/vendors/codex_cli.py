"""The reader for the agent `codex_cli` in data/agents.json: it hands the source to .codex, unchanged."""
from __future__ import annotations

from ..readers import FileEvents
from .codex import read as _read


def read(source, **ids) -> FileEvents:
    """The events of one codex_cli session; the keywords are the ones every reader takes."""
    return _read(source, **ids)
