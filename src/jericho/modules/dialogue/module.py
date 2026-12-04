"""Модуль ядра «диалог»: следующая фраза может быть ответом на вопрос ассистента."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

from jericho.core.agent.task import TaskLayer
from jericho.core.journal.private_run import PrivateRun
from jericho.core.journal.reply_vault import ReplyVault
from jericho.core.modules.config import ModuleConfig, ModuleServices
from jericho.core.prompting.protocols import PromptContext
from jericho.core.services.adapters.file_lock import FileLock
from jericho.core.services.adapters.json_file import JsonStateFile
from jericho.core.services.locked_list import LockedList
from jericho.core.services.paths import Paths
from jericho.core.tools.dispatcher import ToolMiddleware
from jericho.core.tools.tool import Tool
from jericho.modules.dialogue.adapters.conversation_file import JsonFileConversationMemory
from jericho.modules.dialogue.adapters.snapshot_file import JsonSnapshotStore
from jericho.modules.dialogue.context import RecentExchanges
from jericho.modules.dialogue.coverage import ReadCoverages
from jericho.modules.dialogue.foreign import ForeignReadInRun
from jericho.modules.dialogue.materials import MaterialCapture, RunReadings, SnapshotShelf
from jericho.modules.dialogue.read_context import ReadContext
from jericho.modules.dialogue.settings import DialogueSettings
from jericho.modules.dialogue.task_layer import Conversation
from jericho.modules.dialogue.tools import LastReply


class DialogueModule(ModuleConfig):
    name = "dialogue"

    FILE = "conversation.json"      # в папке сеанса: после выхода из системы разговор не сохраняется
    CONTEXT = "context.json"        # снимки прочитанного — там же
    CONTEXT_LOCK = "context.lock"
    LOCK_WAIT = 5.0

    def ready(self, services: ModuleServices) -> None:
        settings = services.settings.section(self.name, DialogueSettings)
        self._file = services.core.paths.runtime_dir / self.FILE
        self._memory = JsonFileConversationMemory(self._file, timedelta(minutes=settings.minutes))
        self._foreign_read = ForeignReadInRun(services.journal, services.run_id, services.core.foreign)
        self._private = PrivateRun(services.journal, services.run_id)
        self._vault = ReplyVault(JsonStateFile(services.core.paths.runtime_dir / ReplyVault.FILE))
        self._services = services
        runtime, core = services.core.paths.runtime_dir, services.core
        self._shelf = SnapshotShelf(
            LockedList(JsonSnapshotStore(runtime / self.CONTEXT), FileLock(runtime / self.CONTEXT_LOCK, self.LOCK_WAIT)),
            core.clock.now, timedelta(minutes=settings.minutes), settings.context_items, settings.context_kb * 1024,
        )
        # Модель снова увидит прошлые ответы — а в них мог быть чужой текст: учёт начинается с него (ревью R06).
        for exchange in self._memory.recent():
            for source in exchange.foreign:
                services.core.foreign.restore(source)

    def tools(self) -> Sequence[Tool[Any]]:
        return (LastReply(self._vault), ReadContext(self._shelf, self._services.core.user, self._services.run_id))

    def tool_layers(self) -> Sequence[ToolMiddleware]:
        core = self._services.core
        return (MaterialCapture(self._shelf, self._services.run_id, core.user, core.confirmation.attended),)

    def task_layer(self) -> TaskLayer:
        return Conversation(
            self._memory, self._foreign_read, self._private,
            RunReadings(self._shelf, self._services.run_id, self._services.core.user),
            ReadCoverages(self._services.journal, self._services.run_id, self._services.core.user),
        )

    def contexts(self) -> Sequence[PromptContext]:
        return (RecentExchanges(self._memory),)

    def eval_files(self, paths: Paths) -> Sequence[Path]:
        return (paths.runtime_dir / self.FILE, paths.runtime_dir / self.CONTEXT)
