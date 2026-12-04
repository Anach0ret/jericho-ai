"""Модуль ядра «задачи» (`jericho.modules.errands`): подключается строкой в `INSTALLED_MODULES` и в `TASK_MIDDLEWARE`.

Без модуля — всё как раньше (решение Р14: включение с чистого состояния, старые файлы не трогаются). С модулем вход
`ask` отдаёт фразу приёму: тот относит её к задаче и собирает попытку в сеансе этой задачи.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import TYPE_CHECKING

from jericho.core.agent.entry import Attempt, PhraseEntry
from jericho.core.agent.model_question import ModelQuestion
from jericho.core.agent.task import TaskLayer
from jericho.core.management.base import Command
from jericho.core.modules.config import ModuleConfig, ModuleServices
from jericho.core.services.adapters.confirmation_file import JsonFileConfirmationStore
from jericho.core.services.confirmation import ConfirmationGate
from jericho.modules.errands.adapters.sqlite_store import SqliteErrandStore
from jericho.modules.errands.command import ErrandsCommand
from jericho.modules.errands.errands import Errands
from jericho.modules.errands.reception import Reception
from jericho.modules.errands.routing import Router
from jericho.modules.errands.sorter import ModelSorter
from jericho.modules.errands.task_layer import ErrandLayer

if TYPE_CHECKING:
    from jericho.core.agent.handle_phrase import HandlePhrase


class ErrandsModule(ModuleConfig):
    name = "errands"
    FILE = "errands.sqlite3"

    def ready(self, services: ModuleServices) -> None:
        core = services.core
        self._core = core
        self._store = SqliteErrandStore(core.paths.state_dir / self.FILE)
        self._errands = Errands(self._store, core.clock.now)
        self._ttl = timedelta(minutes=services.settings.confirmation_minutes)

    def reception(self, handle_phrase: HandlePhrase, attempt: Callable[[str], Attempt], question: ModelQuestion) -> PhraseEntry | None:
        """Приём — только у сборки пользователя; попытка задачи сама его не ставит (иначе — приём внутри приёма)."""
        if self._core.errand:
            return None
        core = self._core
        router = Router(self._store, ModelSorter(question, self._store, Reception.LOCAL), followable=self._errands.followable)
        return Reception(handle_phrase, attempt, self._gate_of, self._errands, self._store, router, core.paths, core.user, core.clock.now)

    def _gate_of(self, errand: str) -> ConfirmationGate:
        """Шлюз сеанса задачи только для взгляда «ждёт ли вопрос»: подтверждать через него нечего — запуска нет."""
        store = JsonFileConfirmationStore(self._core.paths.for_errand(errand).confirmation, self._ttl, self._core.clock.now)
        return ConfirmationGate(store, run_id="")

    def task_layer(self) -> TaskLayer:
        core = self._core
        return ErrandLayer(self._errands, self._store, core.confirmation, core.user, core.errand, Reception.LOCAL, core.clock.now)

    def commands(self, handle_phrase: HandlePhrase) -> Sequence[Command]:
        return (ErrandsCommand(self._store, self._core.user),)
