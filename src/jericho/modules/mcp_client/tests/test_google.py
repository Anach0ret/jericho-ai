"""Вход через Google на подменах: браузера, сети Google и настоящей связки ключей нет (задача 129)."""

import argparse
import datetime as dt
import json
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import requests
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from pydantic import ValidationError
from requests_oauthlib import OAuth2Session

from jericho.core.mcp.access import McpAccess
from jericho.core.mcp.connection import McpUnavailable
from jericho.core.mcp.google import GoogleAccess
from jericho.core.mcp.sdk import SdkConnection, http_client
from jericho.core.services.secrets import MemorySecretStore
from jericho.core.testing.fakes import fake_core
from jericho.modules.mcp_client.command import McpCommand
from jericho.modules.mcp_client.settings import GoogleLogin, McpServer

READ = "https://www.googleapis.com/auth/calendar.events.readonly"
CLIENT = {"installed": {"client_id": "id-1", "client_secret": "s-1", "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token", "redirect_uris": ["http://localhost"]}}
LOGIN = GoogleLogin(scopes=(READ,))


def credentials(token: str = "a1", expires_in: dt.timedelta = dt.timedelta(hours=1)) -> Credentials:
    return Credentials(token, refresh_token="r1", token_uri="https://oauth2.googleapis.com/token", client_id="id-1",
                       client_secret="s-1", scopes=[READ], expiry=dt.datetime.now(dt.UTC).replace(tzinfo=None) + expires_in)


class Browser:
    """Подмена входа в браузере: запоминает, с чем звали, и «выдаёт» заданный доступ."""

    def __init__(self, given: Credentials) -> None:
        self.given = given
        self.flows: list[tuple[InstalledAppFlow, int]] = []

    def __call__(self, flow: InstalledAppFlow, port: int) -> Credentials:
        self.flows.append((flow, port))
        return self.given


def access(secrets: MemorySecretStore, browser: Browser | None = None) -> GoogleAccess:
    return GoogleAccess("calendar", LOGIN, "google_calendar", secrets, browser=browser or Browser(credentials()))


def client_file(tmp_path: Path, data: object = CLIENT) -> str:
    path = tmp_path / "client_secret.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


class TestSignIn:
    def test_client_file_goes_to_the_keyring_and_the_login_asks_only_named_rights(self, tmp_path: Path) -> None:
        secrets, browser = MemorySecretStore(), Browser(credentials())

        granted = access(secrets, browser).sign_in(client_file(tmp_path))

        assert json.loads(secrets.get("google_oauth_client") or "") == CLIENT
        flow, port = browser.flows[0]
        assert list(flow.oauth2session.scope or ()) == [READ] and port == 8765
        assert json.loads(secrets.get("google_calendar") or "")["refresh_token"] == "r1" and granted == (READ,)

    def test_without_a_client_says_how_to_give_one(self) -> None:
        with pytest.raises(SystemExit, match="--client-file"):
            access(MemorySecretStore()).sign_in()

    def test_a_file_that_is_not_an_oauth_client_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(SystemExit, match="не файл клиента OAuth"):
            access(MemorySecretStore()).sign_in(client_file(tmp_path, {"type": "service_account"}))


class TestPartialRights:
    def test_rights_partly_granted_are_kept_and_named(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Ревью Codex 01.12, №4: настоящий разбор ответа Google (`fetch_token`), а не подмена браузера."""
        write = "https://www.googleapis.com/auth/calendar.events"
        login = GoogleLogin(scopes=(READ, write))

        def answer(self: OAuth2Session, method: str, url: str, **kwargs: Any) -> requests.Response:
            """Google выдал одно право из двух: человек снял галочку с записи."""
            given = requests.Response()
            given.status_code, given.request = 200, requests.Request(method, url).prepare()
            given.headers["content-type"] = "application/json"
            given._content = json.dumps({"access_token": "a1", "refresh_token": "r1", "token_type": "Bearer", "expires_in": 3600, "scope": READ}).encode()
            return given

        monkeypatch.setattr(OAuth2Session, "request", answer)

        def browser(flow: InstalledAppFlow, port: int) -> Credentials:
            flow.redirect_uri = f"http://localhost:{port}/"
            flow.fetch_token(code="code-1")
            return flow.credentials  # type: ignore[return-value]

        secrets = MemorySecretStore()
        granted = GoogleAccess("calendar", login, "google_calendar", secrets, browser=browser).sign_in(client_file(tmp_path))

        assert granted == (READ,) and json.loads(secrets.get("google_calendar") or "")["refresh_token"] == "r1"

        asked: list[list[str]] = []
        monkeypatch.setattr(Credentials, "refresh", lambda self, request: asked.append(list(self.scopes or ())))
        record = json.loads(secrets.get("google_calendar") or "")
        record["expiry"] = "2000-01-01T00:00:00Z"
        secrets.set("google_calendar", json.dumps(record))
        GoogleAccess("calendar", login, "google_calendar", secrets).token()
        assert asked == [[READ]]          # продление — с выданным правом, без снятого (повтор ревью, №4)


class TestToken:
    def test_valid_access_is_used_without_the_network(self) -> None:
        secrets = MemorySecretStore()
        secrets.set("google_calendar", credentials("a1").to_json())

        assert access(secrets).token() == "a1"

    def test_expired_access_is_refreshed_and_saved(self, monkeypatch: pytest.MonkeyPatch) -> None:
        secrets = MemorySecretStore()
        secrets.set("google_calendar", credentials("old", expires_in=dt.timedelta(hours=-1)).to_json())

        def refresh(self: Credentials, request: object) -> None:
            self.token, self.expiry = "fresh", dt.datetime.now(dt.UTC).replace(tzinfo=None) + dt.timedelta(hours=1)

        monkeypatch.setattr(Credentials, "refresh", refresh)

        assert access(secrets).token() == "fresh"
        assert json.loads(secrets.get("google_calendar") or "")["token"] == "fresh"

    def test_no_login_is_unavailable_with_the_command_to_log_in(self) -> None:
        with pytest.raises(McpUnavailable, match="mcp-client login calendar"):
            access(MemorySecretStore()).token()

    def test_revoked_login_is_unavailable_and_never_opens_a_browser(self, monkeypatch: pytest.MonkeyPatch) -> None:
        secrets, browser = MemorySecretStore(), Browser(credentials())
        secrets.set("google_calendar", credentials(expires_in=dt.timedelta(hours=-1)).to_json())

        def refused(self: Credentials, request: object) -> None:
            raise RefreshError("invalid_grant")

        monkeypatch.setattr(Credentials, "refresh", refused)

        with pytest.raises(McpUnavailable, match="войди заново"):
            access(secrets, browser).token()
        assert browser.flows == []


    def test_slow_refresh_does_not_outlive_the_connection_deadline(self) -> None:
        """Ревью Codex 01.12, №3: продление шло в цикле событий и срок соединения его не прерывал."""
        def slow() -> str:
            time.sleep(0.5)
            return "a1"

        started = time.monotonic()
        with pytest.raises(McpUnavailable):
            SdkConnection(http_client("https://calendarmcp.invalid/mcp/v1", slow), 0.05).call("list_events", {})
        assert time.monotonic() - started < 0.4

    def test_call_without_login_is_refused_before_the_network(self) -> None:
        connection = SdkConnection(http_client("https://calendarmcp.invalid/mcp/v1", access(MemorySecretStore()).token), 5)

        with pytest.raises(McpUnavailable, match="mcp-client login calendar"):
            connection.call("list_events", {})


class TestSettings:
    def test_rights_are_named_as_full_google_urls(self) -> None:
        with pytest.raises(ValidationError, match="full URL"):
            GoogleLogin(scopes=("calendar.readonly",))
        with pytest.raises(ValidationError):
            GoogleLogin(scopes=())


class TestLoginCommand:
    def test_dry_run_does_not_open_google_or_claim_that_a_browser_will_open(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        core = replace(fake_core(tmp_path), dry_run=True)
        server = McpServer(url="https://sheetsmcp.googleapis.com/mcp/v1self", token="sheets", google=LOGIN)
        monkeypatch.setitem(sys.modules, "jericho.core.mcp.google", None)
        access = McpAccess("sheets", server, core.secrets, dry_run=True)
        command = McpCommand({"sheets": server}, lambda name: tmp_path, lambda name: access.connection(), core,
                             google=lambda name: access)
        with pytest.raises(SystemExit, match="вхолостую"):
            command.run(argparse.Namespace(action="login", server="sheets", client_file="missing.json"))
        assert "откроется браузер" not in capsys.readouterr().out

    def test_login_is_offered_only_for_google_servers_and_reports_missing_rights(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        servers = {
            "calendar": McpServer(url="https://calendarmcp.googleapis.com/mcp/v1", token="google_calendar", google=LOGIN),
            "desk": McpServer(url="http://127.0.0.1:9/mcp"),
        }
        signed: list[str | None] = []

        class Signing:
            def sign_in(self, client_file: str | None = None) -> tuple[str, ...]:
                signed.append(client_file)
                return ()

        command = McpCommand(servers, lambda name: tmp_path, lambda name: None, fake_core(tmp_path),  # type: ignore[arg-type]
                             google=lambda name: Signing())  # type: ignore[arg-type, return-value]
        parser = argparse.ArgumentParser()
        command.configure(parser)

        command.run(parser.parse_args(["login", "calendar", "--client-file", "c.json"]))

        assert signed == ["c.json"] and f"Google не дал: {READ}" in capsys.readouterr().out
        with pytest.raises(SystemExit):
            parser.parse_args(["login", "desk"])
