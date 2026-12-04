"""Модуль ядра «MCP-клиент». Подключение: `INSTALLED_MODULES += ["jericho.modules.mcp_client"]` и раздел `mcp_client`."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jericho.core.modules.registry import ModuleError

try:
    import mcp  # noqa: F401 — SDK нужен клиенту; без него — понятная ошибка, а не ModuleNotFoundError (ревью Codex 25.11, №8)
except ModuleNotFoundError as missing:
    raise ModuleError("jericho.modules.mcp_client needs the MCP SDK: install the extra `jericho-ai[mcp-client]`") from missing

from jericho.core.checks.base import Check
from jericho.core.management.base import Command
from jericho.core.mcp.access import McpAccess
from jericho.core.mcp.connection import McpConnection
from jericho.core.mcp.settings import McpServer
from jericho.core.modules.config import ModuleConfig, ModuleServices
from jericho.core.tools.tool import Tool
from jericho.modules.mcp_client.catalog import Catalog, CatalogError, check_tool
from jericho.modules.mcp_client.checks import ServersAreSynced
from jericho.modules.mcp_client.command import McpCommand
from jericho.modules.mcp_client.settings import McpClientSettings
from jericho.modules.mcp_client.tool import McpTool, PrivateMcpTool

if TYPE_CHECKING:
    from jericho.core.agent.handle_phrase import HandlePhrase


class McpClientModule(ModuleConfig):
    name = "mcp_client"

    def ready(self, services: ModuleServices) -> None:
        self._core = services.core
        self._settings = services.settings.section(self.name, McpClientSettings)
        self.problems: list[str] = []
        self._tools = [tool for name, server in self._settings.servers.items() for tool in self._server_tools(name, server)]

    def tools(self) -> Sequence[Tool[Any]]:
        return self._tools

    def commands(self, handle_phrase: HandlePhrase) -> Sequence[Command]:
        servers = self._settings.servers
        return (McpCommand(servers, self.catalog_path, self.connection, self._core, self.access),) if servers else ()

    def checks(self) -> Sequence[Check]:
        return (ServersAreSynced(),)

    def catalog_path(self, server: str) -> Path:
        return self._core.paths.state_dir / "mcp" / f"{server}.json"

    def connection(self, server: str) -> McpConnection:
        """Вхолостую — без сервера: пробный прогон не должен ничего менять снаружи (ревью Codex 25.11, №1)."""
        return self.access(server).connection()

    def _server_tools(self, name: str, server: McpServer) -> list[McpTool]:
        """Только разрешённые проектом и закреплённые в каталоге; чего не хватает — в `problems` для `check`."""
        try:
            catalog = Catalog.load(self.catalog_path(name))
        except CatalogError as error:
            self.problems.append(str(error))
            return []
        tools: list[McpTool] = []
        for remote_name in server.tools:
            remote = catalog.tools.get(remote_name)
            if remote is None:
                self.problems.append(f"{name}: инструмента `{remote_name}` нет в каталоге — `mcp-client sync {name} --write`")
                continue
            try:
                check_tool(remote)
            except CatalogError as error:
                self.problems.append(f"{name}: {error}")
                continue
            kind = PrivateMcpTool if server.private else McpTool
            tools.append(kind(name, server, remote, self.connection(name), self._core.foreign))
        return tools

    def access(self, server: str) -> McpAccess:
        """Штатный доступ: тот же открытый API, которым пользуются навыки и службы проекта."""
        settings = self._settings.servers[server]
        return McpAccess(server, settings, self._core.secrets, user=self._core.user, dry_run=self._core.dry_run)
