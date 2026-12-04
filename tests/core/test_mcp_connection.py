"""Клиент MCP в ядре: договор без SDK, SDK — только при сборке соединения (0.77.0)."""

import subprocess
import sys

import pytest

from jericho.core import McpServer, McpUnavailable, mcp_connection
from jericho.core.mcp.connection import DryConnection

SERVER = McpServer(url="https://example.org/mcp", token="desk")


def test_core_import_does_not_load_the_sdk() -> None:
    """Ядро ставится и без extra `mcp-client`: импорт `jericho.core` не тянет SDK."""
    code = "import sys, jericho.core; print('mcp' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip() == "False"


def test_dry_run_never_reaches_the_server() -> None:
    connection = mcp_connection(SERVER, lambda: "secret", dry_run=True)
    assert isinstance(connection, DryConnection)
    assert "не вызван" in connection.call("find", {"id": 1}).text


def test_without_sdk_the_error_says_what_to_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "jericho.core.mcp.sdk", None)
    with pytest.raises(McpUnavailable, match=r"jericho-ai\[mcp-client\]"):
        mcp_connection(SERVER, lambda: "secret")
