"""Смысловой разбор моделью (шаг 4 маршрутизации, решение владельца 22.11.2026): реплика без адреса — к какой задаче?

Модель видит только карточки: имя, цель, открытый вопрос (G4 — до адреса чужой контекст не загружается) — и отвечает
номером, «new» или «?». Ответ — подсказка: `Router` сверяет его со списком задач. Вызов без ручек (`ModelQuestion`).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from jericho.core.agent.entities import ReplyStatus
from jericho.core.agent.model_question import ModelQuestion
from jericho.modules.errands.entities import Errand
from jericho.modules.errands.protocols import ErrandStore
from jericho.modules.errands.routing import AskRoute, Intent, NewErrand, Route, Routed

INSTRUCTION = """Ты — диспетчер поручений голосового ассистента. У человека несколько открытых задач; пришла реплика без
явного адреса. Реши, к чему она относится. Ничего не выполняй — только ответь.

Ответ — JSON по форме: "status": "done", "message" — ровно одно из:
- "new" — реплика новая самостоятельная просьба;
- номер задачи (например "2") — реплика продолжает её, уточняет или отвечает на её вопрос;
- "?" и номера через запятую (например "?1,2") — подходит несколько, и по реплике не понять, к какой.
Сомневаешься между задачами — "?": переспросить лучше, чем угадать. Отметка «последняя» — только подсказка."""

_NUMBERS = re.compile(r"\d+")


class ModelSorter:
    def __init__(self, question: ModelQuestion, store: ErrandStore, conversation: str) -> None:
        self._question = question
        self._store = store
        self._conversation = conversation

    def sort(self, text: str, cards: Sequence[Errand], focus: str) -> Route:
        if not cards:
            return NewErrand()
        reply = self._question.ask(INSTRUCTION, f"Задачи:\n{self._cards(cards, focus)}\n\nРеплика: {text}")
        if reply.status is ReplyStatus.FAILED:
            return NewErrand()          # модель не ответила: новая задача не смешает контексты, а просьба не потеряется
        return self._verdict(reply.message, cards)

    def _cards(self, cards: Sequence[Errand], focus: str) -> str:
        user = cards[0].user
        asked = {question.errand: question.text for question in self._store.open_questions(user, self._conversation)}
        return "\n".join(
            f"{number}. «{card.name}» — {card.goal}"
            + (f"; ждёт ответа: {asked[card.id]}" if card.id in asked else "")
            + ("; уже выполнена — реплика может её уточнять" if card.state.done else "")
            + ("; последняя" if card.id == focus else "")
            for number, card in enumerate(cards, start=1)
        )

    @staticmethod
    def _verdict(message: str, cards: Sequence[Errand]) -> Route:
        """Неразборчивый ответ — переспросить человека обо всех задачах: догадка смешала бы контексты."""
        answer = message.strip().strip('"').lower()
        if answer in ("new", "новая"):
            return NewErrand()
        picked = [cards[int(number) - 1].id for number in _NUMBERS.findall(answer) if 0 < int(number) <= len(cards)]
        if len(picked) == 1 and not answer.startswith("?"):
            return Routed(picked[0], Intent.NONE, "sorter")
        return AskRoute(tuple(dict.fromkeys(picked)) or tuple(card.id for card in cards), Intent.NONE)
