"""Отдельный вопрос модели по схеме: без разговора ассистента и без его ручек."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from typing import Protocol

from pydantic import PydanticUserError, TypeAdapter

from jericho.core.agent.entities import BackendAnswer
from jericho.core.agent.protocols import AgentBackend, ModelTimeout, ModelUnavailable
from jericho.core.models.errors import ModelCallError
from jericho.core.models.journal import ModelCallJournal
from jericho.core.services.phrase_deadline import PhraseDeadline


class ModelBackendFactory(Protocol):
    """Сборка отдельного бэкенда без инструментов — зависимость, которую выдаёт composition root."""

    def create(
        self, schema: Mapping[str, object], check: Callable[[Mapping[str, object]], object],
        model: str | None, deadline: PhraseDeadline, journal: ModelCallJournal,
    ) -> AgentBackend: ...


class _AnswerForm[T]:
    def __init__(self, result_type: type[T]) -> None:
        try:
            self._adapter = TypeAdapter(result_type)
            self.schema = self._adapter.json_schema()
        except (PydanticUserError, TypeError, ValueError):
            raise ValueError("result_type must have a JSON schema — use a dataclass or a Pydantic model") from None
        if self.schema.get("type") != "object" and "$ref" not in self.schema:
            raise ValueError("result_type must describe a JSON object — use a dataclass or a Pydantic model")

    def parse(self, value: Mapping[str, object]) -> T:
        try:
            # JSON-граница допускает создание dataclass, strict=True не превращает строку "1" в число.
            return self._adapter.validate_json(json.dumps(dict(value), allow_nan=False), strict=True)
        except (TypeError, ValueError):
            # Текст ValidationError содержит исходные данные. Его не получает ни журнал, ни повтор модели.
            raise ValueError("model answer does not match the requested schema") from None

    def answer(self, answer: BackendAnswer) -> T:
        if answer.structured is None:
            raise ModelCallError("invalid_answer", "model returned no structured answer — check the instruction and result schema")
        try:
            return self.parse(answer.structured)
        except ValueError:
            raise ModelCallError("invalid_answer", "model answer does not match the requested schema — check the instruction and result schema") from None


class ModelAccess:
    """`ask(Result, instruction=…, text=…)` → проверенный Result. Каждый вопрос независим.

    `model` — имя из `agent.models`; None — выбранная модель ассистента. Срок не выходит за общий срок
    фразы и настроенный предел. Нет подключённого бэкенда — явная ошибка, а не неявный сетевой вызов в тесте.
    """

    def __init__(
        self, factory: ModelBackendFactory | None = None, *, timeout: float = 30,
        deadline: PhraseDeadline | None = None,
    ) -> None:
        self._timeout = self._seconds(timeout)
        self._factory = factory
        self._parent = deadline or PhraseDeadline()

    def ask[T](
        self, result_type: type[T], *, instruction: str, text: str,
        model: str | None = None, timeout: float | None = None,
    ) -> T:
        seconds = self._timeout if timeout is None else min(self._timeout, self._seconds(timeout))
        form = _AnswerForm(result_type)
        deadline = PhraseDeadline.from_environment(self._parent.environment(), seconds)
        deadline.start()
        with ModelCallJournal() as journal:
            if self._factory is None:
                raise ModelCallError("not_configured", "model access is not configured — use CoreServices from the assembled project")
            if deadline.passed():
                raise ModelCallError("timeout", "model call deadline has passed — no request was started")
            answer = self._request(form, instruction, text, model, deadline, journal)
            journal.used(answer.meta)
            if deadline.passed():
                raise ModelCallError("timeout", "model answered after the deadline — its answer was discarded")
            return form.answer(answer)

    def _request[T](
        self, form: _AnswerForm[T], instruction: str, text: str, model: str | None,
        deadline: PhraseDeadline, journal: ModelCallJournal,
    ) -> BackendAnswer:
        assert self._factory is not None     # проверено до _request; ручной CoreServices не вызывает модель
        try:
            backend = self._factory.create(form.schema, form.parse, model, deadline, journal)
            return backend.ask(instruction, text)
        except ModelCallError:
            raise
        except Exception as error:
            # В ошибках SDK и CLI могут быть запрос, ответ и ключ; наружу они не выходят.
            journal.failed(error)
            if isinstance(error, (ModelTimeout, TimeoutError)) or deadline.passed():
                raise ModelCallError("timeout", "model did not answer before the deadline — shorten the request") from None
            if isinstance(error, ModelUnavailable):
                raise ModelCallError("unavailable", "model is unavailable or its quota is exhausted — try later or choose another configured profile") from None
            raise ModelCallError("backend_failed", "model call failed — check the configured backend and its credentials") from None

    @staticmethod
    def _seconds(value: float) -> float:
        if not math.isfinite(value) or value <= 0:
            raise ValueError("model timeout must be a finite positive number of seconds")
        return value
