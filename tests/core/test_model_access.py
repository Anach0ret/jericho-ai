"""Публичный вопрос модели: типы, безопасные ошибки и общий срок без сетевых вызовов."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field

from jericho.core import ModelAccess, ModelCallError
from jericho.core.agent.entities import BackendAnswer
from jericho.core.agent.protocols import AgentBackendError, ModelTimeout, ModelUnavailable
from jericho.core.models.journal import ModelCallJournal
from jericho.core.services.phrase_deadline import PhraseDeadline


@dataclass(frozen=True)
class Route:
    department: Literal["sales", "support"]
    confidence: float


class CheckedRoute(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department: Literal["sales", "support"]
    confidence: float = Field(ge=0, le=1)


class Factory:
    def __init__(
        self, answer: Mapping[str, object] | None = None, error: Exception | None = None,
        meta: Mapping[str, object] | None = None,
    ) -> None:
        self.answer = answer
        self.error = error
        self.meta = meta or {}
        self.requests: list[tuple[str, str]] = []
        self.deadlines: list[PhraseDeadline] = []
        self.schema: Mapping[str, object] = {}
        self.check: Callable[[Mapping[str, object]], object] = lambda value: None

    def create(
        self, schema: Mapping[str, object], check: Callable[[Mapping[str, object]], object],
        model: str | None, deadline: PhraseDeadline, journal: ModelCallJournal,
    ) -> Factory:
        self.schema, self.check = schema, check
        journal.selected("fake")
        self.deadlines.append(deadline)
        return self

    def ask(self, system_prompt: str, phrase: str) -> BackendAnswer:
        self.requests.append((system_prompt, phrase))
        if self.error is not None:
            raise self.error
        return BackendAnswer(self.answer, self.meta)


def test_dataclass_answer_is_typed_and_calls_have_no_shared_history() -> None:
    factory = Factory({"department": "support", "confidence": 0.8})
    models = ModelAccess(factory)

    first = models.ask(Route, instruction="Route", text="first")
    second = models.ask(Route, instruction="Other instruction", text="second")

    assert first == second == Route("support", 0.8)
    assert factory.requests == [("Route", "first"), ("Other instruction", "second")]
    assert factory.schema["required"] == ["department", "confidence"]
    assert factory.deadlines[0] is not factory.deadlines[1]


@pytest.mark.parametrize("answer", [
    None, {}, {"department": "unknown", "confidence": 0.8},
    {"department": "support", "confidence": "0.8"},
    {"department": "support", "confidence": 2},
    {"department": "support", "confidence": 0.8, "secret": "PRIVATE_INPUT"},
])
def test_invalid_answer_is_explicit_and_never_contains_model_data(answer: Mapping[str, object] | None) -> None:
    with pytest.raises(ModelCallError) as failed:
        ModelAccess(Factory(answer)).ask(CheckedRoute, instruction="Route", text="PRIVATE_INPUT")

    assert failed.value.code == "invalid_answer"
    assert "PRIVATE_INPUT" not in str(failed.value)


def test_pydantic_constraints_are_honoured() -> None:
    answer = ModelAccess(Factory({"department": "sales", "confidence": 0.9})).ask(CheckedRoute, instruction="Route", text="text")

    assert isinstance(answer, CheckedRoute) and answer.confidence == 0.9


def test_dataclass_types_are_also_strict() -> None:
    with pytest.raises(ModelCallError) as failed:
        ModelAccess(Factory({"department": "sales", "confidence": "0.9"})).ask(Route, instruction="Route", text="text")

    assert failed.value.code == "invalid_answer"


def test_no_implicit_backend_in_tests() -> None:
    with pytest.raises(ModelCallError, match="assembled project") as failed:
        ModelAccess().ask(Route, instruction="Route", text="text")

    assert failed.value.code == "not_configured"


@pytest.mark.parametrize(("error", "code"), [
    (AgentBackendError("PRIVATE_INPUT KEY"), "backend_failed"),
    (RuntimeError("PRIVATE_INPUT KEY"), "backend_failed"),
    (ModelTimeout("PRIVATE_INPUT KEY"), "timeout"),
    (TimeoutError("PRIVATE_INPUT KEY"), "timeout"),
    (ModelUnavailable("PRIVATE_INPUT KEY"), "unavailable"),
])
def test_backend_failures_are_safe_even_when_journaled(error: Exception, code: str, caplog: pytest.LogCaptureFixture) -> None:
    payload = "PRIVATE_INPUT"
    try:
        ModelAccess(Factory(error=error)).ask(Route, instruction="Route", text=payload)
    except ModelCallError as failed:
        assert failed.code == code
        # Как сделал бы необработанное исключение диспетчер: в журнале нет ошибки SDK и её контекста.
        logging.getLogger("model_test").exception("failed")

    assert "PRIVATE_INPUT" not in caplog.text and "KEY" not in caplog.text
    assert "ModelCallError" in caplog.text


def test_validator_for_backend_retry_does_not_repeat_the_invalid_value() -> None:
    factory = Factory({"department": "sales", "confidence": 0.9})
    ModelAccess(factory).ask(Route, instruction="Route", text="text")

    with pytest.raises(ValueError) as failed:
        factory.check({"department": "PRIVATE_INPUT", "confidence": 0.9})

    assert "PRIVATE_INPUT" not in str(failed.value)


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf")])
def test_timeout_must_be_finite_and_positive(timeout: float) -> None:
    factory = Factory()
    with pytest.raises(ValueError, match="finite positive"):
        ModelAccess(factory).ask(Route, instruction="Route", text="text", timeout=timeout)
    assert not factory.requests


def test_parent_deadline_and_configured_limit_are_not_extended() -> None:
    parent = PhraseDeadline(10)
    parent.start()
    original = parent.environment()
    factory = Factory({"department": "sales", "confidence": 0.9})
    models = ModelAccess(factory, timeout=60, deadline=parent)

    models.ask(Route, instruction="Route", text="text", timeout=1000)
    inherited = factory.deadlines[-1].left()
    models.ask(Route, instruction="Route", text="text", timeout=2)
    short = factory.deadlines[-1].left()

    assert inherited is not None and 0 < inherited <= 10
    assert short is not None and 0 < short <= 2
    assert parent.environment() == original


def test_configured_limit_caps_a_long_call_outside_a_phrase() -> None:
    factory = Factory({"department": "sales", "confidence": 0.9})
    ModelAccess(factory, timeout=2).ask(Route, instruction="Route", text="text", timeout=1000)

    left = factory.deadlines[-1].left()
    assert left is not None and 0 < left <= 2


def test_expired_parent_starts_no_backend() -> None:
    factory = Factory()
    with pytest.raises(ModelCallError) as failed:
        ModelAccess(factory, deadline=PhraseDeadline(until=0)).ask(Route, instruction="Route", text="text")

    assert failed.value.code == "timeout" and not factory.deadlines and not factory.requests


def test_late_answer_is_discarded(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = Factory({"department": "sales", "confidence": 0.9})
    original = factory.ask

    def late(system_prompt: str, phrase: str) -> BackendAnswer:
        answer = original(system_prompt, phrase)
        monkeypatch.setattr(factory.deadlines[-1], "passed", lambda: True)
        return answer

    monkeypatch.setattr(factory, "ask", late)
    with pytest.raises(ModelCallError) as failed:
        ModelAccess(factory).ask(Route, instruction="Route", text="text")

    assert failed.value.code == "timeout"


def test_scalar_schema_does_not_start_a_backend() -> None:
    factory = Factory()
    with pytest.raises(ValueError, match="JSON object"):
        ModelAccess(factory).ask(str, instruction="Route", text="text")
    assert not factory.deadlines


def test_transport_failure_after_deadline_is_reported_as_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = Factory()

    def failed(system_prompt: str, phrase: str) -> BackendAnswer:
        monkeypatch.setattr(factory.deadlines[-1], "passed", lambda: True)
        raise AgentBackendError("transport timeout")

    monkeypatch.setattr(factory, "ask", failed)
    with pytest.raises(ModelCallError) as error:
        ModelAccess(factory).ask(Route, instruction="Route", text="text")

    assert error.value.code == "timeout"


def test_unsupported_python_class_fails_before_backend_creation() -> None:
    class NotAForm:
        pass

    factory = Factory()
    with pytest.raises(ValueError, match="JSON schema"):
        ModelAccess(factory).ask(NotAForm, instruction="Route", text="text")
    assert not factory.deadlines
