"""Слой попытки — точка подключения модуля задач к поручению (идея владельца 22.11.2026 об async-middleware, §0
варианта): до модели — карточка своей задачи, после — итог в задачу: вопрос, успех или сбой."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from jericho.core.agent.entities import AgentReply, ReplyStatus
from jericho.core.agent.task import Outcome, Task, TaskHandler
from jericho.core.services.confirmation import ConfirmationGate
from jericho.modules.errands.entities import Errand, Event, Question, QuestionKind, State
from jericho.modules.errands.errands import Errands
from jericho.modules.errands.protocols import ErrandStore

_FINAL = {ReplyStatus.DONE: Event.SUCCEED}


class ErrandLayer:
    """Вне попытки задачи (`errand` пусто) — пропускает поручение как есть: входы без приёма работают по-старому.
    Всё состояние — из хранилища, выданного сборкой: слой готов стать `async def` в АС5 без переделки."""

    def __init__(
        self, errands: Errands, store: ErrandStore, gate: ConfirmationGate, user: str, errand: str, conversation: str,
        now: Callable[[], datetime],
    ) -> None:
        self._errands = errands
        self._store = store
        self._gate = gate
        self._user = user
        self._errand = errand
        self._conversation = conversation
        self._now = now

    def handle(self, task: Task, proceed: TaskHandler) -> Outcome:
        if not self._errand:
            return proceed(task)
        errand = self._store.get(self._user, self._errand)
        if errand is None:
            return Outcome(AgentReply(ReplyStatus.REFUSED, "Этой задачи уже нет."), {"errand": self._errand, "gone": True})
        outcome = proceed(replace(task, message=f"{self._card(errand)}\n\n{task.message}"))
        self._name(outcome.reply)
        self._record(outcome.reply)
        return replace(outcome, details={**outcome.details, "errand": self._errand, "revision": errand.revision})

    def _card(self, errand: Errand) -> str:
        """Карточка своей задачи (минимум 107): чужих задач в попытке нет — только эта. Без имени — просьба его дать."""
        if not self._errands.named(errand):
            return "[Новое поручение: в поле errand дай ему короткое имя — 1–2 слова, как человек назовёт его потом.]"
        return f"[Задача «{errand.name}», редакция {errand.revision}. Цель: {errand.goal}]"

    def _name(self, reply: AgentReply) -> None:
        errand = self._store.get(self._user, self._errand)
        if errand is not None and reply.errand and not self._errands.named(errand):
            self._errands.rename(errand, reply.errand)

    def _record(self, reply: AgentReply) -> None:
        """Итог попытки — переход задачи. Чтение завершённой задачи (не `running`) ничего не меняет (T20)."""
        errand = self._store.get(self._user, self._errand)
        if errand is None or errand.state is not State.RUNNING:
            return
        approval = self._gate.waiting() if self._gate.asked_now() else None
        if approval is not None or reply.status is ReplyStatus.CLARIFY:
            # У «да?» — номер вопроса шлюза: кнопка «Да» под ним — явный адрес этой задачи (`Reception`).
            kind, number = (QuestionKind.APPROVAL, approval.id) if approval is not None else (QuestionKind.SLOT, uuid.uuid4().hex)
            self._store.ask(Question(number, self._user, self._conversation, kind, reply.message, self._now(), errand=errand.id))
            self._errands.apply(errand, Event.ASK)
        elif reply.status is ReplyStatus.STOPPED:
            self._errands.apply(self._errands.apply(errand, Event.CANCEL), Event.STOPPED)
        else:
            self._errands.apply(errand, _FINAL.get(reply.status, Event.FAIL))
