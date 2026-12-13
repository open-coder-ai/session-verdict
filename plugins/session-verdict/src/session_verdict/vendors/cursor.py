"""The reader for the agent `cursor` in data/agents.json: it hands the source to ..cursor_transcript, unchanged."""
from __future__ import annotations

from ..cursor_transcript import read_transcript as _read
from ..readers import FileEvents


def read(source, **ids) -> FileEvents:
    """The events of one cursor session; the keywords are the ones every reader takes."""
    return _read(source, **ids)
