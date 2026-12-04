"""Что модулю нужно от хранилища задач: переходы с проверкой версии, вопросы, входящие, фокус, связь с уведомлениями."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from jericho.modules.errands.entities import Errand, Incoming, Question, QuestionStatus


class VersionConflict(Exception):
    """Задачу успели изменить: перечитать и решить заново (G5), а не применять старое решение."""


class ErrandStore(Protocol):
    """Каждое чтение — в пределах пользователя: чужая задача для него не существует (G4)."""

    def add(self, errand: Errand) -> None: ...

    def get(self, user: str, errand: str) -> Errand | None: ...

    def active(self, user: str) -> Sequence[Errand]: ...

    def recent_done(self, user: str) -> Sequence[Errand]:
        """Завершённые, но ещё не убранные: «покажи результат видео» после успеха (T20)."""
        ...

    def remove(self, user: str, errand: str) -> None:
        """Убрать карточку и вопросы задачи. Номера принятых сообщений (M08) остаются: повтор не станет «новым»."""
        ...

    def save(self, errand: Errand, expected_version: int, revoke_questions: bool = False) -> None:
        """Записать новый снимок задачи, если её версия всё ещё `expected_version`; иначе `VersionConflict`.
        `revoke_questions` — в той же транзакции отозвать её открытые вопросы (Q05: правка, отмена, срок)."""
        ...

    def ask(self, question: Question) -> None: ...

    def open_questions(self, user: str, conversation: str) -> Sequence[Question]:
        """Открытые вопросы разговора: свои вопросы выбора и вопросы задач пользователя."""
        ...

    def close_question(self, user: str, question: str, status: QuestionStatus) -> None: ...

    def remember(self, message: Incoming) -> bool:
        """Запомнить номер доставки; False — такая реплика уже была (M08), второй раз её не применять."""
        ...

    def focus(self, user: str, conversation: str) -> str: ...

    def set_focus(self, user: str, conversation: str, errand: str) -> None: ...

    def link_notice(self, user: str, notice: str, errand: str) -> None:
        """Отправленное уведомление — задачи `errand`: reply на него — явный адрес (шаг 1 маршрутизации)."""
        ...

    def errand_of_notice(self, user: str, notice: str) -> str: ...
