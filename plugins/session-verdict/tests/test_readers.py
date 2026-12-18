"""The reader seam (SV-V1): the allow-list, the loader's refusals, the source and exit-evidence conventions."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from session_verdict import readers
from session_verdict.claude_code import read_file
from session_verdict.lineage import build_timeline
from session_verdict.model import Actor, Source

SRC = Path(readers.__file__).parent
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sessions"
IDS = {"session_id": "s", "agent_id": "main", "parent_agent_id": None, "actor": Actor.MAIN, "source_name": "s.jsonl",
       "session_dir": None}
VENDORS = ["opencode", "cursor", "devin", "codex_cli", "gemini_cli", "antigravity", "copilot", "windsurf", "junie",
           "cline", "goose", "openhands", "factory_droid", "grok", "kimi_code", "mistral_vibe", "tabnine"]
# the keys whose vendors/<key>.py exists (SV-W1)
WIRED = ["opencode", "cursor", "devin", "codex_cli", "gemini_cli", "antigravity", "goose", "openhands", "kimi_code", "copilot"]
UNWIRED = [name for name in VENDORS if name not in WIRED]


def test_the_allow_list_names_claude_and_seventeen_vendors_and_only_claude_is_witnessed():
    listed = readers.agents()
    assert list(listed) == ["claude_code", *VENDORS]
    assert [name for name, info in listed.items() if info["witnessed"]] == ["claude_code"]
    assert listed["claude_code"]["session_id_env"] == "CLAUDE_CODE_SESSION_ID"
    assert listed["kimi_code"]["session_id_env"] == "KIMI_CODE_SESSION_ID"
    assert [n for n, i in listed.items() if i["session_id_env"] is None and n not in VENDORS] == []
    assert all(set(info) - {"owner_sampled"} == {"witnessed", "session_id_env"} for info in listed.values())
    assert [n for n, i in listed.items() if "owner_sampled" in i] == ["codex_cli", "copilot"]
    assert json.loads((SRC / "data" / "agents.json").read_text(encoding="utf-8"))["schema"] == 1


@pytest.mark.parametrize("name", ["", "unknown_agent", "../x", "..", "a/b", "a.b", "session_verdict.model", "os",
                                  "claude_code/../x", "Claude_Code", " claude_code", "claude_code\n", None, 7])
def test_an_unknown_name_or_one_with_a_path_cannot_be_loaded(name):
    with pytest.raises(readers.ReaderRefused):
        readers.load_reader(name)
    with pytest.raises(readers.ReaderRefused):
        readers.agent_info(name)


@pytest.mark.parametrize("vendor", UNWIRED)
def test_a_listed_vendor_has_no_reader_yet_and_nothing_is_read(vendor, tmp_path):
    store = tmp_path / "store.jsonl"
    store.write_text("{}\n", encoding="utf-8")
    with pytest.raises(readers.ReaderRefused, match="no reader is installed"):
        readers.read_source(store, agent=vendor, **IDS)
    assert not (SRC / "vendors" / f"{vendor}.py").exists()


@pytest.mark.parametrize("vendor", WIRED)
def test_a_wired_vendor_loads_its_reader_from_the_vendors_folder(vendor):
    read = readers.load_reader(vendor)
    assert callable(read)
    assert read.__module__ == f"session_verdict.vendors.{vendor}"
    assert (SRC / "vendors" / f"{vendor}.py").is_file()


def test_a_module_outside_the_vendors_folder_cannot_be_loaded(tmp_path, monkeypatch):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "__init__.py").write_text("", encoding="utf-8")
    (outside / "evil.py").write_text("def read(source, **ids):\n    raise AssertionError('loaded')\n",
                                     encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(readers, "_VENDORS_PACKAGE", "elsewhere")
    monkeypatch.setattr(readers, "agents", lambda: {"evil": {"witnessed": False, "session_id_env": None}})
    with pytest.raises(readers.ReaderRefused, match="not a module of the vendors folder"):
        readers.load_reader("evil")


def test_a_vendor_module_in_the_vendors_folder_loads_by_name(tmp_path, monkeypatch):
    folder = tmp_path / "vendors"
    folder.mkdir()
    (folder / "demo.py").write_text("def read(source, **ids):\n    return ('read', source)\n", encoding="utf-8")
    (folder / "bare.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(readers, "_VENDORS_PACKAGE", "vendors")
    monkeypatch.setattr(readers, "_VENDORS_DIR", folder)
    monkeypatch.setattr(readers, "agents", lambda: {n: {"witnessed": False, "session_id_env": None}
                                                    for n in ("demo", "bare")})
    assert readers.read_source("rows", agent="demo") == ("read", "rows")
    with pytest.raises(readers.ReaderRefused, match="no read function"):
        readers.load_reader("bare")


def test_the_claude_reader_reads_a_path_and_refuses_an_opened_source_or_rows(tmp_path):
    path = FIXTURES / "done" / "session.jsonl"
    via_seam = readers.read_source(path, **IDS)
    direct = read_file(path, **IDS)
    assert repr(via_seam) == repr(direct)
    assert repr(readers.read_source(str(path), **IDS)) == repr(direct)
    with open(path, "rb") as opened, pytest.raises(readers.ReaderRefused):
        readers.read_source(opened, **IDS)
    with pytest.raises(readers.ReaderRefused):
        readers.read_source(iter([{"type": "user"}]), **IDS)


def test_a_non_file_source_is_a_store_and_a_row_id():
    assert readers.store_source("opencode.db", 42) == Source("opencode.db", 42)
    for store, row in (("", 1), ("s", -1), ("s", True), ("s", "7"), ("s", 1.5), (None, 1)):
        with pytest.raises(ValueError):
            readers.store_source(store, row)


def test_exit_evidence_has_three_values_and_no_claude_event_sets_it():
    assert readers.EXIT_EVIDENCE == ("numeric", "derived", "none")
    seen = 0
    for path in sorted(FIXTURES.glob("*/session.jsonl")):
        timeline = build_timeline(path, {})
        seen += len(timeline.events)
        assert all("exit_evidence" not in e.detail for e in timeline.events)
    assert seen > 0


def test_claude_code_is_imported_by_the_readers_module_only():
    hits = [p.relative_to(SRC).as_posix() for p in sorted(SRC.rglob("*.py"))
            if "claude_code import" in p.read_text(encoding="utf-8")]
    assert hits == ["readers.py"]
