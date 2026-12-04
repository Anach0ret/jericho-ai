"""Задача, её вопросы и входящие реплики — как в схеме состояний (план 104 §10.1: таблицы T, V, M, Q, F)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class State(StrEnum):
    """Состояние задачи (таблица T). Ожидание бывает трёх причин — у каждой свой выход."""

    QUEUED = "queued"
    RUNNING = "running"
    WAITING_USER = "waiting_user"
    WAITING_RESOURCE = "waiting_resource"
    WAITING_DEVICE = "waiting_device"
    PAUSED = "paused"
    CANCEL_REQUESTED = "cancel_requested"     # запрос остановки, а не доказанная остановка
    NEEDS_RECONCILIATION = "needs_reconciliation"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"

    @property
    def active(self) -> bool:
        return self in ACTIVE

    @property
    def done(self) -> bool:
        return self in DONE


ACTIVE = frozenset({State.QUEUED, State.RUNNING, State.WAITING_USER, State.WAITING_RESOURCE, State.WAITING_DEVICE, State.PAUSED})
DONE = frozenset({State.SUCCEEDED, State.FAILED, State.CANCELLED, State.EXPIRED})


class Event(StrEnum):
    """Что меняет состояние задачи; строки таблицы T — в `transitions.py`."""

    START = "start"                   # T02: выдана попытка
    ASK = "ask"                       # T03: задан вопрос человеку
    WAIT_RESOURCE = "wait_resource"   # T04
    WAIT_DEVICE = "wait_device"       # T04
    ANSWER = "answer"                 # T05: ответ принят, цель та же
    AVAILABLE = "available"           # T06: ресурс или устройство снова доступны
    REVISE = "revise"                 # T07: изменена цель — новая редакция
    PAUSE = "pause"                   # T08: долго нет ответа
    RESUME = "resume"                 # T09: «продолжай»
    CANCEL = "cancel"                 # T10
    STOPPED = "stopped"               # T11: исполнитель остановлен или его не было
    SUCCEED = "succeed"               # T13
    FAIL = "fail"                     # T14
    EXPIRE = "expire"                 # T18: истёк срок задачи
    PROGRESS = "progress"             # T22: прогресс текущей попытки — цель не меняется
    FOLLOW_UP = "follow_up"           # T26: уточнение к недавно выполненной задаче — её открывают заново (окно — `Errands`)


@dataclass(frozen=True, slots=True)
class Errand:
    """Долговечная задача одного пользователя. `revision` растёт только от изменения цели (V02), `version` — от любой
    записи (CAS, G5): запись прогресса не отзывает действующее поручение."""

    id: str
    user: str
    name: str                 # короткое имя для человека: «видео», «лекция»
    goal: str                 # цель текущей редакции
    revision: int
    state: State
    version: int
    created: datetime
    touched: datetime         # последнее событие задачи: от него считается пауза
    expires: datetime         # абсолютный срок задачи (Р14: сутки)
    reason: str = ""          # почему запрошена остановка: «cancel» или «expire»


class QuestionKind(StrEnum):
    ROUTE = "route"           # «к какой задаче?» — вопрос разговора, задачи им не меняются
    SLOT = "slot"             # задаче нужны данные: «какое видео?»
    APPROVAL = "approval"     # «да?» на действие задачи


class QuestionStatus(StrEnum):
    OPEN = "open"
    ANSWERED = "answered"
    REVOKED = "revoked"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class Question:
    id: str
    user: str
    conversation: str
    kind: QuestionKind
    text: str
    asked: datetime
    errand: str = ""                       # чей вопрос; у ROUTE — пусто: он принадлежит разговору
    candidates: tuple[str, ...] = ()       # у ROUTE — из каких задач выбирать
    message: str = ""                      # у ROUTE — реплика, которая ждёт адреса
    status: QuestionStatus = QuestionStatus.OPEN


@dataclass(frozen=True, slots=True)
class Incoming:
    """Входящая реплика с проверенным источником (M01). Адрес из транспорта — подсказка коду, а не право."""

    id: str                     # номер доставки: повтор с тем же номером не применяется второй раз (M08)
    user: str
    conversation: str           # разговор или устройство: фокус и вопросы выбора — его
    text: str
    received: datetime
    errand: str = ""            # явный адрес: кнопка, карточка
    reply_to: str = ""          # reply на сообщение транспорта: если это уведомление задачи — адрес
    focus: str = ""             # снимок фокуса на начало ввода (C13): подсказка маршрутизатору, не адрес
