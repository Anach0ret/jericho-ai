"""Приём: кнопка «Да» — явный адрес своей задачи; ответ на «к какой задаче?»; шлюз — сеанса, где шла фраза."""

from datetime import datetime, timedelta
from pathlib import Path

from jericho.core.agent.entities import ReplyStatus
from jericho.core.agent.entry import Attempt
from jericho.core.agent.handle_phrase import HandlePhrase
from jericho.core.services.adapters.confirmation_file import JsonFileConfirmationStore
from jericho.core.services.confirmation import ConfirmationGate
from jericho.core.services.paths import Paths
from jericho.core.testing import Confirmations, FakeBackend, builder
from jericho.modules.errands.adapters.sqlite_store import SqliteErrandStore
from jericho.modules.errands.entities import Errand, Event, Question, QuestionKind, State
from jericho.modules.errands.errands import Errands
from jericho.modules.errands.reception import Reception
from jericho.modules.errands.routing import Router
from jericho.modules.errands.tests.test_routing import Sorter

NOON = datetime(2026, 11, 22, 12, 0)


class Desk:
    def __init__(self, tmp_path: Path) -> None:
        self.paths = Paths(tmp_path / "state", tmp_path / "run")
        self.store = SqliteErrandStore(tmp_path / "errands.sqlite3")
        self.errands = Errands(self.store, lambda: NOON)
        self.attempts: list[str] = []
        self.fallback = ConfirmationGate(Confirmations(), "run-0")
        self.reception = Reception(
            HandlePhrase(builder(), FakeBackend({"status": "done", "message": "ок"})), self.attempt, self.gate_of, self.errands,
            self.store, Router(self.store, Sorter()), self.paths, "", lambda: NOON,
        )

    def attempt(self, errand: str) -> Attempt:
        self.attempts.append(errand)
        return Attempt(HandlePhrase(builder(), FakeBackend({"status": "done", "message": "ок"})), self.gate_of(errand))

    def gate_of(self, errand: str) -> ConfirmationGate:
        return ConfirmationGate(JsonFileConfirmationStore(self.paths.for_errand(errand).confirmation), "run-1")

    def waiting_for_yes(self, name: str, question: str) -> Errand:
        errand = self.errands.create("", name, f"цель {name}")
        errand = self.errands.apply(self.errands.apply(errand, Event.START), Event.ASK)
        self.store.ask(Question(question, "", Reception.LOCAL, QuestionKind.APPROVAL, f"Открыть {name}?", NOON, errand=errand.id))
        return errand


class TestButtons:
    def test_button_yes_goes_to_the_errand_of_its_question(self, tmp_path: Path) -> None:
        desk = Desk(tmp_path)
        desk.waiting_for_yes("лекция", "q-lecture")
        video = desk.waiting_for_yes("видео", "q-video")

        reply = desk.reception.execute("да", question="q-video")

        assert desk.attempts == [video.id] and reply.status is ReplyStatus.DONE
        assert desk.reception.confirmation(desk.fallback) is not desk.fallback       # шлюз — сеанса задачи «видео»

    def test_gate_of_a_question_is_the_session_of_its_errand(self, tmp_path: Path) -> None:
        desk = Desk(tmp_path)
        desk.waiting_for_yes("видео", "q-video")

        assert desk.reception.confirmation_of("q-video", desk.fallback) is not desk.fallback
        assert desk.reception.confirmation_of("q-unknown", desk.fallback) is desk.fallback
        assert desk.reception.confirmation(desk.fallback) is desk.fallback          # фразы ещё не было


class TestRouteQuestion:
    def test_bare_yes_asks_which_and_choosing_does_not_confirm(self, tmp_path: Path) -> None:
        """C03: «да» при двух «да?» — «к какой задаче?»; выбор «видео» — только выбор: задача показывает свой вопрос."""
        desk = Desk(tmp_path)
        desk.waiting_for_yes("лекция", "q-lecture")
        video = desk.waiting_for_yes("видео", "q-video")

        asked = desk.reception.execute("да")
        chosen = desk.reception.execute("видео")

        assert asked.status is ReplyStatus.CLARIFY and asked.options == ("лекция", "видео")
        assert (chosen.status, chosen.message) == (ReplyStatus.CLARIFY, "«видео» · Открыть видео?")
        still = desk.store.get("", video.id)
        assert desk.attempts == [] and still is not None and still.state is State.WAITING_USER   # ничего не исполнено

    def test_other_phrase_after_the_route_question_drops_it(self, tmp_path: Path) -> None:
        desk = Desk(tmp_path)
        desk.waiting_for_yes("лекция", "q-lecture")
        desk.waiting_for_yes("видео", "q-video")
        desk.reception.execute("да")

        desk.reception.execute("Включи музыку")

        assert [question.kind for question in desk.store.open_questions("", Reception.LOCAL)] == [QuestionKind.APPROVAL] * 2


class TestTidy:
    def test_session_and_card_of_a_finished_errand_go_away_after_its_day(self, tmp_path: Path) -> None:
        """Хлам не копится: сеанс законченной задачи и её карточка убираются, когда прошли её сутки."""
        desk = Desk(tmp_path)
        clock = {"now": NOON}
        desk.errands = Errands(desk.store, lambda: clock["now"])
        desk.reception = Reception(
            HandlePhrase(builder(), FakeBackend({"status": "done", "message": "ок"})), desk.attempt, desk.gate_of, desk.errands,
            desk.store, Router(desk.store, Sorter()), desk.paths, "", lambda: clock["now"],
        )
        old = desk.errands.apply(desk.errands.apply(desk.errands.create("", "окна", "Какие окна?"), Event.START), Event.SUCCEED)
        desk.paths.open_errand(old.id)

        clock["now"] = NOON + timedelta(hours=23)
        desk.reception.execute("стоп")
        assert desk.paths.errand_dir(old.id).is_dir()          # сутки не прошли: «покажи результат» ещё работает

        clock["now"] = NOON + timedelta(hours=25)
        desk.reception.execute("стоп")
        assert not desk.paths.errand_dir(old.id).exists() and desk.store.get("", old.id) is None
