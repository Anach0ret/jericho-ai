"""Модуль задач в сборке (АС1, подзадача 3a): вход `ask` → приём → попытка в сеансе своей задачи."""

import argparse
import sys
from pathlib import Path

import pytest

from jericho.bootstrap import build_commands
from jericho.core.assembly.installation import Installation
from jericho.core.management.base import Command
from jericho.core.services.paths import Paths
from jericho.modules.errands.adapters.sqlite_store import SqliteErrandStore
from jericho.modules.errands.entities import State


class Assistant:
    def __init__(self, tmp_path: Path) -> None:
        self.environment = {
            Installation.SETTINGS_VARIABLE: "tests.core.sample_settings",
            Installation.CONFIGURATION_VARIABLE: "WithErrands",
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_RUNTIME_DIR": str(tmp_path / "run"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
        }
        self.installation = Installation.discover(self.environment, tmp_path, sys.executable)
        self.paths = Paths.under(self.installation.settings().state_name, self.installation.dirs)
        self.store = SqliteErrandStore(self.paths.state_dir / "errands.sqlite3")

    def command(self, name: str) -> Command:
        return next(command for command in build_commands(self.installation) if command.name == name)

    def ask(self, phrase: str, capsys: pytest.CaptureFixture[str]) -> str:
        self.command("ask").run(argparse.Namespace(phrase=phrase))
        return capsys.readouterr().out.strip()

    def errands(self) -> dict[str, State]:
        return {errand.name: errand.state for errand in [*self.store.active(""), *self.store.recent_done("")]}


@pytest.fixture
def assistant(tmp_path: Path) -> Assistant:
    return Assistant(tmp_path)


class TestReception:
    def test_each_phrase_without_address_is_an_errand_in_its_own_session(self, assistant: Assistant, capsys: pytest.CaptureFixture[str]) -> None:
        asked = assistant.ask("Запиши меня на лекцию", capsys)
        done = assistant.ask("Включи видео", capsys)

        assert "«лекция» · На какое время записать?" in asked        # имя дала модель в ответе попытки
        assert "«видео» · Сделал" in done
        assert assistant.errands() == {"лекция": State.WAITING_USER, "видео": State.SUCCEEDED}
        sessions = sorted(path.name for path in (assistant.paths.runtime_dir / Paths.ERRANDS).iterdir())
        assert len(sessions) == 2      # у каждой задачи — свой сеанс: свой разговор и свой «да?»

    def test_conversation_of_one_errand_does_not_see_the_other(self, assistant: Assistant, capsys: pytest.CaptureFixture[str]) -> None:
        """C12: разговор лекции не знает о видео."""
        assistant.ask("Запиши меня на лекцию", capsys)
        assistant.ask("Включи видео", capsys)

        texts = {path.parent.name: path.read_text(encoding="utf-8") for path in (assistant.paths.runtime_dir / Paths.ERRANDS).glob("*/*.json")}
        lecture = next(text for text in texts.values() if "лекцию" in text)
        assert "видео" not in lecture

    def test_bare_stop_stops_the_only_open_errand(self, assistant: Assistant, capsys: pytest.CaptureFixture[str]) -> None:
        assistant.ask("Запиши меня на лекцию", capsys)
        assistant.ask("Включи видео", capsys)

        assert "Остановил задачу «лекция»" in assistant.ask("стоп", capsys)
        assert assistant.errands()["лекция"] is State.CANCELLED

    def test_errands_command_lists_them(self, assistant: Assistant, capsys: pytest.CaptureFixture[str]) -> None:
        assistant.ask("Запиши меня на лекцию", capsys)
        assistant.command("errands").run(argparse.Namespace())

        assert "лекция · waiting_user · ред. 1 · Запиши меня на лекцию" in capsys.readouterr().out

    def test_name_in_the_phrase_addresses_the_errand_without_asking_the_model(self, assistant: Assistant, capsys: pytest.CaptureFixture[str]) -> None:
        """C01: «для лекции — …» — адрес по имени, которое дала модель; смыслового разбора нет."""
        assistant.ask("Запиши меня на лекцию", capsys)
        assistant.ask("Включи видео", capsys)

        assert "«лекция» · На какое время записать?" in assistant.ask("Для лекции — в 10 утра", capsys)

    def test_follow_up_after_a_done_errand_stays_in_its_conversation(self, assistant: Assistant, capsys: pytest.CaptureFixture[str]) -> None:
        """Живая проба 22.11.2026: «А сколько из них браузеров?» после «Какие окна открыты?» — в ту же задачу, к её
        разговору и прочитанному (снимки задачи 113 лежат в её сеансе), а не в новую пустую."""
        assistant.ask("Какие окна открыты?", capsys)

        assert "«видео» · Сделал" in assistant.ask("А сколько из них браузеров?", capsys)     # имя дал сценарий
        assert assistant.errands() == {"видео": State.SUCCEEDED}                              # задача одна
        (conversation,) = (assistant.paths.runtime_dir / Paths.ERRANDS).glob("*/conversation.json")
        text = conversation.read_text(encoding="utf-8")
        assert "Какие окна открыты?" in text and "А сколько из них браузеров?" in text
