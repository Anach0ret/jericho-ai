"""Задача запуска (`JERICHO_ERRAND`): у каждой свой сеанс — разговор, «да?», прочитанное; замок фразы и долгое — общие.

План 104 §10.1, решение Р15 (103 §19): задача — своя папка сеанса, как у пользователя (`test_users.py`). Папка выбирает
данные штатного кода, а не запрещает доступ: адрес задачи проверяет приём до сборки, а сборка без открытой задачи отказывает.
"""

import logging
from dataclasses import replace

import pytest

from jericho.core.assembly.installation import Installation, InstallationError
from jericho.core.assembly.state import State, StateFiles, build_state
from jericho.core.journal.adapters.jsonl import JsonLinesLogReader
from jericho.core.services.paths import Paths


def attempt(installation: Installation, errand: str, user: str = "") -> Installation:
    users = {Installation.USER_VARIABLE: user} if user else {}
    return replace(installation, environment={**installation.environment, Installation.ERRAND_VARIABLE: errand, **users})


def opened(installation: Installation, errand: str, user: str = "") -> State:
    """Попытка задачи, которую приём уже завёл."""
    running = attempt(installation, errand, user)
    settings = running.settings()
    Paths.under(settings.state_name, running.dirs).for_user(running.user).open_errand(errand)
    return build_state(settings, running)


class TestErrandSession:
    def test_each_errand_has_its_own_session_and_shares_the_lock_and_journal(self, installation: Installation) -> None:
        video, lecture = opened(installation, "video"), opened(installation, "lecture")
        plain = build_state(installation.settings(), installation)

        assert video.files.confirmation != lecture.files.confirmation
        assert video.files.confirmation.parent.name == "video"
        assert video.files.private_replies.parent == video.files.confirmation.parent      # личные ответы — тоже свои
        assert video.files.phrase_lock == lecture.files.phrase_lock == plain.files.phrase_lock     # в АС1 работа одна за раз
        assert video.files.journal == lecture.files.journal == plain.files.journal

    def test_errand_session_lies_in_the_session_of_its_user(self, installation: Installation) -> None:
        video = opened(installation, "video", user="1001")

        assert video.files.confirmation.parent.parts[-4:] == ("users", "1001", "errands", "video")
        assert video.files.paths.session.name == "1001"

    def test_yes_in_one_errand_does_not_confirm_the_question_of_another(self, installation: Installation) -> None:
        """C03: два открытых вопроса «да?» в двух задачах не затирают друг друга."""
        video = opened(installation, "video")
        video.gate.consent("open_video", {"title": "Python X"}, "открыть видео")
        lecture = opened(installation, "lecture")
        lecture.gate.consent("send_form", {"lecture": "Архитектура"}, "отправить регистрацию")

        asked = {name: opened(installation, name).confirmations.pending() for name in ("video", "lecture")}
        assert {name: pending.tool if pending else None for name, pending in asked.items()} == {"video": "open_video", "lecture": "send_form"}

    def test_journal_says_which_errand_the_attempt_belongs_to(self, installation: Installation) -> None:
        built = opened(installation, "video")
        logging.getLogger("jericho.test").info("phrase", extra={"data": {"phrase": "включи видео"}})

        assert JsonLinesLogReader(built.files.journal).tail(1)[0].errand == "video"
        assert built.errand == "video"

    def test_tool_server_keeps_the_errand(self, installation: Installation) -> None:
        assert attempt(installation, "video").tool_server_environment("run-1")[Installation.ERRAND_VARIABLE] == "video"
        assert Installation.ERRAND_VARIABLE not in installation.tool_server_environment("run-1")

    def test_files_of_the_assistant_cover_the_sessions_of_errands(self, installation: Installation) -> None:
        """Файловые ручки попытки не дотянутся до «да» и разговора другой задачи: они под защитой, как сеансы пользователей."""
        video, lecture = opened(installation, "video"), opened(installation, "lecture")

        assert any(lecture.files.confirmation.is_relative_to(path) for path in video.services.own_paths)


class TestErrandIsOpenedOnlyByReception:
    def test_attempt_of_an_errand_that_was_not_opened_is_refused_and_creates_nothing(self, installation: Installation) -> None:
        """Старая попытка не воскресит убранную задачу (разбор 22.11.2026, §8 №4 варианта 116)."""
        running = attempt(installation, "gone")

        with pytest.raises(InstallationError, match="not open.*reception"):
            build_state(running.settings(), running)
        assert not StateFiles(running.settings(), running).paths.runtime_dir.exists()

    @pytest.mark.parametrize("errand", ["../video", "a b", "x" * 65])
    def test_errand_that_would_escape_its_folder_is_refused(self, installation: Installation, errand: str) -> None:
        running = attempt(installation, errand)

        with pytest.raises(InstallationError, match="JERICHO_ERRAND"):
            build_state(running.settings(), running)
