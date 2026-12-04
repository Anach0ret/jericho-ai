"""Раздел `mcp_client`: какие серверы подключены и какие их инструменты модели видны. Сервер описывает ядро."""

from __future__ import annotations

import re

from pydantic import Field, field_validator

from jericho.core.conf.settings import SettingsSection
from jericho.core.mcp.settings import GoogleLogin, McpServer, McpToolRule

__all__ = ["GoogleLogin", "McpClientSettings", "McpServer", "McpToolRule"]   # описание сервера — из ядра (0.77.0)

_SERVER = re.compile(r"[a-z][a-z0-9]{0,15}")


class McpClientSettings(SettingsSection):
    """Проект объявляет `mcp_client: McpClientSettings = McpClientSettings(servers={...})` в своих настройках."""

    servers: dict[str, McpServer] = Field(default_factory=dict)

    @field_validator("servers")
    @classmethod
    def _names(cls, servers: dict[str, McpServer]) -> dict[str, McpServer]:
        wrong = [name for name in servers if not _SERVER.fullmatch(name)]
        if wrong:
            raise ValueError(f"mcp_client servers: a name is a short latin word (a-z, digits, up to 16): {', '.join(wrong)}")
        return servers
