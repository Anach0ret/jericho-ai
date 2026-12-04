"""Команда `mcp-client`: закрепить каталог сервера (`sync`), положить его токен в связку ключей (`token`), войти через
Google (`login`)."""

from __future__ import annotations

import argparse
import difflib
import getpass
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from jericho.core.mcp.access import McpAccess
from jericho.core.mcp.connection import McpConnection, McpRemoteTool, McpUnavailable
from jericho.core.mcp.settings import McpServer
from jericho.modules.mcp_client.catalog import Catalog, CatalogError

if TYPE_CHECKING:
    from jericho.core.services.core_services import CoreServices


class McpCommand:
    name = "mcp-client"
    help = "MCP-серверы: sync — показать и закрепить каталог инструментов, token — сохранить токен сервера, login — войти через Google"

    def __init__(
        self, servers: Mapping[str, McpServer], catalog_path: Callable[[str], Path],
        connection: Callable[[str], McpConnection], core: CoreServices, google: Callable[[str], McpAccess] | None = None,
        ask: Callable[[str], str] = getpass.getpass,
    ) -> None:
        self._servers = servers
        self._catalog_path = catalog_path
        self._connection = connection
        self._core = core
        self._google = google
        self._ask = ask

    def configure(self, parser: argparse.ArgumentParser) -> None:
        actions = parser.add_subparsers(dest="action", required=True)
        sync = actions.add_parser("sync", help="получить каталог сервера и показать разницу с закреплённым")
        sync.add_argument("server", choices=sorted(self._servers))
        sync.add_argument("--write", action="store_true", help="закрепить новый каталог")
        token = actions.add_parser("token", help="сохранить токен сервера в связке ключей (ввод скрыт)")
        token.add_argument("server", choices=sorted(self._servers))
        google = sorted(name for name, server in self._servers.items() if server.google is not None)
        if google:
            login = actions.add_parser("login", help="войти через Google в браузере: один раз, дальше доступ продлевается сам")
            login.add_argument("server", choices=google)
            login.add_argument("--client-file", help="JSON клиента OAuth из Google Cloud: сохранить в связку ключей")

    def run(self, args: argparse.Namespace) -> None:
        if args.action == "token":
            self._token(args.server)
        elif args.action == "login":
            self._login(args.server, args.client_file)
        else:
            self._sync(args.server, args.write)

    def _sync(self, server: str, write: bool) -> None:
        path = self._catalog_path(server)
        try:
            fresh = Catalog.of(self._connection(server).tools())
        except McpUnavailable as error:
            raise SystemExit(f"{server}: {error}") from error
        old, broken = self._pinned(path)
        diff = old.diff(fresh)
        allowed = self._servers[server].tools
        for name in sorted(fresh.tools):
            mark = "+" if name in diff.added else "~" if name in diff.changed else " "
            print(f"{mark} {name:<32} {'включён: ' + allowed[name].risk if name in allowed else 'не включён'}")
            if name in diff.added:
                print(_indented(_shown(fresh.tools[name])))
            elif name in diff.changed:
                print(_indented(_changes(old.tools[name], fresh.tools[name])))
        for name in diff.removed:
            print(f"- {name:<32} пропал с сервера")
        if diff.changed:
            print("~ — описание или схема изменились: проверь, что риск в настройках по-прежнему верный")
        if diff.empty and not broken:
            print("каталог не изменился")
        elif write:
            fresh.save(path)
            print(f"закреплено: {path}")
        else:
            print("ничего не записано: прочти описания выше и, если согласен, повтори с --write")

    @staticmethod
    def _pinned(path: Path) -> tuple[Catalog, bool]:
        """Закреплённый каталог и признак «файл повреждён». Повреждённый — не тупик: сравнить не с чем, но `--write`
        запишет новый, даже когда сервер вернул пустой список (ревью Codex 25.11, №7 и повтор)."""
        try:
            return Catalog.load(path), False
        except CatalogError as error:
            print(f"старый каталог не читается, сравнить не с чем: {error}")
            return Catalog({}), True

    def _token(self, server: str) -> None:
        settings = self._servers[server]
        if not settings.token:
            raise SystemExit(f"{server}: у сервера нет `token` в настройках — сначала назови секрет там")
        self._core.secrets.set(settings.secret(self._core.user), self._ask(f"токен сервера «{server}»: "))
        print("сохранено в связке ключей")


    def _login(self, server: str, client_file: str | None) -> None:
        assert self._google is not None
        login = self._servers[server].google
        assert login is not None
        if not self._core.dry_run:
            print(f"откроется браузер: войди в Google и разреши {len(login.scopes)} прав; ответ придёт на http://localhost:{login.port}/")
        try:
            granted = self._google(server).sign_in(client_file)
        except McpUnavailable as error:
            raise SystemExit(f"{server}: {error}") from error
        missing = sorted(set(login.scopes) - set(granted))
        print("вход сохранён в связке ключей" + (f"; Google не дал: {', '.join(missing)}" if missing else ""))


def _shown(tool: McpRemoteTool) -> str:
    """Что модель прочитает об инструменте: описание и схема — их и нужно оценить человеку до `--write`."""
    return "\n".join([f"описание: {tool.description or '(нет)'}", "схема:", json.dumps(tool.schema, ensure_ascii=False, indent=2)])


def _changes(before: McpRemoteTool, after: McpRemoteTool) -> str:
    return "\n".join(difflib.unified_diff(_shown(before).splitlines(), _shown(after).splitlines(), "было", "стало", lineterm=""))


def _indented(text: str) -> str:
    return "\n".join(f"    {line}" for line in text.splitlines())

