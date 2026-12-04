"""Правило MCP-клиента: разрешённый проектом инструмент есть в закреплённом каталоге, и его схема годна."""

from __future__ import annotations

from jericho.core.checks.base import CheckMessage, Project


class ServersAreSynced:
    """E017: иначе ручка молча не появится — модель скажет «не умею», а причина будет не видна."""

    CODE = "jericho.E017"

    def run(self, project: Project) -> list[CheckMessage]:
        return [CheckMessage(self.CODE, "mcp_client", problem)
                for module in project.modules for problem in getattr(module, "problems", ())]
