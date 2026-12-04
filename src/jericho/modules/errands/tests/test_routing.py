"""К какой задаче реплика (план 104 §10.1.2) — случаи C01–C13 корпуса сценариев АС1."""

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import pytest

from jericho.modules.errands.adapters.sqlite_store import SqliteErrandStore
from jericho.modules.errands.entities import Errand, Event, Incoming, Question, QuestionKind
from jericho.modules.errands.errands import Errands
from jericho.modules.errands.routing import AskRoute, Intent, NewErrand, Rejected, Route, Routed, Router

NOON = datetime(2026, 11, 22, 12, 0)


class Sorter:
    """Подмена смыслового разбора: отвечает заданным, запоминает, что ей показали."""

    def __init__(self, answer: Route | None = None) -> None:
        self.answer = answer or NewErrand()
        self.seen: list[tuple[str, tuple[str, ...], str]] = []

    def sort(self, text: str, cards: Sequence[Errand], focus: str) -> Route:
        self.seen.append((text, tuple(card.name for card in cards), focus))
        return self.answer


class World:
    def __init__(self, tmp_path: Path, sorter: Sorter | None = None) -> None:
        self.store = SqliteErrandStore(tmp_path / "errands.sqlite3")
        self.errands = Errands(self.store, lambda: NOON)
        self.sorter = sorter or Sorter()
        self.router = Router(self.store, self.sorter)

    def errand(self, name: str, *events: Event, user: str = "me") -> Errand:
        errand = self.errands.create(user, name, f"цель {name}")
        for event in events:
            errand = self.errands.apply(errand, event)
        return errand

    def asks(self, errand: Errand, kind: QuestionKind) -> None:
        self.store.ask(Question(f"q-{errand.id}", "me", "chat-1", kind, "?", NOON, errand=errand.id))

    def route(self, text: str, **address: str) -> Route:
        return self.router.route(Incoming("m1", "me", "chat-1", text, NOON, **address))


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


WAITING = (Event.START, Event.ASK)


class TestExplicitAddress:
    def test_name_in_any_case_addresses_the_errand(self, world: World) -> None:
        """C01: «для лекции» — задача «лекция»; «видео» не меняет падеж."""
        lecture, video = world.errand("лекция"), world.errand("видео")

        assert world.route("Для лекции — другое время") == Routed(lecture.id, Intent.NONE, "name")
        assert world.route("про видео: вместо X поставь Y") == Routed(video.id, Intent.NONE, "name")

    def test_two_names_in_one_phrase_ask_which(self, world: World) -> None:
        lecture, video = world.errand("лекция"), world.errand("видео")

        assert world.route("и лекцию, и видео") == AskRoute((lecture.id, video.id), Intent.NONE)

    def test_reply_to_a_notice_of_the_errand_addresses_it(self, world: World) -> None:
        video = world.errand("видео")
        world.store.link_notice("me", "tg-77", video.id)

        assert world.route("а другое?", reply_to="tg-77") == Routed(video.id, Intent.NONE, "reply")

    def test_wrong_or_foreign_address_is_refused_and_focus_does_not_replace_it(self, world: World) -> None:
        """C11: несуществующая и чужая задача — один и тот же отказ; фокус вместо неверного адреса не подставляется."""
        foreign = world.errand("видео", user="guest")
        mine = world.errand("лекция")

        assert world.route("покажи", errand="nope", focus=mine.id) == Rejected("not_found")
        assert world.route("покажи", errand=foreign.id, focus=mine.id) == Rejected("not_found")

    def test_explicit_address_beats_focus(self, world: World) -> None:
        lecture, video = world.errand("лекция"), world.errand("видео")

        assert world.route("покажи", errand=lecture.id, focus=video.id) == Routed(lecture.id, Intent.NONE, "button")

    def test_finished_errand_can_be_read_but_not_resumed(self, world: World) -> None:
        """C07, C08, G9: «покажи результат видео» — можно; «продолжай видео» после истечения — отказ."""
        video = world.errand("видео", Event.START, Event.SUCCEED)
        lecture = world.errand("лекция", Event.EXPIRE)

        assert world.route("покажи результат видео") == Routed(video.id, Intent.NONE, "name")
        assert world.route("продолжай лекцию") == Rejected("finished")
        assert lecture.state.done


class TestControlWords:
    def test_bare_yes_with_two_approvals_asks_which(self, world: World) -> None:
        """C03: голое «да» при двух «да?» — выбор, ни одно согласие не тратится."""
        lecture, video = world.errand("лекция", *WAITING), world.errand("видео", *WAITING)
        world.asks(lecture, QuestionKind.APPROVAL)
        world.asks(video, QuestionKind.APPROVAL)

        assert world.route("Да") == AskRoute((lecture.id, video.id), Intent.YES)

    def test_bare_yes_with_an_approval_and_a_slot_asks_which(self, world: World) -> None:
        """C04 (ревью АС0 №2): «да» не уходит в регистрацию лишь потому, что второй вопрос — не «да?»."""
        lecture, video = world.errand("лекция", *WAITING), world.errand("видео", *WAITING)
        world.asks(lecture, QuestionKind.APPROVAL)
        world.asks(video, QuestionKind.SLOT)

        assert world.route("да") == AskRoute((lecture.id, video.id), Intent.YES)

    def test_yes_with_a_command_is_not_a_bare_yes(self, world: World) -> None:
        """C04: «Да, включи другое видео» — не согласие: она уходит смысловому разбору."""
        video = world.errand("видео", *WAITING)
        world.asks(video, QuestionKind.APPROVAL)
        world.sorter.answer = AskRoute((video.id,), Intent.NONE)

        assert world.route("Да, включи другое") == AskRoute((video.id,), Intent.NONE)

    def test_yes_to_the_only_approval_goes_to_it(self, world: World) -> None:
        lecture = world.errand("лекция", *WAITING)
        world.asks(lecture, QuestionKind.APPROVAL)

        assert world.route("да") == Routed(lecture.id, Intent.YES, "only")

    def test_yes_with_nothing_asked_is_refused(self, world: World) -> None:
        world.errand("видео")

        assert world.route("да") == Rejected("nothing_to_confirm")

    def test_bare_resume_with_two_paused_asks_which(self, world: World) -> None:
        """C07."""
        lecture = world.errand("лекция", *WAITING, Event.PAUSE)
        video = world.errand("видео", *WAITING, Event.PAUSE)

        assert world.route("продолжай") == AskRoute((lecture.id, video.id), Intent.RESUME)

    def test_named_stop_stops_only_that_errand(self, world: World) -> None:
        """C09."""
        world.errand("лекция", Event.START)
        video = world.errand("видео", Event.START)

        assert world.route("стоп видео") == Routed(video.id, Intent.STOP, "name")

    def test_bare_stop_with_two_errands_asks_which(self, world: World) -> None:
        """C10, решение владельца 22.11.2026: переспросить «какую остановить?», ничего не трогая."""
        lecture, video = world.errand("лекция", Event.START), world.errand("видео", Event.START)

        assert world.route("Стоп") == AskRoute((lecture.id, video.id), Intent.STOP)


class TestFollowUp:
    def test_follow_up_to_the_last_done_errand_goes_there_without_the_model(self, tmp_path: Path) -> None:
        """Открытых задач нет, последняя выполнена только что — уточнение к ней, без вопроса модели (решение владельца)."""
        world = World(tmp_path)
        windows = world.errand("окна", Event.START, Event.SUCCEED)
        world.router = Router(world.store, world.sorter, followable=world.errands.followable)

        assert world.route("А сколько из них браузеров?", focus=windows.id) == Routed(windows.id, Intent.NONE, "follow")
        assert world.sorter.seen == []

    def test_with_open_errands_the_done_one_is_a_card_for_the_model(self, tmp_path: Path) -> None:
        world = World(tmp_path)
        windows = world.errand("окна", Event.START, Event.SUCCEED)
        world.errand("лекция", *WAITING)
        world.router = Router(world.store, world.sorter, followable=world.errands.followable)

        world.route("А сколько из них браузеров?", focus=windows.id)

        assert world.sorter.seen == [("А сколько из них браузеров?", ("лекция", "окна"), windows.id)]


class TestSorter:
    def test_new_command_goes_to_the_sorter_with_cards_only(self, world: World) -> None:
        """C05: «Включи видео X» при единственном вопросе лекции — решает разбор, а не наличие вопроса."""
        lecture = world.errand("лекция", *WAITING)
        world.asks(lecture, QuestionKind.SLOT)

        assert world.route("Включи видео X", focus=lecture.id) == NewErrand()
        assert world.sorter.seen == [("Включи видео X", ("лекция",), lecture.id)]

    def test_ambiguous_reply_asks_which_and_focus_does_not_decide(self, world: World) -> None:
        """C02, C13: «другое название» к обеим — вопрос выбора, даже при фокусе на одной."""
        lecture, video = world.errand("лекция", *WAITING), world.errand("видео", *WAITING)
        world.sorter.answer = AskRoute((lecture.id, video.id), Intent.NONE)

        assert world.route("Другое название — «Архитектура»", focus=video.id) == AskRoute((lecture.id, video.id), Intent.NONE)

    def test_sorter_cannot_invent_an_errand(self, world: World) -> None:
        world.errand("лекция")
        world.sorter.answer = Routed("someone-elses", Intent.NONE, "sorter")

        assert world.route("что-то") == Rejected("not_found")
