"""Одно безопасное событие на вопрос модели: только явно разрешённые служебные сведения."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping
from types import TracebackType
from typing import ClassVar, Self

from jericho.core.models.errors import ModelCallError

logger = logging.getLogger(__name__)


class ModelCallJournal:
    """Живёт один вызов. Не хранит запрос, ответ или исходное исключение."""

    CODES: ClassVar[frozenset[str]] = frozenset({
        "done", "not_configured", "unknown_model", "timeout", "unavailable", "backend_failed", "invalid_answer", "interrupted",
    })
    COUNTERS: ClassVar[tuple[str, ...]] = ("input_tokens", "output_tokens", "cached_tokens", "num_turns")

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._started = clock()
        self._data: dict[str, object] = {}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        code = self._code(error)
        if error is not None and "error_type" not in self._data:
            self.failed(error)
        data = {**self._data, "code": code if code in self.CODES else "backend_failed",
                "duration_ms": max(0, round((self._clock() - self._started) * 1000))}
        logger.log(logging.INFO if error is None else logging.WARNING, "model_call", extra={"data": data})

    @staticmethod
    def _code(error: BaseException | None) -> str:
        if error is None:
            return "done"
        if isinstance(error, ModelCallError):
            return error.code
        return "backend_failed" if isinstance(error, Exception) else "interrupted"

    def selected(self, backend: str, profile: str = "") -> None:
        """Только идентификаторы из настроек, после проверки имени профиля. Не строка model из запроса."""
        self._data.update(backend=backend, profile=profile)

    def used(self, meta: Mapping[str, object]) -> None:
        for key in self.COUNTERS:
            value = meta.get(key)
            if type(value) is int and 0 <= value < 2**63:
                self._data[key] = value
        cost = meta.get("total_cost_usd")
        if (type(cost) is int or type(cost) is float) and 0 <= cost < 2**63 and math.isfinite(cost):
            self._data["total_cost_usd"] = cost

    def failed(self, error: BaseException) -> None:
        self._data["error_type"] = type(error).__name__
        # SDK спрятан бэкендом в __cause__. Из цепочки берём только классы и числовой статус — не сообщения,
        # args, response, request или ctx. Ограничение обхода держит и случай циклической цепочки исключений.
        cause = error
        for _ in range(8):
            status = vars(cause).get("status_code")
            if type(status) is int and 100 <= status <= 599 and "status_code" not in self._data:
                self._data["status_code"] = status
            if cause.__cause__ is None:
                break
            cause = cause.__cause__
            self._data["cause_type"] = type(cause).__name__
