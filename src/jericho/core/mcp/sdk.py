"""Соединение с MCP-сервером через SDK `mcp`: каталог и вызов инструмента. Импортируется только из `mcp_connection`.

Ручки Jericho синхронные, а сервер ручек вызывает их изнутри своего цикла событий, поэтому клиент работает в своём
потоке со своим циклом. Соединение — на вызов: нечего переносить между пользователями и нечего чинить после обрыва.
Срок вызова диспетчера прерывает ожидание и отменяет работу потока: вызов, ещё не отправленный, уже не уйдёт.
"""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from typing import Any

import anyio
import anyio.to_thread
import httpx2
from mcp import Client, types
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp_types import CONNECTION_CLOSED, INTERNAL_ERROR, MISSING_REQUIRED_CLIENT_CAPABILITY, REQUEST_TIMEOUT

from jericho.core.mcp.connection import McpOutcomeUnknown, McpRejected, McpRemoteTool, McpReply, McpUnavailable

_REFUSED = frozenset({401, 403})
# Коды, по которым не понять, выполнил ли сервер вызов: обрыв, срок, сбой сервера (и заглушка SDK вместо 5xx). Остальные
# ошибки JSON-RPC — ответ сервера на сам запрос: вызов не выполнен.
_NO_VERDICT = frozenset({CONNECTION_CLOSED, REQUEST_TIMEOUT, INTERNAL_ERROR})
# Что делать после отказа с таким кодом — к тексту сервера.
_HINTS = {
    MISSING_REQUIRED_CLIENT_CAPABILITY: "сервер требует подтверждения на своей стороне, а Jericho его пока не показывает — "
                                        "сделай это в самом сервисе",
}
_SAID_CHARS = 500

Connect = Callable[[], AbstractAsyncContextManager[Client]]


def http_client(url: str, token: Callable[[], str | None]) -> Connect:
    """Клиент SDK по HTTP Streamable. Токен берётся при соединении и уходит заголовком `Authorization`: в настройках,
    журнале и у модели его нет. `token` может ходить в сеть (продление входа Google) — поэтому в отдельном потоке:
    срок соединения его прерывает, а не ждёт (ревью Codex 01.12, №3)."""

    @asynccontextmanager
    async def connect() -> AsyncIterator[Client]:
        secret = await anyio.to_thread.run_sync(token, abandon_on_cancel=True)
        refusals: list[tuple[int, str]] = []

        async def note(response: httpx2.Response) -> None:
            """SDK превращает ответ 4xx в безликое «Server returned an error response» и выбрасывает тело, а в нём сервер
            говорит, что делать (Google: «Calendar MCP API … disabled. Enable it by visiting …», 06.12.2026) — помним сами."""
            if response.request.method == "POST" and 400 <= response.status_code < 500:     # GET — фоновый поток, 405 там норма
                refusals.append((response.status_code, await _said(response)))

        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        async with httpx2.AsyncClient(headers=headers, event_hooks={"response": [note]}) as http, AsyncExitStack() as stack:
            try:
                client = await stack.enter_async_context(Client(streamable_http_client(url, http_client=http)))
            except Exception as error:
                if refused := [item for item in refusals if item[0] in _REFUSED]:
                    status, said = refused[0]
                    raise McpUnavailable(f"сервер отказал в доступе ({status}): {said or 'проверь токен — `mcp-client token`'}") from error
                raise
            try:
                yield client
            except MCPError as error:
                if refusals and error.code not in (CONNECTION_CLOSED, REQUEST_TIMEOUT):     # обрыв и срок — исход неизвестен
                    status, said = refusals[-1]
                    raise McpRejected(f"сервер отказал ({status}): {said or error.message}") from error
                raise

    return connect


class SdkConnection:
    def __init__(self, connect: Connect, timeout: float) -> None:
        self._connect = connect
        self._timeout = timeout

    def tools(self) -> Sequence[McpRemoteTool]:
        return _in_own_loop(lambda cancelled: self._list())

    def call(self, tool: str, arguments: Mapping[str, object]) -> McpReply:
        return _in_own_loop(lambda cancelled: self._call(tool, dict(arguments), cancelled))

    async def _list(self) -> Sequence[McpRemoteTool]:
        """Каталог только читается: любой сбой — `McpUnavailable`, повторить безопасно."""
        try:
            with anyio.fail_after(self._timeout):
                async with self._connect() as client:
                    return await _all_tools(client)
        except Exception as error:      # граница SDK
            raise _classified(error, sent=False) from error

    async def _call(self, tool: str, arguments: dict[str, Any], cancelled: threading.Event) -> McpReply:
        """Исход — по тому, ушёл ли вызов: до отправки — `McpUnavailable`, после и без ответа — `McpOutcomeUnknown`.
        Ответ уже получен — ошибка при закрытии соединения его не отменяет."""
        sent, result = False, None
        try:
            with anyio.fail_after(self._timeout):
                async with self._connect() as client:
                    if cancelled.is_set():
                        raise McpUnavailable("срок вызова вышел до отправки — ничего не сделано")
                    sent = True
                    result = await client.call_tool(tool, arguments)
        except Exception as error:      # граница SDK
            if result is None:
                raise _classified(error, sent) from error
        assert result is not None
        return McpReply(result.is_error, _text(result.content, result.structured_content))


async def _all_tools(client: Client) -> list[McpRemoteTool]:
    found: list[McpRemoteTool] = []
    cursor: str | None = None
    while True:
        page = await client.list_tools(cursor=cursor)
        found += [McpRemoteTool(tool.name, tool.description or "", tool.input_schema) for tool in page.tools]
        if not (cursor := page.next_cursor):
            return found


def _classified(error: Exception, sent: bool) -> Exception:
    """Ошибка SDK — в один из трёх исходов: не дошло, отказ сервера, неизвестно. anyio складывает ошибки задач в группу:
    смотрим на первую настоящую. Ошибка JSON-RPC — ответ сервера, вызов не выполнен, даже если запрос ушёл (06.12.2026:
    отказ Google −32021 «нужно подтверждение» выглядел как «неизвестно, сделано ли — не повторяй»)."""
    leaf = _leaf(error)
    if isinstance(leaf, McpUnavailable | McpOutcomeUnknown):
        return leaf
    if isinstance(leaf, MCPError) and leaf.code not in _NO_VERDICT:
        hint = _HINTS.get(leaf.code)
        return McpRejected(f"сервер отказал ({leaf.code}): {leaf.message}" + (f" — {hint}" if hint else ""))
    if sent:
        return McpOutcomeUnknown("timeout" if isinstance(leaf, TimeoutError) else type(leaf).__name__)
    if isinstance(leaf, TimeoutError):
        return McpUnavailable("сервер не ответил вовремя — вызов не отправлен")
    return McpUnavailable(f"сервер не ответил как MCP ({type(leaf).__name__}): проверь адрес и что сервер запущен")


async def _said(response: httpx2.Response) -> str:
    """Что сервер сказал в теле отказа: сообщение ошибки JSON-RPC или текст результата с ошибкой (так отвечает Google на
    403). Тело читается только у JSON: поток событий (SSE) читать здесь нельзя — его разбирает SDK."""
    if not response.headers.get("content-type", "").lower().startswith("application/json"):
        return ""
    try:
        data = json.loads(await response.aread())
    except (httpx2.HTTPError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    error, result = data.get("error"), data.get("result")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"][:_SAID_CHARS]
    content = result.get("content") if isinstance(result, dict) else None
    texts = [part["text"] for part in content if isinstance(part, dict) and isinstance(part.get("text"), str)] if isinstance(content, list) else []
    return " ".join(texts)[:_SAID_CHARS]


def _leaf(error: BaseException) -> BaseException:
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    return error


def _text(content: Sequence[Any], structured: object) -> str:
    """Ответ как текст: картинки и ресурсы — описанием; модели они в первом этапе не нужны (план 120)."""
    parts = [_part(item) for item in content]
    if not parts and structured is not None:
        parts = [repr(structured)]
    return "\n".join(parts)


def _part(item: Any) -> str:
    if isinstance(item, types.TextContent):
        return item.text
    if isinstance(item, types.EmbeddedResource) and isinstance(item.resource, types.TextResourceContents):
        return item.resource.text
    if isinstance(item, types.ResourceLink):
        return f"[ссылка: {item.uri}]"
    return f"[{getattr(item, 'type', 'данные')}: не текст, не показано]"


def _in_own_loop[T](work: Callable[[threading.Event], Awaitable[T]]) -> T:
    """Выполнить в отдельном потоке со своим циклом. Срок ручки (сигнал главному потоку) прерывает ожидание; тогда
    ставится флаг отмены: работа потока отменяется, а вызов, который ещё не ушёл, не уходит (ревью Codex 25.11, №2)."""
    cancelled = threading.Event()
    box: dict[str, Any] = {}

    async def guarded() -> T:
        """Ошибку работы ловим внутри группы задач: иначе anyio завернёт её в ExceptionGroup и исход потеряется."""
        done: list[T] = []
        failed: list[Exception] = []
        async with anyio.create_task_group() as group:
            group.start_soon(_cancel_when, cancelled, group.cancel_scope)
            try:
                done.append(await work(cancelled))
            except Exception as error:
                failed.append(error)
            finally:
                cancelled.set()         # отпустить наблюдателя: работа кончилась так или иначе
        if failed:
            raise failed[0]
        if not done:
            raise McpOutcomeUnknown("отменено по сроку вызова")
        return done[0]

    def target() -> None:
        try:
            box["value"] = anyio.run(guarded)
        except BaseException as error:      # передаётся вызывающему как есть
            box["error"] = error

    thread = threading.Thread(target=target, name="mcp-client", daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            # Короткими ожиданиями: на Windows срок ручки (`interrupt_main`) не прерывает долгий `join` — вызов висел до
            # ответа сервера и уходил после срока (CI Windows 04.12.2026, 0.79.0).
            thread.join(0.05)
    except BaseException:
        cancelled.set()
        raise
    if "error" in box:
        raise box["error"]
    return box["value"]


async def _cancel_when(cancelled: threading.Event, scope: anyio.CancelScope) -> None:
    await anyio.to_thread.run_sync(cancelled.wait, abandon_on_cancel=True)
    scope.cancel()
