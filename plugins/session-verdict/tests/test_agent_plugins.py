"""Every agent package of session-verdict parses, names the same skill, name and version, and runs only the recorder."""

import json
import re
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
REPO = PLUGIN.parent.parent
CLAUDE = PLUGIN / ".claude-plugin" / "plugin.json"
MANIFESTS = [
    PLUGIN / ".codex-plugin" / "plugin.json",
    PLUGIN / ".cursor-plugin" / "plugin.json",
    PLUGIN / ".devin-plugin" / "plugin.json",
    PLUGIN / ".factory-plugin" / "plugin.json",
    PLUGIN / "kimi.plugin.json",
]
MARKETPLACES = [REPO / ".claude-plugin" / "marketplace.json", REPO / ".cursor-plugin" / "marketplace.json",
                REPO / ".factory-plugin" / "marketplace.json", REPO / ".agents" / "plugins" / "marketplace.json"]
HOOK_FILES = sorted((PLUGIN / "hooks").glob("*.json"))
ADAPTERS = json.loads((PLUGIN / "src" / "session_verdict" / "data" / "hook_adapters.json").read_text(encoding="utf-8"))
COMMAND_KEYS = ("command", "bash", "powershell")  # Copilot names its shell commands `bash` and `powershell`
COMMAND = re.compile(r"""scripts/session-verdict"?\s+([\w-]+)""")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def hook_commands(node):
    """Every command string (`command`, `bash`, `powershell`) under a parsed hook file, at any depth."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in COMMAND_KEYS and isinstance(value, str):
                yield value
            else:
                yield from hook_commands(value)
    elif isinstance(node, list):
        for item in node:
            yield from hook_commands(item)


def test_claude_manifest_is_the_reference():
    claude = load(CLAUDE)
    assert claude["name"] == "session-verdict"
    assert re.fullmatch(r"\d+\.\d+\.\d+", claude["version"])


def test_every_declared_version_agrees():
    """The manifests, pyproject.toml and the package all declare the one version."""
    from session_verdict import __version__

    declared = re.search(r'^version = "([^"]+)"', (PLUGIN / "pyproject.toml").read_text(encoding="utf-8"), re.MULTILINE)
    assert declared, "pyproject.toml declares no version"
    versions = {str(p.relative_to(PLUGIN)): load(p)["version"] for p in MANIFESTS + [CLAUDE]}
    versions["pyproject.toml"] = declared.group(1)
    versions["src/session_verdict/__init__.py"] = __version__
    assert len(set(versions.values())) == 1, versions


@pytest.mark.parametrize("path", MANIFESTS + [CLAUDE], ids=lambda p: str(p.relative_to(PLUGIN)))
def test_manifest_parses_names_the_skill_and_matches_the_claude_name_and_version(path):
    data = load(path)
    claude = load(CLAUDE)
    assert data["name"] == claude["name"]
    assert data["version"] == claude["version"]
    skills = data.get("skills")
    if skills is not None:
        assert (PLUGIN / skills / "SKILL.md").is_file()
    hooks = data.get("hooks")
    if hooks is not None:
        assert (PLUGIN / hooks).parent == PLUGIN / "hooks" and (PLUGIN / hooks).is_file()


@pytest.mark.parametrize("path", MANIFESTS, ids=lambda p: str(p.relative_to(PLUGIN)))
def test_agent_manifest_names_its_agent_not_claude(path):
    assert "Claude" not in load(path)["description"]


@pytest.mark.parametrize("path", MARKETPLACES, ids=lambda p: str(p.relative_to(REPO)))
def test_marketplace_parses_and_its_sources_exist(path):
    data = load(path)
    for plugin in data["plugins"]:
        source = plugin["source"]
        # Codex writes the source as {"source": "local", "path": "./..."}; the others as the path itself.
        folder = source["path"] if isinstance(source, dict) else source
        assert (REPO / folder).is_dir()


@pytest.mark.parametrize("path", MARKETPLACES[:3], ids=lambda p: str(p.relative_to(REPO)))
def test_marketplace_has_a_description(path):
    data = load(path)
    assert data.get("description") or data.get("metadata", {}).get("description")


def test_codex_marketplace_uses_the_codex_shape():
    plugin = load(REPO / ".agents" / "plugins" / "marketplace.json")["plugins"][0]
    assert plugin["name"] == "session-verdict" and plugin["source"]["source"] == "local"
    assert plugin["source"]["path"].startswith("./") and plugin["policy"]["installation"] == "AVAILABLE"


@pytest.mark.parametrize("path", HOOK_FILES, ids=lambda p: p.name)
def test_hook_file_parses_and_runs_only_the_recorder(path):
    commands = list(hook_commands(load(path)))
    assert commands, "a hook file must name at least one command"
    for command in commands:
        assert "scripts/session-verdict" in command
        verbs = COMMAND.findall(command)
        assert verbs and all(verb in ("record-base", "record-event") for verb in verbs), command
