"""К какой задаче реплика — порядок плана 104 §10.1.2: явный адрес → управляющее слово → смысловой разбор.

Код решает всё, что можно решить без модели; модель (`Sorter`) получает только остаток и только карточки задач.
Неоднозначность — вопрос «к какой задаче?» (Р2), а не догадка: задачи при этом не меняются.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar, Protocol

import snowballstemmer

from jericho.modules.errands.entities import Errand, Incoming, QuestionKind, State
from jericho.modules.errands.protocols import ErrandStore


class Intent(StrEnum):
    """Управляющее слово реплики. NONE — обычная реплика: её разбирает модель в попытке задачи."""

    NONE = "none"
    YES = "yes"
    NO = "no"
    STOP = "stop"
    RESUME = "resume"


@dataclass(frozen=True, slots=True)
class Routed:
    errand: str
    intent: Intent
    how: str          # чем найден адрес: button, reply, name, only, sorter — для журнала и метрики Р10


@dataclass(frozen=True, slots=True)
class NewErrand:
    """Реплика — новая самостоятельная цель (T01)."""


@dataclass(frozen=True, slots=True)
class AskRoute:
    """Подходят несколько задач: спросить «к какой?», ничего не меняя (M04)."""

    candidates: tuple[str, ...]
    intent: Intent


@dataclass(frozen=True, slots=True)
class Rejected:
    """Адрес не годится. Одинаковый ответ для чужой и несуществующей задачи: существование чужой не раскрывается (G4)."""

    reason: str       # not_found, finished, nothing_to_confirm, nothing_to_resume, nothing_to_stop


type Route = Routed | NewErrand | AskRoute | Rejected


class Sorter(Protocol):
    """Смысловой разбор остатка (шаг 4): по карточкам задач — новая цель, одна из задач или «неоднозначно».
    В жизни — модель; в тестах — сценарий. Ответ проверяется кодом: задача вне карточек — отказ."""

    def sort(self, text: str, cards: Sequence[Errand], focus: str) -> Route:
        """`focus` — снимок фокуса на начало ввода: подсказка, не адрес (C13)."""
        ...


class ControlWords:
    """Реплика целиком из управляющих слов — после того как из неё убраны имя задачи и предлоги при нём.
    «Да, включи другое видео» — не «да»: в ней есть ещё и команда (C04)."""

    WORDS: ClassVar[dict[Intent, frozenset[str]]] = {
        Intent.YES: frozenset({"да", "ага", "угу", "давай", "подтверждаю", "можно", "верно", "конечно"}),
        Intent.NO: frozenset({"нет", "не надо", "неа"}),
        Intent.STOP: frozenset({"стоп", "хватит", "останови", "остановись", "отмени", "отмена", "прекрати"}),
        Intent.RESUME: frozenset({"продолжай", "продолжи", "дальше", "давай дальше", "продолжаем"}),
    }

    def classify(self, words: Sequence[str]) -> Intent:
        phrase = " ".join(words)
        return next((intent for intent, known in self.WORDS.items() if phrase in known), Intent.NONE)


class Names:
    """Короткое имя задачи во фразе в любом падеже: «для лекции» → «лекция». Основы слов — стеммер Snowball
    (решение владельца 22.11.2026: стандартный алгоритм вместо своего правила)."""

    PREPOSITIONS: ClassVar[frozenset[str]] = frozenset({"для", "про", "по", "к", "ко", "у", "в", "во", "с", "со", "о", "об", "на", "задача", "задачи", "задаче", "задачу"})
    WORD = re.compile(r"\w+", re.UNICODE)

    def __init__(self) -> None:
        self._stemmer = snowballstemmer.stemmer("russian")

    def words(self, text: str) -> list[str]:
        return [word.lower() for word in self.WORD.findall(text)]

    def mentioned(self, words: Sequence[str], errands: Sequence[Errand]) -> tuple[list[Errand], list[str]]:
        """Задачи, чьё имя целиком есть во фразе, и слова фразы без имён и предлогов при них."""
        stems = self._stemmer.stemWords(list(words))
        found, used = [], set()
        for errand in errands:
            positions = self._positions(stems, self._stemmer.stemWords(self.words(errand.name)))
            if positions:
                found.append(errand)
                used |= positions
        used |= {index - 1 for index in used if index > 0 and words[index - 1] in self.PREPOSITIONS}
        return found, [word for index, word in enumerate(words) if index not in used]

    @staticmethod
    def _positions(stems: Sequence[str], name: Sequence[str]) -> set[int]:
        """Где во фразе подряд стоят основы имени; пусто — имени нет. «видео 2» — оба слова, а не одно «видео»."""
        size = len(name)
        for start in range(len(stems) - size + 1):
            if list(stems[start:start + size]) == list(name):
                return set(range(start, start + size))
        return set()


class Router:
    """`followable` — недавно выполненные задачи пользователя: к ним ещё может относиться уточнение (T26)."""

    def __init__(
        self, store: ErrandStore, sorter: Sorter, names: Names | None = None, words: ControlWords | None = None,
        followable: Callable[[str], Sequence[Errand]] = lambda user: (),
    ) -> None:
        self._store = store
        self._sorter = sorter
        self._followable = followable
        self._names = names or Names()
        self._words = words or ControlWords()

    def route(self, message: Incoming) -> Route:
        words = self._names.words(message.text)
        explicit = message.errand or (self._store.errand_of_notice(message.user, message.reply_to) if message.reply_to else "")
        if explicit:
            return self._addressed(message, explicit, self._words.classify(words), "button" if message.errand else "reply")
        active = self._store.active(message.user)
        named, rest = self._names.mentioned(words, [*active, *self._store.recent_done(message.user)])
        intent = self._words.classify(rest)
        if len(named) > 1:
            return AskRoute(tuple(errand.id for errand in named), intent)
        if named:
            return self._allowed(named[0], intent, "name")
        if intent is not Intent.NONE:
            return self._by_control(message, intent, active)
        return self._sorted(message, [*active, *self._followable(message.user)])

    def _addressed(self, message: Incoming, errand_id: str, intent: Intent, how: str) -> Route:
        errand = self._store.get(message.user, errand_id)
        return self._allowed(errand, intent, how) if errand else Rejected("not_found")

    @staticmethod
    def _allowed(errand: Errand, intent: Intent, how: str) -> Route:
        """G9: у завершённой задачи можно спросить, что вышло, но нельзя её продолжить, остановить или подтвердить."""
        if errand.state.done and intent is not Intent.NONE:
            return Rejected("finished")
        return Routed(errand.id, intent, how)

    def _by_control(self, message: Incoming, intent: Intent, active: Sequence[Errand]) -> Route:
        if intent in (Intent.YES, Intent.NO):
            return self._by_answer(message, intent)
        wanted = (lambda errand: errand.state is State.PAUSED) if intent is Intent.RESUME else (lambda errand: errand.state.active)
        return self._one_of([errand.id for errand in active if wanted(errand)], intent, f"nothing_to_{intent.value}")

    def _by_answer(self, message: Incoming, intent: Intent) -> Route:
        """«Да/нет» напрямую — только если открыт ровно один вопрос, и он «да?»: человек, говоря «да», не знает вида
        вопроса; при любом втором — выбор адресата (ревью АС0 №2, C04)."""
        questions = [question for question in self._store.open_questions(message.user, message.conversation) if question.kind is not QuestionKind.ROUTE]
        if len(questions) == 1 and questions[0].kind is QuestionKind.APPROVAL:
            return Routed(questions[0].errand, intent, "only")
        if not questions:
            return Rejected("nothing_to_confirm")
        # Вопросы одной задачи — к ней: спрашивать «к какой?» с одним вариантом незачем; её попытка разберёт ответ.
        return self._one_of(tuple(dict.fromkeys(question.errand for question in questions)), intent, "nothing_to_confirm")

    @staticmethod
    def _one_of(candidates: Sequence[str], intent: Intent, nothing: str) -> Route:
        if len(candidates) == 1:
            return Routed(candidates[0], intent, "only")
        return AskRoute(tuple(candidates), intent) if candidates else Rejected(nothing)

    def _sorted(self, message: Incoming, cards: Sequence[Errand]) -> Route:
        """Шаг 4. Открытых задач нет, а последняя выполнена только что, — уточнение к ней, без вопроса модели: так и
        сегодня ведёт себя память разговора, а голос не ждёт лишние секунды (решение владельца 22.11.2026). Иначе —
        модель; её ответ только подсказка: задача не из карточек или выбор не из них — отказ (G4)."""
        if len(cards) == 1 and cards[0].state.done and cards[0].id == message.focus:
            return Routed(cards[0].id, Intent.NONE, "follow")
        route = self._sorter.sort(message.text, cards, message.focus)
        known = {errand.id for errand in cards}
        if isinstance(route, Routed) and route.errand not in known:
            return Rejected("not_found")
        if isinstance(route, AskRoute) and not set(route.candidates) <= known:
            return Rejected("not_found")
        return route
