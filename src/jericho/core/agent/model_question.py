"""Короткий вопрос модели вне поручения (с 0.74.0): например, к какой задаче реплика (модуль `errands`).

Без промпта ассистента, слоёв и ручек: бэкенд собран с `plain` — сервер ручек не подключается, модель только отвечает
(решение владельца 22.11.2026: ограничение держит код, а не просьба к модели). Свой короткий срок: вопрос о маршруте не
должен занимать время поручения. Сбой модели — ответ `failed`, а не исключение: спросивший решит, как быть без ответа.
"""

from __future__ import annotations

import logging

from jericho.core.agent.entities import AgentReply, ReplyStatus
from jericho.core.agent.forms import ReplyForm
from jericho.core.agent.protocols import AgentBackend, AgentBackendError
from jericho.core.services.phrase_deadline import PhraseDeadline

logger = logging.getLogger(__name__)


class ModelQuestion:
    SECONDS = 30.0      # предел вопроса о маршруте: дольше — человек решит сам, ответив на «к какой задаче?»

    def __init__(self, backend: AgentBackend, form: ReplyForm, deadline: PhraseDeadline) -> None:
        self._backend = backend
        self._form = form
        self._deadline = deadline

    def ask(self, instruction: str, text: str) -> AgentReply:
        self._deadline.start()
        try:
            return self._form.parse(self._backend.ask(instruction, text).structured)
        except (AgentBackendError, ValueError) as error:       # ModelTimeout — тоже AgentBackendError
            logger.warning("model_question_failed", extra={"data": {"error": str(error)}})
            return AgentReply(ReplyStatus.FAILED)
        finally:
            self._deadline.stop()
