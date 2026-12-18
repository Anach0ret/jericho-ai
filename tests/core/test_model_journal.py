"""Служебное событие без исходных текстов: успех, ошибки, лимиты и прерывание."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping

import pytest

from jericho.core import ModelAccess, ModelCallError
from jericho.core.agent.entities import BackendAnswer
from jericho.core.agent.protocols import AgentBackendError, ModelTimeout, ModelUnavailable
from jericho.core.journal.adapters.jsonl import JsonLinesFormatter
from jericho.core.models.journal import ModelCallJournal
from tests.core.test_model_access import Factory, Route


def call_event(caplog: pytest.LogCaptureFixture) -> Mapping[str, object]:
    records = [record for record in caplog.records if record.getMessage() == "model_call"]
    assert len(records) == 1
    assert records[0].exc_info is None
    return json.loads(JsonLinesFormatter("test-run").format(records[0]))


def test_success_records_only_valid_counters_and_selected_backend(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="jericho.core.models")
    secret = "private payload never logged"
    meta = {
        "input_tokens": 30, "output_tokens": 4, "cached_tokens": 2, "num_turns": 1, "total_cost_usd": 0.001,
        "model": secret, "request": secret, "calls": [{"text": secret}], "arbitrary_key": secret,
    }
    factory = Factory({"department": "support", "confidence": 0.8}, meta=meta)

    assert ModelAccess(factory).ask(Route, instruction=secret, text=secret).department == "support"

    event = call_event(caplog)
    assert event["code"] == "done" and event["backend"] == "fake" and event["profile"] == ""
    assert event["input_tokens"] == 30 and event["output_tokens"] == 4 and event["total_cost_usd"] == 0.001
    assert event["cached_tokens"] == 2 and event["num_turns"] == 1
    assert isinstance(event["duration_ms"], int) and event["duration_ms"] >= 0
    assert secret not in json.dumps(event) and "calls" not in event and "model" not in event
    assert "traceback" not in event


@pytest.mark.parametrize("value", ["private metric", True, -1, float("nan"), float("inf"), 2**65])
def test_untrusted_or_invalid_metric_is_not_logged(value: object, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="jericho.core.models")
    meta = dict.fromkeys((*ModelCallJournal.COUNTERS, "total_cost_usd"), value)

    ModelAccess(Factory({"department": "support", "confidence": 0.8}, meta=meta)).ask(Route, instruction="Route", text="text")

    event = call_event(caplog)
    assert not (set(meta) & event.keys())


def test_http_failure_preserves_only_type_and_numeric_status(caplog: pytest.LogCaptureFixture) -> None:
    class HttpFailure(Exception):
        status_code: int

    secret = "private SDK key and request"
    cause = HttpFailure(secret)
    cause.status_code = 401
    error = AgentBackendError(secret)
    error.__cause__ = cause

    with pytest.raises(ModelCallError) as failed:
        ModelAccess(Factory(error=error)).ask(Route, instruction=secret, text=secret)

    event = call_event(caplog)
    assert failed.value.code == event["code"] == "backend_failed"
    assert event["error_type"] == "AgentBackendError" and event["cause_type"] == "HttpFailure"
    assert event["status_code"] == 401
    assert secret not in json.dumps(event) and secret not in caplog.text and "traceback" not in event


@pytest.mark.parametrize(("error", "code"), [
    (ModelUnavailable("private limit details"), "unavailable"),
    (ModelTimeout("private timeout details"), "timeout"),
    (RuntimeError("private failure details"), "backend_failed"),
])
def test_failure_has_one_event_and_no_implicit_retry(error: Exception, code: str, caplog: pytest.LogCaptureFixture) -> None:
    factory = Factory(error=error)
    with pytest.raises(ModelCallError) as failed:
        ModelAccess(factory).ask(Route, instruction="Route", text="text")

    assert failed.value.code == call_event(caplog)["code"] == code
    assert len(factory.requests) == 1
    assert str(error) not in caplog.text


def test_invalid_answer_retains_usage_without_its_text(caplog: pytest.LogCaptureFixture) -> None:
    factory = Factory({"department": "private invalid value", "confidence": 0.8}, meta={"input_tokens": 20, "output_tokens": 5})
    with pytest.raises(ModelCallError):
        ModelAccess(factory).ask(Route, instruction="Route", text="text")

    event = call_event(caplog)
    assert event["code"] == "invalid_answer" and event["input_tokens"] == 20 and event["output_tokens"] == 5
    assert "private invalid value" not in caplog.text


def test_late_answer_usage_is_recorded_even_though_answer_is_discarded(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    factory = Factory({"department": "support", "confidence": 0.8}, meta={"input_tokens": 3})
    original = factory.ask

    def late(system_prompt: str, phrase: str) -> BackendAnswer:
        result = original(system_prompt, phrase)
        monkeypatch.setattr(factory.deadlines[-1], "passed", lambda: True)
        return result

    monkeypatch.setattr(factory, "ask", late)
    with pytest.raises(ModelCallError):
        ModelAccess(factory).ask(Route, instruction="Route", text="text")

    event = call_event(caplog)
    assert event["code"] == "timeout" and event["input_tokens"] == 3


def test_external_interrupt_is_logged_but_not_suppressed(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    class Interrupted(BaseException):
        pass

    factory = Factory()

    def stop(system_prompt: str, phrase: str) -> BackendAnswer:
        raise Interrupted("private interrupt details")

    monkeypatch.setattr(factory, "ask", stop)
    with pytest.raises(Interrupted):
        ModelAccess(factory).ask(Route, instruction="Route", text="text")

    event = call_event(caplog)
    assert event["code"] == "interrupted" and event["error_type"] == "Interrupted"
    assert "private interrupt details" not in caplog.text


def test_no_backend_is_an_explicit_event(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(ModelCallError):
        ModelAccess().ask(Route, instruction="Route", text="text")
    assert call_event(caplog)["code"] == "not_configured"


def test_exception_cause_chain_is_bounded_and_status_must_be_an_integer(caplog: pytest.LogCaptureFixture) -> None:
    first, second = RuntimeError("private first"), RuntimeError("private second")
    first.__cause__, second.__cause__ = second, first
    first.__dict__["status_code"] = "private status"
    with pytest.raises(ModelCallError):
        ModelAccess(Factory(error=first)).ask(Route, instruction="Route", text="text")
    event = call_event(caplog)
    assert "status_code" not in event and "private" not in caplog.text
