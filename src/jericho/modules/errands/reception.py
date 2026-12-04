"""Приём поручений (АС1, Р15): реплику — к задаче, задаче — свою попытку в её сеансе.

Стоит перед `HandlePhrase` у входов (`ModuleConfig.reception`). Решает до модели и до замка фразы: куда реплика,
не нужен ли вопрос «к какой задаче?», можно ли эту операцию с задачей. Сеанс задачи заводит только он.
"""

from __future__ import annotations

import shutil
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from jericho.core.agent.entities import AgentReply, ReplyStatus
from jericho.core.agent.entry import Attempt
from jericho.core.agent.handle_phrase import HandlePhrase
from jericho.core.services.confirmation import ConfirmationGate
from jericho.core.services.paths import Paths
from jericho.modules.errands.entities import Errand, Event, Incoming, Question, QuestionKind, QuestionStatus, State
from jericho.modules.errands.errands import Errands
from jericho.modules.errands.protocols import ErrandStore
from jericho.modules.errands.routing import AskRoute, Intent, Names, NewErrand, Rejected, Route, Routed, Router

REFUSALS = {
    "not_found": "Не нашёл такую задачу.",
    "finished": "Эта задача уже закончена — продолжить её нельзя. Скажите заново, если нужно.",
    "nothing_to_confirm": "Сейчас ни одна задача не ждёт «да» или «нет».",
    "nothing_to_resume": "На паузе нет ни одной задачи.",
    "nothing_to_stop": "Сейчас нечего останавливать.",
}


class Reception:
    """Один разговор на машине: терминал и голос — общий (`LOCAL`); у бота — свой разговор на чат (подзадача 3b)."""

    LOCAL = "local"

    def __init__(
        self, handle_phrase: HandlePhrase, attempt: Callable[[str], Attempt], gate_of: Callable[[str], ConfirmationGate],
        errands: Errands, store: ErrandStore, router: Router, paths: Paths, user: str, now: Callable[[], datetime],
        names: Names | None = None,
    ) -> None:
        self.busy = handle_phrase.busy
        self._attempt = attempt
        self._gate_of = gate_of        # шлюз сеанса задачи — без сборки ассистента: только посмотреть, ждёт ли вопрос
        self._last: ConfirmationGate | None = None
        self._errands = errands
        self._store = store
        self._router = router
        self._paths = paths
        self._user = user
        self._now = now
        self._names = names or Names()

    def execute(self, phrase: str, question: str = "", reply_to: str = "") -> AgentReply:
        """`question` — id вопроса «да?», под которым нажата кнопка: явный адрес его задачи."""
        if not phrase.strip():
            return AgentReply(ReplyStatus.IGNORED)
        self._tidy()
        message = Incoming(uuid.uuid4().hex, self._user, self.LOCAL, phrase, self._now(), errand=self._errand_of(question),
                           reply_to=reply_to, focus=self._store.focus(self._user, self.LOCAL))
        chosen = self._route_answer(message)
        if chosen is not None:
            return chosen
        return self._answer(message, self._router.route(message), question)

    def _tidy(self) -> None:
        """Уборка при каждом приёме, без отдельной службы: паузы и сроки, затем сеансы законченных — вместе с карточкой.
        Сеанс убирает только приём, который его и заводил (вопрос владельца 22.11.2026 «не будет ли копиться хлам?»)."""
        self._errands.tidy(self._user)
        for errand in self._errands.finished(self._user):
            shutil.rmtree(self._paths.errand_dir(errand.id), ignore_errors=True)
            self._store.remove(self._user, errand.id)

    def confirmation(self, fallback: ConfirmationGate) -> ConfirmationGate:
        """Шлюз сеанса задачи, где шла последняя фраза; фразы ещё не было или она не дошла до задачи — шлюз входа."""
        return self._last or fallback

    def confirmation_of(self, question: str, fallback: ConfirmationGate) -> ConfirmationGate:
        errand = self._errand_of(question)
        return self._gate_of(errand) if errand else fallback

    def _errand_of(self, question: str) -> str:
        if not question:
            return ""
        found = next((asked for asked in self._store.open_questions(self._user, self.LOCAL) if asked.id == question), None)
        return found.errand if found else ""

    def _answer(self, message: Incoming, route: Route, question: str) -> AgentReply:
        if isinstance(route, Rejected):
            return AgentReply(ReplyStatus.REFUSED, REFUSALS[route.reason])
        if isinstance(route, AskRoute):
            return self._ask_route(message, route)
        if isinstance(route, NewErrand):
            return self._run(self._errands.create(self._user, "", message.text), message, question)
        return self._routed(message, route, question)

    def _routed(self, message: Incoming, route: Routed, question: str) -> AgentReply:
        errand = self._store.get(self._user, route.errand)
        if errand is None:
            return AgentReply(ReplyStatus.REFUSED, REFUSALS["not_found"])
        if errand.state is State.RUNNING:
            return AgentReply(ReplyStatus.FAILED, f"Задача «{errand.name}» ещё выполняется — повторите, когда закончит.")
        if route.intent is Intent.STOP:
            return self._stop(errand)
        return self._run(self._continued(errand), message, question)

    def _continued(self, errand: Errand) -> Errand:
        """Ответ на вопрос задачи — T05, «продолжай» с паузы — T09. Цель не меняется: распознать правку цели — дело
        модели (подзадача 3c). У завершённой задачи — без перехода: только чтение её результата (G9, T20)."""
        if errand.state is State.WAITING_USER:
            return self._errands.apply(errand, Event.ANSWER)
        if errand.state is State.PAUSED:
            return self._errands.apply(errand, Event.RESUME)
        if errand in self._errands.followable(self._user):
            return self._errands.follow(errand)      # T26: недавно выполненную — заново, с её разговором и прочитанным
        return errand

    def _stop(self, errand: Errand) -> AgentReply:
        """T10 → T11: в АС1 исполнителя у задачи между фразами нет — остановка доказана сразу."""
        requested = self._errands.apply(errand, Event.CANCEL)
        self._errands.apply(requested, Event.STOPPED)
        return AgentReply(ReplyStatus.DONE, f"Остановил задачу «{errand.name}».")

    def _run(self, errand: Errand, message: Incoming, question: str) -> AgentReply:
        self._paths.open_errand(errand.id)
        self._store.set_focus(self._user, self.LOCAL, errand.id)
        if errand.state is State.QUEUED:
            errand = self._errands.apply(errand, Event.START)
        attempt = self._attempt(errand.id)
        self._last = attempt.confirmation
        reply = attempt.handle_phrase.execute(message.text, question, message.reply_to)
        named = self._store.get(self._user, errand.id) or errand        # имя могла дать модель в этой попытке
        return replace(reply, message=f"«{named.name}» · {reply.message}") if reply.message else reply

    def _ask_route(self, message: Incoming, route: AskRoute) -> AgentReply:
        """M04: вопрос разговора «к какой задаче?» — задачи не меняются, исходная реплика ждёт адреса."""
        names = [errand.name for id in route.candidates if (errand := self._store.get(self._user, id))]
        self._store.ask(Question(uuid.uuid4().hex, self._user, self.LOCAL, QuestionKind.ROUTE, message.text, message.received,
                                 candidates=route.candidates, message=message.text))
        return AgentReply(ReplyStatus.CLARIFY, f"К какой задаче: {' или '.join(f'«{name}»' for name in names)}?", options=tuple(names))

    def _route_answer(self, message: Incoming) -> AgentReply | None:
        """Ответ на «к какой задаче?» (M05/M06): исходная реплика идёт выбранной задаче — с явным адресом. Голое «да»
        после выбора — только выбор: «да?» задачи остаётся открытым до отдельного ответа (C03). Другая реплика —
        вопрос выбора устарел (M09) и снимается."""
        asked = [question for question in self._store.open_questions(self._user, self.LOCAL) if question.kind is QuestionKind.ROUTE]
        if not asked:
            return None
        route = asked[-1]
        candidates = [errand for id in route.candidates if (errand := self._store.get(self._user, id))]
        chosen, _ = self._names.mentioned(self._names.words(message.text), candidates)
        for question in asked:
            self._store.close_question(self._user, question.id, QuestionStatus.ANSWERED if len(chosen) == 1 else QuestionStatus.EXPIRED)
        if len(chosen) != 1:
            return None
        original = replace(message, text=route.message, errand=chosen[0].id)
        routed = self._router.route(original)
        if isinstance(routed, Routed) and routed.intent in (Intent.YES, Intent.NO):
            return self._pending_question(chosen[0])
        return self._answer(original, routed, "")

    def _pending_question(self, errand: Errand) -> AgentReply:
        waiting = [question for question in self._store.open_questions(self._user, self.LOCAL) if question.errand == errand.id]
        text = waiting[-1].text if waiting else "Что ответить?"
        return AgentReply(ReplyStatus.CLARIFY, f"«{errand.name}» · {text}")
