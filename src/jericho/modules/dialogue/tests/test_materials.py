"""Снимок сохраняет доказательства ответа, но не обходит допуск модели и изоляцию разговора."""

import json
import logging
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import ClassVar

import pytest

from jericho.backends.mcp_tools.server import JerichoMcpServer
from jericho.core import Coverage, Material, ResultLabels, Risk, Tool, ToolDescription, ToolImage, ToolRequest, ToolResult
from jericho.core.agent.active_backend import ActiveBackend
from jericho.core.agent.entities import AgentReply, BackendAnswer, ReplyStatus
from jericho.core.agent.handle_phrase import HandlePhrase
from jericho.core.journal.adapters.jsonl import JsonLinesFormatter, JsonLinesLogReader
from jericho.core.journal.private_run import PrivateRun
from jericho.core.journal.run_trail import RunTrail
from jericho.core.services.adapters.file_lock import FileLock
from jericho.core.services.confirmation import ConfirmationGate
from jericho.core.services.foreign import ForeignText
from jericho.core.services.locked_list import LockedList
from jericho.core.testing import NOON, Confirmations, FakeBackend, builder
from jericho.core.tools.confirm import Confirm
from jericho.core.tools.dispatcher import ToolDispatcher
from jericho.core.tools.middleware import Journal, Refusals
from jericho.core.tools.policy import RiskPolicy
from jericho.modules.dialogue.adapters.conversation_file import JsonFileConversationMemory
from jericho.modules.dialogue.adapters.snapshot_file import JsonSnapshotStore
from jericho.modules.dialogue.coverage import ReadCoverages, ReadReceipt
from jericho.modules.dialogue.foreign import ForeignReadInRun
from jericho.modules.dialogue.materials import MaterialCapture, RunReadings, SnapshotShelf
from jericho.modules.dialogue.read_context import ReadContext
from jericho.modules.dialogue.task_layer import Conversation
from jericho.modules.dialogue.testing import Memory

SECRET = "private-marker-113"


class Clock:
    def __init__(self) -> None:
        self.time = NOON

    def __call__(self) -> datetime:
        return self.time


def shelf_at(path: Path, clock: Clock | None = None, limit: int = 10, size: int = 1024 * 256) -> SnapshotShelf:
    return SnapshotShelf(
        LockedList(JsonSnapshotStore(path / "context.json"), FileLock(path / "context.lock", 2)),
        clock or Clock(), timedelta(minutes=10), limit, size,
    )


class Reading(Tool[ToolRequest]):
    name = "reading"
    risk = Risk.READ
    request_type = ToolRequest
    description = ToolDescription(when="Чтение.", does="Читает.", returns="Текст.", refusals="Нет.")
    private: ClassVar[tuple[str, ...]] = ("text",)

    def __init__(self, result: ToolResult | None = None) -> None:
        self.result = result or ToolResult.success(text=SECRET, memo="прочитал источник").reading(
            Material("чат", "private-title-and-address", Coverage(100, "сообщ.", 115), ("external",)),
        )

    def _run(self, request: ToolRequest) -> ToolResult:
        return self.result


class PublicReading(Reading):
    private: ClassVar[tuple[str, ...]] = ()


class Outbound(PublicReading):
    name = "outbound"
    outbound = True


def dispatcher(
    shelf: SnapshotShelf, run: str = "r1", user: str = "alice", backend: str = "main", attended: bool = True,
    foreign: ForeignText | None = None, trusted: tuple[str, ...] | None = None,
) -> ToolDispatcher:
    policy = RiskPolicy(
        ConfirmationGate(Confirmations(), run, attended=attended), private_backends=trusted,
        active=ActiveBackend(backend, "main"), foreign=foreign,
    )
    return ToolDispatcher([Journal, Refusals, MaterialCapture(shelf, run, user, attended)], policy=policy)


def kept(shelf: SnapshotShelf, labels: ResultLabels | None = None, run: str = "r1", user: str = "alice") -> str:
    return shelf.keep(
        run, user, Material("чат", "private-title-and-address", Coverage(100, "сообщ.", 115)), labels if labels is not None else ResultLabels(private=True), {"messages": [SECRET]},
    ).id


@pytest.fixture
def coverage_journal(tmp_path: Path):
    logger = logging.getLogger("jericho.modules.dialogue.coverage")
    previous = logger.level
    handler = logging.FileHandler(tmp_path / "coverage.jsonl", encoding="utf-8")
    handler.setFormatter(JsonLinesFormatter(""))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield JsonLinesLogReader(tmp_path / "coverage.jsonl")
    finally:
        logger.removeHandler(handler)
        handler.close()
        logger.setLevel(previous)


class TestSnapshotLifecycle:
    def test_exact_material_is_retained_after_source_changes(self, tmp_path: Path) -> None:
        shelf = shelf_at(tmp_path)
        reader = Reading()
        assert dispatcher(shelf).call(reader, {}).ok
        reader.result = ToolResult.success(text="источник изменился")
        identifier, = shelf.of_run("r1", "alice")
        result = dispatcher(shelf, "r2").call(ReadContext(shelf, "alice", "r2"), {"id": identifier})
        assert SECRET in str(result.data["material"])
        assert "источник изменился" not in str(result.data)
        assert "100 из 115" in str(result.data["coverage"])
        assert shelf.of_run("r2", "alice") == (identifier,)

    def test_expired_material_is_removed_from_disk_on_access(self, tmp_path: Path) -> None:
        clock = Clock()
        shelf = shelf_at(tmp_path, clock)
        identifier = kept(shelf)
        clock.time += timedelta(minutes=11)
        assert shelf.alive((identifier,), "alice") == []
        assert SECRET not in (tmp_path / "context.json").read_text(encoding="utf-8")
        assert dispatcher(shelf).call(ReadContext(shelf, "alice", "r2"), {"id": identifier}).error == "context_gone"

    def test_user_and_run_are_both_required_for_cards(self, tmp_path: Path) -> None:
        shelf = shelf_at(tmp_path)
        identifier = kept(shelf)
        assert shelf.of_run("r1", "bob") == ()
        assert RunReadings(shelf, "r1", "bob").card((identifier,)) == ""
        assert dispatcher(shelf, user="bob").call(ReadContext(shelf, "bob", "r2"), {"id": identifier}).error == "context_gone"

    def test_limits_are_visible_and_utf8_stays_valid(self, tmp_path: Path) -> None:
        shelf = shelf_at(tmp_path, limit=1, size=40)
        first = kept(shelf)
        second = shelf.keep("r2", "alice", Material("вывод", "process", Coverage(500, "знаков")), ResultLabels(), {"text": "я" * 500})
        assert shelf.alive((first,), "alice") == []
        assert len(second.data.encode()) <= 40 and not second.whole
        assert "не полностью" in second.card()

    def test_reading_again_does_not_extend_absolute_retention(self, tmp_path: Path) -> None:
        clock = Clock()
        shelf = shelf_at(tmp_path, clock)
        identifier = kept(shelf)
        clock.time += timedelta(minutes=9)
        assert dispatcher(shelf, "r2").call(ReadContext(shelf, "alice", "r2"), {"id": identifier}).ok
        clock.time += timedelta(minutes=2)
        assert shelf.take(identifier, "alice", "r3") is None

    def test_pagination_returns_every_character_once(self, tmp_path: Path) -> None:
        shelf = shelf_at(tmp_path)
        identifier = shelf.keep("r1", "alice", Material("письмо", "mail", Coverage(30000, "знаков")), ResultLabels(), {"text": "я" * 30000}).id
        tool = ReadContext(shelf, "alice", "r2")
        parts: list[str] = []
        start = 0
        while True:
            data = dispatcher(shelf, "r2").call(tool, {"id": identifier, "start": start}).data
            parts.append(str(data["material"]))
            if not data["left"]:
                break
            start = int(str(data["next_start"]))
        assert json.loads("".join(parts)) == {"text": "я" * 30000}

    @pytest.mark.parametrize("attended", [True, False])
    def test_only_attended_successful_material_is_captured(self, tmp_path: Path, attended: bool) -> None:
        shelf = shelf_at(tmp_path)
        dispatch = dispatcher(shelf, attended=attended)
        dispatch.call(Reading(), {})
        dispatch.call(Reading(ToolResult.failure("no_text")), {})
        dispatch.call(Reading(ToolResult.success(text="вспомогательное")), {})
        assert len(shelf.of_run("r1", "alice")) == int(attended)

    def test_images_are_explicitly_not_saved_as_a_complete_snapshot(self, tmp_path: Path) -> None:
        shelf = shelf_at(tmp_path)
        result = Reading().result.showing([ToolImage(b"image")])
        dispatcher(shelf).call(Reading(result), {})
        identifier, = shelf.of_run("r1", "alice")
        assert not shelf.alive((identifier,), "alice")[0].whole


class TestResultProtection:
    @pytest.mark.parametrize("protection", ["local", "private", "labels"])
    def test_confirmation_captures_one_snapshot_with_the_original_protection(self, tmp_path: Path, protection: str) -> None:
        class EffectReading(PublicReading):
            risk = Risk.EFFECT
            local: ClassVar[bool] = protection == "local"
            private: ClassVar[tuple[str, ...]] = ("text",) if protection == "private" else ()

        shelf, confirmations = shelf_at(tmp_path), Confirmations()
        result = ToolResult.success(text=SECRET).reading(Material("вывод", "program", Coverage(1, "строк"), ("external",)))
        if protection == "labels":
            result = result.labelled(ResultLabels(private=True, local=True))
        reader = EffectReading(result)

        def phase(run: str, gate: ConfirmationGate) -> ToolDispatcher:
            return ToolDispatcher(
                [Refusals, MaterialCapture(shelf, run, "alice", True)],
                policy=RiskPolicy(gate, active=ActiveBackend("main", "main")),
            )

        first = phase("asked", ConfirmationGate(confirmations, "asked"))
        assert first.call(reader, {}).error == "needs_confirm"
        assert shelf.of_run("asked", "alice") == ()
        gate = ConfirmationGate(confirmations, "confirmed")
        gate.user_said_yes()
        second = phase("confirmed", gate)
        assert second.call(Confirm(gate, second, [reader], second.session), {}).ok
        identifier, = shelf.of_run("confirmed", "alice")
        snapshot, = shelf.alive((identifier,), "alice")
        assert snapshot.labels.local == (protection in {"local", "labels"})
        assert snapshot.labels.private == (protection in {"private", "labels"})
        assert snapshot.labels.foreign == ("external",)
        assert dispatcher(shelf, "next", backend="spare").call(ReadContext(shelf, "alice", "next"), {"id": identifier}).error == "private_needs_trusted_model"
        trusted = dispatcher(shelf, "next").call(ReadContext(shelf, "alice", "next"), {"id": identifier})
        assert SECRET in str(trusted.data["material"])

    @pytest.mark.parametrize("labels", [ResultLabels(private=True), ResultLabels(local=True)])
    @pytest.mark.parametrize("ok", [True, False])
    def test_result_is_checked_even_on_failure_without_capture_layer(self, tmp_path: Path, labels: ResultLabels, ok: bool) -> None:
        result = ToolResult(ok=ok, error="failed", data={"text": SECRET}).labelled(labels)
        policy = RiskPolicy(ConfirmationGate(Confirmations(), "r"), active=ActiveBackend("spare", "main"))
        dispatched = ToolDispatcher([Refusals], policy=policy).call(PublicReading(result), {})
        assert dispatched.error == "private_needs_trusted_model"
        assert SECRET not in str(dispatched.to_dict())

    @pytest.mark.parametrize("trusted,backend,allowed", [(None, "main", True), (None, "spare", False), ((), "main", False), (("spare",), "spare", True), ((), "", True)])
    def test_trust_configuration_is_preserved(self, tmp_path: Path, trusted: tuple[str, ...] | None, backend: str, allowed: bool) -> None:
        shelf = shelf_at(tmp_path)
        identifier = kept(shelf)
        result = dispatcher(shelf, backend=backend, trusted=trusted).call(ReadContext(shelf, "alice", "r2"), {"id": identifier})
        assert result.ok == allowed
        assert (SECRET in str(result.data)) == allowed

    @pytest.mark.parametrize("labels", [ResultLabels(private=True, foreign=("external",)), ResultLabels(local=True, foreign=("external",))])
    def test_reading_restores_outbound_barrier_and_masks_journal(self, tmp_path: Path, caplog: pytest.LogCaptureFixture, labels: ResultLabels) -> None:
        shelf = shelf_at(tmp_path)
        identifier = kept(shelf, labels)
        foreign = ForeignText()
        dispatch = dispatcher(shelf, "r2", foreign=foreign)
        with caplog.at_level(logging.INFO, logger="jericho"):
            assert dispatch.call(ReadContext(shelf, "alice", "r2"), {"id": identifier}).ok
        assert foreign.sources == {"external"}
        assert dispatch.session.private_read == labels.private and dispatch.session.local_read == labels.local
        assert dispatch.call(Outbound(), {}).error == "needs_confirm"
        records = [record.data for record in caplog.records if hasattr(record, "data")]  # pyright: ignore[reportAttributeAccessIssue]
        assert SECRET not in str(records)
        entry = next(record for record in records if record.get("tool") == "read_context")
        assert bool(entry.get("private")) == labels.private
        assert entry["result"]["memo"] == f"перечитал прочитанное ({identifier})"
        assert any(record.get("source") == "external" for record in records)

    def test_labels_cannot_be_weakened_by_a_second_call(self) -> None:
        result = ToolResult.success().labelled(ResultLabels(private=True, foreign=("a",))).labelled(ResultLabels(local=True, foreign=("b",)))
        assert result.labels == ResultLabels(True, True, ("a", "b"))

    @pytest.mark.parametrize("declared_private", [False, True])
    def test_only_declared_safe_fields_are_unmasked_and_private_wins(self, tmp_path: Path, caplog: pytest.LogCaptureFixture, declared_private: bool) -> None:
        class Labeled(PublicReading):
            journal_safe: ClassVar[tuple[str, ...]] = ("memo",)
            private: ClassVar[tuple[str, ...]] = ("memo",) if declared_private else ()

        result = ToolResult.success(memo="безопасная пометка", text=SECRET).labelled(ResultLabels(private=True))
        with caplog.at_level(logging.INFO, logger="jericho"):
            dispatcher(shelf_at(tmp_path)).call(Labeled(result), {})
        records = [getattr(record, "data", {}) for record in caplog.records]
        entry = next(record for record in records if record.get("tool") == "reading")
        assert entry["result"]["memo"] == ("скрыто: 18 знаков" if declared_private else "безопасная пометка")
        assert SECRET not in str(records)

    def test_undeclared_memo_is_not_automatically_safe(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        result = ToolResult.success(memo=SECRET, text=SECRET).labelled(ResultLabels(private=True))
        with caplog.at_level(logging.INFO, logger="jericho"):
            dispatcher(shelf_at(tmp_path)).call(PublicReading(result), {})
        assert SECRET not in str([getattr(record, "data", {}) for record in caplog.records])

    def test_plain_result_with_dynamic_labels_is_also_hidden(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        shelf = shelf_at(tmp_path)
        with caplog.at_level(logging.INFO, logger="jericho"):
            dispatcher(shelf).call(PublicReading(ToolResult.success(text=SECRET).labelled(ResultLabels(private=True))), {})
        assert SECRET not in str([getattr(record, "data", {}) for record in caplog.records])


class TestConversationMaterial:
    def test_coverage_is_rendered_by_code_even_if_model_claims_complete_reading(self, tmp_path: Path, coverage_journal: JsonLinesLogReader) -> None:
        shelf = shelf_at(tmp_path)
        identifier = kept(shelf, run="answer")
        ReadReceipt(identifier, Coverage(100, "сообщ.", 115), True).record("answer", "alice")
        backend = FakeBackend({"status": "done", "message": "Прочитал весь чат"})
        result = HandlePhrase(builder(), backend, [Conversation(Memory(), readings=RunReadings(shelf, "answer", "alice"), coverage=ReadCoverages(coverage_journal, "answer", "alice"))]).execute("что там?")
        assert result.message.startswith("Покрытие выборки: 100 из 115 сообщ.\n")
        assert identifier not in result.message and "private-title-and-address" not in result.message

    def test_complete_coverage_and_storage_truncation_are_explicit(self, tmp_path: Path, coverage_journal: JsonLinesLogReader) -> None:
        shelf = shelf_at(tmp_path, size=40)
        snapshot = shelf.keep("answer", "alice", Material("чат", "private-title", Coverage(147, "сообщ.", 147)), ResultLabels(), {"text": "я" * 100})
        ReadReceipt(snapshot.id, snapshot.coverage, snapshot.whole).record("answer", "alice")
        backend = FakeBackend({"status": "done", "message": "сводка"})
        result = HandlePhrase(builder(), backend, [Conversation(Memory(), readings=RunReadings(shelf, "answer", "alice"), coverage=ReadCoverages(coverage_journal, "answer", "alice"))]).execute("сводка")
        assert "147 из 147 сообщ." in result.message and "снимок сохранён не полностью" in result.message

    def test_fully_read_material_adds_no_coverage_line(self, coverage_journal: JsonLinesLogReader) -> None:
        ReadReceipt("ctx-page", Coverage(4790, "знаков", 4790), True).record("answer", "alice")
        assert ReadCoverages(coverage_journal, "answer", "alice")() == ""

    def test_only_incomplete_readings_are_named(self, coverage_journal: JsonLinesLogReader) -> None:
        ReadReceipt("ctx-whole", Coverage(4790, "знаков", 4790), True).record("answer", "alice")
        ReadReceipt("ctx-part", Coverage(6000, "знаков", 24478), True).record("answer", "alice")
        ReadReceipt("ctx-unknown", Coverage(30, "сообщ."), True).record("answer", "alice")
        assert ReadCoverages(coverage_journal, "answer", "alice")() == "Покрытие выборки: 6000 из 24478 знаков; 30 сообщ. (всего неизвестно)"

    def test_tool_may_ask_to_confirm_a_complete_selection(self, coverage_journal: JsonLinesLogReader) -> None:
        ReadReceipt("ctx-page", Coverage(4790, "знаков", 4790), True).record("answer", "alice")
        ReadReceipt("ctx-chat", Coverage(147, "сообщ.", 147, report_whole=True), True).record("answer", "alice")
        assert ReadCoverages(coverage_journal, "answer", "alice")() == "Покрытие выборки: 147 из 147 сообщ."

    def test_snapshot_keeps_the_wish_to_confirm_complete_reading(self, tmp_path: Path) -> None:
        shelf = shelf_at(tmp_path)
        shelf.keep("answer", "alice", Material("чат", "chat", Coverage(147, "сообщ.", 147, report_whole=True)), ResultLabels(), {"text": "я"})
        reopened = shelf_at(tmp_path)
        snapshot, = reopened.alive(reopened.of_run("answer", "alice"), "alice")
        assert snapshot.coverage == Coverage(147, "сообщ.", 147, report_whole=True)

    def test_followup_uses_snapshot_after_a_summary_without_the_evidence(self, tmp_path: Path) -> None:
        shelf, memory = shelf_at(tmp_path), Memory()
        first_dispatch = dispatcher(shelf)

        class FirstBackend:
            def ask(self, system_prompt: str, phrase: str) -> BackendAnswer:
                assert first_dispatch.call(Reading(), {}).ok
                return BackendAnswer(structured={"status": "done", "message": "краткая сводка без упоминания"})

        HandlePhrase(builder(), FirstBackend(), [Conversation(memory, private=lambda: ("прочитал источник",), readings=RunReadings(shelf, "r1", "alice"))]).execute("прочитай непрочитанные")
        identifier, = memory.exchanges[-1].materials

        class FollowupBackend:
            def ask(self, system_prompt: str, phrase: str) -> BackendAnswer:
                assert identifier in phrase and "100 из 115" in phrase
                assert SECRET not in phrase and "private-title-and-address" not in phrase
                result = dispatcher(shelf, "r2").call(ReadContext(shelf, "alice", "r2"), {"id": identifier})
                assert SECRET in str(result.data["material"])
                return BackendAnswer(structured={"status": "done", "message": "в прочитанных есть упоминание"})

        HandlePhrase(builder(), FollowupBackend(), [Conversation(memory, private=lambda: ("перечитал источник",), readings=RunReadings(shelf, "r2", "alice"))]).execute("про меня ничего не было?")
        assert memory.exchanges[-1].materials == (identifier,)
        assert SECRET not in str(memory.exchanges)

    def test_long_followup_multiple_sources_and_new_topic(self, tmp_path: Path) -> None:
        shelf, memory = shelf_at(tmp_path), Memory()
        first, second = kept(shelf), kept(shelf)
        memory.remember("прочитай два источника", AgentReply(ReplyStatus.DONE, "прочитал"), materials=(first, second))
        layer = Conversation(memory, readings=RunReadings(shelf, "r2", "alice"))
        backend = FakeBackend({"status": "done", "message": "ответ"})
        handle = HandlePhrase(builder(), backend, [layer])
        handle.execute("нет, я про сообщения, которые ты только что прочитал")
        assert first in backend.asked[-1][1] and second in backend.asked[-1][1]
        # Новая команда имеет приоритет над оставшейся служебной подсказкой.
        reply = handle.execute("включи музыку")
        assert backend.asked[-1][1].startswith("включи музыку")
        assert reply.message == "ответ"

    def test_correction_recovers_source_after_a_reply_without_reading(self, tmp_path: Path) -> None:
        shelf, memory = shelf_at(tmp_path), Memory()
        identifier = kept(shelf)
        memory.remember("прочитай чат", AgentReply(ReplyStatus.DONE, "сводка"), materials=(identifier,))
        backend = FakeBackend({"status": "done", "message": "ответил без чтения"})
        handle = HandlePhrase(builder(), backend, [Conversation(memory, readings=RunReadings(shelf, "r2", "alice"))])
        handle.execute("про меня ничего не было?")
        assert memory.exchanges[-1].materials == ()
        handle.execute("нет, я про сообщения которые ты только что прочитал")
        assert identifier in backend.asked[-1][1]

    def test_new_reading_replaces_group_instead_of_collecting_old_topics(self, tmp_path: Path) -> None:
        shelf, memory = shelf_at(tmp_path), Memory()
        first = kept(shelf)
        second, third = kept(shelf), kept(shelf)
        memory.remember("прочитай чат", AgentReply(ReplyStatus.DONE, "прочитал"), materials=(first,))
        memory.remember("прочитай два письма", AgentReply(ReplyStatus.DONE, "прочитал"), materials=(second, third))
        memory.remember("поясни", AgentReply(ReplyStatus.DONE, "ответил без чтения"))
        backend = FakeBackend({"status": "done", "message": "готово"})
        HandlePhrase(builder(), backend, [Conversation(memory, readings=RunReadings(shelf, "r3", "alice"))]).execute("кто это написал и когда?")
        sent = backend.asked[-1][1]
        assert second in sent and third in sent and first not in sent

    def test_expired_latest_group_does_not_resurrect_older_subject(self, tmp_path: Path) -> None:
        clock = Clock()
        shelf, memory = shelf_at(tmp_path, clock), Memory()
        expired = kept(shelf)
        clock.time += timedelta(minutes=9)
        alive = kept(shelf)
        # Последним обсуждали более старую выборку, срок которой сейчас выйдет.
        memory.remember("новое чтение", AgentReply(ReplyStatus.DONE, "прочитал"), materials=(alive,))
        memory.remember("вернись к старому", AgentReply(ReplyStatus.DONE, "прочитал"), materials=(expired,))
        clock.time += timedelta(minutes=2)
        backend = FakeBackend({"status": "done", "message": "готово"})
        HandlePhrase(builder(), backend, [Conversation(memory, readings=RunReadings(shelf, "r3", "alice"))]).execute("кто там говорил про защиту?")
        assert alive not in backend.asked[-1][1] and expired not in backend.asked[-1][1]

    def test_subject_disappears_with_the_bounded_conversation_history(self, tmp_path: Path) -> None:
        shelf = shelf_at(tmp_path)
        memory = JsonFileConversationMemory(tmp_path / "conversation.json", clock=Clock())
        identifier = kept(shelf)
        memory.remember("прочитай", AgentReply(ReplyStatus.DONE, "прочитал"), materials=(identifier,))
        backend = FakeBackend({"status": "done", "message": "готово"})
        handle = HandlePhrase(builder(), backend, [Conversation(memory, readings=RunReadings(shelf, "r2", "alice"))])
        for _ in range(4):
            handle.execute("другая команда")
        assert identifier in backend.asked[0][1] and identifier not in backend.asked[-1][1]
        assert shelf.alive((identifier,), "alice")  # исчезла ссылка из разговора, а не сам материал

    def test_clarification_keeps_the_sources_for_the_answer(self, tmp_path: Path) -> None:
        shelf, memory = shelf_at(tmp_path), Memory()
        first, second = kept(shelf), kept(shelf)
        memory.remember("прочитай два источника", AgentReply(ReplyStatus.DONE, "прочитал"), materials=(first, second))
        backend = FakeBackend({"status": "clarify", "message": "В первом или втором?"})
        handle = HandlePhrase(builder(), backend, [Conversation(memory, readings=RunReadings(shelf, "r2", "alice"))])
        handle.execute("что решили?")
        assert memory.exchanges[-1].materials == (first, second)
        handle.execute("в первом")
        assert first in backend.asked[-1][1] and second in backend.asked[-1][1]

    def test_clarification_keeps_recovered_group_after_original_exchange_is_evicted(self, tmp_path: Path) -> None:
        shelf = shelf_at(tmp_path)
        memory = JsonFileConversationMemory(tmp_path / "conversation.json", clock=Clock())
        first, second = kept(shelf), kept(shelf)
        memory.remember("прочитай два источника", AgentReply(ReplyStatus.DONE, "прочитал"), materials=(first, second))
        layer = Conversation(memory, readings=RunReadings(shelf, "followup", "alice"))
        backend = FakeBackend({"status": "done", "message": "ответ без чтения"})
        handle = HandlePhrase(builder(), backend, [layer])
        handle.execute("первый вопрос")
        handle.execute("второй вопрос")
        clarify = FakeBackend({"status": "clarify", "message": "В первом или втором?"})
        HandlePhrase(builder(), clarify, [layer]).execute("про какой источник?")
        assert memory.recent()[-1].materials == (first, second)
        assert all(exchange.phrase != "прочитай два источника" for exchange in memory.recent())
        answer = FakeBackend({"status": "done", "message": "ответ"})
        HandlePhrase(builder(), answer, [layer]).execute("в первом")
        assert first in answer.asked[-1][1] and second in answer.asked[-1][1]

    def test_reading_during_clarification_replaces_inherited_group(self, tmp_path: Path) -> None:
        shelf, memory = shelf_at(tmp_path), Memory()
        previous = kept(shelf)
        memory.remember("прочитай", AgentReply(ReplyStatus.DONE, "прочитал"), materials=(previous,))
        current = kept(shelf, run="clarify")
        backend = FakeBackend({"status": "clarify", "message": "Что именно в новом источнике?"})
        HandlePhrase(builder(), backend, [Conversation(memory, readings=RunReadings(shelf, "clarify", "alice"))]).execute("прочитай другой источник")
        assert memory.recent()[-1].materials == (current,)

    def test_links_survive_conversation_file(self, tmp_path: Path) -> None:
        file = tmp_path / "conversation.json"
        JsonFileConversationMemory(file, clock=Clock()).remember("прочитай", AgentReply(ReplyStatus.DONE, "готово"), materials=("ctx-reference",))
        assert JsonFileConversationMemory(file, clock=Clock()).recent()[0].materials == ("ctx-reference",)

    @pytest.mark.parametrize("labels", [ResultLabels(private=True, foreign=("external",)), ResultLabels(local=True, foreign=("external",))])
    def test_mcp_in_another_process_restores_labels_and_run_links(self, tmp_path: Path, labels: ResultLabels) -> None:
        shelf = shelf_at(tmp_path)
        identifier = kept(shelf, labels)
        script = '''
import json, sys
from pathlib import Path
from jericho.modules.dialogue.tests.test_materials import Outbound, shelf_at, dispatcher
from jericho.modules.dialogue.read_context import ReadContext
from jericho.backends.mcp_tools.server import JerichoMcpServer
from jericho.core.journal.adapters.jsonl import LoggingConfigurator
LoggingConfigurator(Path(sys.argv[1]) / "journal.jsonl", "child").configure()
shelf = shelf_at(Path(sys.argv[1]))
dispatch = dispatcher(shelf, "child")
server = JerichoMcpServer([ReadContext(shelf, "alice", "child")], dispatch)
result = server.call("read_context", {"id": sys.argv[2]})
barrier = dispatch.call(Outbound(), {})
print(json.dumps({"ok": result["ok"], "private": dispatch.session.private_read, "local": dispatch.session.local_read, "barrier": barrier.error}))
'''
        process = subprocess.run([sys.executable, "-c", script, str(tmp_path), identifier], capture_output=True, text=True, encoding="utf-8", check=True, timeout=20)
        assert json.loads(process.stdout) == {"ok": True, "private": labels.private, "local": labels.local, "barrier": "needs_confirm"}
        assert shelf.of_run("child", "alice") == (identifier,)
        assert ReadCoverages(JsonLinesLogReader(tmp_path / "journal.jsonl"), "child", "alice")() == "Покрытие выборки: 100 из 115 сообщ."
        assert shelf.of_run("other", "alice") == ()
        journal = JsonLinesLogReader(tmp_path / "journal.jsonl")
        assert ForeignReadInRun(journal, "child", ForeignText())() == ("external",)
        memo = f"перечитал прочитанное ({identifier})"
        expected = (memo,) if labels.private else ()
        assert PrivateRun(journal, "child")() == expected
        assert RunTrail(journal, "child", mark=lambda: None)().memos == expected
        memory = Memory()
        HandlePhrase(builder(), FakeBackend({"status": "done", "message": "ответ по источнику"}), [
            Conversation(memory, private=PrivateRun(journal, "child"), readings=RunReadings(shelf, "child", "alice")),
        ]).execute("что там?")
        assert memory.exchanges[-1].message == (memo + " (полный текст ответа — ручка last_reply)" if labels.private else "ответ по источнику")
        assert SECRET not in (tmp_path / "journal.jsonl").read_text(encoding="utf-8")

    def test_mcp_denied_response_contains_no_material(self, tmp_path: Path) -> None:
        shelf = shelf_at(tmp_path)
        identifier = kept(shelf)
        server = JerichoMcpServer([ReadContext(shelf, "alice", "r2")], dispatcher(shelf, backend="spare"))
        reply = server.reply("read_context", {"id": identifier})
        assert reply.is_error and SECRET not in str(reply)


class TestCoverageLifetime:
    def test_successful_read_survives_expiry_without_extending_material_ttl(self, tmp_path: Path, coverage_journal: JsonLinesLogReader) -> None:
        clock = Clock()
        shelf = shelf_at(tmp_path, clock)
        identifier = kept(shelf)
        clock.time += timedelta(minutes=9, seconds=50)
        assert dispatcher(shelf, "answer").call(ReadContext(shelf, "alice", "answer"), {"id": identifier}).ok
        clock.time += timedelta(seconds=15)
        assert not shelf.alive((identifier,), "alice")
        assert ReadCoverages(coverage_journal, "answer", "alice")() == "Покрытие выборки: 100 из 115 сообщ."

    def test_eviction_keeps_both_readings_and_parts_do_not_duplicate_counts(self, tmp_path: Path, coverage_journal: JsonLinesLogReader) -> None:
        shelf = shelf_at(tmp_path, limit=1)
        dispatch = dispatcher(shelf, "answer")
        assert dispatch.call(Reading(), {}).ok
        identifier, = shelf.of_run("answer", "alice")
        assert dispatch.call(ReadContext(shelf, "alice", "answer"), {"id": identifier}).ok
        assert dispatch.call(Reading(), {}).ok
        assert not shelf.alive((identifier,), "alice")
        assert ReadCoverages(coverage_journal, "answer", "alice")() == "Покрытие выборки: 100 из 115 сообщ.; 100 из 115 сообщ."

    def test_denied_read_does_not_create_receipt(self, tmp_path: Path, coverage_journal: JsonLinesLogReader) -> None:
        shelf = shelf_at(tmp_path)
        identifier = kept(shelf)
        assert not dispatcher(shelf, "answer", backend="spare").call(ReadContext(shelf, "alice", "answer"), {"id": identifier}).ok
        assert ReadCoverages(coverage_journal, "answer", "alice")() == ""

    def test_receipts_are_scoped_to_user_and_run(self, coverage_journal: JsonLinesLogReader) -> None:
        ReadReceipt("ctx-one", Coverage(7, "сообщ.", 10), True).record("answer", "alice")
        ReadReceipt("ctx-two", Coverage(42, "сообщ.", 99), True).record("other", "alice")
        ReadReceipt("ctx-three", Coverage(20, "сообщ.", 50), True).record("answer", "bob")
        assert ReadCoverages(coverage_journal, "answer", "alice")() == "Покрытие выборки: 7 из 10 сообщ."

    def test_long_run_keeps_early_receipts(self, coverage_journal: JsonLinesLogReader) -> None:
        ReadReceipt("ctx-first", Coverage(1, "сообщ.", 2), True).record("answer", "alice")
        for _ in range(600):
            logging.getLogger("jericho.modules.dialogue.coverage").info("other")
        ReadReceipt("ctx-last", Coverage(3, "сообщ.", 4), True).record("answer", "alice")
        assert ReadCoverages(coverage_journal, "answer", "alice")() == "Покрытие выборки: 1 из 2 сообщ.; 3 из 4 сообщ."

    def test_confirmation_question_and_coverage_reach_voice_notification(self, tmp_path: Path, coverage_journal: JsonLinesLogReader) -> None:
        from jericho.core.agent.consent import AskedQuestion
        from jericho.modules.voice.voice_command import ReplyPresenter

        shelf = shelf_at(tmp_path)
        gate = ConfirmationGate(Confirmations(), "answer")
        dispatch = dispatcher(shelf, "answer")

        class Model:
            def ask(self, system_prompt: str, phrase: str) -> BackendAnswer:
                assert dispatch.call(Reading(), {}).ok
                gate.consent("send", {}, "отправить сводку")
                return BackendAnswer({"status": "clarify", "message": "Прочитал весь чат. Продолжить?"})

        result = HandlePhrase(builder(), Model(), [Conversation(Memory(), coverage=ReadCoverages(coverage_journal, "answer", "alice"))], question=AskedQuestion(gate)).execute("прочитай и отправь сводку")
        notification = ReplyPresenter().reply("прочитай и отправь", result)
        assert notification.body.startswith("Отправить сводку? Да или нет.\nПокрытие выборки: 100 из 115 сообщ.")
        assert result.options == ("Да", "Нет")
        assert result.message.count("Покрытие выборки:") == 1


    @pytest.mark.parametrize("rotate", [False, True])
    def test_broken_lines_do_not_hide_early_receipts(self, tmp_path: Path, coverage_journal: JsonLinesLogReader, rotate: bool) -> None:
        ReadReceipt("ctx-first", Coverage(1, "сообщ.", 2), True).record("answer", "alice")
        for _ in range(600):
            logging.getLogger("jericho.modules.dialogue.coverage").info("other")
        ReadReceipt("ctx-last", Coverage(3, "сообщ.", 4), True).record("answer", "alice")
        path = tmp_path / "coverage.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        lines.insert(-2, '{"time":')
        if rotate:
            path.with_suffix(".jsonl.1").write_text("\n".join(lines[:-100]), encoding="utf-8")
            lines = lines[-100:]
        path.write_text("\n".join(lines), encoding="utf-8")
        assert len(coverage_journal.tail(500)) == 500
        assert ReadCoverages(coverage_journal, "answer", "alice")() == "Покрытие выборки: 1 из 2 сообщ.; 3 из 4 сообщ."
