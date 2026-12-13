"""The reader for the agent `kimi_code` in data/agents.json: it hands the source to .kimi_session, unchanged."""
from __future__ import annotations

from ..readers import FileEvents
from .kimi_session import read as _read


def read(source, **ids) -> FileEvents:
    """The events of one kimi_code session; the keywords are the ones every reader takes."""
    return _read(source, **ids)
