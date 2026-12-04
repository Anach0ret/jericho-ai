"""Переходы задачи — таблица T плана 104 §10.1. Неописанный переход запрещён: отказ с кодом, а не молчаливое «то же»."""

from __future__ import annotations

from jericho.modules.errands.entities import ACTIVE, Event, State

_WAITING = (State.WAITING_USER, State.WAITING_RESOURCE, State.WAITING_DEVICE)

TABLE: dict[tuple[State, Event], State] = {
    (State.QUEUED, Event.START): State.RUNNING,                                       # T02
    (State.RUNNING, Event.ASK): State.WAITING_USER,                                   # T03
    (State.RUNNING, Event.WAIT_RESOURCE): State.WAITING_RESOURCE,                     # T04
    (State.RUNNING, Event.WAIT_DEVICE): State.WAITING_DEVICE,                         # T04
    (State.WAITING_USER, Event.ANSWER): State.QUEUED,                                 # T05
    (State.WAITING_RESOURCE, Event.AVAILABLE): State.QUEUED,                          # T06
    (State.WAITING_DEVICE, Event.AVAILABLE): State.QUEUED,                            # T06
    (State.WAITING_USER, Event.PAUSE): State.PAUSED,                                  # T08
    (State.QUEUED, Event.PAUSE): State.PAUSED,                                        # T08
    (State.PAUSED, Event.RESUME): State.QUEUED,                                       # T09
    (State.RUNNING, Event.SUCCEED): State.SUCCEEDED,                                  # T13
    (State.RUNNING, Event.FAIL): State.FAILED,                                        # T14
    (State.RUNNING, Event.PROGRESS): State.RUNNING,                                   # T22
    (State.CANCEL_REQUESTED, Event.CANCEL): State.CANCEL_REQUESTED,                   # повтор отмены безопасен (C09)
    (State.RUNNING, Event.EXPIRE): State.CANCEL_REQUESTED,                            # T18: работающую сначала остановить
    # T26 (живая проба 22.11.2026, решение владельца): «а сколько из них браузеров?» после выполненной задачи — в неё же,
    # к её разговору и прочитанному. Только в окне после выполнения: проверяет `Errands.follow`, а не таблица.
    (State.SUCCEEDED, Event.FOLLOW_UP): State.QUEUED,
    **{(state, Event.REVISE): State.QUEUED for state in ACTIVE},                      # T07
    **{(state, Event.CANCEL): State.CANCEL_REQUESTED for state in ACTIVE},            # T10
    **{(state, Event.EXPIRE): State.EXPIRED for state in (State.QUEUED, State.PAUSED, *_WAITING)},   # T18
}


class TransitionRefused(Exception):
    """Перехода нет в таблице. `code` — для журнала и ответа: что пытались и из какого состояния."""

    def __init__(self, state: State, event: Event) -> None:
        self.code = "transition_refused"
        super().__init__(f"{event.value} is not allowed while the errand is {state.value}")


def next_state(state: State, event: Event) -> State:
    """Новое состояние по таблице T; `STOPPED` — отдельно: итог зависит от причины остановки (`stopped`)."""
    found = TABLE.get((state, event))
    if found is None:
        raise TransitionRefused(state, event)
    return found


def stopped(state: State, reason: str) -> State:
    """T11: исполнитель остановлен или его не было. Остановка по сроку — `expired`, по просьбе — `cancelled`."""
    if state is not State.CANCEL_REQUESTED:
        raise TransitionRefused(state, Event.STOPPED)
    return State.EXPIRED if reason == Event.EXPIRE else State.CANCELLED
