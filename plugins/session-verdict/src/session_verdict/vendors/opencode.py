"""The reader for the agent `opencode` in data/agents.json: it hands the source to .opencode_export, unchanged."""
from __future__ import annotations

from ..readers import FileEvents
from .opencode_export import read as _read


def read(source, **ids) -> FileEvents:
    """The events of one opencode session; the keywords are the ones every reader takes."""
    return _read(source, **ids)
