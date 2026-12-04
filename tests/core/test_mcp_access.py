"""Открытый доступ MCP из кода проекта: те же Google-ключи и изоляция, что у модуля."""

import datetime as dt
import json
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from jericho.core import GoogleLogin, McpAccess, McpRemoteTool, McpReply, McpServer, McpUnavailable, MemorySecretStore
from jericho.core.mcp import access as access_module
from jericho.core.mcp import google as google_module
from jericho.core.mcp.connection import DryConnection
from jericho.core.testing import fake_core
from jericho.modules.mcp_client.module import McpClientModule
from jericho.modules.mcp_client.settings import McpClientSettings

READ = "https://www.googleapis.com/auth/spreadsheets.readonly"
SERVER = McpServer(url="https://sheetsmcp.googleapis.com/mcp/v1self", token="sheets", google=GoogleLogin(scopes=(READ,)))


def credentials(token: str = "valid", expired: bool = False) -> Credentials:
    expiry = dt.datetime.now(dt.UTC).replace(tzinfo=None) + dt.timedelta(hours=-1 if expired else 1)
    return Credentials(token, refresh_token="refresh", token_uri="https://oauth2.googleapis.com/token",
                       client_id="client", client_secret="client-secret", scopes=[READ], expiry=expiry)


class TokenConnection:
    def __init__(self, token: Callable[[], str | None]) -> None:
        self._token = token
        self.tokens: list[str | None] = []

    def tools(self) -> Sequence[McpRemoteTool]:
        self.tokens.append(self._token())
        return ()

    def call(self, tool: str, arguments: Mapping[str, object]) -> McpReply:
        self.tokens.append(self._token())
        return McpReply(False, '{"values": []}')


@pytest.fixture
def connections(monkeypatch: pytest.MonkeyPatch) -> list[TokenConnection]:
    made: list[TokenConnection] = []

    def build(server: McpServer, token: Callable[[], str | None], *, dry_run: bool = False) -> TokenConnection:
        assert not dry_run
        made.append(TokenConnection(token))
        return made[-1]

    monkeypatch.setattr(access_module, "mcp_connection", build)
    return made


def test_core_import_loads_neither_google_nor_optional_mcp_modules() -> None:
    code = "import sys, jericho.core; print(any(n.startswith(('google.auth', 'google.oauth2', 'google_auth_oauthlib', 'mcp', 'jericho.modules.')) for n in sys.modules))"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", check=True)
    assert result.stdout.strip() == "False"


def test_google_connection_reads_the_current_user_token_each_time(connections: list[TokenConnection]) -> None:
    secrets = MemorySecretStore()
    secrets.set("sheets:alice", credentials("alice-first").to_json())
    secrets.set("sheets:bob", credentials("bob").to_json())
    alice = McpAccess("sheets", SERVER, secrets, user="alice").connection()
    bob = McpAccess("sheets", SERVER, secrets, user="bob").connection()
    alice.call("get_values", {})
    secrets.set("sheets:alice", credentials("alice-next").to_json())
    alice.call("get_values", {})
    bob.call("get_values", {})
    assert connections[0].tokens == ["alice-first", "alice-next"]
    assert connections[1].tokens == ["bob"]


def test_no_fallback_to_shared_or_other_user_login(connections: list[TokenConnection]) -> None:
    secrets = MemorySecretStore()
    secrets.set("sheets", credentials("shared").to_json())
    secrets.set("sheets:alice", credentials("alice").to_json())
    connection = McpAccess("sheets", SERVER, secrets, user="bob").connection()
    assert connections[0].tokens == []  # сборка не читает ключи
    with pytest.raises(McpUnavailable, match="mcp-client login sheets"):
        connection.call("get_values", {})


def test_refresh_is_saved_only_for_the_current_user(connections: list[TokenConnection], monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = MemorySecretStore()
    secrets.set("sheets:alice", credentials("old", expired=True).to_json())
    secrets.set("sheets:bob", credentials("bob").to_json())
    before = secrets.get("sheets:bob")

    def refresh(self: Credentials, request: object) -> None:
        self.token, self.expiry = "new", credentials().expiry

    monkeypatch.setattr(Credentials, "refresh", refresh)
    McpAccess("sheets", SERVER, secrets, user="alice").connection().call("get_values", {})
    assert connections[0].tokens == ["new"]
    assert json.loads(secrets.get("sheets:alice") or "")["token"] == "new"
    assert secrets.get("sheets:bob") == before


def test_revoked_access_never_opens_browser(connections: list[TokenConnection], monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = MemorySecretStore()
    secrets.set("sheets", credentials(expired=True).to_json())

    def refused(self: Credentials, request: object) -> None:
        raise RefreshError("invalid_grant")

    def no_browser(*args: object, **kwargs: object) -> None:
        pytest.fail("Вызов инструмента не должен начинать вход")

    monkeypatch.setattr(Credentials, "refresh", refused)
    monkeypatch.setattr(google_module.GoogleAccess, "sign_in", no_browser)
    with pytest.raises(McpUnavailable, match="войди заново"):
        McpAccess("sheets", SERVER, secrets).connection().call("get_values", {})


def test_explicit_sign_in_preserves_the_user_secret_and_granted_scopes(monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = MemorySecretStore()
    secrets.set("google_oauth_client", json.dumps({"installed": {
        "client_id": "client", "client_secret": "client-secret", "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token", "redirect_uris": ["http://localhost"],
    }}))
    calls: list[dict[str, object]] = []

    def browser(self: InstalledAppFlow, **kwargs: object) -> Credentials:
        calls.append(kwargs)
        assert self.oauth2session.scope == [READ]
        return credentials("signed")

    monkeypatch.setattr(InstalledAppFlow, "run_local_server", browser)
    assert McpAccess("sheets", SERVER, secrets, user="alice").sign_in() == (READ,)
    assert calls == [{"port": 8765, "access_type": "offline", "prompt": "consent", "timeout_seconds": 300}]
    assert json.loads(secrets.get("sheets:alice") or "")["token"] == "signed"
    assert secrets.get("sheets") is None


def test_dry_run_needs_no_sdk_google_or_secret_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "jericho.core.mcp.google", None)
    monkeypatch.setitem(sys.modules, "jericho.core.mcp.sdk", None)

    class NoSecrets(MemorySecretStore):
        def get(self, name: str) -> str | None:
            pytest.fail("вхолостую секреты не читаются")

        def set(self, name: str, value: str) -> None:
            pytest.fail("вхолостую секреты не записываются")

    access = McpAccess("sheets", SERVER, NoSecrets(), dry_run=True)
    connection = access.connection()
    assert isinstance(connection, DryConnection)
    assert "не вызван" in connection.call("get_values", {}).text
    with pytest.raises(McpUnavailable, match="вхолостую"):
        access.sign_in("client.json")


def test_without_google_extra_the_error_says_what_to_install(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "jericho.core.mcp.google", None)
    with pytest.raises(McpUnavailable, match=r"jericho-ai\[mcp-google\]"):
        McpAccess("sheets", SERVER, MemorySecretStore()).sign_in()


def test_constant_tokens_keep_user_isolation_and_localhost_without_auth(connections: list[TokenConnection]) -> None:
    secrets = MemorySecretStore()
    secrets.set("desk", "shared")
    secrets.set("desk:alice", "alice")
    server = McpServer(url="https://example.org/mcp", token="desk")
    McpAccess("desk", server, secrets, user="alice").connection().call("find", {})
    with pytest.raises(McpUnavailable, match="mcp-client token desk"):
        McpAccess("desk", server, secrets, user="bob").connection().call("find", {})
    McpAccess("local", McpServer(url="http://127.0.0.1:9/mcp"), secrets).connection().tools()
    assert connections[0].tokens == ["alice"] and connections[2].tokens == [None]
    with pytest.raises(McpUnavailable, match="GoogleLogin"):
        McpAccess("desk", server, secrets).sign_in()


def test_module_and_project_code_share_the_same_access(connections: list[TokenConnection], tmp_path: Path) -> None:
    core = replace(fake_core(tmp_path), secrets=MemorySecretStore(), dry_run=False)
    core.secrets.set("sheets", credentials("shared-by-both").to_json())
    module = McpClientModule()
    module._core = core
    module._settings = McpClientSettings(servers={"sheets": SERVER})
    module.connection("sheets").call("get_values", {})
    McpAccess("sheets", SERVER, core.secrets).connection().call("get_values", {})
    assert [connection.tokens for connection in connections] == [["shared-by-both"], ["shared-by-both"]]
