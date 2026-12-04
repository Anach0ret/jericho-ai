"""Задачи пользователя: завести, перевести по таблице T, убрать по сроку. Переход и отзыв вопросов — одной записью."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta

from jericho.modules.errands.entities import Errand, Event, State
from jericho.modules.errands.protocols import ErrandStore
from jericho.modules.errands.transitions import TransitionRefused, next_state, stopped

# Изменение цели, отмена и срок отзывают открытые вопросы задачи (Q05): ответ на старый вопрос не должен ничего решить.
_REVOKING = frozenset({Event.REVISE, Event.CANCEL, Event.EXPIRE})


class Errands:
    """Сроки — решение владельца 22.11.2026 (Р14): без ответа час — пауза, сутки — задача истекла вместе с согласиями."""

    LIFETIME = timedelta(hours=24)
    PAUSE_AFTER = timedelta(hours=1)
    PLACEHOLDER = "задача"      # имя до ответа модели; её имя — поле `errand` формы ответа попытки
    FOLLOW_WINDOW = timedelta(minutes=10)   # сколько выполненную задачу можно продолжить — как живёт память разговора

    def __init__(self, store: ErrandStore, now: Callable[[], datetime], new_id: Callable[[], str] = lambda: uuid.uuid4().hex[:12]) -> None:
        self._store = store
        self._now = now
        self._new_id = new_id

    def create(self, user: str, name: str, goal: str) -> Errand:
        """T01: новая цель — новая задача, редакция 1. Имя, уже занятое активной задачей, получает номер: «видео 2»."""
        now = self._now()
        errand = Errand(
            id=self._new_id(), user=user, name=self._free_name(user, name.strip().lower() or self.PLACEHOLDER), goal=goal, revision=1,
            state=State.QUEUED, version=1, created=now, touched=now, expires=now + self.LIFETIME,
        )
        self._store.add(errand)
        return errand

    def apply(self, errand: Errand, event: Event, goal: str = "") -> Errand:
        """Переход по таблице T. Чужая версия — `VersionConflict`: перечитать задачу и решить заново (G5)."""
        changed = self._changed(errand, event, goal)
        self._store.save(changed, errand.version, revoke_questions=event in _REVOKING)
        return changed

    def named(self, errand: Errand) -> bool:
        return errand.name.split(" ")[0] != self.PLACEHOLDER

    def rename(self, errand: Errand, name: str) -> Errand:
        """Имя от модели вместо временного: занятое другой активной задачей — с номером."""
        free = self._free_name(errand.user, name.strip().lower(), besides=errand.id)
        renamed = replace(errand, name=free, version=errand.version + 1)
        self._store.save(renamed, errand.version)
        return renamed

    def followable(self, user: str) -> Sequence[Errand]:
        """Выполненные недавно — к ним ещё может относиться уточнение (T26)."""
        now = self._now()
        return [errand for errand in self._store.recent_done(user) if self._in_window(errand, now)]

    def follow(self, errand: Errand) -> Errand:
        """T26: открыть выполненную задачу заново — только в окне после выполнения; позже — новая задача."""
        if not self._in_window(errand, self._now()):
            raise TransitionRefused(errand.state, Event.FOLLOW_UP)
        return self.apply(errand, Event.FOLLOW_UP)

    def _in_window(self, errand: Errand, now: datetime) -> bool:
        return errand.state is State.SUCCEEDED and now - errand.touched <= self.FOLLOW_WINDOW

    def finished(self, user: str) -> Sequence[Errand]:
        """Законченные, чьи сутки прошли: их сеанс и карточку пора убрать. До того «покажи результат» ещё работает (T20)."""
        now = self._now()
        return [errand for errand in self._store.recent_done(user) if now >= errand.expires]

    def tidy(self, user: str) -> Sequence[Errand]:
        """Истёкшие — в `expired` (работающие — через остановку), молчащие дольше часа — на паузу. Что изменилось."""
        now = self._now()
        changed: list[Errand] = []
        for errand in self._store.active(user):
            if now >= errand.expires:
                changed.append(self.apply(errand, Event.EXPIRE))
            elif errand.state in (State.WAITING_USER, State.QUEUED) and now - errand.touched >= self.PAUSE_AFTER:
                changed.append(self.apply(errand, Event.PAUSE))
        return changed

    def _changed(self, errand: Errand, event: Event, goal: str) -> Errand:
        base = replace(errand, version=errand.version + 1, touched=self._now())
        if event is Event.STOPPED:
            return replace(base, state=stopped(errand.state, errand.reason))
        state = next_state(errand.state, event)
        if event is Event.REVISE:
            return replace(base, state=state, revision=errand.revision + 1, goal=goal or errand.goal)
        if event in (Event.CANCEL, Event.EXPIRE) and state is State.CANCEL_REQUESTED:
            return replace(base, state=state, reason=errand.reason or event.value)
        return replace(base, state=state)

    def _free_name(self, user: str, name: str, besides: str = "") -> str:
        taken = {errand.name for errand in self._store.active(user) if errand.id != besides}
        if name not in taken:
            return name
        return next(f"{name} {number}" for number in range(2, len(taken) + 3) if f"{name} {number}" not in taken)
