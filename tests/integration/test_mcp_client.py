"""MCP-клиент в сборке: ручки — только разрешённые проектом и закреплённые в каталоге; чего нет — видно в `check`."""

import argparse
import sys
from pathlib import Path

import pytest

from jericho.bootstrap import _assemble, build_commands
from jericho.core.assembly.installation import Installation
from jericho.core.mcp.connection import McpRemoteTool
from jericho.core.services.paths import Paths
from jericho.core.tools.risk import Risk
from jericho.modules.mcp_client.catalog import Catalog

SCHEMA = {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}


def installed(tmp_path: Path, configuration: str) -> Installation:
    environment = {
        Installation.SETTINGS_VARIABLE: "tests.core.sample_settings", Installation.CONFIGURATION_VARIABLE: configuration,
        "XDG_STATE_HOME": str(tmp_path / "state"), "XDG_RUNTIME_DIR": str(tmp_path / "run"), "XDG_CONFIG_HOME": str(tmp_path / "config"),
    }
    return Installation.discover(environment, tmp_path, sys.executable)


@pytest.fixture
def installation(tmp_path: Path) -> Installation:
    return installed(tmp_path, "WithMcp")


def synced(installation: Installation, *names: str) -> None:
    state = Paths.under(installation.settings().state_name, installation.dirs).state_dir
    Catalog.of([McpRemoteTool(name, f"операция {name}", SCHEMA) for name in names]).save(state / "mcp" / "desk.json")


def test_only_allowed_and_synced_tools_become_tools_with_the_project_risk(installation: Installation) -> None:
    synced(installation, "find_ticket", "create_ticket", "delete_all")

    tools = {tool.name: tool for tool in _assemble(installation).toolset.tools if tool.name.startswith("desk_")}

    assert {name: tool.risk for name, tool in tools.items()} == {"desk_find_ticket": Risk.READ, "desk_create_ticket": Risk.EFFECT}


def test_allowed_tool_missing_from_the_catalog_is_reported_by_check(installation: Installation, capsys: pytest.CaptureFixture[str]) -> None:
    synced(installation, "find_ticket")
    check = next(command for command in build_commands(installation) if command.name == "check")

    with pytest.raises(SystemExit):
        check.run(argparse.Namespace())

    out = capsys.readouterr().out
    assert "jericho.E017" in out and "create_ticket" in out and "mcp-client sync desk --write" in out


def test_dry_run_does_not_reach_the_server(tmp_path: Path) -> None:
    """Ревью Codex 25.11, №1: вхолостую вызов не уходит — сервер по адресу `127.0.0.1:9` и не нужен."""
    dry = installed(tmp_path, "WithMcpDry")
    synced(dry, "find_ticket", "create_ticket")
    built = _assemble(dry)
    find = next(tool for tool in built.toolset.tools if tool.name == "desk_find_ticket")

    result = built.toolset.dispatcher.call(find, {"title": "Принтер"})

    assert result.ok and "вхолостую" in str(result.data["text"])
