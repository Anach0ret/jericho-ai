"""Описание MCP-сервера: адрес, имя секрета, сроки и какие инструменты разрешены (для ручек модели — с риском)."""

from __future__ import annotations

from typing import Self
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from jericho.core.conf.settings import SettingsSection
from jericho.core.tools.risk import Risk

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class McpToolRule(SettingsSection):
    """Разрешение одного инструмента сервера. Риск ставит проект, а не сервер: подсказки сервера — не право."""

    risk: Risk = Risk.EFFECT        # не назван — самый строгий: «да» перед каждым вызовом


class GoogleLogin(SettingsSection):
    """Вход через Google вместо постоянного токена (задача 129): `mcp-client login <сервер>`. Ключи входа — в связке
    ключей под именем `token` сервера, клиент Google Cloud — под именем `client`; в этом файле секретов нет."""

    client: str = "google_oauth_client"     # имя секрета с JSON клиента OAuth (один клиент на все серверы Google)
    scopes: tuple[str, ...] = Field(min_length=1)    # только эти права: меньше прав — меньше вреда при ошибке модели
    port: int = Field(default=8765, ge=1024, le=65535)   # ответ входа — `http://localhost:<port>/`; адрес — в клиенте

    @field_validator("scopes")
    @classmethod
    def _google_scopes(cls, scopes: tuple[str, ...]) -> tuple[str, ...]:
        wrong = [scope for scope in scopes if not scope.startswith("https://www.googleapis.com/auth/")]
        if wrong:
            raise ValueError(f"mcp_client google.scopes: a scope is a full URL https://www.googleapis.com/auth/…: {', '.join(wrong)}")
        return scopes


class McpServer(SettingsSection):
    """Удалённый сервер по HTTP Streamable. Токен или вход через Google — в связке ключей под именем `token`, не в этом
    файле."""

    url: str
    token: str = ""                                    # имя секрета; пусто — без авторизации (только localhost)
    timeout: float = Field(default=30, gt=0, le=300)   # секунд на соединение и вызов вместе
    chars: int = Field(default=8000, ge=500, le=50_000)   # сколько текста ответа отдать модели
    tools: dict[str, McpToolRule] = Field(default_factory=dict)   # белый список: не названный модели не виден
    # Сервер с личными данными (почта, календарь, Диск): его ручки — `Tool.private`. Ответ и параметры в журнал не
    # пишутся, вызывает их только бэкенд из `agent.private_backends`, вынос наружу после них — только с «да».
    private: bool = False
    google: GoogleLogin | None = None      # вход через Google; нет — постоянный токен (`mcp-client token`)

    @field_validator("url")
    @classmethod
    def _url(cls, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS):
            return url
        raise ValueError("mcp_client: url must be https:// (plain http — only for localhost): the token travels in a header")

    @model_validator(mode="after")
    def _token_off_localhost(self) -> Self:
        if not self.token and urlsplit(self.url).hostname not in _LOCAL_HOSTS:
            raise ValueError("mcp_client: a remote server needs `token` — the name of its secret (`<project> secret set <name>`)")
        return self

    def secret(self, user: str) -> str:
        """Имя секрета для этого пользователя: у каждого свой токен, на чужой или общий не откатываемся."""
        return f"{self.token}:{user}" if user else self.token
