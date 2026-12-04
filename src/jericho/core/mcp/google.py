"""Вход в MCP-серверы Google (почта, календарь, Диск): один раз командой, дальше доступ продлевается сам.

Вход — `google-auth-oauthlib`, продление — `google-auth`: библиотеки Google, а не своя реализация OAuth. Вход из SDK
`mcp` не взят (задача 129, решение владельца 01.12.2026): он просит все права сервера, а не названные проектом, не
просит долгого доступа (`access_type=offline`) и открывает браузер посреди вызова — в боте и голосом это тупик.
Поэтому вызов браузер не открывает никогда: нет входа или он отозван — отказ с подсказкой `mcp-client login`.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from jericho.core.mcp.connection import McpUnavailable
from jericho.core.mcp.settings import GoogleLogin
from jericho.core.services.secrets import SecretError, SecretStore

Browser = Callable[[InstalledAppFlow, int], Credentials]


class _Timed(Request):
    """Запрос к Google со своим сроком: без него продление ждёт до 120 с по умолчанию библиотеки."""

    def __init__(self, timeout: float) -> None:
        super().__init__()
        self._timeout = max(1, math.ceil(timeout))     # библиотека принимает целые секунды

    def __call__(self, url: str, method: str = "GET", body: Any = None, headers: Any = None, timeout: Any = None, **kwargs: Any) -> Any:
        return super().__call__(url, method=method, body=body, headers=headers, timeout=self._timeout, **kwargs)


@contextmanager
def _partial_rights() -> Iterator[None]:
    """Человек вправе снять галочку с части прав: `oauthlib` тогда бросает `Warning("Scope has changed")` и вход
    теряется (ревью Codex 01.12, №4). Штатный переключатель `oauthlib` — только на время входа; чего не выдали,
    команда скажет сама."""
    before = os.environ.get("OAUTHLIB_RELAX_TOKEN_SCOPE")
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
    try:
        yield
    finally:
        if before is None:
            del os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"]
        else:
            os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = before


def _in_browser(flow: InstalledAppFlow, port: int) -> Credentials:
    """Браузер на странице входа Google, ответ — на `http://localhost:<port>/`. Долгий доступ: `offline` и `consent`
    (без `consent` Google повторно не выдаёт ключ продления)."""
    credentials = flow.run_local_server(port=port, access_type="offline", prompt="consent", timeout_seconds=300)
    if not isinstance(credentials, Credentials):      # клиент «внешнего аккаунта» — не тот вход, ключа продления нет
        raise SystemExit("Google выдал не тот вид доступа: нужен клиент OAuth вида «Web application» или «Desktop app»")
    return credentials


class GoogleAccess:
    """Доступ одного пользователя к одному серверу: вход хранится в связке ключей под именем `secret`."""

    def __init__(
        self, server: str, login: GoogleLogin, secret: str, secrets: SecretStore, timeout: float = 30, browser: Browser = _in_browser,
    ) -> None:
        self._server = server
        self._timeout = timeout
        self._login = login
        self._secret = secret
        self._secrets = secrets
        self._browser = browser

    def sign_in(self, client_file: str | None = None) -> tuple[str, ...]:
        """Вход в браузере; возвращает выданные права. `client_file` — JSON клиента из Google Cloud: сохраняется в
        связку ключей (имя — `client` в настройках), файл после этого можно удалить."""
        if client_file is not None:
            self._secrets.set(self._login.client, _client_from(client_file))
        flow = InstalledAppFlow.from_client_config(json.loads(self._client()), scopes=list(self._login.scopes))
        with _partial_rights():
            credentials = self._browser(flow, self._login.port)
        granted = tuple(credentials.granted_scopes or credentials.scopes or ())
        self._secrets.set(self._secret, _with_scopes(credentials, granted))
        return granted

    def token(self) -> str:
        """Действующий ключ доступа для заголовка `Authorization`; истёк — продлить и сохранить."""
        credentials = self._stored()
        if not credentials.valid:
            self._refresh(credentials)
        return str(credentials.token)

    def _stored(self) -> Credentials:
        saved = self._read(self._secret)
        if not saved:
            raise McpUnavailable(f"нет входа в «{self._server}»: `mcp-client login {self._server}`")
        return Credentials.from_authorized_user_info(json.loads(saved))   # права — выданные при входе, они в записи

    def _refresh(self, credentials: Credentials) -> None:
        try:
            credentials.refresh(_Timed(self._timeout))
        except RefreshError as error:      # вход отозван, клиент удалён, права сменились
            raise McpUnavailable(f"Google не продлил вход в «{self._server}» ({error}): войди заново — `mcp-client login {self._server}`") from error
        self._secrets.set(self._secret, credentials.to_json())

    def _client(self) -> str:
        client = self._read(self._login.client)
        if not client:
            raise SystemExit(f"{self._server}: нет клиента Google — `mcp-client login {self._server} --client-file <client_secret.json>`")
        return client

    def _read(self, name: str) -> str | None:
        try:
            return self._secrets.get(name)
        except SecretError as error:
            raise McpUnavailable(f"связка ключей не прочитана ({name}): {error}") from error


def _with_scopes(credentials: Credentials, granted: tuple[str, ...]) -> str:
    """Запись входа с выданными правами, а не запрошенными: продление с невыданным правом Google отклоняет, и частичное
    согласие превращалось бы во «войди заново» через час (повтор ревью Codex 01.12, №4)."""
    record = json.loads(credentials.to_json())
    record["scopes"] = list(granted)
    return json.dumps(record)


def _client_from(path: str) -> str:
    """Файл клиента, скачанный из Google Cloud (`{"web": …}` или `{"installed": …}`): проверить и вернуть текстом."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SystemExit(f"файл клиента не прочитан: {error}") from error
    if not isinstance(data, dict) or not ({"web", "installed"} & set(data)):
        raise SystemExit("это не файл клиента OAuth из Google Cloud: в нём нет раздела `web` или `installed`")
    return json.dumps(data)
