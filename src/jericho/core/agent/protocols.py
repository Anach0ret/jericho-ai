"""Разговор с моделью: то, что каркасу нужно от бэкенда."""

from __future__ import annotations

from typing import Protocol

from jericho.core.agent.entities import BackendAnswer, SwitchReason


class AgentBackendError(Exception):
    """Модель недоступна, не уложилась во время или ответила ошибкой."""


class ModelTimeout(AgentBackendError):
    """Поручение не уложилось в срок фразы (`agent.timeout`): модель и ручки работали дольше. Что успело
    выполниться, видно в журнале; запасному бэкенду такое поручение не передаётся — часть его уже сделана."""


class ModelUnavailable(AgentBackendError):
    """Модель не дала ответа: исчерпан лимит, перегружена, нет связи или молчит дольше своей доли срока. Другой
    бэкенд может справиться — если в настройках есть запасной (`agent.fallback_backends`), поручение уходит ему.
    `reason` — почему (с 0.83.0): его увидит пользователь в строке о запасной модели."""

    def __init__(self, message: str, reason: SwitchReason = SwitchReason.UNAVAILABLE, seconds: float = 0.0) -> None:
        super().__init__(message)
        self.reason = reason
        self.seconds = seconds


class AgentBackend(Protocol):
    """Модель с подключёнными инструментами. Сама ведёт цикл «вызов → результат → следующий ход»."""

    def ask(self, system_prompt: str, phrase: str) -> BackendAnswer: ...
