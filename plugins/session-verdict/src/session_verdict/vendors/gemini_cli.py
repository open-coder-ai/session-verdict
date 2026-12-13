"""The reader for the agent `gemini_cli` in data/agents.json: it hands the source to .gemini_session, unchanged."""
from __future__ import annotations

from ..readers import FileEvents
from .gemini_session import read as _read


def read(source, **ids) -> FileEvents:
    """The events of one gemini_cli session; the keywords are the ones every reader takes."""
    return _read(source, **ids)
