"""Снимки прочитанного: ровно то, что модель получила от ручки чтения, — для следующих фраз разговора (задача 113).

Сводка ассистента не доказывает, что в чате не было упоминания, а повторное чтение даст другую выборку: источник
меняется. Поэтому хранится сам ответ ручки, помеченный `Material`, — в папке сеанса, недолго и под пределами.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from jericho.core.services.ids import short_id
from jericho.core.services.locked_list import LockedList
from jericho.core.tools.dispatcher import CallHandler, ToolCall
from jericho.core.tools.material import Coverage, Material, ResultLabels
from jericho.core.tools.result import ToolResult
from jericho.modules.dialogue.coverage import ContextRead, ReadReceipt


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Снимок одной выдачи. `data` — ответ ручки текстом JSON без `memo`; `whole` — сохранён целиком (больше предела —
    только начало, и это видно, а не молча). `runs` — запуски фраз, которые его создали или перечитали: по ним обмен
    разговора связывается со снимком в процессе фразы, а пишет снимок процесс ручек (сервер ручек CLI-бэкенда)."""

    id: str
    user: str
    time: datetime
    kind: str
    source: str
    coverage: Coverage
    labels: ResultLabels
    data: str
    whole: bool
    runs: tuple[str, ...]

    def card(self) -> str:
        """Строка карточки — без названия, адреса и содержимого: только id, вид, покрытие и время."""
        stored = "" if self.whole else ", сохранено не полностью"
        return f"{self.id} — {self.kind}, {self.coverage.words()}, {self.time:%H:%M}{stored}"


class SnapshotShelf:
    """Снимки под замком (пишут разные процессы): не старше `ttl`, не больше `limit`, снимок не больше `size` байт."""

    PREFIX = "ctx-"

    def __init__(self, items: LockedList[Snapshot], now: Callable[[], datetime], ttl: timedelta, limit: int, size: int) -> None:
        self._items = items
        self._now = now
        self._ttl = ttl
        self._limit = limit
        self._size = size

    def keep(
        self, run: str, user: str, material: Material, labels: ResultLabels, data: dict[str, object], *, text_only: bool = True,
    ) -> Snapshot:
        text = json.dumps(data, ensure_ascii=False, default=str)
        part = text.encode()[: self._size].decode(errors="ignore")
        snapshot = Snapshot(
            f"{self.PREFIX}{short_id(size=16)}", user, self._now(), material.kind, material.source, material.coverage, labels,
            part, part == text and text_only, (run,),
        )
        with self._items.changing() as items:
            items[:] = [*self._fresh(items), snapshot][-self._limit :]
        return snapshot

    def of_run(self, run: str, user: str) -> tuple[str, ...]:
        """Снимки, созданные или перечитанные в этой фразе, — ссылки её обмена разговора."""
        return tuple(item.id for item in self._live() if run in item.runs and item.user == user)

    def alive(self, ids: tuple[str, ...], user: str) -> list[Snapshot]:
        """Из этих снимков — ещё живые, по порядку."""
        found = {item.id: item for item in self._live() if item.user == user}
        return [found[item] for item in ids if item in found]

    def take(self, snapshot: str, user: str, run: str) -> Snapshot | None:
        """Снимок для выдачи этому пользователю; перечитан этой фразой — её обмен тоже на него ссылается. Чужой,
        неизвестный или устаревший — None."""
        with self._items.changing() as items:
            items[:] = self._fresh(items)
            for index, item in enumerate(items):
                if item.id == snapshot and item.user == user:
                    if run not in item.runs:
                        items[index] = replace(item, runs=(*item.runs, run))
                    return items[index]
        return None

    def _fresh(self, items: list[Snapshot]) -> list[Snapshot]:
        oldest = self._now() - self._ttl
        return [item for item in items if item.time >= oldest]

    def _live(self) -> list[Snapshot]:
        with self._items.changing() as items:
            items[:] = self._fresh(items)
            return list(items)


class MaterialCapture:
    """Слой ручек модуля: ответ, помеченный материалом, — снимком. Только при человеке рядом: фоновая работа и задача по
    расписанию предмет разговора не меняют. Слой стоит внутри диспетчера после политики: снимок — только допущенного.

    Передающие ручки (`relays`) снимок не дублируют: исходный вызов проходит тот же диспетчер и уже сохранён.

    Метки снимка не мягче ручки: личные поля ручки или её ответа — `private`, `Tool.local` — `local`,
    источники чужого текста — из материала."""

    def __init__(self, shelf: SnapshotShelf, run: str, user: str, attended: bool) -> None:
        self._shelf = shelf
        self._run = run
        self._user = user
        self._attended = attended

    def __call__(self, handle: CallHandler) -> CallHandler:
        def captured(call: ToolCall) -> ToolResult:
            result = handle(call)
            if result.ok and result.material is not None and self._attended and not call.tool.relays:
                snapshot = self._shelf.keep(
                    self._run, self._user, result.material, self._labels(call, result, result.material), self._data(result),
                    text_only=not result.images,
                )
                ReadReceipt(snapshot.id, snapshot.coverage, snapshot.whole).record(self._run, self._user)
            elif result.ok and isinstance(result, ContextRead) and result.receipt is not None and self._attended and not call.tool.relays:
                result.receipt.record(self._run, self._user)
            return result
        return captured

    @staticmethod
    def _labels(call: ToolCall, result: ToolResult, material: Material) -> ResultLabels:
        given = result.labels or ResultLabels()
        private = bool(call.tool.private) or bool(call.tool.private_in(result)) or given.private
        return ResultLabels(private, call.tool.local or given.local, tuple(sorted({*material.foreign, *given.foreign})))

    @staticmethod
    def _data(result: ToolResult) -> dict[str, object]:
        return {key: value for key, value in result.data.items() if key != "memo"}


class RunReadings:
    """Прочитанное глазами процесса фразы: какие снимки — её (по запуску) и карточка живых для следующей фразы."""

    CARD = (
        "[Недавно прочитано: {cards}. Вопрос без своего предмета («про меня?», «кто писал…?», «что решили?») — о "
        "прочитанном: открой read_context с его id, а не память и не свою сводку. Прочитанного несколько и неясно, о "
        "каком, — уточни. Явно другая команда — выполняй её.]"
    )

    def __init__(self, shelf: SnapshotShelf, run: str, user: str = "") -> None:
        self._shelf = shelf
        self._run = run
        self._user = user

    def ids(self) -> tuple[str, ...]:
        return self._shelf.of_run(self._run, self._user)

    def card(self, ids: tuple[str, ...]) -> str:
        """Карточка живых снимков из этих; ни одного — пусто."""
        alive = self._shelf.alive(tuple(dict.fromkeys(ids)), self._user)
        return self.CARD.format(cards="; ".join(item.card() for item in alive)) if alive else ""
