"""Вход поручения: то, чему входы (терминал, голос, бот) отдают фразу. Обычно это `HandlePhrase`; модуль может
поставить перед ним свой приём (`ModuleConfig.reception`) — например, относящий фразу к одной из задач.

Где шла фраза, знает только вход: у приёма задач вопрос «да?» лежит в сеансе задачи, а не пользователя. Поэтому
входы с кнопками (голос, бот) берут шлюз подтверждений у входа, а не держат свой."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from jericho.core.agent.entities import AgentReply
from jericho.core.services.confirmation import ConfirmationGate

if TYPE_CHECKING:
    from jericho.core.agent.handle_phrase import HandlePhrase


class PhraseEntry(Protocol):
    busy: AgentReply      # «поручение не взято: другое ещё идёт» — его можно повторить

    def execute(self, phrase: str, question: str = "", reply_to: str = "") -> AgentReply: ...

    def confirmation(self, fallback: ConfirmationGate) -> ConfirmationGate:
        """Шлюз сеанса, где шла последняя фраза: задан ли в ней вопрос «да?» и какой. `fallback` — шлюз входа."""
        ...

    def confirmation_of(self, question: str, fallback: ConfirmationGate) -> ConfirmationGate:
        """Шлюз сеанса, где ждёт вопрос `question` — для кнопки «Да» до того, как фраза ушла."""
        ...


@dataclass(frozen=True, slots=True)
class Attempt:
    """Ассистент, собранный для сеанса задачи (`bootstrap.attempt`): поручение и его шлюз подтверждений."""

    handle_phrase: HandlePhrase
    confirmation: ConfirmationGate
