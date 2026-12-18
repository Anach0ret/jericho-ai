"""Служебные факты успешного чтения: без текста источника, независимо от жизни снимков."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from jericho.core.journal.entities import PhraseRecord
from jericho.core.journal.protocols import JournalReader
from jericho.core.tools.material import Coverage
from jericho.core.tools.result import ToolResult

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ReadReceipt:
    id: str
    coverage: Coverage
    whole: bool

    def record(self, run: str, user: str) -> None:
        logger.info("context_read", extra={"data": {
            "run": run, "user": user, "id": self.id, "coverage": self.coverage.to_dict(), "whole": self.whole,
        }})


@dataclass(frozen=True, slots=True)
class ContextRead(ToolResult):
    """Внутренний ответ read_context: квитанция не входит в ответ модели и проходит политику вместе с ним."""

    receipt: ReadReceipt | None = None


class ReadCoverages:
    """Читается и в процессе фразы: сервер ручек пишет тот же журнал. Повторы частей одного снимка объединяются.
    В строку попадает неполное (прочитано меньше, чем есть, объём неизвестен, снимок сохранён не целиком) и полное,
    если ручка просила его подтверждать (`Coverage.report_whole`)."""

    def __init__(self, journal: JournalReader, run: str, user: str) -> None:
        self._journal, self._run, self._user = journal, run, user

    def __call__(self) -> str:
        limit = 500
        entries = self._journal.tail(limit)
        # Длинная фраза не теряет ранние чтения из-за фиксированного хвоста журнала.
        while len(entries) == limit and not any(entry.run == self._run and entry.event == PhraseRecord.RECEIVED for entry in entries):
            limit *= 2
            entries = self._journal.tail(limit)
        found: dict[str, str] = {}
        for entry in entries:
            if entry.run != self._run or entry.user != self._user or entry.event != "context_read":
                continue
            data = entry.details
            count = data.get("coverage")
            if not isinstance(count, dict):
                continue
            coverage = Coverage.from_dict(count)
            whole = bool(data.get("whole"))
            if coverage.complete and whole and not coverage.report_whole:
                continue  # прочитано всё, а ручка не просила это подтверждать — строка была бы шумом
            amount = f"{coverage.taken} из {coverage.total} {coverage.unit}" if coverage.total is not None else f"{coverage.taken} {coverage.unit} (всего неизвестно)"
            found[str(data["id"])] = amount + ("" if whole else "; снимок сохранён не полностью")
        return f"Покрытие выборки: {'; '.join(found.values())}" if found else ""
