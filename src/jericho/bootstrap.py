"""Composition root каркаса: порядок сборки приложения из проекта, названного в окружении.

Саму сборку ведут участки ядра (`core/assembly/`): состояние → модули и навыки → ручки → агент → команды.
Навыки собирают себя сами, каждый в своём `skill.py`. Какой проект собирается, решает переменная
`JERICHO_SETTINGS_MODULE`; что в нём подключено и с какими значениями — его настройки и файлы этой машины
(`~/.config/<имя проекта>/`). Ни одного имени проекта в этом файле нет.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from jericho.core.agent.entry import Attempt
from jericho.core.assembly.agent import Agent, build_agent
from jericho.core.assembly.commands import build_commands as build_core_commands
from jericho.core.assembly.installation import Installation
from jericho.core.assembly.models import build_model_access
from jericho.core.assembly.modules import load_modules, ready_modules
from jericho.core.assembly.skills import SkillSet, build_skills
from jericho.core.assembly.state import State, build_state
from jericho.core.assembly.tools import Toolset, build_toolset
from jericho.core.conf.settings import Settings
from jericho.core.management.base import Command
from jericho.core.modules.registry import InstalledModules


def build_commands(installation: Installation | None = None) -> tuple[Command, ...]:
    """Всё приложение в виде команд терминала: поручение, сервер ручек, проверки — каждая из них команда."""
    installation = installation or Installation.discover(os.environ, Path.home(), sys.executable)
    built = _assemble(installation)
    entry = built.modules.reception(built.agent.handle_phrase, partial(attempt, installation), built.agent.question)
    return build_core_commands(
        built.settings, installation, built.state, built.skills, built.modules, built.toolset, built.agent, entry
    )


def attempt(installation: Installation, errand: str) -> Attempt:
    """Ассистент, собранный для сеанса задачи `errand`, — в том же процессе: импорты уже сделаны, сборка ~0,05 с
    (решение владельца 22.11.2026 для АС1; пул готовых процессов — АС4). Сеанс задачи заводит приём, не эта сборка."""
    child = replace(installation, environment={**installation.environment, Installation.ERRAND_VARIABLE: errand})
    built = _assemble(child)
    return Attempt(built.agent.handle_phrase, built.state.gate)


@dataclass(frozen=True, slots=True)
class _Built:
    settings: Settings
    state: State
    skills: SkillSet
    modules: InstalledModules
    toolset: Toolset
    agent: Agent


def _assemble(installation: Installation) -> _Built:
    """Одна точка сборки: состояние → модули → навыки → ручки → агент. Порядок — условие правильной работы."""
    settings = installation.settings()
    state = build_state(settings, installation)
    state = replace(state, services=replace(state.services, models=build_model_access(settings, state)))
    modules = load_modules(settings)
    skills = build_skills(settings, state, modules)
    ready_modules(modules, settings, state, skills.installed, installation)
    toolset = build_toolset(settings, skills, modules, state)
    return _Built(settings, state, skills, modules, toolset, build_agent(settings, skills, modules, toolset, state, installation))
