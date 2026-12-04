"""Снимки прочитанного в JSON-файле папки сеанса: на Linux — `$XDG_RUNTIME_DIR` (оперативная память, только владелец),
после выхода из системы их нет; на macOS и Windows папка сеанса — на диске, срок хранения держит код."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from jericho.core.services.adapters.json_file import JsonStateFile
from jericho.core.tools.material import Coverage, ResultLabels
from jericho.modules.dialogue.materials import Snapshot


class JsonSnapshotStore:
    def __init__(self, path: Path) -> None:
        self._file = JsonStateFile(path)

    def load(self) -> list[Snapshot]:
        """Нет файла — снимков нет; испорченный откладывается в сторону, а не затирается."""
        return self._file.read(self._parsed, [])

    def save(self, items: Sequence[Snapshot]) -> None:
        self._file.write([self._record(item) for item in items])

    @staticmethod
    def _record(item: Snapshot) -> dict[str, object]:
        labels = item.labels
        return {
            "id": item.id, "user": item.user, "time": item.time.isoformat(), "kind": item.kind, "source": item.source,
            "coverage": item.coverage.to_dict(), "labels": {"private": labels.private, "local": labels.local, "foreign": list(labels.foreign)},
            "data": item.data, "whole": item.whole, "runs": list(item.runs),
        }

    @staticmethod
    def _parsed(records: Any) -> list[Snapshot]:
        return [
            Snapshot(
                record["id"], record["user"], datetime.fromisoformat(record["time"]), record["kind"], record["source"],
                Coverage(record["coverage"]["taken"], record["coverage"]["unit"], record["coverage"].get("total")),
                ResultLabels(record["labels"]["private"], record["labels"]["local"], tuple(record["labels"]["foreign"])),
                record["data"], record["whole"], tuple(record["runs"]),
            )
            for record in records
        ]
