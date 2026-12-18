"""Сборка публичного доступа к модели до ready() служб и навыков. Никаких обращений к модели при сборке."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from jericho.core.agent.model_choice import ModelChoiceFile
from jericho.core.agent.protocols import AgentBackend
from jericho.core.assembly.agent import model_choices
from jericho.core.assembly.state import State
from jericho.core.backends.config import BackendLoader, BackendServices
from jericho.core.conf.settings import Settings
from jericho.core.models.access import ModelAccess, ModelCallError
from jericho.core.models.journal import ModelCallJournal
from jericho.core.services.phrase_deadline import PhraseDeadline
from jericho.core.tools.dispatcher import ToolDispatcher


@dataclass(frozen=True, slots=True)
class ConfiguredModels:
    settings: Settings
    default_model: str | None = None

    def create(
        self, schema: Mapping[str, object], check: Callable[[Mapping[str, object]], object],
        model: str | None, deadline: PhraseDeadline, journal: ModelCallJournal,
    ) -> AgentBackend:
        if model is not None and model not in self.settings.agent.models:
            raise ModelCallError("unknown_model", "model profile is not configured — add its name to agent.models")
        chosen = self.default_model if model is None else model
        choice = self.settings.agent.models.get(chosen) if chosen is not None else None
        journal.selected(choice.backend if choice else self.settings.agent.backend, chosen if choice and chosen else "")
        loader = BackendLoader()
        settings = model_choices(self.settings, loader).applied(chosen)
        if not settings.agent.backend:
            raise ModelCallError("not_configured", "no model backend — set agent.backend in project settings")
        backend = loader.load(settings.agent.backend)
        # Отдельный экземпляр на каждый вызов. Даже диспетчер не получает ручек проекта; CLI не запускает MCP.
        backend.ready(BackendServices(
            settings=settings, tools=(), dispatcher=ToolDispatcher(), reply_schema=schema,
            launch=(), child_environment={}, check_reply=check, deadline=deadline, plain=True,
        ))
        return backend.backend()


def build_model_access(settings: Settings, state: State) -> ModelAccess:
    models = ConfiguredModels(settings, ModelChoiceFile(state.files.model_choice).current())
    return ModelAccess(models, timeout=settings.agent.timeout, deadline=state.phrase_deadline)
