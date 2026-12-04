"""Доступ к MCP из кода проекта: штатные секреты, Google-вход и пользовательская изоляция.

Без SDK и Google-библиотек при импорте ядра. Сборка соединения не читает секреты и не ходит в сеть;
браузер открывает только явный sign_in(), а не вызов инструмента.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from jericho.core.mcp.connection import McpConnection, McpUnavailable, mcp_connection
from jericho.core.mcp.settings import McpServer
from jericho.core.services.secrets import SecretError, SecretStore

if TYPE_CHECKING:
    from jericho.core.mcp.google import GoogleAccess


class McpAccess:
    """Один сервер и один пользователь. Те же настройки и секреты, что у команды mcp-client.

    Проект передаёт core.secrets, core.user и core.dry_run при сборке навыка/службы.
    Доступ не разрешает инструменты модели и не заменяет её диспетчер риска: выбор разрешённых
    действий, учёт чужого текста и личных данных остаются обязанностью вызывающего кода.
    """

    def __init__(self, name: str, server: McpServer, secrets: SecretStore, *, user: str = "", dry_run: bool = False) -> None:
        self._name = name
        self._server = server
        self._secrets = secrets
        self._user = user
        self._dry_run = dry_run

    def connection(self) -> McpConnection:
        """Соединение с ленивым чтением/продлением токена; dry_run не требует SDK, секретов и сети."""
        return mcp_connection(self._server, self._token, dry_run=self._dry_run)

    def sign_in(self, client_file: str | None = None) -> tuple[str, ...]:
        """Явный вход Google (для команды проекта): браузер и запись ключей, не ручка модели.

        Возвращает фактически выданные права. client_file — JSON клиента OAuth, сохраняемый
        штатным SecretStore. Вхолостую вход запрещён, даже если локальный клиент уже сохранён.
        """
        if self._dry_run:
            raise McpUnavailable("вхолостую вход Google не выполняется: запустите команду входа в рабочей конфигурации")
        return self._google().sign_in(client_file)

    def _token(self) -> str | None:
        if self._server.google is not None:
            return self._google().token()
        if not self._server.token:
            return None
        try:
            secret = self._secrets.get(self._server.secret(self._user))
        except SecretError as error:
            raise McpUnavailable(f"токен сервера «{self._name}» не прочитан: {error}") from error
        if not secret:
            raise McpUnavailable(f"нет токена сервера «{self._name}»: `mcp-client token {self._name}`")
        return secret

    def _google(self) -> GoogleAccess:
        login = self._server.google
        if login is None:
            raise McpUnavailable(f"{self._name}: для входа Google добавьте `google = GoogleLogin(scopes=(...))` в настройки сервера")
        try:
            from jericho.core.mcp.google import GoogleAccess
        except ModuleNotFoundError as missing:
            raise McpUnavailable("входу Google нужен extra `jericho-ai[mcp-google]`: установите его в проекте") from missing
        return GoogleAccess(self._name, login, self._server.secret(self._user), self._secrets, self._server.timeout)
