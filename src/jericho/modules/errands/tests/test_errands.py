"""Задачи: переходы по таблице T, версия (CAS), отзыв вопросов, сроки (план 104 §10.1, Р14)."""

import sys
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from jericho.modules.errands.adapters.sqlite_store import SqliteErrandStore
from jericho.modules.errands.entities import Event, Incoming, Question, QuestionKind, QuestionStatus, State
from jericho.modules.errands.errands import Errands
from jericho.modules.errands.protocols import VersionConflict
from jericho.modules.errands.transitions import TABLE, TransitionRefused, next_state

NOON = datetime(2026, 11, 22, 12, 0)


class Clock:
    def __init__(self) -> None:
        self.now = NOON

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def store(tmp_path: Path) -> SqliteErrandStore:
    return SqliteErrandStore(tmp_path / "errands.sqlite3")


def numbered() -> Callable[[], str]:
    counter = iter(range(1, 100))
    return lambda: f"e{next(counter)}"


class TestTransitions:
    def test_transition_that_is_not_in_the_table_is_refused(self) -> None:
        with pytest.raises(TransitionRefused, match="resume is not allowed while the errand is running"):
            next_state(State.RUNNING, Event.RESUME)

    def test_finished_errand_cannot_be_continued_or_revised(self) -> None:
        """T19: у завершённой задачи нет выхода — кроме уточнения к выполненной (T26, окно держит `Errands.follow`)."""
        exits = {(state, event) for (state, event) in TABLE if state.done}
        assert exits == {(State.SUCCEEDED, Event.FOLLOW_UP)}

    def test_progress_does_not_change_the_state(self) -> None:
        assert next_state(State.RUNNING, Event.PROGRESS) is State.RUNNING


class TestErrands:
    def test_new_errand_is_queued_with_first_revision_and_a_day_to_live(self, store: SqliteErrandStore) -> None:
        errand = Errands(store, Clock(), numbered()).create("me", "Видео", "Включи видео Python X")

        assert (errand.state, errand.revision, errand.name, errand.expires - errand.created) == (State.QUEUED, 1, "видео", timedelta(hours=24))
        assert store.get("me", errand.id) == errand

    def test_busy_name_gets_a_number(self, store: SqliteErrandStore) -> None:
        errands = Errands(store, Clock(), numbered())
        errands.create("me", "видео", "X")

        assert errands.create("me", "видео", "Y").name == "видео 2"

    def test_revise_bumps_the_revision_and_revokes_open_questions(self, store: SqliteErrandStore) -> None:
        """C01, Q05: «вместо X поставь Y» — редакция +1, вопрос старой редакции больше ничего не решает."""
        errands = Errands(store, Clock(), numbered())
        video = errands.create("me", "видео", "Включи видео Python X")
        store.ask(Question("q1", "me", "chat-1", QuestionKind.APPROVAL, "Открыть X?", NOON, errand=video.id))

        revised = errands.apply(video, Event.REVISE, goal="Включи видео Python Y")

        assert (revised.revision, revised.goal, revised.state) == (2, "Включи видео Python Y", State.QUEUED)
        assert store.open_questions("me", "chat-1") == []

    def test_answer_keeps_the_revision(self, store: SqliteErrandStore) -> None:
        errands = Errands(store, Clock(), numbered())
        video = errands.apply(errands.apply(errands.create("me", "видео", "X"), Event.START), Event.ASK)

        assert errands.apply(video, Event.ANSWER).revision == 1

    def test_stale_version_is_a_conflict_not_an_overwrite(self, store: SqliteErrandStore) -> None:
        """G5, C18: правка не теряется из-за записи прогресса — проигравший перечитывает."""
        errands = Errands(store, Clock(), numbered())
        running = errands.apply(errands.create("me", "видео", "X"), Event.START)
        errands.apply(running, Event.PROGRESS)

        with pytest.raises(VersionConflict, match="read it again"):
            errands.apply(running, Event.REVISE, goal="Y")

    def test_cancel_of_running_waits_for_the_stop_and_is_safe_to_repeat(self, store: SqliteErrandStore) -> None:
        """C09: «отменено» — только после остановки; повтор отмены ничего не ломает."""
        errands = Errands(store, Clock(), numbered())
        requested = errands.apply(errands.apply(errands.create("me", "видео", "X"), Event.START), Event.CANCEL)
        again = errands.apply(requested, Event.CANCEL)

        assert (requested.state, again.state) == (State.CANCEL_REQUESTED, State.CANCEL_REQUESTED)
        assert errands.apply(again, Event.STOPPED).state is State.CANCELLED

    def test_tidy_pauses_the_silent_and_expires_the_old(self, store: SqliteErrandStore) -> None:
        clock = Clock()
        errands = Errands(store, clock, numbered())
        silent = errands.apply(errands.apply(errands.create("me", "лекция", "A"), Event.START), Event.ASK)
        running = errands.apply(errands.create("me", "видео", "B"), Event.START)

        clock.now = NOON + timedelta(hours=1)
        assert {errand.state for errand in errands.tidy("me")} == {State.PAUSED}
        clock.now = NOON + timedelta(hours=25)
        changed = {errand.id: errand for errand in errands.tidy("me")}

        assert changed[silent.id].state is State.EXPIRED
        assert changed[running.id].state is State.CANCEL_REQUESTED       # работающую — сначала остановить (T18)
        assert errands.apply(changed[running.id], Event.STOPPED).state is State.EXPIRED


class TestFollowUp:
    def test_done_errand_can_be_followed_up_only_within_ten_minutes(self, store: SqliteErrandStore) -> None:
        """T26 (живая проба 22.11.2026): «а сколько из них браузеров?» — в выполненную задачу, но только сразу после."""
        clock = Clock()
        errands = Errands(store, clock, numbered())
        done = errands.apply(errands.apply(errands.create("me", "окна", "Какие окна открыты?"), Event.START), Event.SUCCEED)

        clock.now = NOON + timedelta(minutes=9)
        assert errands.followable("me") == [done]
        reopened = errands.follow(done)
        assert (reopened.state, reopened.revision) == (State.QUEUED, 1)       # та же цель — та же редакция

        late = errands.apply(errands.apply(reopened, Event.START), Event.SUCCEED)
        clock.now += timedelta(minutes=11)
        assert errands.followable("me") == []
        with pytest.raises(TransitionRefused):
            errands.follow(late)


class TestStore:
    def test_errand_of_another_user_does_not_exist_for_you(self, store: SqliteErrandStore) -> None:
        video = Errands(store, Clock(), numbered()).create("me", "видео", "X")

        assert store.get("guest", video.id) is None and store.active("guest") == []

    def test_repeated_delivery_is_recognised(self, store: SqliteErrandStore) -> None:
        """M08: тот же номер доставки второй раз не применяется."""
        message = Incoming("m1", "me", "chat-1", "да", NOON)

        assert store.remember(message) is True
        assert store.remember(message) is False

    def test_route_question_belongs_to_its_conversation(self, store: SqliteErrandStore) -> None:
        store.ask(Question("q1", "me", "chat-1", QuestionKind.ROUTE, "К какой?", NOON, candidates=("a", "b"), message="m1"))
        store.ask(Question("q2", "me", "chat-1", QuestionKind.SLOT, "Какое видео?", NOON, errand="b"))

        assert [question.id for question in store.open_questions("me", "chat-2")] == ["q2"]
        store.close_question("me", "q1", QuestionStatus.ANSWERED)
        assert [question.id for question in store.open_questions("me", "chat-1")] == ["q2"]

    @pytest.mark.skipif(sys.platform == "win32", reason="права 0600/0700 — POSIX; на Windows — профиль пользователя")
    def test_file_is_closed_to_others(self, store: SqliteErrandStore, tmp_path: Path) -> None:
        store.focus("me", "chat-1")

        assert (tmp_path / "errands.sqlite3").stat().st_mode & 0o077 == 0
