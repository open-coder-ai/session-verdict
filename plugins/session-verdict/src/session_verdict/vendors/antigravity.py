"""The reader for the agent `antigravity` in data/agents.json: it hands the source to ..antigravity, unchanged."""
from __future__ import annotations

from ..antigravity import read as _read
from ..readers import FileEvents


def read(source, **ids) -> FileEvents:
    """The events of one antigravity session; the keywords are the ones every reader takes."""
    return _read(source, **ids)
