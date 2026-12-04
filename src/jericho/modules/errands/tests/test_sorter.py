"""Смысловой разбор моделью: только карточки, ответ — подсказка, неразборчивое — переспросить."""

from datetime import datetime
from pathlib import Path

import pytest

from jericho.core.agent.forms import Brief
from jericho.core.agent.model_question import ModelQuestion
from jericho.core.services.phrase_deadline import PhraseDeadline
from jericho.core.testing import FakeBackend
from jericho.modules.errands.adapters.sqlite_store import SqliteErrandStore
from jericho.modules.errands.entities import Errand
from jericho.modules.errands.errands import Errands
from jericho.modules.errands.routing import AskRoute, Intent, NewErrand, Routed
from jericho.modules.errands.sorter import ModelSorter

NOON = datetime(2026, 11, 22, 12, 0)


def cards(tmp_path: Path) -> tuple[SqliteErrandStore, list[Errand]]:
    store = SqliteErrandStore(tmp_path / "errands.sqlite3")
    errands = Errands(store, lambda: NOON)
    return store, [errands.create("", "лекция", "Запиши на лекцию"), errands.create("", "видео", "Включи видео Python X")]


def sorter(store: SqliteErrandStore, answer: dict[str, object]) -> tuple[ModelSorter, FakeBackend]:
    backend = FakeBackend(answer)
    return ModelSorter(ModelQuestion(backend, Brief(), PhraseDeadline(30)), store, "local"), backend


@pytest.mark.parametrize(("message", "expected"), [("new", "new"), ("2", "video"), ("?1,2", "ask-both"), ("не знаю", "ask-both")])
def test_verdict_of_the_model_becomes_a_route(tmp_path: Path, message: str, expected: str) -> None:
    store, (lecture, video) = cards(tmp_path)
    routes = {"new": NewErrand(), "video": Routed(video.id, Intent.NONE, "sorter"), "ask-both": AskRoute((lecture.id, video.id), Intent.NONE)}

    assert sorter(store, {"status": "done", "message": message})[0].sort("а другое?", [lecture, video], focus=video.id) == routes[expected]


def test_model_sees_only_cards_and_the_phrase(tmp_path: Path) -> None:
    store, (lecture, video) = cards(tmp_path)
    routing, backend = sorter(store, {"status": "done", "message": "new"})

    routing.sort("а другое?", [lecture, video], focus=video.id)

    (_, phrase), = backend.asked
    assert phrase == "Задачи:\n1. «лекция» — Запиши на лекцию\n2. «видео» — Включи видео Python X; последняя\n\nРеплика: а другое?"


def test_without_open_errands_the_model_is_not_asked(tmp_path: Path) -> None:
    store, _ = cards(tmp_path)
    routing, backend = sorter(store, {"status": "done", "message": "1"})

    assert routing.sort("включи музыку", [], focus="") == NewErrand() and backend.asked == []
