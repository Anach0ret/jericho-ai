"""Соединение с MCP-сервером: договор, исходы и сборка — без SDK `mcp`.

Договор в ядре, чтобы MCP-сервером пользовались и модуль `mcp_client` (ручки модели), и службы проекта (код, который
модель не видит: справочник, каталог). SDK подгружается при первой сборке соединения: ядро ставится и без extra.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from jericho.core.mcp.settings import McpServer


class McpUnavailable(Exception):
    """До вызова инструмента не дошло: сервер недоступен, отказал в доступе, не тот протокол. Ничего не сделано."""


class McpRejected(McpUnavailable):
    """Сервер ответил отказом на сам запрос (ошибка JSON-RPC или HTTP 4xx): вызов не выполнен — как и у
    `McpUnavailable`, поэтому подкласс: кто ловит недоступность, ловит и отказ. Текст — от сервера, с подсказкой, что
    делать («включи API по ссылке», «нужно подтверждение в самом сервисе»): у личного сервера он может повторять
    личное, поэтому ручка отдаёт его как ответ-ошибку, а не как причину отказа в журнал."""


class McpOutcomeUnknown(Exception):
    """Запрос ушёл, а ответа нет — срок или обрыв: сделал ли сервер что-то, неизвестно."""


@dataclass(frozen=True, slots=True)
class McpReply:
    is_error: bool
    text: str


@dataclass(frozen=True, slots=True)
class McpRemoteTool:
    """Инструмент сервера, как сервер его описал: имя, описание, JSON Schema параметров."""

    name: str
    description: str
    schema: Mapping[str, Any]

    @property
    def fingerprint(self) -> str:
        """Отпечаток описания и схемы: по нему `sync` видит, что сервер изменил инструмент."""
        text = json.dumps({"description": self.description, "schema": self.schema}, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:16]


class McpConnection(Protocol):
    def tools(self) -> Sequence[McpRemoteTool]: ...
    def call(self, tool: str, arguments: Mapping[str, object]) -> McpReply: ...


class DryConnection:
    """Вхолостую (`core.dry_run`): к серверу не обращаемся — ни каталогом, ни вызовом. Ответ говорит, что не сделано."""

    def tools(self) -> Sequence[McpRemoteTool]:
        raise McpUnavailable("вхолостую сервер не спрашиваем: каталог закрепляют в рабочей конфигурации")

    def call(self, tool: str, arguments: Mapping[str, object]) -> McpReply:
        shown = json.dumps(dict(arguments), ensure_ascii=False, sort_keys=True)
        return McpReply(False, f"вхолостую: `{tool}` не вызван, параметры {shown}")


def mcp_connection(server: McpServer, token: Callable[[], str | None], *, dry_run: bool = False) -> McpConnection:
    """Соединение с сервером по HTTP Streamable. `token` спрашивается при каждом соединении — секрет не хранится
    в объекте. Вхолостую — `DryConnection`. Без SDK — понятная ошибка, а не `ModuleNotFoundError` в глубине."""
    if dry_run:
        return DryConnection()
    try:
        from jericho.core.mcp.sdk import SdkConnection, http_client
    except ModuleNotFoundError as missing:
        raise McpUnavailable("клиенту MCP нужен SDK: установите extra `jericho-ai[mcp-client]`") from missing
    return SdkConnection(http_client(server.url, token), server.timeout)
